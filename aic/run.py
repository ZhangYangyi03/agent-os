"""run.py -- the search, not a script.

A fixed checklist counts as an answer only if the space is trivial. The space here
is (rule chain) x (flag tier), and which one wins is not predictable: on the
transpose kernel -O3 measures 1.9x SLOWER than -O0 because it vectorises a bad
store order, and tiling alone measured slower than no rewrite at all until the
4x4 register block was added. That is the phase-ordering problem, and the only
honest response to it is to measure the order rather than assume one.

So the search is:

    stage 1  flag ladder on the naive source            (the compiler's own work)
    stage 2  beam search over rule chains, width 2      (STOKE/Ansor's shape:
             enumerate, verify every candidate, keep the ones that measure well)
    stage 3  re-tune the flag tier on the winning chain  (undo the phase order)
    stage 4  PGO: profile-generate -> run -> profile-use (the axis flags cannot reach)
    stage 5  the model's candidates, same three gates   (ai.py)

Every stage stores its receipts in the JSON, including the ones that failed and
why, because the failures are what makes the wins believable.

    python aic/run.py --problem dot
    python aic/run.py --all --json aic/last-run.json
    python aic/run.py --serve
"""
import argparse
import itertools
import json
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ai            # noqa: E402
import kbench        # noqa: E402
import rules         # noqa: E402
from corpus import BY_ID, PROBLEMS  # noqa: E402

BEAM = 2          # how many chains survive a depth
MAX_RULES = 3     # a chain longer than this is a rewrite nobody can read


def pgo(problem, kernel_src, flags, label):
    """gcc's profile-guided path: build with counters, run the real workload, rebuild
    with the profile. This is the one axis -O3 cannot give you -- the compiler is
    told which branch of *this* kernel is hot instead of guessing."""
    rec = dict(label=label, flags=list(flags) + ["-fprofile-use"], rule="pgo",
               why="先插桩跑一遍真实输入，再按 profile 重编译", source=kernel_src)
    d = None
    try:
        d = os.path.join(os.environ.get("TEMP", "."), "aic-pgo-%d" % os.getpid())
        os.makedirs(d, exist_ok=True)
        cpath = os.path.join(d, "k.c")
        gen = os.path.join(d, "gen.exe")
        use = os.path.join(d, "use.exe")
        with open(cpath, "w", encoding="utf-8") as f:
            f.write(kbench.build_source(problem, kernel_src))
        cp = subprocess.run([kbench.GCC, "-O2", "-fprofile-generate", "-o", gen, cpath],
                            capture_output=True, text=True, timeout=120)
        if cp.returncode != 0:
            rec.update(ok=False, stage="pgo-generate", error=cp.stderr.strip()[:400])
            return rec
        subprocess.run([gen], cwd=d, capture_output=True, text=True, timeout=300)
        cp = subprocess.run([kbench.GCC] + list(flags) + ["-fprofile-use", "-o", use, cpath],
                            capture_output=True, text=True, timeout=120)
        if cp.returncode != 0:
            rec.update(ok=False, stage="pgo-use", error=cp.stderr.strip()[:400])
            return rec
        rp = subprocess.run([use], cwd=d, capture_output=True, text=True, timeout=300)
        outs, ms = kbench._parse(rp.stdout)
        ok, detail = kbench._matches(problem, outs, problem["ref"]())
        rec.update(ok=ok, ms=ms, verify=detail, out=outs[:4],
                   stage=None if ok else "verify")
        rec["gflops"] = round(problem["flops"] * problem["n"] / (ms / 1000.0) / 1e9, 2) if ms else None
        return rec
    except subprocess.TimeoutExpired:
        rec.update(ok=False, stage="pgo-timeout", error="插桩运行超时")
        return rec
    except Exception as e:  # noqa: BLE001
        rec.update(ok=False, stage="pgo-exception", error="%s: %s" % (type(e).__name__, e))
        return rec
    finally:
        if d and os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)


