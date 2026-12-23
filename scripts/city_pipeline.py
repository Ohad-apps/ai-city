#!/usr/bin/env python3
"""AI City pipeline: mayor decision -> agents -> app + building.

Split into per-agent stages so each agent is its own GitHub Actions step;
the jobs/steps API then shows exactly who is working right now (the city
front-end polls it). Stages: clerk, deputy, engineer, architect, critic,
deputy-final, painter, journalist, finalize. Intermediate state lives in
.city_state.json between steps (gitignored, deleted by finalize).

Every agent outcome is recorded (ok/failed/skipped + reason) in
reports/<issue>.json, printed to the workflow log, and rendered as a
Hebrew status table in /tmp/comment.md. Non-fatal failures are never silent.
A fatal stage records the halt in state and still exits 0 so later steps
run (and visibly skip); finalize writes the real exit code to
GITHUB_OUTPUT: 0 built, 3 escalated to mayor, 1 failed.
Running with no stage argument runs all stages in sequence (local use)."""
import base64, json, os, re, sys, time, urllib.request, urllib.error
from datetime import date

KEY = os.environ.get("NVIDIA_API_KEY", "")
API = "https://integrate.api.nvidia.com/v1"
ISSUE = os.environ.get("ISSUE_NUMBER", "0")
TITLE = os.environ.get("ISSUE_TITLE", "")
BODY = os.environ.get("ISSUE_BODY", "")
# Deputy is advisory only (mayor order 2026-12-22): opinion recorded in
# report/status/newspaper, never vetoes or halts. [mayor-override] marker
# is obsolete/harmless, kept only for resume compatibility.
MAYOR_OVERRIDE = (os.environ.get("MAYOR_OVERRIDE") == "1"
                  or "[mayor-override]" in TITLE or "[mayor-override]" in BODY)
RESUME = os.environ.get("RESUME") == "1"  # resume from engineer, no clerk/deputy rerun

def pinned_slug():
    """If the mayor decision names an existing app (apps/<slug>/...), the
    upgrade must land in place on that slug, never as a new app."""
    m = re.search(r"apps/([a-z0-9-]+)/", TITLE + "\n" + BODY)
    if m and os.path.isfile(f"apps/{m.group(1)}/index.html"):
        return m.group(1)
    return None
GLM = "z-ai/glm-5.3-flash"
# Engineer fallback chain (mayor order 2026-12-22): life-check ping in
# order, first model that answers becomes engineer+architect+critic.
ENGINEER_CHAIN = [
    ("moonshotai/kimi-k3.1-pro", "Kimi K3.1 Pro", 1048576),
    ("z-ai/glm-5.3-flash", "GLM-5.3 Flash", 1048576),
    ("stepfun-ai/step-5-preview", "Step 5 Preview", 1048576),
    ("minimaxai/minimax-m3.1-flash", "MiniMax M3.1 Flash", 262144),
    ("thinkingmachines/inkling-2-small", "Inkling 2 Small", 1048576),
]
PING_IDLE = 60  # seconds with no streamed chunk on the ping = dead, next model
SUPER = "nvidia/nemotron-3.5-super-vl-120b-a12b"
STATE_FILE = ".city_state.json"
AGENTS = []  # {name,status,reason}; bound to state["agents"] on load

STAGES = ["clerk", "deputy", "engineer", "architect", "critic",
          "deputy-final", "painter", "journalist", "finalize"]
STAGE_AGENT = {"clerk": "פקיד", "deputy": "סגן", "deputy-final": "סגן",
               "engineer": "מהנדס", "architect": "אדריכל", "critic": "מבקר",
               "painter": "צייר", "journalist": "עיתונאי"}

def report(name, status, reason=""):
    AGENTS.append({"name": name, "status": status, "reason": reason})
    print(f"[agent] {name}: {status} {reason}", flush=True)

def http(url, payload, timeout=180):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode("utf-8", "replace")[:500]}
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}

def chat(model, messages, max_tokens=4000, effort=None, thinking_off=False, timeout=300):
    p = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": False}
    if effort: p["reasoning_effort"] = effort
    if thinking_off: p["chat_template_kwargs"] = {"enable_thinking": False}
    for attempt in range(3):
        code, d = http(f"{API}/chat/completions", p, timeout)
        if code == 200:
            break
        if code in (429, 500, 502, 503, 504) and attempt < 2:
            print(f"[retry] {model} HTTP {code}, retry {attempt+2}/3 in {5*(attempt+1)}s", flush=True)
            time.sleep(5 * (attempt + 1)); continue
        raise RuntimeError(f"HTTP {code}: {str(d)[:300]}")
    return d["choices"][0]["message"]["content"]

GLM_IDLE = 120  # seconds without any streamed chunk = model not thinking/writing

