import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from app.config import settings
from app.security import hash_password

_lock = threading.RLock()
_conn: Optional[sqlite3.Connection] = None


def _ensure_dir(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def get_conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            _ensure_dir(settings.db_path)
            _conn = sqlite3.connect(settings.db_path, check_same_thread=False, timeout=15.0)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL;")
            _conn.execute("PRAGMA synchronous=NORMAL;")
            _conn.execute("PRAGMA foreign_keys=ON;")
            _conn.execute("PRAGMA busy_timeout=5000;")
        return _conn


def close_conn() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


@contextmanager
def db_tx() -> Iterator[sqlite3.Connection]:
    conn = get_conn()
    with _lock:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def init_db() -> None:
    with db_tx() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('fan', 'admin')) DEFAULT 'fan',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                team_a TEXT NOT NULL,
                team_a_short TEXT NOT NULL,
                team_b TEXT NOT NULL,
                team_b_short TEXT NOT NULL,
                venue TEXT NOT NULL,
                overs_limit INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'live',
                current_innings INTEGER NOT NULL DEFAULT 1,
                target INTEGER,
                cycle INTEGER NOT NULL DEFAULT 1,
                winner TEXT,
                last_seq INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS balls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                cycle INTEGER NOT NULL DEFAULT 1,
                innings INTEGER NOT NULL,
                over_number INTEGER NOT NULL,
                ball_in_over INTEGER NOT NULL,
                is_legal INTEGER NOT NULL,
                extra_type TEXT,
                runs_off_bat INTEGER NOT NULL,
                extra_runs INTEGER NOT NULL,
                total_runs INTEGER NOT NULL,
                is_wicket INTEGER NOT NULL,
                wicket_type TEXT,
                batter TEXT NOT NULL,
                non_striker TEXT NOT NULL,
                bowler TEXT NOT NULL,
                commentary TEXT,
                commentary_source TEXT DEFAULT 'pending',
                score_runs INTEGER NOT NULL,
                score_wickets INTEGER NOT NULL,
                score_legal_balls INTEGER NOT NULL,
                created_at REAL NOT NULL,
                UNIQUE(match_id, seq)
            );
            CREATE INDEX IF NOT EXISTS idx_balls_match_seq ON balls(match_id, seq);
            CREATE INDEX IF NOT EXISTS idx_balls_match_cycle_inn ON balls(match_id, cycle, innings);

            CREATE TABLE IF NOT EXISTS predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                cycle INTEGER NOT NULL DEFAULT 1,
                innings INTEGER NOT NULL,
                over_number INTEGER NOT NULL,
                bucket TEXT NOT NULL CHECK (bucket IN ('0-5', '6-10', '11+')),
                status TEXT NOT NULL CHECK (status IN ('pending', 'scored')) DEFAULT 'pending',
                points INTEGER NOT NULL DEFAULT 0,
                actual_runs INTEGER,
                created_at REAL NOT NULL,
                scored_at REAL,
                UNIQUE(match_id, user_id, cycle, innings, over_number)
            );
            CREATE INDEX IF NOT EXISTS idx_pred_match_lookup ON predictions(match_id, cycle, innings, over_number);

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                user_name TEXT NOT NULL,
                user_role TEXT NOT NULL,
                text TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chat_match_time ON chat_messages(match_id, id DESC);

            CREATE TABLE IF NOT EXISTS innings_summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                cycle INTEGER NOT NULL,
                innings INTEGER NOT NULL,
                summary_text TEXT NOT NULL,
                highlights_json TEXT NOT NULL,
                source TEXT NOT NULL,
                created_at REAL NOT NULL,
                UNIQUE(match_id, cycle, innings)
            );
            """
        )

        now = time.time()
        # Seed admin account
        conn.execute(
            """
            INSERT OR IGNORE INTO users (email, password_hash, name, role, created_at)
            VALUES (?, ?, ?, 'admin', ?)
            """,
            (settings.admin_email.lower(), hash_password(settings.admin_password), settings.admin_name, now),
        )
        # Seed demo fan account
        conn.execute(
            """
            INSERT OR IGNORE INTO users (email, password_hash, name, role, created_at)
            VALUES (?, ?, ?, 'fan', ?)
            """,
            (settings.demo_fan_email.lower(), hash_password(settings.demo_fan_password), settings.demo_fan_name, now),
        )
        # Seed always-live demo match
        conn.execute(
            """
            INSERT OR IGNORE INTO matches (
                id, title, team_a, team_a_short, team_b, team_b_short, venue,
                overs_limit, status, current_innings, target, cycle, winner,
                last_seq, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'live', 1, NULL, 1, NULL, 0, ?, ?)
            """,
            (
                settings.demo_match_id,
                "India vs Australia · Live T20",
                "India",
                "IND",
                "Australia",
                "AUS",
                "Wankhede Stadium, Mumbai",
                settings.demo_innings_overs,
                now,
                now,
            ),
        )


def rows_to_dicts(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(r) for r in rows]


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None
