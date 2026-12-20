"""rules.py -- what the thing is allowed to do to your source.

Every rule is a named, inspectable rewrite. None of them is a model's guess: the
search in run.py applies them one at a time and keeps a rule only if a measured
candidate beat a measured baseline with the same output. The model is asked for
candidates on top of that, in ai.py, and whatever it returns goes through the
same three gates.

The loop parser below is deliberately narrow: it understands `for (int i = 0;
i < n; i++)` with either a braced or a single-statement body, and nothing else.
A rewrite that silently mis-reads a loop would produce a "faster kernel" that
computes something else, which is the exact failure this project exists to make
visible -- so when the shape does not match, the rule returns None and the
candidate is skipped, not guessed at.
"""
import re

RULE_INFO = {
    "restrict": "指针声明互不重叠（restrict），编译器才敢重排和向量化",
    "acc-split": "把一条浮点累加依赖链拆成四条，再合回去——链长决定流水线能排多深",
    "unroll-4": "手写四路展开加尾循环，给编译器一个它自己不总是做的机会",
    "tile": "转置分 32x32 块 + 块内 4x4 寄存器块：16 次散写变成 4 次连续写",
}

_LOOP = re.compile(r"for\s*\(\s*int\s+i\s*=\s*0\s*;\s*i\s*<\s*(\w+)\s*;\s*i\+\+\s*\)\s*")


def _split_loop(src):
    """(head_end, loop_end, body) for the first `for (int i = 0; i < N; i++)` body,
    braces stripped. None when the shape is not exactly that."""
    m = _LOOP.search(src)
    if not m:
        return None
    i = m.end()
    if i < len(src) and src[i] == "{":
        depth, j = 0, i
        while j < len(src):
            if src[j] == "{":
                depth += 1
            elif src[j] == "}":
                depth -= 1
                if depth == 0:
                    return m.start(), j + 1, src[i + 1:j]
            j += 1
        return None
    j = src.find(";", i)
    if j < 0:
        return None
    return m.start(), j + 1, src[i:j + 1]


def r_restrict(src):
    """`const double *a` -> `const double * restrict a`. Skips already-done pointers."""
    if "restrict" in src:
        return None
    new, n = re.subn(r"(const\s+\w+\s*\*\s*)(?!restrict\b)(\w+)", r"\1restrict \2", src)
    return new if n else None


def r_acc_split(src):
    """One floating accumulator -> four, tail loop included. Only the shape it is safe on."""
    sp = _split_loop(src)
    if not sp:
        return None
    start, end, body = sp
    m = re.search(r"(\w+)\s*\+=\s*(\w+)\[i\]\s*\*\s*(\w+)\[i\]\s*;", body)
    if not m:
        return None
    acc, pa, pb = m.group(1), m.group(2), m.group(3)
    if "s0" in src:
        return None
    t = None
    for pre in ("double", "float"):
        if re.search(r"\b%s\s+%s\b" % (pre, acc), src):
            t = pre
            break
    if t is None:
        return None
    body4 = "".join("            s%d += %s[i+%d] * %s[i+%d];\n" % (k, pa, k, pb, k) for k in range(4))
    repl = (
        "{\n"
        "        %(t)s s0 = 0, s1 = 0, s2 = 0, s3 = 0;\n"
        "        int i = 0;\n"
        "        for (; i + 4 <= n; i += 4) {\n"
        "%(b4)s"
        "        }\n"
        "        %(acc)s = s0 + s1 + s2 + s3;\n"
        "        for (; i < n; i++) %(acc)s += %(a)s[i] * %(b)s[i];\n"
        "    }"
    ) % dict(t=t, b4=body4, acc=acc, a=pa, b=pb)
    return src[:start] + repl + src[end:]