def chat_stream(model, messages, max_tokens=4000, effort=None, idle=GLM_IDLE, label="GLM", early_exit=False):
    """Streaming chat, idle timeout only, reasoning visible in log.

    Reasoning stays HIGH (mayor order): delta.reasoning_content /
    delta.reasoning / delta.thinking are parsed, logged with snippets,
    and count as input. Any SSE line (incl. keepalives/comments) counts
    as input and resets the idle socket timeout. Fails only on HTTP
    error or `idle` seconds with literally nothing arriving.
    """
    p = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": True}
    if effort: p["reasoning_effort"] = effort
    # NOTE: do NOT send include_reasoning to Inkling: verified 2026-12-22
    # it triggers HTTP 422 content-safety rejection. Without it, reasoning
    # streams fine in delta.reasoning_content (first chunk ~34s, high effort).
    req = urllib.request.Request(f"{API}/chat/completions",
        data=json.dumps(p).encode(),
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json",
                 "Accept": "text/event-stream"})
    t0 = time.time(); first = None; chunks = 0; parts = []
    rchunks = 0; rchars = 0; last_log = t0; snippet = ""
    try:
        with urllib.request.urlopen(req, timeout=idle) as r:
            while True:
                raw = r.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue  # blank SSE separator; socket read already reset idle
                now = time.time()
                if not line.startswith("data:"):
                    # keepalive/comment/event line = input, model/connection alive
                    chunks += 1
                    print(f"[stream] {label}: keepalive/input {line[:80]!r} at {int(now-t0)}s", flush=True)
                    if first is None: first = now - t0
                    if early_exit: break
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunks += 1
                if first is None:
                    first = now - t0
                    print(f"[stream] {label}: first input after {first:.1f}s", flush=True)
                try:
                    delta = json.loads(data)["choices"][0].get("delta", {}) or {}
                except Exception:
                    delta = {}
                reasoning = (delta.get("reasoning_content") or delta.get("reasoning")
                             or delta.get("thinking") or "")
                if reasoning:
                    rchunks += 1; rchars += len(reasoning)
                    snippet = (snippet + reasoning)[-160:]
                    if rchunks == 1 or now - last_log >= 5:
                        last_log = now
                        print(f"[thinking] {label}: {rchunks} reasoning chunks, {rchars} chars, "
                              f"{int(now-t0)}s: ...{snippet[-120:]!r}", flush=True)
                if delta.get("content"):
                    parts.append(delta["content"])
                elif not reasoning and now - last_log >= 30:
                    last_log = now
                    print(f"[stream] {label}: input flowing, {chunks} chunks, {int(now-t0)}s", flush=True)
                if early_exit and (reasoning or delta.get("content")):
                    print(f"[stream] {label}: alive (reasoning={bool(reasoning)}), ping done", flush=True)
                    break
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8','replace')[:300]}")
    except Exception as e:
        raise RuntimeError(f"no input for {idle}s or stream error after {chunks} chunks "
                           f"({rchunks} reasoning, {int(time.time()-t0)}s): {type(e).__name__}: {e}")
    stats = {"first_token_s": round(first, 1) if first is not None else None,
             "chunks": chunks, "reasoning_chunks": rchunks, "reasoning_chars": rchars,
             "total_s": int(time.time() - t0)}
    print(f"[stream] {label}: done {stats}", flush=True)
    if chunks == 0:
        raise RuntimeError(f"stream ended with no chunks ({stats['total_s']}s)")
    return "".join(parts), stats


def jparse(text):
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}

def deputy(context, question):
    """Deputy = Nemotron 3.5 Super VL, thinking off (low).

    Replaced Nemotron Decision 2026-12-22 (DEGRADED on NVIDIA).
    Returns {approve, confidence, allocation, reason_he} or raises."""
    out = chat(SUPER, [{"role": "user", "content":
        "אתה סגן ראש העיר של עיר הסוכנים. " + question + "\n" + context +
        "\nהחזר JSON בלבד, בלי טקסט נוסף: "
        "{\"approve\":true/false,\"confidence\":0.0-1.0,"
        "\"allocation\":\"חלוקת עבודה קצרה ומורכבות (simple/medium/complex)\","
        "\"reason_he\":\"נימוק קצר בעברית\"}"}],
        max_tokens=600, thinking_off=True, timeout=120)
    ans = jparse(out)
    if "approve" not in ans or "confidence" not in ans:
        raise RuntimeError(f"deputy bad JSON: {out[:200]}")
    ans["approve"] = bool(ans["approve"])
    ans["confidence"] = max(0.0, min(1.0, float(ans["confidence"])))
    print(f"[agent] סגן: {json.dumps(ans, ensure_ascii=False)[:400]}", flush=True)
    return ans