def run_problem(problem, use_ai=True, budget=120.0):
    t0 = time.time()
    attempts = []
    base = kbench.evaluate(problem, problem["kernel"], ["-O0"], "baseline -O0")
    attempts.append(base)
    if not base.get("ok"):
        return dict(problem=problem["id"], name=problem["name"], why=problem["why"],
                    attempts=attempts, error="基线自己就没过闸：" + str(base.get("error"))[:300])

    def consider(r, best):
        attempts.append(r)
        return r if (r.get("ok") and r["ms"] < best["ms"]) else best

    best = base

    # ---- stage 1: the flag ladder, no source change
    for name, flags in rules.FLAG_LADDER:
        best = consider(kbench.evaluate(problem, problem["kernel"], flags, "flags:" + name,
                                        dict(rule="flags", why="只换编译选项，不动源码")), best)

    # ---- stage 2: beam search over rule chains. Width is printed in the receipt
    # because it bounds how much of the space was actually looked at.
    beam = [([], problem["kernel"], "none")]
    for depth in range(MAX_RULES):
        cands = []
        for chain, src, _ in beam:
            for name, _fn in rules.RULES:
                if name in chain:
                    continue
                new_src, applied, skipped = rules.apply_chain(src, [name])
                if not applied:
                    if skipped:
                        attempts.append(dict(label="rules:%s" % "+".join(chain + [name]),
                                             flags=list(best["flags"]), ok=False, stage="inapplicable",
                                             error="规则形状不匹配，跳过（不是失败，是不适用）",
                                             rule=name, source=src))
                    continue
                cands.append((chain + applied, new_src, name))
        if not cands:
            break
        scored = []
        for chain, src, name in cands:
            rs = "+".join(chain)
            r = kbench.evaluate(problem, src, best["flags"], "rules:" + rs,
                                dict(rule=rs, why="；".join(rules.RULE_INFO[c] for c in chain)))
            r["chain"] = chain
            attempts.append(r)
            if r.get("ok"):
                scored.append((r["ms"], chain, src))
        if not scored:
            break
        scored.sort(key=lambda x: x[0])
        beam = [(c, s, n) for _, c, s in scored[:BEAM] for n in [c[-1]]]
        for ms, chain, src in scored:
            if ms < best["ms"]:
                best = dict(attempts[[a["label"] for a in attempts].index("rules:" + "+".join(chain))])
                best["source"] = src

    # ---- stage 3: re-tune flags on the winning source (this is where transpose flipped)
    if best.get("source") and best["source"] != problem["kernel"]:
        for name, flags in rules.FLAG_LADDER:
            best = consider(kbench.evaluate(problem, best["source"], flags,
                                            "retune:%s" % name,
                                            dict(rule=best.get("rule"), why="同一份改写，换编译选项重测")), best)

    # ---- stage 4: profile-guided, on the winner
    if time.time() - t0 < budget:
        try:
            best = consider(pgo(problem, best.get("source") or problem["kernel"], best["flags"],
                                "pgo"), best)
        except Exception as e:  # noqa: BLE001
            attempts.append(dict(label="pgo", ok=False, stage="exception", error=str(e)[:200]))

    # ---- stage 5: the model, same gates
    ai_stage = dict(skipped=True, why="未启用", candidates=[])
    if use_ai and time.time() - t0 < budget:
        prop = ai.propose(problem, best["ms"], best["flags"],
                          timeout=max(20, int(budget - (time.time() - t0))))
        ai_stage = prop
        for cand in prop.get("candidates", [])[:3]:
            r = kbench.evaluate(problem, cand["source"], best["flags"], "ai:%s" % cand["rule"],
                                dict(rule=cand["rule"], why=cand["why"]))
            r["by_model"] = prop.get("model")
            best = consider(r, best)

    # ---- stage 6: the foreign toolchain. Same source, same flags, different
    # compiler (WSL Ubuntu gcc 13 vs the Windows mingw gcc 14). This is the axis
    # that answers "can you just swap the compiler": yes, and here is the number.
    cross = []
    wsl = kbench.wsl_gcc()
    if wsl and time.time() - t0 < budget * 2:
        for label, flags, src in (("wsl:naive", ["-O2"], problem["kernel"]),
                                  ("wsl:naive-O3n", ["-O3", "-march=native"], problem["kernel"]),
                                  ("wsl:winner", best["flags"], best.get("source") or problem["kernel"])):
            r = kbench.evaluate_wsl(problem, src, flags, label,
                                    dict(rule="crosstoolchain", why="换成 WSL 里的 gcc 13，源码不变"))
            cross.append(r)
            print("   [cross] %-14s %s" % (r.get("label"), r.get("ms") if r.get("ok") else "FAILED"), flush=True)
            best = consider(r, best)
    src_naive, src_best = problem["kernel"], best.get("source") or problem["kernel"]
    return dict(problem=problem["id"], name=problem["name"], why=problem["why"],
                unit=problem["unit"], n=problem["n"], reps=problem["reps"], tol=problem["tol"],
                baseline=dict(label=base["label"], ms=base["ms"], gflops=base.get("gflops")),
                best=dict(label=best["label"], ms=best["ms"], gflops=best.get("gflops"),
                          flags=best["flags"], rule=best.get("rule"), why=best.get("why"),
                          source=src_best),
                speedup=round(base["ms"] / best["ms"], 2) if best.get("ms") else None,
                source_changed=(src_best.strip() != src_naive.strip()),
                searched=dict(stages=6, beam=BEAM, max_rules=MAX_RULES,
                              evaluations=len(attempts),
                              toolchains=[kbench.GCC] + ([wsl[0]] if wsl else []),
                              cross=dict((c["label"], c.get("ms")) for c in cross)),
                attempts=attempts, ai=ai_stage,
                seconds=round(time.time() - t0, 1), gcc=kbench.GCC)


