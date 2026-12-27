# Krikbuzz Live — Real-Time AI Cricket Match Centre

A mobile-first, always-live cricket match centre built with **FastAPI**, **SQLite (WAL mode)**, **native WebSockets**, optional **Redis pub/sub** multi-instance scaling, and **grounded AI** (Gemini / Groq free-tier APIs with deterministic zero-hallucination fallback).

## Verified Benchmark & Test Results
- **Unit & Contract Tests:** `11/11 passed` in `1.73s` (`python -m unittest discover -s tests -v`)
- **50-Client WebSocket Fan-out Test:** `250/250` deliveries received, `0` missing, **p50 = 6.5 ms | p95 = 10.9 ms | max = 11.2 ms** (SLA: `< 1,000 ms`)

## Quick Start (Windows PowerShell)

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Copy environment template
Copy-Item .env.example .env

# 4. Run server (always-live demo match starts automatically)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Open `http://localhost:8000` in your browser (works in mobile viewport and desktop).

### Linux / macOS
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

### Run Tests & 50-Client Load Test
```powershell
python -m unittest discover -s tests -v
python tests/load_test.py --base http://127.0.0.1:8000 --clients 50 --balls 5
```

### Scale Across 2 Instances with Redis Pub/Sub (G1)
```powershell
docker compose up --build
```
Starts `redis`, `api-1` (`:8001`, simulator enabled), and `api-2` (`:8002`, subscriber replica sharing the event bus via Redis pub/sub).

## Environment Variables (`.env.example`)
| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_PATH` | SQLite database file path | `data/krikbuzz.db` |
| `JWT_SECRET` | HS256 signing secret (generate strong random value in prod) | dev default |
| `SIM_ENABLED` | Run background always-live `demo` ball simulator | `true` |
| `SIM_INTERVAL_SECONDS` | Ball delivery interval (must be `<= 3s`) | `2.6` |
| `REDIS_URL` | Optional Redis URL for multi-instance WS hub (`G1`) | empty (in-memory) |
| `GEMINI_API_KEY` | Optional free-tier Gemini API key | empty (grounded fallback) |
| `GROQ_API_KEY` | Optional free-tier Groq API key | empty (grounded fallback) |
| `CHAT_RATE_LIMIT_COUNT` | Max chat messages per window | `5` |
| `CHAT_RATE_LIMIT_WINDOW` | Sliding window duration in seconds | `10.0` |

## Seeded Test Logins
| Role | Email | Password | Permissions |
|---|---|---|---|
| **Admin** | `admin@krikbuzz.live` | `Admin@12345` | All fan features + `POST /api/matches/:id/simulate` (emit/pause/resume/reset) |
| **Fan** | `fan@krikbuzz.live` | `Fan@12345` | Live feed, predictions, leaderboard, chat, Ask the Match |

*(New signups via `POST /api/auth/signup` always receive role `fan` enforced server-side.)*

## API & WebSocket Contract
- `GET /api/health` → `{ "status": "ok" }`
- `POST /api/auth/signup` `{email, password, name}` → `{ "token", "user" }`
- `POST /api/auth/login` `{email, password}` → `{ "token", "user" }`
- `GET /api/matches` → list of matches (includes `demo`)
- `GET /api/matches/:id` → full scoreboard snapshot (overs, CRR, target, RRR, crease, recent balls, summaries)
- `GET /api/matches/:id/balls?since=<seq>` → `{ "balls": [...] }` strictly ordered after `seq`
- `WS /ws?matchId=<id>&since=<seq>` → replays missed balls in ascending `seq` order, then `replay_complete`, then live `"type": "ball"` events
- `POST /api/matches/:id/predictions` `{innings, over, bucket}` (`0-5`, `6-10`, `11+`) — locked when over starts, 1 per user per over
- `GET /api/matches/:id/leaderboard` → live ranked points table (`10` exact / `3` adjacent)
- `POST /api/matches/:id/chat` `{text}` — realtime WS broadcast, `429` rate limit (`5 / 10s`), `422` AI moderation
- `POST /api/matches/:id/ask` `{question}` → `{ "answer", "source" }` strictly grounded in DB stats
- `POST /api/matches/:id/simulate` — **admin only** (`401` unauth, `403` fan)

## Feature Status
| ID | Requirement | Status |
|---|---|---|
| M1 | Auth & server-enforced roles (`fan`, `admin`) using scrypt + HS256 JWT | ✅ Complete |
| M2 | Sequenced deliveries (`UNIQUE(match_id, seq)`), legal-ball overs & run rate | ✅ Complete |
| M3 | WebSocket fan-out (`<1s`, verified 11.2 ms max @ 50 clients) + `since=<seq>` replay | ✅ Complete |
| M4 | Next-over predictions, over-start lock, duplicate guard, 10/3 scoring, live leaderboard | ✅ Complete |
| M5 | Realtime fan chat, 5/10s sliding-window rate limit (`429`), AI moderation (`422`) | ✅ Complete |
| M6a | Non-blocking async 1-line AI commentary generated from ball data only | ✅ Complete |
| M6b | Grounded "Ask the Match" Q&A with refusal guardrails for unanswerable questions | ✅ Complete |
| M7 | Mobile-first responsive UI, loading/empty/error states, keyboard + ARIA live region | ✅ Complete |
| G1 | Redis pub/sub hub for scaling WebSockets across 2 instances (`docker-compose.yml`) | ✅ Complete |
| G2 | AI innings summary with 3 highlights on innings completion | ✅ Complete |
| Bonus | Offline PWA scorecard (`manifest.json` + `sw.js`) | ✅ Complete |
| Bonus | Browser Push Notifications toggle for wickets | ✅ Complete |
| Bonus | Voice "Ask the Match" (`SpeechRecognition` API) | ✅ Complete |

## Free-Tier Deployment (Render)
1. Push this repository to a **public GitHub repo** (e.g., `Lakshmankumarr/krikbuzz-live`).
2. On [Render](https://render.com), click **New → Blueprint** and select your repo (`render.yaml` is pre-configured for the free tier).
3. Optionally add `GEMINI_API_KEY` or `GROQ_API_KEY` in the Render dashboard environment variables.
4. Keep the live URL awake until 31 Jan (note: Render free tier spins down after inactivity; a free uptime ping to `/api/health` every 10 minutes keeps it warm).

## AI Usage Log
- **Assistance Used:** Used AI coding assistant to scaffold modular FastAPI backend, SQLite schema, responsive HTML/CSS/JS PWA frontend, test suites, and documentation.
- **Runtime AI Integration:** Optional Gemini (`gemini-2.0-flash`) / Groq (`llama-3.1-8b-instant`) for ball commentary, chat moderation, Ask the Match Q&A, and innings summaries, paired with a strict deterministic grounded fallback so the app remains accurate and available with zero API cost.
- **Verification:** All logic reviewed and verified locally via `unittest` contract/unit suite (`11/11`) and 50-client concurrent WebSocket load benchmark (`0` dropped balls, `11.2 ms` max latency).