def save_report(extra):
    os.makedirs("reports", exist_ok=True)
    rep = {"issue": ISSUE, "date": str(date.today()), "agents": AGENTS, **extra}
    try:  # reflect last activity on the workers' houses (agents.json)
        adata = json.load(open("agents.json"))
        by_name = {}
        for a in AGENTS: by_name[a["name"]] = a  # last report per agent wins
        for ag in adata["agents"]:
            if extra.get("engineer_model_name") and ag.get("id") in ("engineer", "architect", "critic"):
                ag["model"] = extra["engineer_model_name"]
            short = ag["name"].split()[0]
            hit = by_name.get(ag["name"]) or by_name.get(short)
            if hit:
                ag["last_status"] = hit["status"]; ag["last_reason"] = hit["reason"]
                ag["last_active"] = str(date.today())
                ag["status"] = "failed" if hit["status"] == "failed" else "idle"
                ag["task"] = hit["reason"] or "מחכה להחלטה הבאה"
        json.dump(adata, open("agents.json", "w"), ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[agent] agents.json update failed: {e}", flush=True)
    json.dump(rep, open(f"reports/{ISSUE}.json", "w"), ensure_ascii=False, indent=2)
    rows = "\n".join(
        f"| {a['name']} | {'✓' if a['status']=='ok' else '✗' if a['status']=='failed' else '—'} | {a['reason']} |"
        for a in AGENTS)
    open("/tmp/comment.md", "w").write(
        f"{extra.get('headline','')}\n\n| סוכן | מצב | פרטים |\n|---|---|---|\n{rows}\n")
    return rep

# ---- state between steps ----
def load_state():
    global AGENTS
    if os.path.exists(STATE_FILE):
        S = json.load(open(STATE_FILE))
    else:
        S = {"agents": [], "deputy_info": {}, "spec": None, "slug": None,
             "template": "generic", "color": "#f2d8a7", "critic_score": None,
             "poster": None, "article": None, "halt": None,
             "engineer_model": None, "engineer_model_name": None, "model_url": None,
             "engineer_pings": []}
    AGENTS = S["agents"]
    return S

def save_state(S):
    json.dump(S, open(STATE_FILE, "w"), ensure_ascii=False, indent=2)

def halt(S, exit_code, headline):
    S["halt"] = {"exit_code": exit_code, "headline": headline}

# ---- stages ----
def stage_clerk(S):
    if RESUME:
        # Resume after a halt (e.g. deputy veto overridden by the mayor):
        # reuse the persisted spec, do not call the clerk model again.
        try:
            rep = json.load(open(f"reports/{ISSUE}.json"))
            spec = rep["spec"]
            S["deputy_info"] = rep.get("deputy") or {}
        except Exception:
            slug = re.sub(r"[^a-z0-9]+", "-", TITLE.lower()).strip("-")[:40] or f"app-{ISSUE}"
            spec = {"slug": slug, "name_he": TITLE.replace("[city]", "").strip(),
                    "spec": f"{TITLE}\n{BODY}".strip(), "building": "generic"}
        pin = pinned_slug()
        if pin:
            spec["slug"] = pin
            print(f"[clerk] slug pinned to existing app: {pin} (upgrade in place)", flush=True)
        S["spec"] = spec
        S["slug"] = re.sub(r"[^a-z0-9-]", "", spec["slug"].lower())[:40]
        report("פקיד", "skipped", f"חידוש מהדוח — מפרט קיים ({spec['name_he']}), הפקיד לא רץ שוב")
        return
    decision_text = f"{TITLE}\n{BODY}".strip()
    try:
        out = chat(SUPER, [{"role": "user", "content":
            "אתה פקיד עיריית עיר הסוכנים. ראש העיר החליט:\n" + decision_text +
            "\nהחזר JSON בלבד: {\"slug\":\"english-kebab-slug\",\"name_he\":\"שם האפליקציה בעברית\","
            "\"spec\":\"מפרט קצר ומדויק לאפליקציית ווב סטטית אחת בעברית, אייפון תחילה\","
            "\"building\":\"איזה בניין מתאים: house/tower/shop/station/lighthouse/library/airport/generic\"}"}],
            thinking_off=True)
        spec = jparse(out)
        assert spec.get("slug") and spec.get("spec")
        report("פקיד", "ok", f"מפרט: {spec['name_he']}")
    except Exception as e:
        report("פקיד", "failed", str(e)[:200])
        slug = re.sub(r"[^a-z0-9]+", "-", TITLE.lower()).strip("-")[:40] or f"app-{ISSUE}"
        spec = {"slug": slug, "name_he": TITLE.replace("[city]", "").strip(),
                "spec": decision_text, "building": "generic"}
        report("פקיד", "skipped", "נבנה מפרט גולמי מההחלטה")
    pin = pinned_slug()
    if pin:
        spec["slug"] = pin
        print(f"[clerk] slug pinned to existing app: {pin} (upgrade in place)", flush=True)
    S["spec"] = spec
    S["slug"] = re.sub(r"[^a-z0-9-]", "", spec["slug"].lower())[:40]

def stage_deputy(S):
    spec = S["spec"]
    if RESUME and MAYOR_OVERRIDE:
        veto = S.get("deputy_info") or {}
        S["deputy_info"] = {**veto, "overridden_by_mayor": True}
        report("סגן", "skipped",
               f"וטו הסגן (אישור {veto.get('approve')}, ביטחון {veto.get('confidence', 0):.0%}) "
               "נעקף בהוראת ראש העיר — הסגן לא רץ שוב, הבנייה ממשיכה")
        return
    decision_text = f"{TITLE}\n{BODY}".strip()
    try:
        ans = deputy(f"החלטת ראש העיר: {decision_text}\nמפרט: {spec['spec']}",
            "כתוב חוות דעת מייעצת בלבד לעיתון העיר: האם כדאי לבנות את האפליקציה הזו? אין לך סמכות וטו, ראש העיר מחליט והבנייה תמשיך בכל מקרה.")
        S["deputy_info"] = {**ans, "advisory_only": True}
        verdict = "בעד" if ans["approve"] else "נגד"
        report("סגן", "ok", f"חוות דעת (מייעץ בלבד): {verdict} ביטחון {ans['confidence']:.0%} — {ans.get('reason_he','')[:100]} | {ans.get('allocation','')[:80]}. ראש העיר מחליט, הבנייה ממשיכה בכל מקרה.")
    except Exception as e:
        report("סגן", "failed", f"{str(e)[:180]} — ממשיכים בחלוקה רגילה")


def free_apis_excerpt(spec):
    """Relevant FREE_APIS.md excerpt for the direct engineer prompt."""
    try:
        text = open("FREE_APIS.md").read()
    except Exception:
        return "Use only keyless APIs. Never invent data presented as real."
    sections = re.split(r"(?=^## )", text, flags=re.M)
    head = sections[0] if sections else ""
    rules = next((x for x in sections if x.startswith("## Top rules")), "")
    hay = (spec.get("name_he","") + " " + spec.get("spec","") + " " + TITLE + " " + BODY).lower()
    keys = []
    if any(k in hay for k in ("מזג", "weather", "תחזית", "טמפרטורה")):
        keys += ["Weather", "Maps, geo"]
    if any(k in hay for k in ("מפה", "map", "מיקום")):
        keys += ["Maps, geo"]
    if any(k in hay for k in ("מטבע", "שער", "finance", "crypto", "בורסה")):
        keys += ["Finance"]
    if any(k in hay for k in ("מצלמה", "camera", "webcam")):
        keys += ["Public cameras"]
    picked = [x for x in sections if any(x.startswith("## " + k) for k in keys)]
    if not picked:  # generic: section titles + endpoints only, keep prompt lean
        picked = ["\n".join(l for l in text.splitlines()
                              if l.startswith("## ") or l.startswith("| "))[:5000]]
    return (head + rules + "".join(picked))[:7000]

def extract_html(text):
    """Extract one complete HTML document; return (html, error)."""
    if not text or not text.strip():
        return None, "empty response"
    t = re.sub(r"^```(?:html)?\s*", "", text.strip(), flags=re.I)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"<!DOCTYPE html.*?</html\s*>", t, re.I | re.S) or \
        re.search(r"<html[\s>].*?</html\s*>", t, re.I | re.S)
    if not m:
        return None, "no complete <html>...</html> document (truncated?)"
    html = m.group(0)
    if not html.lower().startswith("<!doctype"):
        html = "<!DOCTYPE html>\n" + html
    if len(html) < 800:
        return None, f"HTML too short ({len(html)} chars)"
    for tag in ("<head", "<body", "</body>"):
        if tag not in html.lower():
            return None, f"missing {tag}"
    return html, None