def print_report(res):
    if res.get("error"):
        print("!! %s: %s" % (res["problem"], res["error"]))
        return
    print("")
    print("=" * 84)
    print("%-10s %-14s -O0 %.4f ms  ->  %.4f ms   x%.2f   (%d 次编译/运行, %.0fs)"
          % (res["problem"], res["name"], res["baseline"]["ms"], res["best"]["ms"],
             res["speedup"] or 0, res["searched"]["evaluations"], res["seconds"]))
    print("  胜出：%s  [%s]" % (res["best"]["label"], " ".join(res["best"]["flags"])))
    if res["best"].get("why"):
        print("  理由：%s" % res["best"]["why"])
    print("  %-38s %10s %9s %5s" % ("attempt", "ms", "GFLOP/s", "ok"))
    for a in res["attempts"]:
        err = "" if a.get("ok") else "  <- %s: %s" % (a.get("stage"), str(a.get("error"))[:58])
        print("  %-38s %10s %9s %5s%s"
              % (a["label"], ("%.4f" % a["ms"]) if a.get("ms") else "-",
                 (a.get("gflops") if a.get("gflops") is not None else "-")
                 if res["unit"] == "GFLOP/s" else "-",
                 "yes" if a.get("ok") else "NO", err))
    st = res.get("ai") or {}
    if st.get("skipped"):
        print("  AI 候选：跳过（%s）" % st.get("why"))
    elif not st.get("ok"):
        print("  AI 候选：失败（%s）" % st.get("why"))
    elif not st.get("candidates"):
        print("  AI 候选：模型回了 0 个可解析候选")
    else:
        print("  AI 候选：%d 个，来自 %s" % (len(st["candidates"]), st.get("model")))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--problem", default="dot")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--ai", action="store_true")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--json", default="")
    ap.add_argument("--budget", type=float, default=120.0)
    a = ap.parse_args(argv)
    if a.serve:
        import serve
        return serve.main(a.port)
    probs = PROBLEMS if a.all else [BY_ID[a.problem]]
    out = []
    for p in probs:
        res = run_problem(p, use_ai=a.ai, budget=a.budget)
        out.append(res)
        print_report(res)
        sys.stdout.flush()
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("\n回执写到 %s" % a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
