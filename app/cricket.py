import random
import time
from typing import Any, Dict, List, Optional, Tuple

from app.db import db_tx, row_to_dict, rows_to_dicts

TEAM_A_BATTERS = [
    "R. Sharma",
    "Y. Jaiswal",
    "V. Kohli",
    "S. Yadav",
    "H. Pandya",
    "R. Pant",
    "R. Jadeja",
    "A. Patel",
    "J. Bumrah",
    "A. Singh",
    "K. Yadav",
]

TEAM_B_BATTERS = [
    "T. Head",
    "M. Marsh",
    "G. Maxwell",
    "M. Stoinis",
    "T. David",
    "J. Inglis",
    "M. Wade",
    "P. Cummins",
    "M. Starc",
    "J. Hazlewood",
    "A. Zampa",
]

TEAM_A_BOWLERS = ["J. Bumrah", "A. Singh", "H. Pandya", "K. Yadav", "A. Patel", "R. Jadeja"]
TEAM_B_BOWLERS = ["M. Starc", "J. Hazlewood", "P. Cummins", "A. Zampa", "G. Maxwell", "M. Stoinis"]

WICKET_TYPES = ["caught", "bowled", "lbw", "caught behind"]

BUCKET_ORDER = ["0-5", "6-10", "11+"]


def format_overs(legal_balls: int) -> str:
    return f"{legal_balls // 6}.{legal_balls % 6}"


def calc_run_rate(runs: int, legal_balls: int) -> float:
    if legal_balls <= 0:
        return 0.0
    return round(runs / (legal_balls / 6.0), 2)


def runs_to_bucket(runs: int) -> str:
    if runs <= 5:
        return "0-5"
    if runs <= 10:
        return "6-10"
    return "11+"


def score_prediction_points(predicted_bucket: str, actual_runs: int) -> int:
    actual_bucket = runs_to_bucket(actual_runs)
    if predicted_bucket == actual_bucket:
        return 10
    p_idx = BUCKET_ORDER.index(predicted_bucket)
    a_idx = BUCKET_ORDER.index(actual_bucket)
    if abs(p_idx - a_idx) == 1:
        return 3
    return 0


