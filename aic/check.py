r"""check.py -- prove the gates are real, not decorative.

An optimiser that "verified" nothing is indistinguishable from one that verified
everything, unless something deliberately wrong is fed through it. So this file
feeds three wrong things and insists that each one is caught, then checks that
the housekeeping claims in the README are true:

    gate 2 is live        a kernel that computes the wrong number must FAIL verify
    gate 1 is live        a kernel that does not compile must FAIL with gcc's words
    the budget is live    a kernel that never returns must be killed, not waited on
    rules are idempotent  applying a rule twice is the same as applying it once
    no absolute paths     nothing in the package names this machine's user directory

    python aic/check.py          # exit 0 = every claim held
"""
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import kbench  # noqa: E402
import rules  # noqa: E402
from corpus import DOT, PROBLEMS  # noqa: E402

ok_all = True


def gate(name, passed, detail=""):
    global ok_all
    ok_all = ok_all and passed
    print("  %-34s %s%s" % (name, "HELD" if passed else "FAILED", ("  " + detail) if detail else ""))


def main():
    print("aic/check.py -- 五条断言，全部当场跑\n")

    # ---- every shipped kernel passes its own gates at -O0
    print(" 每个内核在 -O0 下都必须自己先过闸（否则测的就不是优化器）：")
    for p in PROBLEMS:
        r = kbench.evaluate(p, p["kernel"], ["-O0"], "sanity " + p["id"])
        gate("baseline %s" % p["id"], bool(r.get("ok")), r.get("verify") or str(r.get("error"))[:80])

    # ---- gate 2: wrong maths must be caught
    print("\n 闸 2 是否真的活着（故意算错）：")
    wrong = DOT["kernel"].replace("s += a[i] * b[i];", "s += a[i] + b[i];")
    r = kbench.evaluate(DOT, wrong, ["-O2"], "wrong-maths")
    gate("算错的核被闸 2 抓住", (not r.get("ok")) and r.get("stage") == "verify",
         (r.get("verify") or str(r.get("error")))[:60])

    # ---- gate 1: broken source must be caught with the compiler's words
    print("\n 闸 1 是否真的活着（故意写坏）：")
    broken = DOT["kernel"].replace("double s = 0.0;", "double s = 0.0")
    r = kbench.evaluate(DOT, broken, ["-O2"], "broken")
    gate("写坏的核被 gcc 拒绝", (not r.get("ok")) and r.get("stage") == "compile",
         (str(r.get("error") or "")[:60]))

    # ---- the budget: a kernel that never returns must be killed
    print("\n 时间预算是否真的会动手（死循环内核）：")
    hang = ("void kernel(const double *a, const double *b, double *out, int n) {\n"
            "    for (;;) { out[0] = a[0] * b[0]; }\n}\n")
    t0 = time.time()
    r = kbench.evaluate(DOT, hang, ["-O2"], "hang", run_timeout=20)
    gate("死循环被终止（不是被等待）", (not r.get("ok")) and r.get("stage") in ("timeout", "run"),
         "stage=%s, %.1fs" % (r.get("stage"), time.time() - t0))

    # ---- rules: applying twice changes nothing the second time
    print("\n 规则是否可重复施加（幂等）：")
    once, applied, _ = rules.apply_chain(DOT["kernel"], ["restrict"])
    twice, applied2, skipped2 = rules.apply_chain(once, ["restrict"])
    gate("restrict 二次施加无副作用", once == twice and "restrict" in skipped2,
         "applied_first=%r second_skipped=%r" % (applied, skipped2))

    # ---- the package must not name this machine
    print("\n 包内是否写死了本机路径：")
    # built at runtime on purpose: writing the literal into the file would make
    # the file itself the thing it is checking for.
    needles = ["C:" + chr(92) * 2 + "Users", "D:" + chr(92) * 2 + "Users", "/Us" + "ers/"]
    bad = []
    for fn in sorted(os.listdir(HERE)):
        if not fn.endswith((".py", ".md")):
            continue
        with open(os.path.join(HERE, fn), encoding="utf-8", errors="replace") as f:
            body = f.read()
        if any(nd in body for nd in needles):
            bad.append(fn)
    gate("没有绝对路径", not bad, ", ".join(bad))

    print("\n结论：%s" % ("五条断言全部成立" if ok_all else "有断言不成立，README 里的说法要改"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
