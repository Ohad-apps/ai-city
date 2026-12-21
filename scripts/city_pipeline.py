#!/usr/bin/env python3
"""AI City pipeline: mayor decision -> agents -> app + building.
Every agent outcome is recorded (ok/failed/skipped + reason) in
reports/<issue>.json, printed to the workflow log, and rendered as a
Hebrew status table in /tmp/comment.md. Non-fatal failures are never silent.
Exit: 0 built, 3 escalated to mayor, 1 failed."""
import base64, json, os, re, subprocess, sys, time, urllib.request, urllib.error
from datetime import date

KEY = os.environ["NVIDIA_API_KEY"]
API = "https://integrate.api.nvidia.com/v1"
ISSUE = os.environ.get("ISSUE_NUMBER", "0")
TITLE = os.environ.get("ISSUE_TITLE", "")
BODY = os.environ.get("ISSUE_BODY", "")
GLM = "z-ai/glm-5.3-flash"
SUPER = "nvidia/nemotron-3.5-super-vl-120b-a12b"
DECISION = "nvidia/nemotron-3.5-decision-8b"
AGENTS = []  # {name,status,reason}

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
    code, d = http(f"{API}/chat/completions", p, timeout)
    if code != 200:
        raise RuntimeError(f"HTTP {code}: {str(d)[:300]}")
    return d["choices"][0]["message"]["content"]

def jparse(text):
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}

def deputy(state, questions):
    """Nemotron Decision via /v1/systemone. Returns answers dict or raises."""
    code, d = http(f"{API}/systemone",
        {"model": DECISION, "state": state, "questions": questions}, timeout=60)
    print(f"[agent] סגן HTTP {code}: {str(d)[:400]}", flush=True)
    if code != 200:
        raise RuntimeError(f"HTTP {code}: {str(d)[:300]}")
    return d.get("answers", {})

def save_report(extra):
    os.makedirs("reports", exist_ok=True)
    rep = {"issue": ISSUE, "date": str(date.today()), "agents": AGENTS, **extra}
    try:  # reflect last activity on the workers' houses (agents.json)
        adata = json.load(open("agents.json"))
        by_name = {}
        for a in AGENTS: by_name[a["name"]] = a  # last report per agent wins
        for ag in adata["agents"]:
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