def ball_to_public(row: Dict[str, Any], match: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    legal = row["score_legal_balls"]
    runs = row["score_runs"]
    wickets = row["score_wickets"]
    batting_team = "IND" if row["innings"] == 1 else "AUS"
    bowling_team = "AUS" if row["innings"] == 1 else "IND"
    if match:
        batting_team = match["team_a_short"] if row["innings"] == 1 else match["team_b_short"]
        bowling_team = match["team_b_short"] if row["innings"] == 1 else match["team_a_short"]

    if row["is_wicket"]:
        outcome_label = "W"
    elif row["extra_type"] == "wide":
        outcome_label = f"{row['total_runs']}wd" if row["total_runs"] > 1 else "wd"
    elif row["extra_type"] == "noball":
        outcome_label = f"{row['total_runs']}nb" if row["total_runs"] > 1 else "nb"
    else:
        outcome_label = str(row["runs_off_bat"])

    return {
        "type": "ball",
        "match_id": row["match_id"],
        "seq": row["seq"],
        "cycle": row["cycle"],
        "innings": row["innings"],
        "over": row["over_number"],
        "ball_in_over": row["ball_in_over"],
        "over_display": f"{row['over_number'] - 1}.{row['ball_in_over']}" if row["is_legal"] else f"{row['over_number'] - 1}.{row['ball_in_over']}*",
        "is_legal": bool(row["is_legal"]),
        "extra_type": row["extra_type"],
        "runs_off_bat": row["runs_off_bat"],
        "extra_runs": row["extra_runs"],
        "total_runs": row["total_runs"],
        "is_wicket": bool(row["is_wicket"]),
        "wicket_type": row["wicket_type"],
        "outcome_label": outcome_label,
        "batter": row["batter"],
        "non_striker": row["non_striker"],
        "bowler": row["bowler"],
        "commentary": row["commentary"] or "",
        "commentary_source": row["commentary_source"] or "pending",
        "batting_team": batting_team,
        "bowling_team": bowling_team,
        "score": {
            "runs": runs,
            "wickets": wickets,
            "legal_balls": legal,
            "overs": format_overs(legal),
            "run_rate": calc_run_rate(runs, legal),
        },
        "created_at": row["created_at"],
    }


def compute_innings_state(balls: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute exact batting, bowling, and scoreboard state from stored balls."""
    runs = 0
    wickets = 0
    legal_balls = 0
    batters: Dict[str, Dict[str, Any]] = {}
    bowlers: Dict[str, Dict[str, Any]] = {}
    over_runs: Dict[int, int] = {}

    for b in balls:
        runs += b["total_runs"]
        if b["is_legal"]:
            legal_balls += 1
        if b["is_wicket"]:
            wickets += 1

        ov = b["over_number"]
        over_runs[ov] = over_runs.get(ov, 0) + b["total_runs"]

        bat = b["batter"]
        if bat not in batters:
            batters[bat] = {"name": bat, "runs": 0, "balls": 0, "fours": 0, "sixes": 0, "out": False}
        batters[bat]["runs"] += b["runs_off_bat"]
        if b["extra_type"] != "wide":
            batters[bat]["balls"] += 1
        if b["runs_off_bat"] == 4:
            batters[bat]["fours"] += 1
        if b["runs_off_bat"] == 6:
            batters[bat]["sixes"] += 1
        if b["is_wicket"]:
            batters[bat]["out"] = True

        bowl = b["bowler"]
        if bowl not in bowlers:
            bowlers[bowl] = {"name": bowl, "runs": 0, "legal_balls": 0, "wickets": 0}
        bowlers[bowl]["runs"] += b["total_runs"]
        if b["is_legal"]:
            bowlers[bowl]["legal_balls"] += 1
        if b["is_wicket"]:
            bowlers[bowl]["wickets"] += 1

    batter_list = []
    for stat in batters.values():
        sr = round((stat["runs"] / stat["balls"]) * 100.0, 1) if stat["balls"] > 0 else 0.0
        batter_list.append({**stat, "strike_rate": sr})

    bowler_list = []
    for stat in bowlers.values():
        econ = round(stat["runs"] / (stat["legal_balls"] / 6.0), 2) if stat["legal_balls"] > 0 else 0.0
        bowler_list.append({**stat, "overs": format_overs(stat["legal_balls"]), "economy": econ})

    return {
        "runs": runs,
        "wickets": wickets,
        "legal_balls": legal_balls,
        "overs": format_overs(legal_balls),
        "run_rate": calc_run_rate(runs, legal_balls),
        "batters": batter_list,
        "bowlers": bowler_list,
        "over_runs": over_runs,
    }


def _get_current_innings_balls(conn, match_id: str, cycle: int, innings: int) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM balls
        WHERE match_id = ? AND cycle = ? AND innings = ?
        ORDER BY seq ASC
        """,
        (match_id, cycle, innings),
    ).fetchall()
    return rows_to_dicts(rows)


def _derive_crease_and_bowler(
    balls: List[Dict[str, Any]], innings: int
) -> Tuple[str, str, str, int, int, int]:
    """Return (striker, non_striker, bowler, next_over, legal_in_current_over, next_ball_in_over)."""
    batting_order = TEAM_A_BATTERS if innings == 1 else TEAM_B_BATTERS
    bowling_attack = TEAM_B_BOWLERS if innings == 1 else TEAM_A_BOWLERS

    if not balls:
        return batting_order[0], batting_order[1], bowling_attack[0], 1, 0, 1

    last = balls[-1]
    striker = last["batter"]
    non_striker = last["non_striker"]
    dismissed = {b["batter"] for b in balls if b["is_wicket"]}
    next_batter_idx = min(len(dismissed) + 1, len(batting_order) - 1)

    if last["is_wicket"]:
        # Next batter comes in at striker's end
        for candidate in batting_order:
            if candidate not in dismissed and candidate != non_striker:
                striker = candidate
                break
        else:
            striker = batting_order[next_batter_idx]
    else:
        # Rotate strike on odd runs off bat
        if last["runs_off_bat"] % 2 == 1:
            striker, non_striker = non_striker, striker

    total_legal = last["score_legal_balls"]
    completed_overs = total_legal // 6
    legal_in_over = total_legal % 6
    next_over = completed_overs + 1

    if last["is_legal"] and legal_in_over == 0:
        # End of over: rotate strike
        striker, non_striker = non_striker, striker

    bowler = bowling_attack[(next_over - 1) % len(bowling_attack)]
    next_ball_in_over = legal_in_over + 1
    return striker, non_striker, bowler, next_over, legal_in_over, next_ball_in_over


def _choose_delivery_outcome(rng: random.Random) -> Tuple[int, int, bool, Optional[str], bool, Optional[str]]:
    """Return (runs_off_bat, extra_runs, is_legal, extra_type, is_wicket, wicket_type)."""
    roll = rng.random()
    if roll < 0.24:
        return 0, 0, True, None, False, None
    if roll < 0.54:
        return 1, 0, True, None, False, None
    if roll < 0.67:
        return 2, 0, True, None, False, None
    if roll < 0.70:
        return 3, 0, True, None, False, None
    if roll < 0.82:
        return 4, 0, True, None, False, None
    if roll < 0.89:
        return 6, 0, True, None, False, None
    if roll < 0.945:
        return 0, 0, True, None, True, rng.choice(WICKET_TYPES)
    if roll < 0.98:
        return 0, 1, False, "wide", False, None
    # No-ball with occasional bat runs
    bat = rng.choice([0, 0, 1, 4])
    return bat, 1, False, "noball", False, None


def simulate_next_ball(match_id: str, seed: Optional[int] = None) -> Dict[str, Any]:
    """
    Atomically generate and persist the next delivery for a match.
    Handles:
      - strictly increasing seq
      - accurate legal-ball accounting
      - auto-scoring predictions when an over finishes
      - innings transition & target setting
      - match completion & looping fresh cycle for 'demo'
    Returns dict with ball, match, scored_predictions, innings_ended, ended_innings_balls.
    """
    rng = random.Random(seed) if seed is not None else random.Random()
    now = time.time()

    with db_tx() as conn:
        match_row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
        if not match_row:
            raise ValueError(f"Match '{match_id}' not found")
        match = dict(match_row)

        innings_balls = _get_current_innings_balls(conn, match_id, match["cycle"], match["current_innings"])
        state = compute_innings_state(innings_balls)

        # If previous cycle finished (e.g., manual pause), start fresh cycle cleanly
        if match["status"] == "completed":
            match["cycle"] += 1
            match["current_innings"] = 1
            match["target"] = None
            match["winner"] = None
            match["status"] = "live"
            innings_balls = []
            state = compute_innings_state([])

        striker, non_striker, bowler, over_num, legal_in_over, ball_in_over = _derive_crease_and_bowler(
            innings_balls, match["current_innings"]
        )

        runs_off_bat, extra_runs, is_legal, extra_type, is_wicket, wicket_type = _choose_delivery_outcome(rng)
        total_runs = runs_off_bat + extra_runs

        new_seq = int(match["last_seq"]) + 1
        new_score_runs = state["runs"] + total_runs
        new_score_wickets = state["wickets"] + (1 if is_wicket else 0)
        new_score_legal = state["legal_balls"] + (1 if is_legal else 0)

        cur = conn.execute(
            """
            INSERT INTO balls (
                match_id, seq, cycle, innings, over_number, ball_in_over,
                is_legal, extra_type, runs_off_bat, extra_runs, total_runs,
                is_wicket, wicket_type, batter, non_striker, bowler,
                commentary, commentary_source, score_runs, score_wickets,
                score_legal_balls, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                match_id,
                new_seq,
                match["cycle"],
                match["current_innings"],
                over_num,
                ball_in_over,
                1 if is_legal else 0,
                extra_type,
                runs_off_bat,
                extra_runs,
                total_runs,
                1 if is_wicket else 0,
                wicket_type,
                striker,
                non_striker,
                bowler,
                "",
                "pending",
                new_score_runs,
                new_score_wickets,
                new_score_legal,
                now,
            ),
        )
        ball_row = row_to_dict(conn.execute("SELECT * FROM balls WHERE id = ?", (cur.lastrowid,)).fetchone())
        assert ball_row is not None

        # Check if this ball completed an over
        over_completed = bool(is_legal and (new_score_legal % 6 == 0))
        scored_predictions: List[Dict[str, Any]] = []
        if over_completed:
            over_total = sum(
                b["total_runs"]
                for b in innings_balls
                if b["over_number"] == over_num
            ) + total_runs

            pending_preds = rows_to_dicts(
                conn.execute(
                    """
                    SELECT * FROM predictions
                    WHERE match_id = ? AND cycle = ? AND innings = ? AND over_number = ? AND status = 'pending'
                    """,
                    (match_id, match["cycle"], match["current_innings"], over_num),
                ).fetchall()
            )
            for p in pending_preds:
                pts = score_prediction_points(p["bucket"], over_total)
                conn.execute(
                    """
                    UPDATE predictions
                    SET status = 'scored', points = ?, actual_runs = ?, scored_at = ?
                    WHERE id = ?
                    """,
                    (pts, over_total, now, p["id"]),
                )
                scored_predictions.append(
                    {
                        "id": p["id"],
                        "user_id": p["user_id"],
                        "innings": over_num and match["current_innings"],
                        "over": over_num,
                        "bucket": p["bucket"],
                        "actual_runs": over_total,
                        "points": pts,
                    }
                )

        # Check innings end conditions
        max_legal = match["overs_limit"] * 6
        innings_ended = False
        ended_innings = match["current_innings"]
        ended_cycle = match["cycle"]
        ended_innings_balls: List[Dict[str, Any]] = []
        match_completed = False

        if match["current_innings"] == 1:
            if new_score_legal >= max_legal or new_score_wickets >= 10:
                innings_ended = True
                ended_innings_balls = innings_balls + [ball_row]
                match["target"] = new_score_runs + 1
                match["current_innings"] = 2
        else:
            target = match["target"] or 0
            chased = target > 0 and new_score_runs >= target
            all_out_or_done = new_score_legal >= max_legal or new_score_wickets >= 10
            if chased or all_out_or_done:
                innings_ended = True
                match_completed = True
                ended_innings_balls = innings_balls + [ball_row]
                if chased:
                    match["winner"] = f"{match['team_b']} won by {10 - new_score_wickets} wickets"
                elif new_score_runs == target - 1:
                    match["winner"] = "Match tied"
                else:
                    match["winner"] = f"{match['team_a']} won by {target - 1 - new_score_runs} runs"

                # Loop forever for the demo match by advancing cycle immediately
                match["cycle"] += 1
                match["current_innings"] = 1
                match["target"] = None
                match["status"] = "live"

        conn.execute(
            """
            UPDATE matches
            SET last_seq = ?, current_innings = ?, target = ?, cycle = ?,
                winner = ?, status = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_seq,
                match["current_innings"],
                match["target"],
                match["cycle"],
                match["winner"],
                match["status"],
                now,
                match_id,
            ),
        )
        updated_match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())

    return {
        "ball_row": ball_row,
        "ball": ball_to_public(ball_row, updated_match),
        "match": updated_match,
        "over_completed": over_completed,
        "scored_predictions": scored_predictions,
        "innings_ended": innings_ended,
        "ended_innings": ended_innings,
        "ended_cycle": ended_cycle,
        "ended_innings_balls": ended_innings_balls,
        "match_completed": match_completed,
    }


