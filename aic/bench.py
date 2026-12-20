r"""bench.py -- the axis, isolated: which compiler builds this kernel best.

run.py measures a search (rules, flags, PGO, model, toolchain). This file answers
the narrower question the operator actually asked -- "can you just swap the
compiler on this machine" -- with nothing else moving: the same source, the same
flags, every compiler present.

    python aic/bench.py                 # every kernel, every compiler, -O2 and -O3
    python aic/bench.py --problem dot

Compilers found, and why each one is here:
    gcc64      C:\msys64\mingw64  gcc 14.2, x86-64, the default
    gcc32      C:\msys64\mingw32  gcc 14.2, i686 ABI -- SSE2 max, no AVX
    wsl-gcc    WSL Ubuntu         gcc 13.3, glibc, ELF -- a different ABI entirely
Nothing else: MSVC and clang are not installed here (msys64\clang64\bin is empty).
AIC_GCC=<path> prepends any other compiler without touching this file.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kbench  # noqa: E402
from corpus import BY_ID, PROBLEMS  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--problem", default="")
    ap.add_argument("--flags", default="-O2,-O3")
    a = ap.parse_args(argv)
    probs = [BY_ID[a.problem]] if a.problem else PROBLEMS
    tiers = [f.split() for f in a.flags.split(",")]
    cc = kbench.compilers()
    wsl = kbench.wsl_gcc()
    print("编译器：%s" % ", ".join("%s=%s" % (n, p) for n, p in cc))
    print("另有：%s" % (wsl[0] if wsl else "WSL 不可用"))
    print("")
    hdr = "%-10s %-14s" % ("kernel", "compiler")
    for f in tiers:
        hdr += " %12s" % " ".join(f)
    print(hdr)
    for p in probs:
        for name, path in cc:
            row = "%-10s %-14s" % (p["id"], name)
            for f in tiers:
                r = kbench.evaluate(p, p["kernel"], f, "%s %s" % (name, " ".join(f)),
                                    run_timeout=120, cc=path)
                row += " %12s" % (("%.4f ms" % r["ms"]) if r.get("ok") else "FAIL")
            print(row, flush=True)
        for f in tiers:
            r = kbench.evaluate_wsl(p, p["kernel"], f, "wsl " + " ".join(f), run_timeout=120)
            row = "%-10s %-14s %12s" % (p["id"], "wsl-gcc", ("%.4f ms" % r["ms"]) if r.get("ok") else "FAIL")
            print(row, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