def direct_html_call(model, name, prompt, label):
    """One direct streaming call; reasoning high, idle watchdog only."""
    effort = None if model.startswith("stepfun-ai/") else "high"
    for max_tokens in (32768, 16384):
        try:
            out, st = chat_stream(model, [{"role": "user", "content": prompt}],
                                  max_tokens=max_tokens, effort=effort,
                                  idle=GLM_IDLE, label=label)
            print(f"[engineer] {label}: {len(out)} chars content, {st}", flush=True)
            return out
        except RuntimeError as e:
            if max_tokens > 16384 and ("max_tokens" in str(e) or "422" in str(e) or "400" in str(e)):
                print(f"[engineer] {label}: max_tokens={max_tokens} rejected ({str(e)[:120]}), retry 16384", flush=True)
                continue
            raise

def engineer_prompt(spec, slug):
    existing = ""
    path = f"apps/{slug}/index.html"
    if os.path.isfile(path):
        html = open(path).read()
        existing = (f"\nUPGRADE IN PLACE: apps/{slug}/index.html already exists. "
                    "Edit THIS app: keep its working structure, design and data wiring, "
                    "apply only the requested changes, return the complete updated document. "
                    "Do not start from scratch and do not create a different app.\n"
                    f"Existing {path}:\n{html}\n")
    return f"""You are the city engineer of AI City. Build ONE static web app and return it directly.{existing}
App name (Hebrew): {spec['name_he']}
Spec: {spec['spec']}
Mayor decision: {TITLE}
{BODY}

Output contract (strict):
- Return EXACTLY ONE complete HTML document, nothing else. No markdown fences, no explanation.
- It will be saved as apps/{slug}/index.html. Single file, inline CSS/JS, CDN libraries allowed.
- Hebrew RTL UI (lang="he" dir="rtl"), iPhone portrait first, works in landscape too, touch-first.
- Very low-poly pastel aesthetic if 3D; clean minimal design, precise type, no generic dark AI-slop,
  no glow/gradient cards.
- First visible button must be harmless. No external API keys, no build step, no private keys.
- Live data: use ONLY a keyless API from the catalog excerpt below. Never invent endpoints and
  never present invented data as real. Validate JSON fields, show loading/error states, credit the
  data source in the UI (e.g. Open-Meteo CC BY 4.0).
- If 3D models are used, load free Polyfork models from their CDN URL only, with credit line
  "3D models: Polyfork (polyfork.dev)" and a graceful fallback if the CDN fails.
- Complete and working in one pass: no TODOs, no placeholders, no truncated code. Keep it focused
  enough to finish: quality and correctness over feature sprawl.

FREE_APIS.md excerpt:
{free_apis_excerpt(spec)}"""

def partial_html(text):
    """Return partial HTML document start if truncated, else None."""
    if not text: return None
    t = re.sub(r"^```(?:html)?\s*", "", text.strip(), flags=re.I)
    m = re.search(r"<!DOCTYPE html.*", t, re.I | re.S) or re.search(r"<html[\s>].*", t, re.I | re.S)
    if not m: return None
    part = m.group(0)
    if "</html>" in part.lower(): return None
    return part

def stitch(partial, continuation):
    """Append continuation, removing duplicated overlap at the seam."""
    cont = re.sub(r"^```(?:html)?\s*", "", continuation.strip(), flags=re.I)
    cont = re.sub(r"\s*```$", "", cont)
    # If model restarted document, prefer its complete version handled by caller;
    # here strip any repeated tail: longest suffix of partial == prefix of cont.
    max_ov = min(600, len(partial), len(cont))
    for ov in range(max_ov, 4, -1):
        if partial[-ov:] == cont[:ov]:
            print(f"[engineer] stitch: removed {ov} chars duplicated overlap", flush=True)
            return partial + cont[ov:]
    return partial + cont

def complete_html(model, name, out, label):
    """Continuation loop: if truncated, continue exactly from cutoff (max 5)."""
    html, err = extract_html(out)
    if not err: return html, None
    part = partial_html(out)
    if not part: return None, err
    for i in range(1, 6):
        print(f"[engineer] truncated HTML ({len(part)} chars); continuation {i}/5", flush=True)
        tail = part[-3000:]
        prompt = ("You were writing ONE complete HTML document and your output was cut off. "
                  "Continue EXACTLY from the cutoff point. Output ONLY the continuation, "
                  "starting with the very next character. Do NOT repeat any previous code, "
                  "do NOT restart, no markdown fences, no explanation. Finish the document "
                  "with </html>.\n\nThe document so far ends with:\n" + tail)
        cont = direct_html_call(model, name, prompt, f"{label} continuation {i}")
        if not cont.strip():
            print(f"[engineer] continuation {i} empty", flush=True); continue
        # Model restarted with a complete doc: accept it.
        h2, e2 = extract_html(cont)
        if not e2:
            print(f"[engineer] continuation {i} returned complete document", flush=True)
            return h2, None
        part = stitch(part, cont)
        html, err = extract_html(part)
        print(f"[engineer] after continuation {i}: {len(part)} chars, err={err}", flush=True)
        if not err: return html, None
    return None, f"still truncated after 5 continuations ({len(part)} chars)"

