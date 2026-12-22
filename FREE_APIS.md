# FREE_APIS.md — keyless API catalog (verified Dec 2026)

Compact reference the city engineer reads before building. Prefer these; never invent endpoints.

## Top rules (browser / GitHub Pages safety)
- Apps run publicly on GitHub Pages: **keyless APIs only** in client code. NEVER embed private keys or `NVIDIA_API_KEY`.
- Validate expected JSON fields; do NOT trust HTTP 200 alone (deprecated APIs return 200 with error bodies).
- Handle rate-limit signals: `429`, `503` (MusicBrainz), `x-ratelimit-remaining`, `retry-after`.
- Browsers cannot set custom `User-Agent` via `fetch()`. APIs requesting one (MET Norway, Nominatim, Open Library, MusicBrainz): cautious cached use, or Python/CI only.
- Always: timeout, loading/error states, sample/offline fallback data.

## Deprecated / broken in 2026 — DO NOT USE
| API | Status | Use instead |
|---|---|---|
| `restcountries.com/v3.1` | Deprecated 2026; HTTP 200 with `"success": false`, points to keyed v5 | Static data / Wikidata client-side; keyed v5 server-side |
| NASA legacy APOD | Migrated 2026-09-10 to WordPress; legacy shut down 2026-12-01 | `https://science.nasa.gov/wp-json/wp/v2/apod-basic` |
| NASA Earth & Mars Rover | Archived | Earthdata GIBS (Earth imagery) |
| Met `/public/collection/v1/search` | Shut down 2026-10-01 (HTTP 410) | `/public/collection/v1.1/search` (`offset`, `limit <= 500`) |
| ReliefWeb | v1 HTTP 410; v2 HTTP 403 without approved `appname` | Not keyless anymore; skip |

## Weather, Earth & space
| API | Endpoint | Limits / caveats |
|---|---|---|
| Open-Meteo | `https://api.open-meteo.com/v1/forecast?latitude=51.5&longitude=-0.12&current=temperature_2m,wind_speed_10m` | Forecast/history/air/marine/elevation/flood/geocoding. Non-commercial 10k/day, 5k/hr, 600/min, 300k/mo. CC BY 4.0 credit |
| USGS Earthquakes | `https://earthquake.usgs.gov/fdsnws/event/1/` | MUST pass `format=geojson`; max 20,000 events/query (else 400); `orderby=time` + `limit<=1000` = no date cap, else 731 days |
| NWS (US only) | `https://api.weather.gov` | Forecasts, radar, alerts |
| MET Norway | Locationforecast (api.met.no) | Open data; requires identifying User-Agent → CI/Python preferred |
| NASA Open APIs | `https://api.nasa.gov/` ; APOD `https://science.nasa.gov/wp-json/wp/v2/apod-basic` | `DEMO_KEY` 30/hr, 50/day per IP; free key 1,000/hr; DONKI max 30-day range |
| Open Notify | `http://api.open-notify.org/iss-now.json` | ISS location, simple REST |

## Maps, geo & Israeli open data
| API | Endpoint | Limits / caveats |
|---|---|---|
| data.gov.il (CKAN) | `https://data.gov.il/api/3/action/datastore_search?resource_id=...` | Docs: `https://data.gov.il/he/docs` |
| OVER | `GET https://www.over.org.il/api/v1/datasets` | Israeli gov dataset versions; exposes `ckan_id`, `ckan_name` |
| Nominatim (OSM) | `https://nominatim.openstreetmap.org` `/search` `/reverse` `/lookup` | Max 1 req/sec, identifying User-Agent/Referer, OSM attribution, cache. NO autocomplete/heavy polling (periodic max 4/min) |
| Overpass (OSM) | `https://overpass-api.de/api/interpreter` | Overpass QL; light non-commercial use (~10k queries/day fair use) |

## Public cameras / webcams (verified live 2026-12-21)
Official traffic-camera catalogs, keyless, browser-callable. Images are
still frames refreshed in place: cache-bust with `?t=Date.now()` and refresh
no faster than every 10-30s. Some cameras are offline/stale - filter and
handle image onerror. Attribute the agency in the UI.

| API | Endpoint | Limits / caveats |
|---|---|---|
| TfL JamCams (London, ~889 cams) | `GET https://api.tfl.gov.uk/Place/Type/JamCam` | CORS `*`, anonymous rate-limited (~50/min; free app key raises it). Each item: `commonName`, `lat`, `lon`, `additionalProperties[]` with keys `available`, `imageUrl` (jpg on `jamcams.tfl.gov.uk`), `videoUrl` (short mp4 clip), `view`. Attribution: "Powered by TfL Open Data" |
| Caltrans CCTV (California, ~3,400 cams) | `GET https://cwwp2.dot.ca.gov/data/d{N}/cctv/cctvStatusD{NN}.json` for districts 1-12 (e.g. `d7`/`D07` = Los Angeles) | CORS `*`. Big files (~2MB/district): fetch ONE district, cache it. `data[].cctv`: `location{locationName,nearbyPlace,latitude,longitude,route,direction}`, `inService`, `imageData.static.currentImageURL` (jpg, ~2min refresh), `imageData.streamingVideoURL` (HLS m3u8 on many cams, needs hls.js) |
| DriveBC (British Columbia, ~1,073 cams) | `GET https://www.drivebc.ca/api/webcams/` | List items: `id`, `name`, `caption`, `links.imageDisplay` (relative `/images/<id>.jpg?t=...`, prefix `https://www.drivebc.ca`), `marked_stale`/`marked_delayed` flags to filter. Credit DriveBC.ca |

