# Architecture — Krikbuzz Live

## System Diagram

```mermaid
flowchart LR
    Client["Mobile-First PWA Client\n(Scoreboard, Feed, Predict, Chat, Ask AI,\nService Worker, Voice, Wicket Alerts)"]
    WS["WebSocket Hub (/ws?matchId&since)"]
    API["FastAPI REST API\n(Auth, Matches, Predict, Chat, Ask, Admin Sim)"]
    Sim["Always-Live Ball Simulator\n(Async loop, 2.6s/ball)"]
    DB[("SQLite WAL\n(users, matches, balls,\npredictions, chat, summaries)")]
    Redis[("Redis Pub/Sub\n(Optional G1 multi-instance)")]
    AI["AI Service\n(Gemini / Groq + Grounded Fallback)"]

    Client -- "REST (Bearer JWT)" --> API
    Client <-- "WS (Ball, Commentary, Chat, Leaderboard)" --> WS
    Sim --> DB
    Sim --> WS
    Sim -. "create_task (non-blocking)" .-> AI
    AI -. "WS patch: commentary / summary" .-> WS
    API --> DB
    API --> AI
    API --> WS
    WS <--> Redis
```

## Data Model

1. **`users`**: `id`, `email (UNIQUE)`, `password_hash (scrypt)`, `name`, `role ('fan' | 'admin')`, `created_at`
2. **`matches`**: `id (PK, 'demo')`, team metadata, `overs_limit`, `status`, `current_innings`, `target`, `cycle`, `winner`, `last_seq`
3. **`balls`**: `match_id`, `seq`, `cycle`, `innings`, `over_number`, `ball_in_over`, `is_legal`, `extra_type`, `runs_off_bat`, `extra_runs`, `total_runs`, `is_wicket`, `wicket_type`, `batter`, `non_striker`, `bowler`, `commentary`, `commentary_source`, `score_runs`, `score_wickets`, `score_legal_balls`
   - **`UNIQUE(match_id, seq)`** guarantees strictly monotonic, gap-free ordering per match.
   - Index `idx_balls_match_seq(match_id, seq)` makes `since=<seq>` replay an $O(\log N + k)$ range scan.
4. **`predictions`**: `match_id`, `user_id`, `cycle`, `innings`, `over_number`, `bucket ('0-5' | '6-10' | '11+')`, `status`, `points`, `actual_runs`
   - **`UNIQUE(match_id, user_id, cycle, innings, over_number)`** prevents double predictions atomically at the database level.
5. **`chat_messages`**: `match_id`, `user_id`, `user_name`, `user_role`, `text`, `created_at`
6. **`innings_summaries`**: `match_id`, `cycle`, `innings`, `summary_text`, `highlights_json`, `source`

## Key Design Walkthroughs (Interview Prep)

### 1. How a Reconnecting Fan Gets Every Missed Ball Without Gaps or Duplicates
1. Client stores the highest confirmed delivery `seq` in `localStorage` (`krikbuzz_last_seq`).
2. On disconnect, client reconnects with exponential backoff to `/ws?matchId=demo&since=<lastSeq>`.
3. Server **registers the socket in the live hub FIRST** so no ball emitted during the DB read can be lost.
4. Server queries `SELECT * FROM balls WHERE match_id = ? AND seq > ? ORDER BY seq ASC` and streams every missed delivery in strict order, followed by a `replay_complete` marker.
5. Client stores deliveries in a `Map` keyed by `seq` (`state.ballsBySeq`), so any delivery arriving during the replay/live handoff window is idempotently deduplicated on the client with zero gaps and zero duplicate rows.

### 2. How We Stop the AI from Inventing Stats (Anti-Hallucination Pipeline)
- **Ball Commentary (`M6a`)**: Prompt receives ONLY a compact JSON snapshot of that single delivery (`batter`, `bowler`, `runs_off_bat`, `extra_type`, `is_wicket`, `score_after`). Generated in a background `asyncio.create_task` so LLM latency never stalls live score fan-out.
- **Ask the Match (`M6b`)**:
  1. First, a keyword guardrail intercepts questions outside stored telemetry (weather, future match outcome, salaries, external history, toss, stadium capacity) and immediately refuses with a clear message.
  2. For stat questions, `build_match_facts()` aggregates exact ground-truth figures directly from SQLite (`runs`, `wickets`, `legal_balls`, `top_scorer`, `top_wicket_taker`, `extras`, `boundaries`).
  3. The LLM runs at `temperature=0.2` with strict instructions to cite ONLY values from `MATCH_FACTS_JSON` and refuse if absent.
  4. If no API key is configured (zero-cost deployment) or the LLM times out, a deterministic SQLite-backed answering engine produces the exact stat sentence with zero hallucination risk.

### 3. What Breaks First at 100,000 Concurrent Fans (and How We Scale It)
1. **Single-process WebSocket memory & fan-out loop (breaks first)**: 100k open sockets exceed single-process file descriptor limits and Python `asyncio` fan-out time (`O(N)` serialization per ball). **Fix:** Serialize the JSON payload once, run a fleet of stateless WS edge pods (e.g., 10–20 pods × 5k–10k conns behind a L7 load balancer with sticky/clean WS routing), and fan out via **Redis pub/sub** (already wired via `REDIS_URL` in `app/realtime.py`) or Kafka/NATS.
2. **SQLite single-writer lock & ephemeral disk**: Under heavy concurrent signups, predictions, and chat writes, SQLite serializes writes on one file lock. **Fix:** Move transactional state to **PostgreSQL** (with read replicas for `GET /balls` & leaderboard) and cache hot ball history (`last 100 balls` + snapshot) in **Redis** so 99% of reads never touch Postgres.
3. **In-memory chat rate limiter (`_chat_buckets`)**: Per-process dict allows `5 × N_instances` bursts across multiple pods. **Fix:** Move sliding-window counters to **Redis** (`ZREMRANGEBYSCORE` + `ZADD` + `EXPIRE` in a Lua script).
4. **Broadcast amplification on `loadSnapshot()`**: In the current client, receiving a WS `ball` triggers an extra `GET /api/matches/demo` snapshot fetch. At 100k fans, that causes a thundering herd of 100k HTTP GETs every 2.6 seconds. **Fix:** Push the complete scoreboard delta directly inside the WS `ball` frame (or serve a 1-second CDN-cached snapshot) so clients make zero follow-up REST calls per ball.

## Trade-offs Chosen
- **SQLite WAL over managed Postgres (default)**: Zero-cost, single-file setup, zero connection overhead, easy to verify & reproduce anywhere; schema uses standard SQL for straightforward migration to Postgres.
- **Native WebSockets over Socket.IO**: Lighter framing, exact compliance with the required `/ws?matchId=<id>&since=<seq>` contract, fewer dependencies, easy 50+ client testing with Python `websockets`.
- **Vanilla HTML/CSS/JS PWA over heavy React build**: Instant cold loads on mobile networks, zero bundler failure modes, simple offline Service Worker shell caching.
- **Non-blocking commentary task**: Guarantees sub-15 ms score updates even if the external LLM API takes 800 ms or fails.
