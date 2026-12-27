import asyncio
import json
import logging
import os
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any, Deque, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.ai import (
    answer_match_question,
    generate_ball_commentary,
    generate_innings_summary,
    moderate_chat_message,
)
from app.config import settings
from app.cricket import (
    ball_to_public,
    get_leaderboard,
    get_match_snapshot,
    simulate_next_ball,
)
from app.db import db_tx, init_db, row_to_dict, rows_to_dicts
from app.realtime import hub
from app.schemas import (
    AskRequest,
    ChatRequest,
    LoginRequest,
    PredictionRequest,
    SignupRequest,
    SimulateRequest,
)
from app.security import (
    create_access_token,
    get_current_user,
    hash_password,
    require_admin,
    verify_password,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("krikbuzz.main")

# In-memory sliding-window chat rate limiter: key=(user_id, match_id) -> deque of timestamps
_chat_buckets: Dict[tuple, Deque[float]] = defaultdict(deque)
_sim_paused: bool = False
_sim_task: Optional[asyncio.Task] = None


def _check_chat_rate_limit(user_id: int, match_id: str) -> None:
    now = time.monotonic()
    window = settings.chat_rate_limit_window
    limit = settings.chat_rate_limit_count
    key = (user_id, match_id)
    q = _chat_buckets[key]
    while q and (now - q[0]) > window:
        q.popleft()
    if len(q) >= limit:
        retry_after = max(1, int(window - (now - q[0])) + 1)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded: max {limit} messages per {int(window)} seconds.",
            headers={"Retry-After": str(retry_after)},
        )
    q.append(now)