Windy Webcams (worldwide scenic cams) needs a free API key -> server-side
only, never in frontend code. There is no keyless worldwide scenic-webcam
API; the three catalogs above are the reliable keyless option.

Israel: no official live-camera API (checked 2026-12-21). Netivei Israel
traffic cameras are internal-only; data.gov.il has camera *locations* only
(Beer Sheva security cameras `cameras-br7`, enforcement cameras), no feeds.
Israeli scenic cams (Tel Aviv beaches, Jerusalem/Kotel, Haifa, Eilat) exist
via Windy (key required), beachcam.co.il, and YouTube live streams -
embed-only, no keyless JSON catalog.

## Finance, FX & crypto
| API | Endpoint | Limits / caveats |
|---|---|---|
| Frankfurter v2 | `https://frankfurter.dev/` `/v2/rates?quotes=usd,gbp` `/v2/rate/eur/usd` `/v2/rates.csv` | 219 currencies + 39 assets, 133 central banks, daily history since 1948, JSON/CSV, open-source, no SLA |
| CoinGecko Public | `https://api.coingecko.com/api/v3/` | 5–15 req/min depending on load; free signup raises limits |
| ExchangeRate-API | open.er-api.com | Free tier, daily updates; check current terms |
| Open Exchange Rates / ExchangeRates | — | Free tiers ~1,000 req/mo; key required → server-side only |

## Culture, knowledge & media
| API | Endpoint | Limits / caveats |
|---|---|---|
| The Met Open Access | `https://collectionapi.metmuseum.org/public/collection/v1.1/search` | 470k+ CC0 works; `offset`, `limit<=500`; check `isPublicDomain` |
| Art Institute of Chicago | `https://api.artic.edu/api/v1/artworks` | CC0 majority; `is_public_domain=true`; 60 req/min; AIC-User-Agent appreciated |
| Cleveland Museum | `https://www.clevelandart.org/open-access-api` | CC0, IIIF |
| Europeana | `https://api.europeana.eu/` | Key required; CC0 metadata; `reusability=open` |
| Wikipedia REST | `https://en.wikipedia.org/api/rest_v1/page/summary/{title}` | Summaries; identify via Api-User-Agent where possible |
| Open Library | `https://openlibrary.org/developers/api` | ~1 req/sec default, 3x with identifier+email; User-Agent requested |
| MusicBrainz WS/2 | `https://musicbrainz.org/ws/2/` | 1 req/sec; `fmt=json` required; overload = HTTP 503 (not 429); MBIDs, CC0 core data |

## Dev, games, trivia, anime & food
| API | Endpoint | Limits / caveats |
|---|---|---|
| GitHub REST | `https://api.github.com` | Unauthenticated 60/hr per IP; token 5,000/hr; watch `x-ratelimit-remaining` |
| Hacker News | `https://hacker-news.firebaseio.com/v0/` | Official Firebase API; no documented rate limit |
| JSONPlaceholder | `https://jsonplaceholder.typicode.com/` | Fake REST for prototypes/tests |
| Open Trivia DB | `https://opentdb.com/api.php?amount=10` | 1 req / 5 sec per IP, max 50 questions/call, CC BY-SA 4.0 |
| PokéAPI | `https://pokeapi.co` | Keyless Pokémon data; cache locally |
| Jikan | `https://api.jikan.moe/v4/anime?q=naruto` | Anime/manga JSON |
| TheMealDB | `https://www.themealdb.com/api/json/v1/1` | Recipes, categories, ingredients |
| Dog CEO | `https://dog.ceo/api/breeds/image/random` | Random dog images, keyless |

## Free LLM APIs (Dec 2026) — SERVER-SIDE ONLY
All require an API key: NEVER in public frontend code; GitHub Secrets / backend only.
| Provider | Free-tier highlights | Caveats |
|---|---|---|
| Google AI Studio (Gemini API) | Gemini Flash/Flash-Lite, Gemma | Per-project limits; resets midnight Pacific; training/credit terms vary by region |
| Groq | GPT-OSS 120B/20B, Qwen, Whisper | e.g. GPT-OSS 120B: 10 RPM, 100 RPD, 8k TPM, 200k TPD |
| OpenRouter | `:free` models (Gemma, Nemotron Ultra, GLM) | 20 RPM, 50 RPD (1,000 after $10 credits) |
| Cloudflare Workers AI | GPT-OSS, Gemma, Llama | 10,000 Neurons/day, resets 00:00 UTC |
| GitHub Models | GPT-OSS, DeepSeek, Qwen, Llama | GitHub account required; ~30 RPM, 200k tokens/day per model |
| NVIDIA build.nvidia.com | Nemotron etc. | Prototype use; follow deprecation notices (`x-deprecation` header) |
| Mistral API | — | Free tier returned HTTP 402 (Dec 2026); not a fixed free tier |
| Cerebras / Hugging Face | Trial credits | Not stable free tiers; Cerebras $5/30-day trial |

## Indexes for more
- DevHunt Free APIs: `https://devhunt.org/free-apis` (414 APIs, 166 keyless)
- PublicAPIs.dev: `https://publicapis.dev/free-apis` (291 verified APIs)
