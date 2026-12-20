"""ai.py -- the model's half, kept deliberately small and deliberately gated.

The model is asked for JSON: a list of {rule, why, source}. Its job is to propose
a rewrite, never to bless one. Everything it returns is compiled, verified
against the same reference, and timed by kbench.py -- so a confident answer that
changes the number is shown as a verification failure next to the diff, which is
the honest outcome for an optimiser that cannot prove what it wrote.

If no endpoint answers, this returns a stated skip instead of pretending: an
empty "AI stage" that reads like a success is the one thing this file must not do.
"""
import json
import os
import re
import time
import urllib.request

CONFIG_CANDIDATES = [
    os.path.join(os.environ.get("USERPROFILE", ""), ".autoforge", "config.json"),
]

SYSTEM = (
    "你是一个 C 内核优化器。只输出 JSON 数组，不要解释性文字之外的任何东西。"
    "每个元素：{\"rule\": 规则名, \"why\": 一句话原因, \"source\": 完整可编译的 kernel 函数源码}。"
    "约束：函数签名必须与原函数逐字相同；不得改变可见行为（同样的输入必须得到同样的输出，"
    "浮点只允许在 1e-9 相对误差内）；不得分配堆内存；不得使用系统调用或多线程。"
)


def _config():
    for p in CONFIG_CANDIDATES:
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    return {}


def endpoint():
    """(base_url, api_key, model) -- the first configured chat endpoint that has a key."""
    c = _config()
    if c.get("api_key") and c.get("base_url"):
        return c["base_url"].rstrip("/"), c["api_key"], c.get("model") or "DeepSeek-V4-Pro-0813"
    for f in c.get("fallbacks", []) or []:
        if f.get("api_key") and f.get("base_url"):
            return f["base_url"].rstrip("/"), f["api_key"], f.get("model") or "?"
    return None, None, None


def propose(problem, baseline, flags, timeout=90):
    base, key, model = endpoint()
    if not base:
        return dict(ok=False, skipped=True, why="配置里没有可用的 chat 端点", candidates=[])
    prompt = (
        "内核 %s（%s）。当前源码：\n%s\n\n"
        "基线：每次调用 %.4f ms，编译选项 %s。\n"
        "请给最多 3 个候选改写，按你预期的收益从高到低。可用手段：restrict 声明、"
        "多累加器拆依赖链、__builtin_assume_aligned、循环展开、分块。\n"
        "严格输出一个 JSON 数组，元素形如 "
        "{\"rule\":\"名字\",\"why\":\"一句话\",\"source\":\"完整函数源码\"}，不要任何别的文字。"
    ) % (problem["id"], problem["name"], problem["kernel"], baseline, " ".join(flags))
    body = json.dumps({"model": model, "temperature": 0.2, "max_tokens": 3000,
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.loads(r.read().decode("utf-8", "replace"))
        msg = payload["choices"][0]["message"]
        text = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
        cands = parse(text)
        if not cands and reasoning:
            # some endpoints put everything in the reasoning channel and leave
            # content empty; the candidates are still in there, so look.
            cands = parse(reasoning)
        return dict(ok=True, model=model, candidates=cands,
                    seconds=round(time.time() - t0, 1),
                    empty_reply=(not text.strip()),
                    raw=(text or reasoning)[:2000])
    except Exception as e:  # noqa: BLE001
        return dict(ok=False, skipped=False, model=model,
                    seconds=round(time.time() - t0, 1),
                    why="%s: %s" % (type(e).__name__, str(e)[:200]), candidates=[])


def parse(text):
    """Pull the JSON array out of a reply that may be wrapped in prose or fences."""
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except json.JSONDecodeError:
        # a truncated or single-quoted array should not take the run down
        items = []
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and isinstance(it.get("source"), str) and "kernel" in it["source"]:
            out.append(dict(rule=str(it.get("rule", "model"))[:40],
                            why=str(it.get("why", ""))[:200],
                            source=it["source"]))
    return out[:3]