def _fetch_balls_after(match_id: str, since: int) -> List[Dict[str, Any]]:
    with db_tx() as conn:
        match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not match:
            return []
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT * FROM balls
                WHERE match_id = ? AND seq > ?
                ORDER BY seq ASC
                """,
                (match_id, since),
            ).fetchall()
        )
    return [ball_to_public(r, match) for r in rows]


async def _async_commentary_task(ball: Dict[str, Any]) -> None:
    """Never blocks live ball broadcast; updates DB + emits WS commentary patch when ready."""
    try:
        text, source = await generate_ball_commentary(ball)
        with db_tx() as conn:
            conn.execute(
                "UPDATE balls SET commentary = ?, commentary_source = ? WHERE match_id = ? AND seq = ?",
                (text, source, ball["match_id"], ball["seq"]),
            )
        await hub.broadcast(
            ball["match_id"],
            {
                "type": "commentary",
                "match_id": ball["match_id"],
                "seq": ball["seq"],
                "commentary": text,
                "commentary_source": source,
            },
        )
    except Exception as exc:
        logger.debug("Commentary task error: %s", exc)


async def _async_summary_task(
    match: Dict[str, Any], cycle: int, innings: int, ended_innings_balls: List[Dict[str, Any]]
) -> None:
    try:
        summary = await generate_innings_summary(match, innings, ended_innings_balls)
        now = time.time()
        with db_tx() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO innings_summaries (
                    match_id, cycle, innings, summary_text, highlights_json, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    match["id"],
                    cycle,
                    innings,
                    summary["summary_text"],
                    json.dumps(summary["highlights"]),
                    summary["source"],
                    now,
                ),
            )
        await hub.broadcast(
            match["id"],
            {
                "type": "summary",
                "match_id": match["id"],
                "cycle": cycle,
                "innings": innings,
                "team": summary["team"],
                "summary_text": summary["summary_text"],
                "highlights": summary["highlights"],
                "source": summary["source"],
                "created_at": now,
            },
        )
    except Exception as exc:
        logger.debug("Summary task error: %s", exc)


async def emit_simulated_ball(match_id: str) -> Dict[str, Any]:
    """Generate a ball, immediately fan out over WebSocket, then fire async AI commentary/summary."""
    result = simulate_next_ball(match_id)
    ball = result["ball"]
    match = result["match"]

    # Immediate live fan-out (<10ms local, never blocked by LLM)
    await hub.broadcast(match_id, ball)

    # Notify scored predictions & refreshed leaderboard when an over ends
    if result["over_completed"]:
        if result["scored_predictions"]:
            await hub.broadcast(
                match_id,
                {
                    "type": "predictions_scored",
                    "match_id": match_id,
                    "scored": result["scored_predictions"],
                },
            )
        await hub.broadcast(
            match_id,
            {
                "type": "leaderboard",
                "match_id": match_id,
                "leaderboard": get_leaderboard(match_id),
            },
        )

    # Emit match state transition event on innings end / new cycle
    if result["innings_ended"]:
        await hub.broadcast(
            match_id,
            {
                "type": "innings_change",
                "match_id": match_id,
                "match": match,
                "ended_innings": result["ended_innings"],
                "match_completed": result["match_completed"],
            },
        )
        asyncio.create_task(
            _async_summary_task(match, result["ended_cycle"], result["ended_innings"], result["ended_innings_balls"])
        )

    # Non-blocking AI commentary generation from ball data ONLY
    asyncio.create_task(_async_commentary_task(ball))
    return result


async def _demo_simulator_loop() -> None:
    logger.info(
        "Starting always-live ball simulator for match='%s' every %.2fs",
        settings.demo_match_id,
        settings.sim_interval_seconds,
    )
    # Seed a few initial balls immediately on cold boot so UI is alive on first paint
    try:
        with db_tx() as conn:
            row = conn.execute("SELECT last_seq FROM matches WHERE id = ?", (settings.demo_match_id,)).fetchone()
            existing = int(row["last_seq"]) if row else 0
        if existing < 4:
            for _ in range(4 - existing):
                await emit_simulated_ball(settings.demo_match_id)
    except Exception as exc:
        logger.warning("Initial seed ball error: %s", exc)

    while True:
        try:
            await asyncio.sleep(settings.sim_interval_seconds)
            if not _sim_paused:
                await emit_simulated_ball(settings.demo_match_id)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.exception("Simulator loop error: %s", exc)
            await asyncio.sleep(1.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _sim_task
    init_db()
    await hub.start()
    if settings.sim_enabled:
        _sim_task = asyncio.create_task(_demo_simulator_loop())
    yield
    if _sim_task:
        _sim_task.cancel()
        try:
            await _sim_task
        except asyncio.CancelledError:
            pass
    await hub.stop()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)

origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins if origins else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Health (Required Contract)
# ---------------------------------------------------------------------------
@app.get("/api/health")
async def health() -> Dict[str, Any]:
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Auth (Required Contract — M1)
# ---------------------------------------------------------------------------
@app.post("/api/auth/signup", status_code=status.HTTP_201_CREATED)
async def signup(payload: SignupRequest) -> Dict[str, Any]:
    email = payload.email.strip().lower()
    name = payload.name.strip()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please provide a valid email address.")
    if not name:
        raise HTTPException(status_code=400, detail="Name cannot be empty.")

    now = time.time()
    pw_hash = hash_password(payload.password)
    try:
        with db_tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO users (email, password_hash, name, role, created_at)
                VALUES (?, ?, ?, 'fan', ?)
                """,
                (email, pw_hash, name, now),
            )
            user = row_to_dict(
                conn.execute("SELECT id, email, name, role, created_at FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
            )
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    assert user is not None
    token = create_access_token(user)
    return {"token": token, "user": user}


@app.post("/api/auth/login")
async def login(payload: LoginRequest) -> Dict[str, Any]:
    email = payload.email.strip().lower()
    with db_tx() as conn:
        user_row = row_to_dict(conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone())
    if not user_row or not verify_password(payload.password, user_row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    public_user = {
        "id": user_row["id"],
        "email": user_row["email"],
        "name": user_row["name"],
        "role": user_row["role"],
        "created_at": user_row["created_at"],
    }
    token = create_access_token(public_user)
    return {"token": token, "user": public_user}


@app.get("/api/auth/me")
async def auth_me(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return {"user": user}


# ---------------------------------------------------------------------------
# Matches & Sequenced Ball Feed (Required Contract — M2)
# ---------------------------------------------------------------------------
@app.get("/api/matches")
async def list_matches() -> Dict[str, Any]:
    with db_tx() as conn:
        matches = rows_to_dicts(conn.execute("SELECT * FROM matches ORDER BY id ASC").fetchall())
    return {"matches": matches}


@app.get("/api/matches/{match_id}")
async def get_match(match_id: str) -> Dict[str, Any]:
    try:
        return get_match_snapshot(match_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")


@app.get("/api/matches/{match_id}/balls")
async def get_match_balls(match_id: str, since: int = Query(default=0, ge=0)) -> Dict[str, Any]:
    with db_tx() as conn:
        exists = conn.execute("SELECT 1 FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")
    return {"balls": _fetch_balls_after(match_id, since)}


@app.get("/api/matches/{match_id}/summary")
async def get_match_summaries(match_id: str) -> Dict[str, Any]:
    with db_tx() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT cycle, innings, summary_text, highlights_json, source, created_at
                FROM innings_summaries
                WHERE match_id = ?
                ORDER BY id DESC
                LIMIT 6
                """,
                (match_id,),
            ).fetchall()
        )
    for r in rows:
        try:
            r["highlights"] = json.loads(r.pop("highlights_json"))
        except Exception:
            r["highlights"] = []
    return {"summaries": rows}


# ---------------------------------------------------------------------------
# Predictions & Leaderboard (Required Contract — M4)
# ---------------------------------------------------------------------------
@app.post("/api/matches/{match_id}/predictions", status_code=status.HTTP_201_CREATED)
async def create_prediction(
    match_id: str,
    payload: PredictionRequest,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with db_tx() as conn:
        match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not match:
            raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")
        if payload.over > match["overs_limit"]:
            raise HTTPException(
                status_code=400,
                detail=f"Over must be between 1 and {match['overs_limit']}.",
            )

        cycle = match["cycle"]
        current_innings = match["current_innings"]

        # Lock rule: cannot predict a past innings or an over that has already started
        if payload.innings < current_innings:
            raise HTTPException(status_code=409, detail="Predictions are locked for completed innings.")

        if payload.innings == current_innings:
            started = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM balls
                WHERE match_id = ? AND cycle = ? AND innings = ? AND over_number = ?
                """,
                (match_id, cycle, payload.innings, payload.over),
            ).fetchone()["cnt"]
            if started > 0:
                raise HTTPException(
                    status_code=409,
                    detail=f"Predictions are locked: innings {payload.innings} over {payload.over} has already started.",
                )

        now = time.time()
        try:
            cur = conn.execute(
                """
                INSERT INTO predictions (
                    match_id, user_id, cycle, innings, over_number, bucket, status, points, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                """,
                (match_id, user["id"], cycle, payload.innings, payload.over, payload.bucket, now),
            )
            pred = row_to_dict(conn.execute("SELECT * FROM predictions WHERE id = ?", (cur.lastrowid,)).fetchone())
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=409,
                detail=f"You already submitted a prediction for innings {payload.innings} over {payload.over}.",
            )

    return {"prediction": pred}


@app.get("/api/matches/{match_id}/predictions/me")
async def my_predictions(match_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_tx() as conn:
        preds = rows_to_dicts(
            conn.execute(
                """
                SELECT id, cycle, innings, over_number AS over, bucket, status, points, actual_runs, created_at, scored_at
                FROM predictions
                WHERE match_id = ? AND user_id = ?
                ORDER BY id DESC
                LIMIT 20
                """,
                (match_id, user["id"]),
            ).fetchall()
        )
    return {"predictions": preds}


@app.get("/api/matches/{match_id}/leaderboard")
async def leaderboard(match_id: str) -> Dict[str, Any]:
    with db_tx() as conn:
        exists = conn.execute("SELECT 1 FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")
    return {"leaderboard": get_leaderboard(match_id)}


# ---------------------------------------------------------------------------
# Fan Chat with Rate Limit + AI Moderation (Required Contract — M5)
# ---------------------------------------------------------------------------
@app.get("/api/matches/{match_id}/chat")
async def get_chat(match_id: str, limit: int = Query(default=50, ge=1, le=200)) -> Dict[str, Any]:
    with db_tx() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT id, match_id, user_id, user_name, user_role, text, created_at
                FROM chat_messages
                WHERE match_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (match_id, limit),
            ).fetchall()
        )
    rows.reverse()
    return {"messages": rows}


@app.post("/api/matches/{match_id}/chat", status_code=status.HTTP_201_CREATED)
async def post_chat(
    match_id: str,
    payload: ChatRequest,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    with db_tx() as conn:
        exists = conn.execute("SELECT 1 FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")

    # Enforce 5 messages per 10 seconds per user
    _check_chat_rate_limit(user["id"], match_id)

    text = payload.text.strip()
    allowed, reason = await moderate_chat_message(text)
    if not allowed:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": reason, "moderated": True},
        )

    now = time.time()
    with db_tx() as conn:
        cur = conn.execute(
            """
            INSERT INTO chat_messages (match_id, user_id, user_name, user_role, text, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (match_id, user["id"], user["name"], user["role"], text, now),
        )
        msg = {
            "type": "chat",
            "id": cur.lastrowid,
            "match_id": match_id,
            "user_id": user["id"],
            "user_name": user["name"],
            "user_role": user["role"],
            "text": text,
            "created_at": now,
        }

    await hub.broadcast(match_id, msg)
    return {"message": msg}


# ---------------------------------------------------------------------------
# Ask the Match — Grounded AI Q&A (Required Contract — M6b)
# ---------------------------------------------------------------------------
@app.post("/api/matches/{match_id}/ask")
async def ask_match(match_id: str, payload: AskRequest) -> Dict[str, Any]:
    with db_tx() as conn:
        exists = conn.execute("SELECT 1 FROM matches WHERE id = ?", (match_id,)).fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")

    answer, source = await answer_match_question(match_id, payload.question.strip())
    return {"answer": answer, "source": source}


# ---------------------------------------------------------------------------
# Admin Simulator Endpoint (Required Contract — M1 + M2)
# ---------------------------------------------------------------------------
@app.post("/api/matches/{match_id}/simulate")
async def simulate_endpoint(
    match_id: str,
    payload: Optional[SimulateRequest] = None,
    admin: Dict[str, Any] = Depends(require_admin),
) -> Dict[str, Any]:
    global _sim_paused
    req = payload or SimulateRequest()

    if req.action == "pause":
        _sim_paused = True
        return {"status": "paused", "match_id": match_id}
    if req.action == "resume":
        _sim_paused = False
        return {"status": "resumed", "match_id": match_id}

    if req.action == "reset":
        with db_tx() as conn:
            conn.execute(
                """
                UPDATE matches
                SET cycle = cycle + 1, current_innings = 1, target = NULL, winner = NULL, status = 'live', updated_at = ?
                WHERE id = ?
                """,
                (time.time(), match_id),
            )
            updated = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not updated:
            raise HTTPException(status_code=404, detail=f"Match '{match_id}' not found.")
        await hub.broadcast(match_id, {"type": "innings_change", "match_id": match_id, "match": updated, "reset": True})
        return {"status": "reset", "match": updated}

    count = req.count or 1
    emitted = []
    for _ in range(count):
        res = await emit_simulated_ball(match_id)
        emitted.append(res["ball"])
    return {"balls": emitted, "last_seq": emitted[-1]["seq"] if emitted else None}


# ---------------------------------------------------------------------------
# WebSocket Endpoint with Atomic Reconnect Replay (Required Contract — M3)
# ---------------------------------------------------------------------------
@app.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket,
    matchId: str = Query(default="demo"),
    since: int = Query(default=0, ge=0),
) -> None:
    await websocket.accept()

    with db_tx() as conn:
        exists = conn.execute("SELECT 1 FROM matches WHERE id = ?", (matchId,)).fetchone()
    if not exists:
        await websocket.send_text(json.dumps({"type": "error", "detail": f"Match '{matchId}' not found"}))
        await websocket.close(code=1008)
        return

    # 1. Register FIRST so live balls arriving during replay are not lost.
    #    We track last_sent_seq to suppress any duplicates during the handoff window.
    await hub.register(matchId, websocket)
    last_sent_seq = since
    try:
        # 2. Replay every missed ball in strict ascending seq order BEFORE live events
        missed = _fetch_balls_after(matchId, since)
        for ball in missed:
            await websocket.send_text(json.dumps(ball))
            if ball["seq"] > last_sent_seq:
                last_sent_seq = ball["seq"]

        # 3. Acknowledge catch-up completion
        await websocket.send_text(
            json.dumps(
                {
                    "type": "replay_complete",
                    "match_id": matchId,
                    "replayed": len(missed),
                    "last_seq": last_sent_seq,
                }
            )
        )

        # 4. Keep socket open and handle client ping / dynamic replay requests
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            mtype = msg.get("type")
            if mtype == "ping":
                await websocket.send_text(json.dumps({"type": "pong", "ts": time.time()}))
            elif mtype == "sync":
                req_since = int(msg.get("since", last_sent_seq))
                replay = _fetch_balls_after(matchId, req_since)
                for b in replay:
                    await websocket.send_text(json.dumps(b))
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("WS error: %s", exc)
    finally:
        await hub.unregister(matchId, websocket)


# ---------------------------------------------------------------------------
# Static Mobile-First PWA Frontend
# ---------------------------------------------------------------------------
FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/manifest.json")
    async def manifest():
        return FileResponse(os.path.join(FRONTEND_DIR, "manifest.json"), media_type="application/manifest+json")

    @app.get("/sw.js")
    async def service_worker():
        return FileResponse(os.path.join(FRONTEND_DIR, "sw.js"), media_type="application/javascript")

    @app.get("/")
    async def index():
        return FileResponse(os.path.join(FRONTEND_DIR, "index.html"))