def build_direct(S, model, name, prompt, label):
    """Direct build + continuation loop if truncated, one repair if invalid."""
    spec, slug = S["spec"], S["slug"]
    app_path = f"apps/{slug}/index.html"
    out = direct_html_call(model, name, prompt, label)
    html, err = complete_html(model, name, out, label)
    if err:
        print(f"[engineer] invalid HTML ({err}); one repair call", flush=True)
        repair = (prompt + f"\n\nYour previous answer was invalid: {err}. "
                  "Return the COMPLETE corrected HTML document only, no fences, no explanation. "
                  f"Previous answer (may be truncated):\n{out[:12000]}")
        out = direct_html_call(model, name, repair, label + " repair")
        html, err = complete_html(model, name, out, label + " repair")
        if err:
            raise RuntimeError(f"invalid HTML after repair+continuations: {err}")
    os.makedirs(os.path.dirname(app_path), exist_ok=True)
    open(app_path, "w").write(html)
    print(f"[engineer] wrote {app_path} ({len(html)} chars)", flush=True)
    return app_path

def stage_engineer(S):
    spec, slug = S["spec"], S["slug"]
    # Life-check chain: ping each model in order; first alive builds.
    chosen = None; ping_log = []
    for model, name, ctx in ENGINEER_CHAIN:
        # Step always reasons and takes no reasoning_effort knob.
        effort = None if model.startswith("stepfun-ai/") else "high"
        try:
            _, st = chat_stream(model, [{"role": "user", "content": "hi"}],
                                max_tokens=1024, effort=effort, idle=PING_IDLE,
                                label=f"ping {name}", early_exit=True)
            print(f"[ping] ✓ {name} alive, first token {st['first_token_s']}s", flush=True)
            ping_log.append({"model": model, "name": name, "alive": True,
                             "first_token_s": st["first_token_s"]})
            chosen = (model, name, ctx)
            break
        except Exception as e:
            print(f"[ping] ✗ {name} dead: {str(e)[:160]}", flush=True)
            ping_log.append({"model": model, "name": name, "alive": False,
                             "error": str(e)[:160]})
    S["engineer_pings"] = ping_log
    summary = ", ".join(f"{p['name']} {'✓' if p['alive'] else '✗'}" for p in ping_log)
    if not chosen:
        report("מהנדס", "failed", f"life-check: {summary} — כל 5 המודלים לא עונים, הבנייה נעצרת")
        halt(S, 1, "❌ אף מודל מהנדס לא עונה (נבדקו 5). הבנייה נעצרה.")
        return
    model, name, ctx = chosen
    S["engineer_model"] = model; S["engineer_model_name"] = name
    print(f"[agent] מהנדס: life-check {summary} — {name} בונה בקריאה ישירה", flush=True)
    t0 = time.time()
    try:
        build_direct(S, model, name, engineer_prompt(spec, slug), f"engineer {name}")
    except Exception as e:
        report("מהנדס", "failed", f"מהנדס {name} (ישיר): {str(e)[:220]}")
        halt(S, 1, "❌ הבנייה נכשלה.")
        return
    report("מהנדס", "ok",
           f"מהנדס {name} בנה את {spec['name_he']} בקריאה ישירה ב־{int(time.time()-t0)} שניות (life-check: {summary})")


def mayor_model_url():
    m = re.search(r"polyfork\.dev/(?:asset/([a-z0-9-]+)|cdn/([a-z0-9-]+)\.glb)", BODY)
    if not m:
        return None
    slug = m.group(1) or m.group(2)
    return f"https://polyfork.dev/cdn/{slug}.glb"

def stage_architect(S):
    spec = S["spec"]
    url = mayor_model_url()
    if url:
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "ai-city-architect/1.0"})  # Polyfork 403s the default urllib UA
            with urllib.request.urlopen(req, timeout=30) as r:
                ok = r.status == 200
        except Exception as e:
            ok = False
            print(f"[architect] mayor model HEAD failed: {e}", flush=True)
        if ok:
            S["model_url"] = url
            report("אדריכל", "ok", f"מודל ראש העיר מ־Polyfork: {url} (נבדק, נטען)")
            S["template"] = spec.get("building", "generic")
            return
        report("אדריכל", "failed", f"מודל ראש העיר {url} לא נטען — בוחר מהקטלוג")
    template = spec.get("building", "generic")
    if template not in ("house","tower","shop","station","lighthouse","library","airport","generic"):
        template = "generic"
    try:
        out, _ = chat_stream(S.get("engineer_model") or GLM, [{"role": "user", "content":
            f"אתה אדריכל עיר low-poly פסטלית. האפליקציה: {spec['name_he']} — {spec['spec']}\n"
            "בחר בניין מהקטלוג: house/tower/shop/station/lighthouse/library/airport/generic "
            "וצבע פסטלי אחד. החזר JSON בלבד: {\"template\":\"...\",\"color\":\"#rrggbb\",\"opinion\":\"חוות דעת קצרה בעברית\"}"}],
            max_tokens=1000, effort="low", label="architect")
        arch = jparse(out)
        template = arch.get("template", template); S["color"] = arch.get("color", "#f2d8a7")
        report("אדריכל", "ok", f"{template} {S['color']} — {arch.get('opinion','')[:120]}")
    except Exception as e:
        S["color"] = "#f2d8a7"
        report("אדריכל", "failed", f"{str(e)[:150]} — נבחר {template} כברירת מחדל")
    S["template"] = template


