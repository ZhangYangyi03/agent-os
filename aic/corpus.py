"""corpus.py -- the kernels, and what "the same answer" means for each.

Every input comes from an integer hash, not a random seed, so the Python
reference at the bottom recomputes exactly the number the C prints. A candidate
that changes that number is not an optimisation, it is a bug -- gate 2 in
kbench.py says so with the diff, not with an opinion.

One rule about the baseline: it is -O0. That is what a naive build of the same
source gets, and the ladder in run.py measures how much of the win is the
compiler's, how much is the flags', and how much is the source rewrite. If the
baseline were already -O3 the whole point would be invisible.
"""
import textwrap

# ---------------------------------------------------------------- problem 1
DOT = dict(
    id="dot",
    name="双精度点积",
    why="一个累加器 = 一条依赖链。这是最容易被改好、也最容易被改坏的内核。",
    n=4096,
    kernel=textwrap.dedent("""\
        void kernel(const double *a, const double *b, double *out, int n) {
            double s = 0.0;
            for (int i = 0; i < n; i++) s += a[i] * b[i];
            out[0] = s;
        }
    """),
    decl="static double a[N], b[N], out[1];",
    init=textwrap.dedent("""\
        for (int i = 0; i < N; i++) {
            a[i] = (double)((unsigned)i * 2654435761u % 1000u) / 1000.0;
            b[i] = (double)((unsigned)i * 40503u % 1000u) / 1000.0;
        }
    """),
    call="kernel(a, b, out, N);",
    show='printf("OUT %.17g\\n", out[0]);',
    flops=2,
    reps=400,
    tol=1e-9,
    unit="GFLOP/s",
    # the & 0xFFFFFFFF is not decoration: the C multiplies in uint32 and wraps,
    # so the Python reference must wrap the same way or the two answers differ by
    # a percent and gate 2 "fails" for a reason that is the harness's fault.
    ref=lambda: [sum((((i * 2654435761) & 0xFFFFFFFF) % 1000) / 1000.0
                     * (((i * 40503) & 0xFFFFFFFF) % 1000) / 1000.0
                     for i in range(4096))],
)

# ---------------------------------------------------------------- problem 2
AXPY = dict(
    id="axpy",
    name="float 三维乘加",
    why="访存受限：算力再快也要等内存。这里的收益来自对齐与不重叠声明，不是来自算术。",
    n=1 << 20,
    kernel=textwrap.dedent("""\
        void kernel(const float *x, const float *y, float *out, int n) {
            float alpha = 2.0f;
            for (int i = 0; i < n; i++) out[i] = alpha * x[i] + y[i];
        }
    """),
    decl="static float x[N], y[N], out[N];",
    init=textwrap.dedent("""\
        for (int i = 0; i < N; i++) {
            x[i] = (float)((unsigned)i * 2654435761u % 1000u) / 1000.0f;
            y[i] = (float)((unsigned)i * 97u % 1000u) / 1000.0f;
        }
    """),
    call="kernel(x, y, out, N);",
    show=('printf("OUT %d %.9g\\n", 0, (double)out[0]);\n'
          '    printf("OUT %d %.9g\\n", N/3, (double)out[N/3]);\n'
          '    printf("OUT %d %.9g\\n", N-1, (double)out[N-1]);'),
    flops=3,
    reps=40,
    tol=1e-5,
    unit="GFLOP/s",
    ref=lambda: [((((i * 2654435761) & 0xFFFFFFFF) % 1000) / 1000.0) * 2.0
                 + ((((i * 97) & 0xFFFFFFFF) % 1000) / 1000.0)
                 for i in (0, (1 << 20) // 3, (1 << 20) - 1)],
)

# ---------------------------------------------------------------- problem 3
TALLY = dict(
    id="tally",
    name="整数平方求和",
    why="整数内点积，自动向量化能不能开，全看这条循环的信息够不够。",
    # 4M x 60 reps at -O0 is a minute per attempt, and the number would not change:
    # the baseline is slow for a reason already visible at 1M, so the budget goes
    # into more attempts instead of into a longer single measurement.
    n=1 << 20,
    kernel=textwrap.dedent("""\
        void kernel(const unsigned char *in, unsigned long long *out, int n) {
            unsigned long long s = 0;
            for (int i = 0; i < n; i++) s += (unsigned long long)in[i] * in[i];
            out[0] = s;
        }
    """),
    decl="static unsigned char in[N]; static unsigned long long out[1];",
    init=textwrap.dedent("""\
        for (int i = 0; i < N; i++) in[i] = (unsigned char)((unsigned)i * 2654435761u % 251u);
    """),
    call="kernel(in, out, N);",
    show='printf("OUT %llu\\n", out[0]);',
    flops=2,
    reps=60,
    tol=0,
    unit="GFLOP/s",
    ref=lambda: [sum((((i * 2654435761) & 0xFFFFFFFF) % 251) ** 2 for i in range(1 << 20))],
)

# ---------------------------------------------------------------- problem 4
TRANSPOSE = dict(
    id="transpose",
    name="1024 方阵转置",
    why="纯访存：不做源码改写时，每写一个元素都要换一次缓存行；分块之后同一个块在缓存里被用完。",
    n=1024,
    kernel=textwrap.dedent("""\
        void kernel(const float *in, float *out, int n) {
            for (int i = 0; i < N; i++) {
                for (int j = 0; j < N; j++) {
                    out[j * N + i] = in[i * N + j];
                }
            }
        }
    """),
    decl="static float in[N * N], out[N * N];",
    init=textwrap.dedent("""\
        for (int i = 0; i < N * N; i++) in[i] = (float)((unsigned)i * 2654435761u % 1000u) / 1000.0f;
    """),
    call="kernel(in, out, N);",
    show=('printf("OUT %d %.9g\\n", 0, (double)out[0]);\n'
          '    printf("OUT %d %.9g\\n", 1, (double)out[1023 * 1024 + 0]);\n'
          '    printf("OUT %d %.9g\\n", 2, (double)out[7 * 1024 + 999]);'),
    flops=1,
    reps=8,
    tol=1e-6,
    unit="GB/s",
    # only the sampled cells: recomputing a million multiplies in Python for a
    # spot check is the same evidence at a thousandth of the cost.
    # the three cells read back are out[0] (= in[0]), out[1023*1024] (= in[1023])
    # and out[7*1024+999] (= in[999*1024+7]) -- written out because the index
    # arithmetic is the thing being tested, not something to hide in a loop.
    ref=lambda: [(((k * 2654435761) & 0xFFFFFFFF) % 1000) / 1000.0
                 for k in (0, 1023, 999 * 1024 + 7)],
)

PROBLEMS = [DOT, AXPY, TALLY, TRANSPOSE]
BY_ID = {p["id"]: p for p in PROBLEMS}