def main():
    decision_text = f"{TITLE}\n{BODY}".strip()
    # 1) Clerk: decision -> spec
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
    slug = re.sub(r"[^a-z0-9-]", "", spec["slug"].lower())[:40]

    # 2) Deputy: allocation + approval probability
    deputy_info = {}
    try:
        ans = deputy(f"Mayor decision: {decision_text}\nSpec: {spec['spec']}", {
            "approve": {"type": "noul", "instructions":
                "Should the city build this app? It must be a safe, feasible static web app."},
            "complexity": {"type": "choice", "instructions": "How complex is this build?",
                "criteria": {"simple": "single screen, simple logic",
                             "medium": "several features or game logic",
                             "complex": "3D, physics, or heavy state"}}})
        deputy_info = ans
        prob = ans.get("approve", {}).get("noul")
        report("סגן", "ok", f"אישור {prob}, מורכבות {ans.get('complexity',{}).get('choice')}")
        if prob is not None and prob < 0.6:
            save_report({"headline": f"⏸️ הסגן לא בטוח (הסתברות אישור {prob:.0%}) — מחכה להכרעת ראש העיר. לא נבנה כלום.",
                         "deputy": deputy_info, "spec": spec})
            return 3
    except Exception as e:
        report("סגן", "failed", f"{str(e)[:180]} — ממשיכים בחלוקה רגילה")

    # 3) GLM probe (no fallback builder: failure stops the build)
    try:
        chat(GLM, [{"role": "user", "content": "OK"}], max_tokens=256, effort="low", timeout=120)
        report("מהנדס", "ok", "GLM עונה, מתחיל לבנות")
    except Exception as e:
        report("מהנדס", "failed", f"GLM לא עונה: {str(e)[:180]} — הבנייה נעצרת, אין גיבוי")
        save_report({"headline": "❌ המהנדס (GLM) לא עונה. הבנייה נעצרה.", "deputy": deputy_info, "spec": spec})
        return 1

    # 4) Engineer builds the app with OpenCode/GLM
    prompt = f"""You are the city engineer of AI City. Build ONE static web app.
App name (Hebrew): {spec['name_he']}
Spec: {spec['spec']}
Rules:
- Create exactly apps/{slug}/index.html (single file, inline CSS/JS, CDN libraries allowed).
- Hebrew RTL UI, iPhone portrait first, works in landscape too, touch-first.
- Very low-poly pastel aesthetic if 3D; clean minimal design, no generic dark AI-slop.
- First visible button must be harmless. No external API keys. No build step.
- For live data, read FREE_APIS.md in repo root and use a keyless API from it (e.g. Open-Meteo for weather). Never invent data presented as real.
- If 3D models are needed, use the polyfork MCP tools (free models only, load from CDN URL,
  credit line "3D models: Polyfork (polyfork.dev)"); graceful fallback if CDN fails.
- ANTI-LOOP: write code first, verify once, finish. Max 2 self-QA runs. Never write probe scripts.
- Do not touch index.html, city.json, news.json, scripts/, .github/, opencode.json, CONSTITUTION.md."""
    t0 = time.time()
    r = subprocess.run(["opencode", "run", "--auto", prompt],
                       capture_output=True, text=True, timeout=2400)
    print(r.stdout[-4000:]); print(r.stderr[-2000:], file=sys.stderr)
    app_path = f"apps/{slug}/index.html"
    if r.returncode != 0 or not os.path.exists(app_path):
        report("מהנדס", "failed", f"OpenCode exit {r.returncode}, app exists={os.path.exists(app_path)}")
        save_report({"headline": "❌ הבנייה נכשלה.", "deputy": deputy_info, "spec": spec})
        return 1
    AGENTS[-1] = {"name": "מהנדס", "status": "ok",
                  "reason": f"בנה את {spec['name_he']} ב־{int(time.time()-t0)} שניות"}

    # 5) Architect: building template + color (Polyfork model_url optional from app)
    template = spec.get("building", "generic")
    if template not in ("house","tower","shop","station","lighthouse","library","airport","generic"):
        template = "generic"
    try:
        out = chat(GLM, [{"role": "user", "content":
            f"אתה אדריכל עיר low-poly פסטלית. האפליקציה: {spec['name_he']} — {spec['spec']}\n"
            "בחר בניין מהקטלוג: house/tower/shop/station/lighthouse/library/airport/generic "
            "וצבע פסטלי אחד. החזר JSON בלבד: {\"template\":\"...\",\"color\":\"#rrggbb\",\"opinion\":\"חוות דעת קצרה בעברית\"}"}],
            max_tokens=1000, effort="low")
        arch = jparse(out)
        template = arch.get("template", template); color = arch.get("color", "#f2d8a7")
        report("אדריכל", "ok", f"{template} {color} — {arch.get('opinion','')[:120]}")
    except Exception as e:
        color = "#f2d8a7"
        report("אדריכל", "failed", f"{str(e)[:150]} — נבחר {template} כברירת מחדל")

    # 6) QA: screenshots + blank check + GLM visual critic
    critic_score = None
    try:
        shots = screenshot(app_path)
        blank = [s for s in shots if is_blank(s)]
        if blank:
            raise RuntimeError(f"מסך ריק בצילום {blank}")
        img = base64.b64encode(open(shots[0], "rb").read()).decode()
        out = chat(GLM, [{"role": "user", "content": [
            {"type": "text", "text": f"אתה מבקר העיר. האפליקציה אמורה להיות: {spec['name_he']} — {spec['spec']}\n"
             "הסתכל בצילום והחזר JSON בלבד: {\"score\":1-10,\"verdict\":\"משפט בעברית\"}"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}}]}],
            max_tokens=1000, effort="low")
        crit = jparse(out); critic_score = crit.get("score")
        report("מבקר", "ok", f"ציון {critic_score}/10 — {crit.get('verdict','')[:120]}")
        if critic_score is not None and critic_score < 4:
            save_report({"headline": f"❌ המבקר פסל את האפליקציה (ציון {critic_score}/10). הבניין לא עלה לעיר.",
                         "deputy": deputy_info, "spec": spec, "critic_score": critic_score})
            return 1
    except Exception as e:
        report("מבקר", "failed", str(e)[:200])
        if "מסך ריק" in str(e):
            save_report({"headline": "❌ QA: האפליקציה ריקה/שבורת. הבניין לא עלה לעיר.",
                         "deputy": deputy_info, "spec": spec})
            return 1

    # 7) Deputy final approval
    try:
        ans = deputy(f"Built app {spec['name_he']}. Critic score: {critic_score}. "
                     f"Agents: {json.dumps(AGENTS, ensure_ascii=False)}", {
            "approve": {"type": "noul", "instructions":
                "Should this building be added to the city?"}})
        prob = ans.get("approve", {}).get("noul")
        deputy_info["final"] = ans
        report("סגן", "ok", f"אישור סופי {prob}")
        if prob is not None and prob < 0.6:
            save_report({"headline": f"⏸️ הסגן לא אישר סופית ({prob:.0%}) — מחכה לראש העיר. האפליקציה בנויה, הבניין לא עלה.",
                         "deputy": deputy_info, "spec": spec, "critic_score": critic_score})
            return 3
    except Exception as e:
        report("סגן", "failed", f"אישור סופי נכשל: {str(e)[:150]} — ממשיכים")

    # 8) Painter (optional, non-fatal)
    poster = None
    try:
        code, d = http("https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.2-klein-4b",
            {"prompt": f"cute very low-poly pastel city poster for an app called {spec['name_he']}, "
                       "flat colors, no text", "mode": "base", "cfg_scale": 3.5,
             "width": 768, "height": 768, "steps": 4}, timeout=120)
        print(f"[agent] צייר HTTP {code}", flush=True)
        b64 = (d.get("artifacts") or [{}])[0].get("base64")
        if code == 200 and b64:
            os.makedirs("assets", exist_ok=True)
            poster = f"assets/{slug}.jpg"
            open(poster, "wb").write(base64.b64decode(b64))
            report("צייר", "ok", f"פוסטר {poster}")
        else:
            report("צייר", "failed", f"HTTP {code}: {str(d)[:150]}")
    except Exception as e:
        report("צייר", "failed", str(e)[:180])

    # 9) Add building to city at a free plot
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
        "template": template, "color": color, "app": app_path, "date": str(date.today()),
        "decision": TITLE.replace("[city]", "").strip(), "built_by": "מהנדס העיר (GLM)"})
    json.dump(city, open("city.json", "w"), ensure_ascii=False, indent=2)

    # 10) Journalist: newspaper entry (includes agent statuses)
    try:
        article = chat(SUPER, [{"role": "user", "content":
            f"אתה עיתונאי עיר הסוכנים. כתוב ידיעה קצרה ומשעשעת בעברית (3-4 משפטים) על פתיחת "
            f"האפליקציה {spec['name_he']} והבניין החדש בעיר. החלטת ראש העיר: {decision_text}"}],
            max_tokens=600, thinking_off=True).strip()
        report("עיתונאי", "ok", "ידיעה פורסמה")
    except Exception as e:
        article = f"האפליקציה {spec['name_he']} נפתחה בעיר."
        report("עיתונאי", "failed", f"{str(e)[:150]} — פורסמה ידיעה קצרה")
    news = json.load(open("news.json"))
    news.append({"date": str(date.today()), "title": f"נפתח: {spec['name_he']}",
                 "body": article, "agents": AGENTS, "poster": poster})
    json.dump(news, open("news.json", "w"), ensure_ascii=False, indent=2)

    save_report({"headline": f"🏛️ ההחלטה בוצעה: **{spec['name_he']}** עלתה לעיר.\n"
                             f"עיר: https://ohad-apps.github.io/ai-city/ · אפליקציה: https://ohad-apps.github.io/ai-city/{app_path}",
                 "deputy": deputy_info, "spec": spec, "critic_score": critic_score, "plot": plot})
    return 0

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
    sys.exit(main())