def critique_once(S, app_path):
    spec = S["spec"]
    shots = screenshot(app_path)
    blank = [x for x in shots if is_blank(x)]
    if blank:
        raise RuntimeError(f"מסך ריק בצילום {blank}")
    img = base64.b64encode(open(shots[0], "rb").read()).decode()
    out, _ = chat_stream(S.get("engineer_model") or GLM, [{"role": "user", "content": [
        {"type": "text", "text": f"אתה מבקר העיר. האפליקציה אמורה להיות: {spec['name_he']} — {spec['spec']}\n"
         "הסתכל בצילום והחזר JSON בלבד: {\"score\":1-10,\"verdict\":\"משפט בעברית\","
         "\"defects\":[\"פגם קונקרטי לתיקון בעברית\"]}"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}}]}],
        max_tokens=1000, effort="low", label="critic")
    return jparse(out)

def stage_critic(S):
    spec, slug = S["spec"], S["slug"]
    app_path = f"apps/{slug}/index.html"
    try:
        crit = critique_once(S, app_path)
        S["critic_score"] = crit.get("score")
        defects = crit.get("defects") or []
        report("מבקר", "ok", f"ציון {S['critic_score']}/10 — {crit.get('verdict','')[:120]}")
        # Rejected with concrete defects: one direct engineer repair, then re-check.
        if defects and S["critic_score"] is not None and S["critic_score"] < 6:
            model = S.get("engineer_model") or GLM
            name = S.get("engineer_model_name") or "GLM"
            print(f"[critic] rejected ({S['critic_score']}/10), defects={defects}; engineer repair", flush=True)
            try:
                current = open(app_path).read()
                prompt = (engineer_prompt(spec, slug) +
                          "\n\nThe city critic rejected your first version. Fix ONLY these defects, "
                          "keep everything else working:\n- " + "\n- ".join(str(d) for d in defects) +
                          f"\n\nCurrent HTML:\n{current[:30000]}")
                build_direct(S, model, name, prompt, f"engineer {name} critic-repair")
                report("מהנדס", "ok", f"תיקון לפי המבקר ({len(defects)} פגמים)")
                crit = critique_once(S, app_path)
                S["critic_score"] = crit.get("score")
                report("מבקר", "ok", f"אחרי תיקון: ציון {S['critic_score']}/10 — {crit.get('verdict','')[:120]}")
            except Exception as e:
                report("מהנדס", "failed", f"תיקון לפי המבקר נכשל: {str(e)[:180]}")
        if S["critic_score"] is not None and S["critic_score"] < 4:
            halt(S, 1, f"❌ המבקר פסל את האפליקציה (ציון {S['critic_score']}/10). הבניין לא עלה לעיר.")
    except Exception as e:
        report("מבקר", "failed", str(e)[:200])
        if "מסך ריק" in str(e):
            halt(S, 1, "❌ QA: האפליקציה ריקה/שבורת. הבניין לא עלה לעיר.")


def stage_deputy_final(S):
    spec = S["spec"]
    try:
        ctx = (f"הבנייה נעצרה: {S['halt']['headline'][:200]}" if S["halt"]
               else f"נבנתה האפליקציה {spec['name_he']}. ציון מבקר: {S['critic_score']}/10.")
        ans = deputy(ctx + " " +
                     f"סטטוס סוכנים: {json.dumps(AGENTS, ensure_ascii=False)[:800]}",
            "כתוב חוות דעת מייעצת בלבד לעיתון העיר על התוצאה. אין לך סמכות וטו, ראש העיר מחליט.")
        S["deputy_info"]["final"] = {**ans, "advisory_only": True}
        verdict = "בעד" if ans["approve"] else "נגד"
        report("סגן", "ok", f"חוות דעת סופית (מייעץ בלבד): {verdict} ביטחון {ans['confidence']:.0%} — {ans.get('reason_he','')[:100]}. הבניין עולה בכל מקרה.")
    except Exception as e:
        report("סגן", "failed", f"חוות דעת סופית נכשלה: {str(e)[:150]} — ממשיכים")

def stage_painter(S):
    spec, slug = S["spec"], S["slug"]
    try:
        code, d = http("https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.2-klein-4b",
            {"prompt": f"cute very low-poly pastel city poster for an app called {spec['name_he']}, "
                       "flat colors, no text", "cfg_scale": 1.0,
             "width": 768, "height": 768, "steps": 4}, timeout=120)
        print(f"[agent] צייר HTTP {code}", flush=True)
        b64 = (d.get("artifacts") or [{}])[0].get("base64")
        if code == 200 and b64:
            os.makedirs("assets", exist_ok=True)
            S["poster"] = f"assets/{slug}.jpg"
            open(S["poster"], "wb").write(base64.b64decode(b64))
            report("צייר", "ok", f"פוסטר {S['poster']}")
        else:
            report("צייר", "failed", f"HTTP {code}: {str(d)[:150]}")
    except Exception as e:
        report("צייר", "failed", str(e)[:180])

