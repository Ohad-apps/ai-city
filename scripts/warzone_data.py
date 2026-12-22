#!/usr/bin/env python3
"""Warzone data pipeline: fetch military aircraft from adsb.fi + adsb.lol
(/v2/mil, keyless, no CORS so the browser cannot fetch them directly),
merge by ICAO hex, write apps/warzone-live-map/data.json.
No-ops gracefully until the app exists."""
import json, os, sys, urllib.request
from datetime import datetime, timezone

APP_DIR = "apps/warzone-live-map"
SOURCES = [("adsb.fi", "https://opendata.adsb.fi/api/v2/mil"),
           ("adsb.lol", "https://api.adsb.lol/v2/mil")]

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ai-city-warzone/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r).get("ac") or []

def main():
    if not os.path.isfile(os.path.join(APP_DIR, "index.html")):
        print("warzone app not built yet — no-op")
        return 0
    merged, counts = {}, {}
    for name, url in SOURCES:
        try:
            ac = fetch(url)
        except Exception as e:
            print(f"{name}: fetch failed {e}")
            counts[name] = 0
            continue
        counts[name] = len(ac)
        for a in ac:
            hex_id = (a.get("hex") or "").lower()
            if not hex_id or a.get("lat") is None or a.get("lon") is None:
                continue
            if hex_id in merged:
                continue  # first source wins; dedupe by ICAO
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
            }
    if not merged:
        print("no aircraft from any source — keeping previous data.json")
        return 0
    out = {"updated_at": datetime.now(timezone.utc).isoformat(),
           "sources": counts, "count": len(merged),
           "aircraft": sorted(merged.values(), key=lambda x: x["hex"])}
    with open(os.path.join(APP_DIR, "data.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"sources={counts} merged={len(merged)} -> {APP_DIR}/data.json")
    return 0

if __name__ == "__main__":
    sys.exit(main())
