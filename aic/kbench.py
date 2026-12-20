"""kbench.py -- the measured half.

A kernel is only "faster" if it still prints the same answer, so every candidate
walks the same three gates before its number is shown:

   1 compile   gcc, exit 0
   2 verify    output matches the Python reference, which recomputes the same
               deterministic inputs -- not "looks plausible"
   3 measure   best of 5 trials x reps calls, wall clock via QueryPerformanceCounter

A candidate that dies in gate 1 or 2 is reported as failed WITH the compiler
output or the numeric diff. That error is the evidence: it is how you can tell
the optimiser was guessing.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time

HARNESS = r"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>
#define N %(n)d

/* ---- KERNEL (the only part the optimiser may rewrite) ---- */
%(kernel)s
/* ---- END KERNEL ---- */

static double now_s(void) {
    LARGE_INTEGER f, c;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}

%(decl)s

static void init_arrays(void) {
%(init)s
}

int main(void) {
    init_arrays();
    double best = 1e30;
    for (int t = 0; t < 5; t++) {
        double t0 = now_s();
        for (int r = 0; r < %(reps)d; r++) { %(call)s }
        double dt = (now_s() - t0) / %(reps)d * 1000.0;
        if (dt < best) best = dt;
    }
    %(show)s
    printf("MS %%.6f\n", best);
    return 0;
}
"""

GCC = os.environ.get("AIC_GCC", "gcc")


def build_source_linux(problem, kernel_src):
    """The same harness with clock_gettime instead of QueryPerformanceCounter.
    Nothing else changes, so a timing from WSL is the same measurement."""
    s = build_source(problem, kernel_src)
    s = s.replace("#include <windows.h>", "#include <time.h>")
    s = s.replace("""static double now_s(void) {
    LARGE_INTEGER f, c;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}""", """static double now_s(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}""")
    return s


def wsl_gcc():
    """A second, foreign toolchain without installing anything: the WSL Ubuntu
    already on this machine has gcc 13. It is the same source, a different
    compiler, a different libc and a different ABI -- which is exactly what makes
    it a useful axis rather than a duplicate."""
    try:
        r = subprocess.run(["wsl", "bash", "-lc", "gcc -dumpfullversion"],
                           capture_output=True, timeout=60)
        r.stdout = r.stdout.decode("utf-8", "replace")
        if r.returncode == 0 and r.stdout.strip():
            return ("wsl-gcc" + r.stdout.strip().split()[0], "wsl")
    except Exception:  # noqa: BLE001 -- no WSL is a fact, not an error
        pass
    return None


def evaluate_wsl(problem, kernel_src, flags, label, extra=None, run_timeout=300):
    """Same three gates, run through WSL. The compile and the run both happen on
    the Linux side; the file is written on the Windows side because that is where
    the package lives, and /mnt/ reads it without a copy step."""
    rec = dict(label=label, flags=list(flags), cc="wsl-gcc", rule=(extra or {}).get("rule"),
               why=(extra or {}).get("why"), source=kernel_src,
               sha1=hashlib.sha1(kernel_src.encode()).hexdigest()[:12])
    d = None
    try:
        d = tempfile.mkdtemp(prefix="aic-wsl-")
        cpath = os.path.join(d, "k.c")
        with open(cpath, "w", encoding="utf-8", newline="\n") as f:
            f.write(build_source_linux(problem, kernel_src))
        mp = "/mnt/" + cpath[0].lower() + cpath[2:].replace("\\", "/")
        cmd = "cd %s && gcc %s -o k k.c && ./k" % (os.path.dirname(mp), " ".join(flags))
        t0 = time.time()
        r = subprocess.run(["wsl", "bash", "-lc", cmd], capture_output=True,
                           timeout=run_timeout)
        r.stdout = r.stdout.decode("utf-8", "replace")
        r.stderr = r.stderr.decode("utf-8", "replace")
        rec["compile_s"] = round(time.time() - t0, 2)
        if r.returncode != 0:
            rec.update(ok=False, stage="compile", error=(r.stderr or r.stdout).strip()[:800])
            return rec
        outs, ms = _parse(r.stdout)
        if ms is None:
            rec.update(ok=False, stage="run", error="没有 MS 行：%r" % r.stdout[:200])
            return rec
        ok, detail = _matches(problem, outs, problem["ref"]())
        rec.update(ok=ok, ms=ms, verify=detail, out=outs[:4])
        if not ok:
            rec.update(stage="verify")
        rec["gflops"] = round(problem["flops"] * problem["n"] / (ms / 1000.0) / 1e9, 2) if ms else None
        return rec
    except subprocess.TimeoutExpired as te:
        rec.update(ok=False, stage="timeout", error="超过 %.0fs 预算被终止" % (te.timeout or 0))
        return rec
    except Exception as e:  # noqa: BLE001
        rec.update(ok=False, stage="exception", error="%s: %s" % (type(e).__name__, e))
        return rec
    finally:
        if d:
            shutil.rmtree(d, ignore_errors=True)


