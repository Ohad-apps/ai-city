#!/usr/bin/env python3
"""Warzone data pipeline: fetch military aircraft server-side (Actions),
merge by ICAO hex, write apps/warzone-live-map/data.json.

Sources: adsb.fi + adsb.lol (/v2/mil, keyless, no CORS so browser cannot
fetch them), plus OpenSky Network states/all. OpenSky has no military-only
endpoint, so its states are used only to enrich aircraft already identified
as military by adsb.fi/adsb.lol (position/velocity/country), never to invent
military classification. Per-source status is written to data.json so
failures are visible, not silent.

position_source per aircraft: 'adsb' (transponder broadcasting),
'mlat' (transponder off, privately captured by multilateration),
'unknown' when the feed does not say. Never invented.
"""
import json, os, sys, urllib.request
from datetime import datetime, timezone

APP_DIR = "apps/warzone-live-map"
SOURCES = [("adsb.fi", "https://opendata.adsb.fi/api/v2/mil"),
           ("adsb.lol", "https://api.adsb.lol/v2/mil")]
OPENSKY_URL = "https://opensky-network.org/api/states/all"

def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ai-city-warzone/1.0"})
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.load(r)

def position_source(a):
    t = (a.get("type") or "").lower()
    if t == "mlat":
        return "mlat"
    if t.startswith("adsb"):
        return "adsb"
    return "unknown"

def main():
    if not os.path.isfile(os.path.join(APP_DIR, "index.html")):
        print("warzone app not built yet — no-op")
        return 0
    merged, counts, status = {}, {}, {}
    for name, url in SOURCES:
        try:
            ac = fetch_json(url).get("ac") or []
            status[name] = "ok"
        except Exception as e:
            print(f"{name}: fetch failed {e}")
            counts[name] = 0
            status[name] = f"failed: {e}"
            continue
        counts[name] = len(ac)
        for a in ac:
            hex_id = (a.get("hex") or "").strip().lower().lstrip("~")
            if not hex_id or a.get("lat") is None or a.get("lon") is None:
                continue
            ps = position_source(a)
            if hex_id in merged:
                # Prefer a known position_source over unknown.
                if merged[hex_id]["position_source"] == "unknown" and ps != "unknown":
                    merged[hex_id]["position_source"] = ps
                continue
            merged[hex_id] = {
                "hex": hex_id,
                "flight": (a.get("flight") or "").strip() or None,
                "type": a.get("t"),
                "registration": a.get("r"),
                "country": None,
                "lat": a["lat"], "lon": a["lon"],
                "altitude": a.get("alt_baro") if isinstance(a.get("alt_baro"), (int, float)) else None,
                "speed": a.get("gs"),
                "heading": a.get("track"),
                "source": name,
                "position_source": ps,
            }
    # OpenSky: enrich known-military aircraft only.
    counts["opensky"] = 0
    try:
        states = fetch_json(OPENSKY_URL).get("states") or []
        matched = 0
        for s in states:
            hex_id = (s[0] or "").lower()
            if hex_id not in merged:
                continue
            matched += 1
            rec = merged[hex_id]
            rec["country"] = rec["country"] or s[2]
            if rec["position_source"] == "unknown" and len(s) > 16:
                rec["position_source"] = {0: "adsb", 2: "mlat"}.get(s[16], "unknown")
            rec["opensky"] = True
        counts["opensky"] = matched
        status["opensky"] = f"ok ({matched} known-military matched of {len(states)} states)"
    except Exception as e:
        print(f"opensky: fetch failed {e}")
        status["opensky"] = f"failed: {e}"
    if not merged:
        print("no aircraft from any source — keeping previous data.json")
        return 0
    out = {"updated_at": datetime.now(timezone.utc).isoformat(),
           "sources": counts, "sources_status": status,
           "count": len(merged),
           "aircraft": sorted(merged.values(), key=lambda x: x["hex"])}
    with open(os.path.join(APP_DIR, "data.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"sources={counts} status={status} merged={len(merged)} -> {APP_DIR}/data.json")
    return 0

if __name__ == "__main__":
    sys.exit(main())