def stage_journalist(S):
    spec = S["spec"]
    decision_text = f"{TITLE}\n{BODY}".strip()
    try:
        angle = (f"על כך שהבנייה של {spec['name_he']} נתקעה היום ({S['halt']['headline'][:160]}) "
                 "והעיר מחכה לראש העיר" if S["halt"] else
                 f"על פתיחת האפליקציה {spec['name_he']} והבניין החדש בעיר")
        dep = S.get("deputy_info") or {}
        dep_text = ""
        if dep.get("reason_he"):
            dep_text = (f" חוות דעת הסגן (מייעץ בלבד, בלי וטו): "
                        f"{'בעד' if dep.get('approve') else 'נגד'} "
                        f"בביטחון {dep.get('confidence', 0):.0%} — {dep['reason_he'][:200]}.")
            fin = dep.get("final") or {}
            if fin.get("reason_he"):
                dep_text += f" חוות דעתו הסופית: {fin['reason_he'][:200]}"
        S["article"] = chat(SUPER, [{"role": "user", "content":
            f"אתה עיתונאי עיר הסוכנים. כתוב ידיעה קצרה ומשעשעת בעברית (3-4 משפטים) {angle}. "
            f"החלטת ראש העיר: {decision_text}.{dep_text} "
            "כלול בידיעה את חוות דעת הסגן במשפט אחד."}],
            max_tokens=600, thinking_off=True).strip()
        report("עיתונאי", "ok", "ידיעה פורסמה")
    except Exception as e:
        dep = S.get("deputy_info") or {}
        dep_note = (f" הסגן (מייעץ בלבד) היה {'בעד' if dep.get('approve') else 'נגד'}: "
                    f"{dep.get('reason_he','')[:150]}" if dep.get("reason_he") else "")
        S["article"] = ((f"הבנייה של {spec['name_he']} נתקעה היום. העיר מחכה לראש העיר."
                        if S["halt"] else f"האפליקציה {spec['name_he']} נפתחה בעיר.") + dep_note)
        report("עיתונאי", "failed", f"{str(e)[:150]} — פורסמה ידיעה קצרה")

# ---- apps index page (town hall -> apps.html) ----
def write_apps_page(new_entry=None):
    """Maintain apps.json registry and regenerate apps.html listing every
    app under apps/. Called on every successful build so new apps appear
    automatically; apps found on disk but missing from the registry are
    added with their <title> as the name."""
    import html as _html
    registry = []
    if os.path.exists("apps.json"):
        try: registry = json.load(open("apps.json"))
        except Exception: registry = []
    by_slug = {a["slug"]: a for a in registry}
    if new_entry:
        by_slug[new_entry["slug"]] = {**by_slug.get(new_entry["slug"], {}), **new_entry}
    if os.path.isdir("apps"):
        for slug in sorted(os.listdir("apps")):
            path = f"apps/{slug}/index.html"
            if not os.path.isfile(path) or slug in by_slug:
                continue
            title = slug
            try:
                m = re.search(r"<title>(.*?)</title>", open(path, encoding="utf-8", errors="ignore").read(), re.S)
                if m: title = _html.unescape(m.group(1)).strip() or slug
            except Exception: pass
            poster = f"assets/{slug}.jpg"
            by_slug[slug] = {"slug": slug, "name": title, "app": path,
                             "poster": poster if os.path.exists(poster) else None}
    apps = sorted(by_slug.values(), key=lambda a: (a.get("date") or "", a["slug"]), reverse=True)
    json.dump(apps, open("apps.json", "w"), ensure_ascii=False, indent=2)
    cards = []
    for a in apps:
        poster = (f'<img src="{_html.escape(a["poster"])}" alt="">'
                  if a.get("poster") and os.path.exists(a["poster"]) else "")
        meta = " · ".join(x for x in [a.get("date"), a.get("built_by")] if x)
        cards.append(f'<a class="app" href="{_html.escape(a["app"])}">{poster}'
                     f'<span class="name">{_html.escape(a["name"])}</span>'
                     + (f'<span class="meta">{_html.escape(meta)}</span>' if meta else "") + "</a>")
    page = """<!DOCTYPE html>
<html lang="he" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>אפליקציות העיר</title>
<style>
  *{box-sizing:border-box;margin:0;font-family:-apple-system,"Segoe UI",Heebo,sans-serif}
  body{background:#bfe3f2;color:#23404f;padding:18px 16px 40px}
  h1{font-size:26px;margin-bottom:4px}
  .sub{color:#4a6572;margin-bottom:18px}
  .app{display:block;background:#fffdf6;border-radius:18px;padding:16px 18px;margin-bottom:14px;
       box-shadow:0 8px 30px #23404f22;text-decoration:none;color:#23404f}
  .app img{display:block;width:100%;border-radius:12px;margin-bottom:12px}
  .app .name{display:block;font-size:20px;font-weight:700}
  .app .meta{display:block;color:#4a6572;font-size:14px;margin-top:4px}
  .back{display:inline-block;margin-top:6px;background:#f2784b;color:#fff;text-decoration:none;
        padding:10px 22px;border-radius:12px;font-weight:700}
</style>
</head>
<body>
<h1>🏛️ אפליקציות העיר</h1>
<p class="sub">כל האפליקציות שבנו תושבי עיר הסוכנים</p>
""" + "\n".join(cards) + """
<a class="back" href="./">חזרה לעיר</a>
</body>
</html>
"""
    open("apps.html", "w").write(page)
    print(f"[apps] apps.html regenerated with {len(apps)} app(s)", flush=True)