def compilers():
    """Every C compiler actually present on this host, measured rather than assumed.

    The point of listing them is that "which compiler" is an axis like any other:
    on this machine MSVC and clang are absent (clang64/ exists under msys64 but
    has no compiler in bin/), so the honest axis is gcc 64-bit vs gcc 32-bit --
    a different ABI, different vector widths, and a real if modest gap. AIC_GCC
    adds or replaces the first entry, so a clang install needs no code change.
    """
    import glob
    found = []
    env = os.environ.get("AIC_GCC")
    if env:
        found.append(("env:AIC_GCC", env))
    for label, pat in (("gcc64", r"%s\mingw64\bin\gcc.exe" % os.environ.get("MSYS2", r"C:\msys64")),
                       ("gcc32", r"%s\mingw32\bin\gcc.exe" % os.environ.get("MSYS2", r"C:\msys64")),
                       ("clang64", r"%s\clang64\bin\clang.exe" % os.environ.get("MSYS2", r"C:\msys64"))):
        if os.path.exists(pat) and (label, pat) not in found:
            found.append((label, pat))
    if not found:
        found.append(("path:gcc", "gcc"))
    return found


def build_source(problem, kernel_src):
    return HARNESS % dict(n=problem["n"], kernel=kernel_src, decl=problem["decl"], init=problem["init"],
                          call=problem["call"], show=problem["show"],
                          reps=problem["reps"])


def _parse(stdout):
    outs, ms = [], None
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("OUT "):
            outs.append(line[4:])
        elif line.startswith("MS "):
            ms = float(line[3:])
    return outs, ms


def _matches(problem, outs, ref):
    """Tolerance in one place. Integers must be exact; floats may move a little,
    and the tolerance is printed with the receipt so a 'fast' answer that drifted
    is visible rather than trusted."""
    if len(outs) != len(ref):
        return False, "输出条数 %d != %d" % (len(outs), len(ref))
    tol = problem["tol"]
    if tol == 0:
        got = [int(o.split()[-1]) for o in outs]
        ok = got == [int(r) for r in ref]
        return ok, "整数精确比较：%s" % ("一致" if ok else "%r != %r" % (got[:1], ref[:1]))
    got = [float(o.split()[-1]) for o in outs]
    worst = 0.0
    for g, r in zip(got, ref):
        d = abs(g - r) / max(1e-30, abs(r))
        worst = max(worst, d)
    return worst <= tol, "最大相对差 %.3e（容差 %.0e）" % (worst, tol)


def evaluate(problem, kernel_src, flags, label, extra=None, workdir=None, run_timeout=300, cc=None):
    """Compile + verify + time one candidate. Never raises: a failure is a result."""
    cc = cc or GCC
    rec = dict(label=label, flags=list(flags), cc=os.path.basename(cc), rule=(extra or {}).get("rule"),
               why=(extra or {}).get("why"), source=kernel_src,
               sha1=hashlib.sha1(kernel_src.encode()).hexdigest()[:12])
    src = build_source(problem, kernel_src)
    d = werk = None
    try:
        d = workdir or tempfile.mkdtemp(prefix="aic-")
        cpath = os.path.join(d, "k.c")
        epath = os.path.join(d, "k.exe")
        with open(cpath, "w", encoding="utf-8") as f:
            f.write(src)
        t0 = time.time()
        cp = subprocess.run([cc] + flags + ["-o", epath, cpath],
                            capture_output=True, text=True, timeout=120)
        rec["compile_s"] = round(time.time() - t0, 2)
        if cp.returncode != 0:
            rec.update(ok=False, stage="compile",
                       error=(cp.stderr or cp.stdout).strip()[:800])
            return rec
        rp = subprocess.run([epath], capture_output=True, text=True, timeout=run_timeout)
        if rp.returncode != 0:
            rec.update(ok=False, stage="run", error=(rp.stderr or "").strip()[:400])
            return rec
        outs, ms = _parse(rp.stdout)
        if ms is None:
            rec.update(ok=False, stage="run", error="没有 MS 行：%r" % rp.stdout[:200])
            return rec
        ok, detail = _matches(problem, outs, problem["ref"]())
        rec.update(ok=ok, ms=ms, verify=detail, out=outs[:4])
        if not ok:
            rec.update(stage="verify")
        rec["gflops"] = round(problem["flops"] * problem["n"] / (ms / 1000.0) / 1e9, 2) if ms else None
        return rec
    except subprocess.TimeoutExpired as te:
        rec.update(ok=False, stage="timeout",
                   error="超过 %.0fs 预算被终止" % (te.timeout or 0))
        return rec
    except Exception as e:  # noqa: BLE001 -- a broken candidate must not break the run
        rec.update(ok=False, stage="exception", error="%s: %s" % (type(e).__name__, e))
        return rec
    finally:
        if werk is None and d and os.path.isdir(d):
            for fn in os.listdir(d):
                try:
                    os.remove(os.path.join(d, fn))
                except OSError:
                    pass
            try:
                os.rmdir(d)
            except OSError:
                pass
