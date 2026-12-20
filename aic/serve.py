"""serve.py -- the same pipeline, on a page, at 127.0.0.1:8770.

Slower than the command line, and it exists for one reason: an optimisation
claim that cannot be watched is a claim, and this one can. Press a kernel and you
get the ladder back -- every attempt, its flag set, its milliseconds, and the
exact error text for the ones that died in a gate.

Read-only in the sense that matters: it binds loopback, runs gcc on a temp copy,
and writes nothing outside it.
"""
import json
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run as pipeline  # noqa: E402
from corpus import BY_ID, PROBLEMS  # noqa: E402

PAGE = """<!doctype html><meta charset="utf-8"><title>aic -- AI 优化编译器</title>
<style>
 body{background:#0b0e13;color:#d8dee9;font:14px/1.55 ui-monospace,Consolas,monospace;margin:0;padding:26px 34px}
 h1{font-size:17px;font-weight:600;margin:0 0 4px;letter-spacing:.02em}
 .sub{color:#6b7a90;margin-bottom:20px}
 button{background:#16202c;color:#7fd1ff;border:1px solid #24384c;border-radius:4px;
        padding:7px 13px;margin:0 6px 8px 0;cursor:pointer;font:inherit}
 button:hover{background:#1d2b3a}
 table{border-collapse:collapse;margin:6px 0 18px;width:100%%;font-size:13px}
 td,th{border-bottom:1px solid #1a2331;padding:3px 10px 3px 0;text-align:left}
 th{color:#6b7a90;font-weight:500}
 .ok{color:#8fdc9a}.no{color:#e0796f}.dim{color:#5d6b80}
 .big{color:#f0f4f8;font-size:15px}.x{color:#7fd1ff}
 pre{background:#0e141c;border:1px solid #1a2331;padding:10px;overflow:auto;max-height:220px;font-size:12px}
</style>
<h1>aic — AI 优化编译器</h1>
<div class=sub>每个数字都是当场编译、当场对答案、当场计时得来的；过不了闸的候选会带着编译器原话显示出来。</div>
<div id=btn></div><div id=out class=dim>点一个内核。</div>
<script>
const probs=%PROBS%;
document.getElementById('btn').innerHTML=probs.map(p=>`<button onclick="go('${p.id}')">${p.id} — ${p.name}</button>`).join('');
async function go(id){
  const o=document.getElementById('out'); o.textContent='编译、对答案、计时中…… '+'（约 5–25 秒）';
  const r=await fetch('/api/run?problem='+id); const j=await r.json();
  if(j.error){o.textContent=j.error;return;}
  let h=`<div class=big>${j.problem} ${j.name}　-O0 ${j.baseline.ms.toFixed(4)} ms → ${j.best.ms.toFixed(4)} ms
        <span class=x>×${j.speedup.toFixed(2)}</span> <span class=dim>(${j.seconds}s)</span></div>
        <div class=sub>${j.why}</div><div>胜出：<b>${j.best.label}</b> [${j.best.flags.join(' ')}]</div>
        <div class=dim>${j.best.why||''}</div>
        <table><tr><th>attempt</th><th>ms</th><th>GFLOP/s</th><th>闸</th></tr>`;
  for(const a of j.attempts){
    h+=`<tr><td>${a.label}</td><td>${a.ms?a.ms.toFixed(4):'-'}</td><td>${a.gflops||'-'}</td>
        <td class="${a.ok?'ok':'no'}">${a.ok?'ok':(a.stage+': '+String(a.error||'').slice(0,110))}</td></tr>`;
  }
  h+='</table>';
  if(j.ai&&j.ai.skipped) h+=`<div class=dim>AI 候选：跳过（${j.ai.why}）</div>`;
  h+=`<pre>${(j.best.source||'').replace(/</g,'&lt;')}</pre>`;
  o.className=''; o.innerHTML=h;
}
</script>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, ctype, body):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/":
            probs = json.dumps([dict(id=p["id"], name=p["name"]) for p in PROBLEMS], ensure_ascii=False)
            return self._send(200, "text/html", PAGE.replace("%PROBS%", probs))
        if u.path == "/api/problems":
            return self._send(200, "application/json",
                              json.dumps([dict(id=p["id"], name=p["name"], why=p["why"]) for p in PROBLEMS],
                                         ensure_ascii=False))
        if u.path == "/api/run":
            q = urllib.parse.parse_qs(u.query)
            pid = (q.get("problem") or ["dot"])[0]
            use_ai = (q.get("ai") or ["0"])[0] == "1"
            if pid not in BY_ID:
                return self._send(404, "application/json", json.dumps({"error": "没有这个内核：" + pid}))
            try:
                res = pipeline.run_problem(BY_ID[pid], use_ai=use_ai, budget=120.0)
            except Exception as e:  # noqa: BLE001
                return self._send(500, "application/json",
                                  json.dumps({"error": "%s: %s" % (type(e).__name__, e)}, ensure_ascii=False))
            return self._send(200, "application/json", json.dumps(res, ensure_ascii=False))
        self._send(404, "text/plain", "not found")


def main(port=8770):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print("aic 页面： http://127.0.0.1:%d/" % port)
    print("内核： %s" % ", ".join(p["id"] for p in PROBLEMS))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n停。")
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 8770))