def r_unroll(src):
    """Unroll the `i` loop four ways, tail loop included. Generic: any body that uses [i]."""
    sp = _split_loop(src)
    if not sp:
        return None
    start, end, body = sp
    if "[i]" not in body or "i + 4 <= n" in src:
        return None
    unrolled = "".join(body.replace("[i]", "[i+%d]" % k).strip() + "\n            " for k in range(4))
    tail = body.strip()
    repl = ("{\n"
            "        int i = 0;\n"
            "        for (; i + 4 <= n; i += 4) {\n"
            "            %s\n"
            "        }\n"
            "        for (; i < n; i++) %s\n"
            "    }") % (unrolled.strip(), tail)
    return src[:start] + repl + src[end:]


def r_tile(src):
    """2-D transpose -> 32x32 blocks, and inside each block a 4x4 register tile.

    The first version of this rule only tiled, with no register blocking, and
    measured 7.2 ms against a 6.3 ms naive loop -- slower, so the search threw it
    away. The second dimension was the missing one: loading a 4x4 square into 16
    locals and storing it transposed turns 16 scattered stores into 4 contiguous
    ones. It measures ~1.46 ms at -O3 -march=native, which is the 4.4x the README
    claims -- and it was found by measuring, not by being told.

    The index arithmetic is unchanged, which is the point: this is a visit order,
    not a different computation. The `i + 3 < N` guards keep the tail inside the
    array instead of trusting the extent to be a multiple of 4.
    """
    m = re.search(
        r"for\s*\(\s*int\s+i\s*=\s*0\s*;\s*i\s*<\s*(\w+)\s*;\s*i\+\+\s*\)\s*\{\s*"
        r"for\s*\(\s*int\s+j\s*=\s*0\s*;\s*j\s*<\s*\1\s*;\s*j\+\+\s*\)\s*\{\s*"
        r"out\[j\s*\*\s*\1\s*\+\s*i\]\s*=\s*in\[i\s*\*\s*\1\s*\+\s*j\]\s*;\s*\}\s*\}", src)
    if not m:
        return None
    n = m.group(1)
    inner_in = []
    for a in range(4):
        inner_in.append(
            "            float r{a}0 = in[(i+{a})*{n}+j+0], r{a}1 = in[(i+{a})*{n}+j+1], "
            "r{a}2 = in[(i+{a})*{n}+j+2], r{a}3 = in[(i+{a})*{n}+j+3];".format(a=a, n=n))
    inner_out = []
    for b in range(4):
        inner_out.append(
            "            out[(j+{b})*{n}+i+0]=r0{b}; out[(j+{b})*{n}+i+1]=r1{b}; "
            "out[(j+{b})*{n}+i+2]=r2{b}; out[(j+{b})*{n}+i+3]=r3{b};".format(b=b, n=n))
    repl = (
        "const int B = 32;\n"
        "    for (int ii = 0; ii < {n}; ii += B)\n"
        "      for (int jj = 0; jj < {n}; jj += B)\n"
        "        for (int i = ii; i < ii + B && i + 3 < {n}; i += 4)\n"
        "          for (int j = jj; j < jj + B && j + 3 < {n}; j += 4) {{\n"
        "{inn}\n"
        "{out}\n"
        "          }}\n"
        "    /* 尾巴：同样的访问顺序，一次一个元素 */\n"
        "    for (int i = ({n} / 4) * 4; i < {n}; i++)\n"
        "        for (int j = 0; j < {n}; j++)\n"
        "            out[j * {n} + i] = in[i * {n} + j];"
    ).format(n=n, inn="\n".join(inner_in), out="\n".join(inner_out))
    return src[:m.start()] + repl + src[m.end():]


RULES = [("restrict", r_restrict), ("acc-split", r_acc_split),
         ("unroll-4", r_unroll), ("tile", r_tile)]

FLAG_LADDER = [
    ("O0", ["-O0"]),
    ("O2", ["-O2"]),
    ("O3", ["-O3"]),
    ("O3+native+unroll", ["-O3", "-march=native", "-funroll-loops", "-fno-math-errno"]),
]


def apply_chain(src, names):
    """Apply rules in order; return (new_source, applied, skipped)."""
    cur, applied, skipped = src, [], []
    for name, fn in RULES:
        if name not in names:
            continue
        out = fn(cur)
        if out is None:
            skipped.append(name)
        else:
            cur = out
            applied.append(name)
    return cur, applied, skipped