def get_match_snapshot(match_id: str) -> Dict[str, Any]:
    """Return full rich scoreboard snapshot for REST and UI initial load."""
    with db_tx() as conn:
        match_row = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
        if not match_row:
            raise ValueError(f"Match '{match_id}' not found")
        match = dict(match_row)

        cycle = match["cycle"]
        current_innings = match["current_innings"]
        inn1_balls = _get_current_innings_balls(conn, match_id, cycle, 1)
        inn2_balls = _get_current_innings_balls(conn, match_id, cycle, 2)
        current_balls = inn1_balls if current_innings == 1 else inn2_balls

        inn1_state = compute_innings_state(inn1_balls)
        inn2_state = compute_innings_state(inn2_balls)
        curr_state = inn1_state if current_innings == 1 else inn2_state

        striker, non_striker, bowler, next_over, legal_in_over, _ = _derive_crease_and_bowler(
            current_balls, current_innings
        )

        # Next predictable over: any over that has NOT started yet
        if legal_in_over == 0:
            next_predictable_over = next_over
        else:
            next_predictable_over = next_over + 1
        if next_predictable_over > match["overs_limit"]:
            next_predictable_over = None

        last_balls_raw = rows_to_dicts(
            conn.execute(
                """
                SELECT * FROM balls
                WHERE match_id = ?
                ORDER BY seq DESC
                LIMIT 30
                """,
                (match_id,),
            ).fetchall()
        )
        last_balls_raw.reverse()

        summaries = rows_to_dicts(
            conn.execute(
                """
                SELECT cycle, innings, summary_text, highlights_json, source, created_at
                FROM innings_summaries
                WHERE match_id = ?
                ORDER BY id DESC
                LIMIT 4
                """,
                (match_id,),
            ).fetchall()
        )

    batting_team = match["team_a_short"] if current_innings == 1 else match["team_b_short"]
    bowling_team = match["team_b_short"] if current_innings == 1 else match["team_a_short"]

    req_run_rate = None
    runs_needed = None
    balls_remaining = None
    if current_innings == 2 and match["target"] is not None:
        runs_needed = max(0, match["target"] - curr_state["runs"])
        balls_remaining = max(0, match["overs_limit"] * 6 - curr_state["legal_balls"])
        req_run_rate = calc_run_rate(runs_needed, balls_remaining) if balls_remaining > 0 else 0.0

    # Current over pills
    current_over_num = (curr_state["legal_balls"] // 6) + 1 if curr_state["legal_balls"] % 6 != 0 else max(1, curr_state["legal_balls"] // 6)
    current_over_balls = [
        ball_to_public(b, match)["outcome_label"]
        for b in current_balls
        if b["over_number"] == current_over_num
    ]

    # Top batter / bowler across current innings
    active_batters = [b for b in curr_state["batters"] if b["name"] in {striker, non_striker}]

    return {
        "match": match,
        "scoreboard": {
            "batting_team": batting_team,
            "bowling_team": bowling_team,
            "innings": current_innings,
            "runs": curr_state["runs"],
            "wickets": curr_state["wickets"],
            "legal_balls": curr_state["legal_balls"],
            "overs": curr_state["overs"],
            "overs_limit": match["overs_limit"],
            "run_rate": curr_state["run_rate"],
            "target": match["target"],
            "runs_needed": runs_needed,
            "balls_remaining": balls_remaining,
            "required_run_rate": req_run_rate,
            "current_over_balls": current_over_balls,
            "striker": striker,
            "non_striker": non_striker,
            "bowler": bowler,
            "next_predictable_over": next_predictable_over,
            "last_seq": match["last_seq"],
        },
        "innings_scores": {
            "1": {
                "team": match["team_a_short"],
                "runs": inn1_state["runs"],
                "wickets": inn1_state["wickets"],
                "overs": inn1_state["overs"],
                "run_rate": inn1_state["run_rate"],
                "batters": inn1_state["batters"],
                "bowlers": inn1_state["bowlers"],
            },
            "2": {
                "team": match["team_b_short"],
                "runs": inn2_state["runs"],
                "wickets": inn2_state["wickets"],
                "overs": inn2_state["overs"],
                "run_rate": inn2_state["run_rate"],
                "batters": inn2_state["batters"],
                "bowlers": inn2_state["bowlers"],
            },
        },
        "active_batters": active_batters,
        "recent_balls": [ball_to_public(b, match) for b in last_balls_raw],
        "summaries": summaries,
    }


def get_leaderboard(match_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    with db_tx() as conn:
        rows = conn.execute(
            """
            SELECT
                u.id AS user_id,
                u.name AS name,
                u.email AS email,
                COALESCE(SUM(p.points), 0) AS points,
                COUNT(CASE WHEN p.status = 'scored' THEN 1 END) AS scored_count,
                COUNT(CASE WHEN p.points = 10 THEN 1 END) AS exact_hits,
                COUNT(CASE WHEN p.points = 3 THEN 1 END) AS adjacent_hits,
                COUNT(CASE WHEN p.status = 'pending' THEN 1 END) AS pending_count
            FROM predictions p
            JOIN users u ON u.id = p.user_id
            WHERE p.match_id = ?
            GROUP BY u.id, u.name, u.email
            ORDER BY points DESC, exact_hits DESC, scored_count ASC, u.name ASC
            LIMIT ?
            """,
            (match_id, limit),
        ).fetchall()
    result = []
    for idx, r in enumerate(rows, start=1):
        d = dict(r)
        d["rank"] = idx
        result.append(d)
    return result