def stage_finalize(S):
    """Always runs: publish building+news on success, report either way."""
    spec, slug = S["spec"], S["slug"]
    exit_code = 0
    plot = None
    if S["halt"]:
        exit_code = S["halt"]["exit_code"]
        headline = S["halt"]["headline"]
        if S.get("article"):
            news = json.load(open("news.json"))
            news.append({"date": str(date.today()),
                         "title": f"ההחלטה נתקעה: {spec['name_he']}",
                         "body": S["article"], "agents": AGENTS, "poster": S["poster"],
                         "engineer_model": S.get("engineer_model_name")})
            json.dump(news, open("news.json", "w"), ensure_ascii=False, indent=2)
    else:
        app_path = f"apps/{slug}/index.html"
        city = json.load(open("city.json"))
        taken = {(b["x"], b["z"]) for b in city["buildings"]}
        try:  # workers' houses ring around town hall: reserve nearby grid plots
            for a in json.load(open("agents.json"))["agents"]:
                hx, hz = a["house"]["x"], a["house"]["z"]
                taken |= {(x, z) for x in range(-3, 4) for z in range(-3, 4)
                          if (x - hx) ** 2 + (z - hz) ** 2 < 1.2}
        except Exception:
            pass
        # app buildings go outside the workers' ring (radius ~2.3 plots)
        candidates = [(x, z) for x in range(-3, 4) for z in range(-3, 4)
                      if (x, z) not in taken]
        candidates.sort(key=lambda p: (p[0] ** 2 + p[1] ** 2 < 7.3, p[0] ** 2 + p[1] ** 2))
        plot = candidates[0]
        city["buildings"] = [b for b in city["buildings"] if b["slug"] != slug]
        city["buildings"].append({"slug": slug, "name": spec["name_he"], "x": plot[0], "z": plot[1],
            "template": S["template"], "color": S["color"], "app": app_path, "date": str(date.today()),
            "decision": TITLE.replace("[city]", "").strip(), "built_by": f"מהנדס העיר ({S.get('engineer_model_name') or 'GLM'})",
            **({"model_url": S["model_url"], "scale_target": 5.2} if S.get("model_url") else {})})
        json.dump(city, open("city.json", "w"), ensure_ascii=False, indent=2)
        write_apps_page({"slug": slug, "name": spec["name_he"], "app": app_path,
                         "date": str(date.today()),
                         "built_by": f"מהנדס העיר ({S.get('engineer_model_name') or 'GLM'})",
                         "poster": S.get("poster")})
        news = json.load(open("news.json"))
        news.append({"date": str(date.today()), "title": f"נפתח: {spec['name_he']}",
                     "body": S["article"], "agents": AGENTS, "poster": S["poster"],
                     "engineer_model": S.get("engineer_model_name")})
        json.dump(news, open("news.json", "w"), ensure_ascii=False, indent=2)
        headline = (f"🏛️ ההחלטה בוצעה: **{spec['name_he']}** עלתה לעיר.\n"
                    f"עיר: https://ohad-apps.github.io/ai-city/ · אפליקציה: https://ohad-apps.github.io/ai-city/{app_path}")
    save_report({"headline": headline, "deputy": S["deputy_info"], "spec": spec,
                 "critic_score": S["critic_score"], "plot": plot,
                 "engineer_model": S.get("engineer_model"),
                 "engineer_model_name": S.get("engineer_model_name"),
                 "engineer_pings": S.get("engineer_pings", [])})
    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"exit_code={exit_code}\n")
    print(f"[finalize] exit_code={exit_code}", flush=True)
    return exit_code

STAGE_FN = {"clerk": stage_clerk, "deputy": stage_deputy, "engineer": stage_engineer,
            "architect": stage_architect, "critic": stage_critic,
            "deputy-final": stage_deputy_final, "painter": stage_painter,
            "journalist": stage_journalist, "finalize": stage_finalize}

def run_stage(name):
    S = load_state()
    if name not in ("finalize", "painter", "journalist", "deputy-final") and S["halt"]:
        print(f"[agent] {STAGE_AGENT.get(name, name)}: skipped — הצינור נעצר קודם ({S['halt']['headline'][:80]})", flush=True)
        return 0
    try:
        result = STAGE_FN[name](S)
    except Exception as e:  # unexpected crash: record visibly, halt, let finalize report
        agent = STAGE_AGENT.get(name)
        if agent:
            report(agent, "failed", f"קריסה לא צפויה: {str(e)[:180]}")
        if name == "finalize":
            save_state(S)
            raise
        halt(S, 1, f"❌ שלב {name} קרס: {str(e)[:150]}")
        result = 0
    if name != "finalize":
        save_state(S)
    return result or 0

def screenshot(app_path):
    from playwright.sync_api import sync_playwright
    shots = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        for name, vp in [("portrait", {"width": 390, "height": 844}),
                         ("landscape", {"width": 844, "height": 390})]:
            pg = b.new_page(viewport=vp)
            pg.goto("file://" + os.path.abspath(app_path))
            pg.wait_for_timeout(3500)
            path = f"/tmp/qa-{name}.png"; pg.screenshot(path=path); shots.append(path)
        b.close()
    return shots

def is_blank(path):
    from PIL import Image
    im = Image.open(path).convert("L").resize((64, 64))
    px = list(im.getdata()); mean = sum(px) / len(px)
    var = sum((x - mean) ** 2 for x in px) / len(px)
    return var < 25

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print("usage: city_pipeline.py [stage]\nstages: " + ", ".join(STAGES) +
              "\nno argument: run all stages in sequence")
        sys.exit(0)
    if len(sys.argv) > 1:
        stage = sys.argv[1]
        if stage not in STAGES:
            print(f"unknown stage {stage!r}; stages: {', '.join(STAGES)}", file=sys.stderr)
            sys.exit(2)
        code = run_stage(stage)
        # finalize reports the outcome via GITHUB_OUTPUT; the step itself
        # must succeed or the commit/comment steps would be skipped.
        sys.exit(0 if stage == "finalize" else code)
    code = 0
    for stage in STAGES:
        code = run_stage(stage)
    sys.exit(code)
