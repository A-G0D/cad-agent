# Text -> verified CadQuery part. LLM writes {spec, code}; kernel executes; deterministic gate checks code vs spec; failures feed back.
# Races N candidates in parallel (no added latency); first that passes the gate wins.
import json, re, subprocess, time, http.client, ssl, threading, queue, sys, os
import fixes, verify
HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.environ.get("CAD_PY", sys.executable)  # interpreter that has cadquery
def _env(k, d=None):  # environment first, then an optional dotenv file named by CAD_ENV
    if os.environ.get(k): return os.environ[k]
    try:
        for l in open(os.environ.get("CAD_ENV", ".env")):
            if l.startswith(k + "="): return l.split("=", 1)[1].strip().strip("\"'")
    except OSError: pass
    return d
KEY, MODEL = _env("DEEPSEEK_API_KEY"), os.environ.get("CAD_MODEL") or _env("DEEPSEEK_MODEL", "deepseek-flash")
host, _, path = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com/anthropic").replace("https://", "").rstrip("/").partition("/")
SYS = """You are a CAD engineer. Output exactly two fenced blocks and nothing else:
```json
{"bbox":[X,Y,Z],"holes":{"<diameter_mm>":<count>},"volume":<mm3 or null>,"solids":1}
```
```python
import cadquery as cq
...
result = <Workplane>
```
Rules: millimetres, Z up. bbox = overall size in mm. holes = counts of cylindrical holes/bores/slots-with-round-ends excluded, by diameter (only through/blind round holes incl. pockets with round walls), {} if none. volume = exact analytic volume of the finished solid if you can compute it, else null.
CadQuery 2.x pitfalls: box() is centered; circle().extrude(h) starts at z=0; use .faces(">Z").workplane() before hole()/cboreHole(); rect(forConstruction=True).vertices() for corner patterns; fillet/chamfer need edge selectors like "|Z"; shell via .faces(">Z").shell(-t); cut with .cut(); build one valid single solid; no prints or file IO."""
_LOCAL = None
if not os.environ.get("CAD_NO_FIX2"): SYS += fixes.POLYGON_RULE + fixes.UNIT_RULE
if not os.environ.get("CAD_NO_FIX4"): SYS += fixes.SPEC_RULE
def llm_local(msgs, temp=0.0):
    global _LOCAL
    from mlx_lm import load, generate
    from mlx_lm.sample_utils import make_sampler
    if _LOCAL is None: _LOCAL = load(os.environ.get("CAD_LOCAL", "mlx-community/Qwen2.5-Coder-3B-Instruct-4bit"))
    m, tok = _LOCAL
    p = tok.apply_chat_template([{"role": "system", "content": SYS}] + msgs, add_generation_prompt=True, tokenize=False)
    out = generate(m, tok, prompt=p, max_tokens=900, sampler=make_sampler(temp=temp))
    return out, {"input_tokens": len(p) // 4, "output_tokens": len(out) // 4}
def llm_cli(msgs, model):
    # Claude Code CLI backend; multi-turn flattened into one prompt. shortcut: ~9s CLI startup per call, benchmark only.
    p = "\n\n".join(("User: " if m["role"] == "user" else "Assistant: ") + m["content"] for m in msgs)
    r = subprocess.run(["claude", "-p", "--model", model, "--tools", "", "--disable-slash-commands", "--no-session-persistence",
        "--system-prompt", SYS, "--output-format", "json", p], capture_output=True, text=True, timeout=120)
    d = json.loads(r.stdout); u = d.get("usage", {})
    return d["result"], {"input_tokens": u.get("input_tokens", 0), "output_tokens": u.get("output_tokens", 0), "cost": d.get("total_cost_usd")}
def llm(msgs, temp=0.0):
    if os.environ.get("CAD_LOCAL"): return llm_local(msgs, temp)
    if os.environ.get("CAD_CLI"): return llm_cli(msgs, os.environ["CAD_CLI"])
    if not KEY: raise RuntimeError("DEEPSEEK_API_KEY is not set")
    c = http.client.HTTPSConnection(host, timeout=40, context=ssl.create_default_context())
    c.request("POST", f"/{path}/v1/messages", json.dumps({"model": MODEL, "max_tokens": 12000 if os.environ.get("CAD_THINK") else 1200, "system": SYS, "temperature": temp,
        "thinking": {"type": "enabled", "budget_tokens": 3000} if os.environ.get("CAD_THINK") else {"type": "disabled"}, "messages": msgs}),
        {"content-type": "application/json", "anthropic-version": "2023-06-01", "authorization": f"Bearer {KEY}", "x-api-key": KEY})
    r = c.getresponse(); d = json.loads(r.read())
    if r.status != 200: raise RuntimeError(f"HTTP {r.status} {str(d)[:200]}")
    return next(b["text"] for b in d["content"] if b["type"] == "text"), d["usage"]
def parse(t):
    j = re.search(r"```json\n(.*?)```", t, re.S); p = re.search(r"```python\n(.*?)```", t, re.S)
    if not p: raise ValueError("no python block")
    try: spec = json.loads(j.group(1)) if j else {}
    except ValueError as e: raise ValueError(f"the json block is not valid JSON ({e}); quote arithmetic strings") from None
    return spec, p.group(1)
class Worker:
    def __init__(s): s.lock = threading.Lock(); s._start()
    def _start(s):
        s.p = subprocess.Popen([PY, f"{HERE}/kernel.py"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        s.ready = s.p.stdout.readline().strip() == "ready"
    def run(s, code, out=None, timeout=30):
        with s.lock:
            if not s.ready: return {"ok": False, "error": f"kernel did not start: check that {PY} has cadquery (set CAD_PY)"}
            p = s.p; q = queue.Queue()
            try:
                p.stdin.write(json.dumps({"code": code, "out": out}) + "\n"); p.stdin.flush()
                threading.Thread(target=lambda: q.put(p.stdout.readline()), daemon=True).start()
                return json.loads(q.get(timeout=timeout))
            except Exception: p.kill(); s._start(); return {"ok": False, "error": "kernel timeout/crash"}
def gate(spec, m):
    """Deterministic check of measured geometry vs the spec. Returns list of failures (empty = pass). Details and warnings: verify.verify()."""
    return verify.fails(verify.verify(spec, m))
def attempt(prompt, w, temp, tries=3, stop=None, live=None):
    """One candidate: model -> kernel -> checks -> feedback, up to `tries` replies. `stop` (threading.Event) ends it between replies.
    `live` (dict) gets the best result so far under "r", so a caller that times out can still use it."""
    msgs = [{"role": "user", "content": prompt}]; usage = [0, 0]; code = ""; fails = ["format"]; log = []; history = []; best = held = None; prev = None; n = 0
    def say(t, text): msgs.extend([{"role": "assistant", "content": t}, {"role": "user", "content": text}])
    for i in range(tries):
        if stop is not None and stop.is_set(): break
        n = i + 1
        try: t, u = llm(msgs, temp)
        except Exception as e: fails = [f"model call failed: {type(e).__name__}: {e}"[:300]]; log.append({"try": n, "fails": fails}); continue
        usage[0] += u["input_tokens"]; usage[1] += u["output_tokens"]
        try: spec, code = parse(t)
        except Exception as e: fails = [f"format: {e}"]; log.append({"try": n, "fails": fails}); say(t, f"Format error: {e}. Resend both blocks."); continue
        m = w.run(code); notes = verify.drift(history, spec, m); checks = verify.verify(spec, m) + notes; fails = verify.fails(checks)
        log.append({"try": n, "fails": fails, "warnings": [c["detail"] for c in checks if c["status"] == "warn"], "spec": spec})
        if not fails:
            r = dict(ok=True, code=code, spec=spec, metrics=m, tries=n, usage=usage, notes=notes, attempts=log)
            miss = fixes.missing_numbers(prompt, code) if held is None and i < tries - 1 and not os.environ.get("CAD_NO_FIX3") else []  # one nudge, never on the last try
            if not miss: return r
            history.append((spec, m))  # compare the nudged answer with the held part too
            held = r  # keep the passing part: a worse reply to the nudge must not lose it
            if live is not None: live["r"] = {**r, "usage": list(usage), "attempts": list(log)}
            say(t, f"Check: these prompt numbers appear nowhere in your code: {miss}. If a dimension was dropped, fix the code; if the code is right, resend it unchanged."); continue
        if m.get("ok"):
            history.append((spec, m))
            if best is None or len(fails) <= len(best["fails"]): best = dict(code=code, spec=spec, fails=fails, notes=notes)  # unverified fallback: fewest failed checks, then latest
            if live is not None and not held: live["r"] = dict(ok=False, ran=best["code"], code=best["code"], tries=n, usage=list(usage), fails=best["fails"] + ["timeout"], best=best, attempts=list(log))
        say(t, verify.feedback(checks, m, "" if os.environ.get("CAD_NO_FIX1") else fixes.hint(" ".join(fails)), repeated=fails == prev)); prev = fails
    if held: return {**held, "tries": n}
    return dict(ok=False, ran=best["code"] if best else "", code=code, tries=n, usage=usage, fails=fails, best=best, attempts=log)
def deliver(r, prompt, w, out, fallback=False):
    """Export r's program to out.step/.stl, re-verify that exact build and the files read back, and write out.report.json. Updates r.
    Outputs from an earlier run at the same path are removed first, so files on disk always belong to the report next to them."""
    for e in (".step", ".stl", ".report.json"):
        if os.path.exists(out + e): os.remove(out + e)
    b = (r.get("best") or {}) if fallback else r; code, spec = b.get("code", ""), b.get("spec", {})
    if code:
        m = w.run(code, out, timeout=60); checks = verify.verify(spec, m) + b.get("notes", [])
        if m.get("ok"): checks += verify.export_checks(m.get("export"))
        if prompt and (miss := fixes.missing_numbers(prompt, code)): checks.append(verify.check("prompt_numbers", "warn", f"numbers in the request that appear nowhere in the program: {miss}", "May be a derived value, or a dropped dimension."))
    else: m = {"ok": False}; checks = [verify.check("execution", "fail", "no program ran: " + "; ".join(r.get("fails", [])))]
    if fallback:
        r["fallback"] = bool(m.get("ok"))  # unverified: ok stays False
        if code: r["code"] = code  # callers save or score r["code"]; keep it the program that was exported
    elif bad := verify.fails(checks): r.update(ok=False, fails=bad, ran=code, best=dict(code=code, spec=spec, fails=bad, notes=r.get("notes", [])))
    r["report"] = verify.build_report(prompt, spec, code, m, checks, r.get("attempts", []), fallback and bool(m.get("ok")))
    try: os.makedirs(os.path.dirname(out) or ".", exist_ok=True); verify.write_report(r["report"], out + ".report.json"); r["report_path"] = out + ".report.json"
    except OSError as e: r["report_error"] = str(e)
    return r
def design(prompt, workers, out=None):
    """Race len(workers) candidates (temp 0 + diverse); return first verified one. With `out`, ok also requires the exported files to match."""
    t0 = time.perf_counter(); q = queue.Queue(); stop = threading.Event(); limit = int(os.environ.get("CAD_TIMEOUT", 90)); got = []; live = [{} for _ in workers]
    def race(i, w):
        try: r = attempt(prompt, w, 0.0 if i == 0 else 0.8, stop=stop, live=live[i])
        except Exception as e: r = dict(ok=False, ran="", code="", tries=0, usage=[0, 0], fails=[f"{type(e).__name__}: {e}"[:300]])
        q.put(r)
    for i, w in enumerate(workers): threading.Thread(target=race, args=(i, w), daemon=True).start()
    r = None; late = []
    for _ in workers:
        try: c = late.pop(0) if late else q.get(timeout=limit)
        except queue.Empty:  # timed out: use what the candidates have built so far, passing parts first
            late = sorted((p["r"] for p in live if p.get("r")), key=lambda c: not c["ok"])
            if not late: break
            c = late.pop(0)
        if c["ok"] and out: deliver(c, prompt, workers[0], out)
        if c["ok"]: r = c; break
        got.append(c)
    stop.set()  # the losing candidate makes no further model calls
    if r is None:
        r = min(got, key=lambda c: (not c.get("ran"), len((c.get("best") or c)["fails"])), default=None) or dict(ok=False, code="", tries=0, usage=[0, 0], fails=["timeout"])
        if out: deliver(r, prompt, workers[0], out, fallback=True)
    r["seconds"] = round(time.perf_counter() - t0, 2); return r
USAGE = """usage: agent.py [--out PATH] [--strict] PROMPT...        design a part; writes PATH.step, PATH.stl, PATH.report.json (default PATH: out_last)
       agent.py [--out PATH] --check REPLY_FILE [PROMPT...]   no model call: build, verify and export a saved reply (```json spec + ```python program)
--strict: exit 1 when the part is not verified (--check always does). Programs are executed with your permissions."""
def main(argv):
    argv = list(argv); out, src, strict = HERE + "/out_last", None, False
    while argv and argv[0] in ("--out", "--check", "--strict", "--help", "-h"):  # leading options only; the rest is the prompt, as before
        a = argv.pop(0)
        if a in ("--help", "-h"): print(USAGE); return 0
        if a == "--strict": strict = True; continue
        if not argv: print(USAGE, file=sys.stderr); return 2
        if a == "--out": out = argv.pop(0)
        else: src = argv.pop(0); strict = True
    prompt = " ".join(argv)
    if not prompt and not src: print(USAGE, file=sys.stderr); return 2
    if src:
        try:
            with open(src) as f: spec, code = parse(f.read())
        except (OSError, ValueError) as e: print(f"cannot use {src}: {e}", file=sys.stderr); return 2
        r = deliver(dict(ok=True, code=code, spec=spec, tries=0, usage=[0, 0]), prompt, Worker(), out)
    else: r = design(prompt, [Worker(), Worker()], out)
    print(json.dumps({k: r[k] for k in r if k not in ("code", "report", "attempts", "best", "notes")}, indent=1)); print(r["code"])
    print(verify.render(r["report"]), file=sys.stderr)
    if r.get("report_path"): print(f"  report {r['report_path']}", file=sys.stderr)
    return 1 if strict and not r["ok"] else 0
if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
