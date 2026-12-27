import json
import re
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.config import settings
from app.cricket import compute_innings_state, format_overs
from app.db import db_tx, rows_to_dicts

# Deterministic abusive/toxic patterns for fast zero-latency & offline moderation
_ABUSIVE_PATTERNS = [
    r"\bf+u+c+k+\w*\b",
    r"\bs+h+i+t+\w*\b",
    r"\bb+i+t+c+h+\w*\b",
    r"\ba+s+s+h+o+l+e+\w*\b",
    r"\bb+a+s+t+a+r+d+\w*\b",
    r"\bd+i+c+k+\w*\b",
    r"\bm+o+t+h+e+r+f+\w*\b",
    r"\bc+u+n+t+\w*\b",
    r"\bs+l+u+t+\w*\b",
    r"\bwhore\b",
    r"\bidiot\b",
    r"\bmoron\b",
    r"\bstupid\s+bastard\b",
    r"\bkill\s+yourself\b",
    r"\bkys\b",
    r"\bi[' ]?ll\s+kill\s+you\b",
    r"\bgo\s+die\b",
    r"\bfix(ed|ing)?\s+match\s+scam\b",
    r"\bmadarchod\b",
    r"\bbhenchod\b",
    r"\bchutiya\b",
    r"\bgaandu\b",
    r"\bharami\b",
    r"\bsaala\s+kutte\b",
]
_ABUSIVE_RE = re.compile("|".join(_ABUSIVE_PATTERNS), re.IGNORECASE)

# Questions outside stored match telemetry that MUST be refused (anti-hallucination guardrail)
_UNANSWERABLE_KEYWORDS = [
    "weather", "rain", "humidity", "wind", "temperature", "pitch report",
    "salary", "net worth", "wife", "girlfriend", "age", "birthday", "height",
    "who will win", "predict who wins", "future", "next match", "world cup",
    "ipl", "ticket", "price", "stadium capacity", "umpire name", "referee",
    "toss", "head to head", "history", "prime minister", "president", "stock",
    "bitcoin", "recipe", "joke", "poem",
]


async def _call_llm(system_prompt: str, user_prompt: str, max_tokens: int = 160) -> Optional[Tuple[str, str]]:
    """
    Call Gemini or Groq if configured; return (text, provider_name) or None on failure/missing key.
    Uses tight timeouts so live flows never stall.
    """
    if settings.gemini_api_key:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
        }
        try:
            async with httpx.AsyncClient(timeout=4.5) as client:
                resp = await client.post(url, params={"key": settings.gemini_api_key}, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                    if text:
                        return text, f"gemini:{settings.gemini_model}"
        except Exception:
            pass

    if settings.groq_api_key:
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": f"Bearer {settings.groq_api_key}", "Content-Type": "application/json"}
        payload = {
            "model": settings.groq_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        try:
            async with httpx.AsyncClient(timeout=4.5) as client:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code == 200:
                    data = resp.json()
                    text = data["choices"][0]["message"]["content"].strip()
                    if text:
                        return text, f"groq:{settings.groq_model}"
        except Exception:
            pass

    return None


def deterministic_commentary(ball: Dict[str, Any]) -> str:
    """Strictly grounded one-line commentary using only the delivery payload."""
    batter = ball["batter"]
    bowler = ball["bowler"]
    score = ball["score"]
    score_txt = f"{ball['batting_team']} {score['runs']}/{score['wickets']} ({score['overs']})"

    if ball["is_wicket"]:
        wtype = ball.get("wicket_type") or "out"
        return f"WICKET! {bowler} strikes — {batter} is {wtype}. {score_txt}."
    if ball.get("extra_type") == "wide":
        return f"Wide ball from {bowler}, {ball['total_runs']} extra added. {score_txt}."
    if ball.get("extra_type") == "noball":
        bat_runs = ball["runs_off_bat"]
        extra_note = f" and {batter} scores {bat_runs} off the bat" if bat_runs > 0 else ""
        return f"No-ball by {bowler}{extra_note}, free hit coming up. {score_txt}."
    r = ball["runs_off_bat"]
    if r == 6:
        return f"SIX! {batter} launches {bowler} into the stands! {score_txt}."
    if r == 4:
        return f"FOUR! Crisp boundary by {batter} off {bowler}. {score_txt}."
    if r == 3:
        return f"Great running! {batter} picks up 3 off {bowler}. {score_txt}."
    if r == 2:
        return f"Good placement by {batter}, back for 2 off {bowler}. {score_txt}."
    if r == 1:
        return f"Single taken by {batter} off {bowler}, strike rotated. {score_txt}."
    return f"Dot ball! Tight line from {bowler} to {batter}. {score_txt}."


async def generate_ball_commentary(ball: Dict[str, Any]) -> Tuple[str, str]:
    """Generate a single crisp line of commentary from ball data ONLY."""
    facts = {
        "batting_team": ball["batting_team"],
        "bowler": ball["bowler"],
        "batter": ball["batter"],
        "over": ball["over_display"],
        "runs_off_bat": ball["runs_off_bat"],
        "extra_type": ball["extra_type"],
        "extra_runs": ball["extra_runs"],
        "total_runs": ball["total_runs"],
        "is_wicket": ball["is_wicket"],
        "wicket_type": ball["wicket_type"],
        "score_after": f"{ball['score']['runs']}/{ball['score']['wickets']} ({ball['score']['overs']})",
    }
    system = (
        "You are a crisp T20 cricket commentator. Write EXACTLY ONE lively sentence (max 22 words) "
        "describing ONLY the ball facts provided. Never invent shot angles, stadium crowd details, "
        "speeds, or stats not present in the JSON."
    )
    llm_res = await _call_llm(system, json.dumps(facts), max_tokens=60)
    if llm_res:
        text, provider = llm_res
        one_line = " ".join(text.splitlines()).strip()
        return one_line[:220], provider
    return deterministic_commentary(ball), "grounded-template"


async def moderate_chat_message(text: str) -> Tuple[bool, str]:
    """
    Return (allowed, reason). Blocks abusive, hateful, threatening, or harassing messages (HTTP 422).
    Runs fast deterministic check first, then optional LLM check when API key is configured.
    """
    cleaned = text.strip()
    if not cleaned:
        return False, "Message cannot be empty."

    if _ABUSIVE_RE.search(cleaned):
        return False, "Message blocked by moderation: abusive or harassing language detected."

    # Simple anti-spam check: excessive repeated characters (e.g. aaaaaaaaaaaa)
    if re.search(r"(.)\1{10,}", cleaned):
        return False, "Message blocked by moderation: spam pattern detected."

    if settings.gemini_api_key or settings.groq_api_key:
        system = (
            "You are a strict live cricket chat moderator. Reply ONLY with valid JSON: "
            '{"allowed": true} or {"allowed": false, "reason": "short reason"}. '
            "Block profanity, insults, slurs, harassment, threats, hate speech, or scams. "
            "Allow normal cricket banter, cheering, and match predictions."
        )
        llm_res = await _call_llm(system, f"Message: {cleaned}", max_tokens=50)
        if llm_res:
            raw, _ = llm_res
            try:
                match = re.search(r"\{.*\}", raw, re.DOTALL)
                if match:
                    parsed = json.loads(match.group(0))
                    if not parsed.get("allowed", True):
                        return False, str(parsed.get("reason") or "Abusive or inappropriate content.")
            except Exception:
                pass

    return True, "ok"


def build_match_facts(match_id: str) -> Dict[str, Any]:
    """Extract exact ground-truth stats directly from SQLite for 'Ask the match'."""
    with db_tx() as conn:
        m = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
        if not m:
            return {}
        match = dict(m)
        cycle = match["cycle"]
        balls_raw = rows_to_dicts(
            conn.execute(
                """
                SELECT * FROM balls
                WHERE match_id = ? AND cycle = ?
                ORDER BY seq ASC
                """,
                (match_id, cycle),
            ).fetchall()
        )

    inn1 = [b for b in balls_raw if b["innings"] == 1]
    inn2 = [b for b in balls_raw if b["innings"] == 2]
    s1 = compute_innings_state(inn1)
    s2 = compute_innings_state(inn2)

    # Aggregate across both innings of current cycle
    all_batters: Dict[str, Dict[str, Any]] = {}
    all_bowlers: Dict[str, Dict[str, Any]] = {}
    for inn_idx, state in ((1, s1), (2, s2)):
        team = match["team_a_short"] if inn_idx == 1 else match["team_b_short"]
        for bat in state["batters"]:
            all_batters[bat["name"]] = {**bat, "team": team, "innings": inn_idx}
        for bowl in state["bowlers"]:
            all_bowlers[bowl["name"]] = {**bowl, "team": team, "innings": inn_idx}

    top_scorer = max(all_batters.values(), key=lambda x: (x["runs"], -x["balls"]), default=None)
    top_wicket_taker = max(all_bowlers.values(), key=lambda x: (x["wickets"], -x["runs"]), default=None)

    curr_state = s1 if match["current_innings"] == 1 else s2
    curr_team = match["team_a_short"] if match["current_innings"] == 1 else match["team_b_short"]
    last_ball = balls_raw[-1] if balls_raw else None

    total_fours = sum(1 for b in balls_raw if b["runs_off_bat"] == 4)
    total_sixes = sum(1 for b in balls_raw if b["runs_off_bat"] == 6)
    total_wickets = sum(1 for b in balls_raw if b["is_wicket"])
    total_extras = sum(b["extra_runs"] for b in balls_raw)

    return {
        "match_title": match["title"],
        "venue": match["venue"],
        "cycle": cycle,
        "overs_limit": match["overs_limit"],
        "current_innings": match["current_innings"],
        "current_batting_team": curr_team,
        "current_score": f"{curr_state['runs']}/{curr_state['wickets']} ({curr_state['overs']} overs)",
        "current_run_rate": curr_state["run_rate"],
        "target": match["target"],
        "innings_1": {
            "team": match["team_a_short"],
            "runs": s1["runs"],
            "wickets": s1["wickets"],
            "overs": s1["overs"],
            "run_rate": s1["run_rate"],
            "over_runs": s1["over_runs"],
        },
        "innings_2": {
            "team": match["team_b_short"],
            "runs": s2["runs"],
            "wickets": s2["wickets"],
            "overs": s2["overs"],
            "run_rate": s2["run_rate"],
            "over_runs": s2["over_runs"],
        },
        "top_scorer": top_scorer,
        "top_wicket_taker": top_wicket_taker,
        "all_batters": list(all_batters.values()),
        "all_bowlers": list(all_bowlers.values()),
        "totals": {
            "balls_recorded": len(balls_raw),
            "fours": total_fours,
            "sixes": total_sixes,
            "wickets": total_wickets,
            "extras": total_extras,
        },
        "last_ball": {
            "seq": last_ball["seq"],
            "batter": last_ball["batter"],
            "bowler": last_ball["bowler"],
            "total_runs": last_ball["total_runs"],
            "is_wicket": bool(last_ball["is_wicket"]),
            "wicket_type": last_ball["wicket_type"],
            "extra_type": last_ball["extra_type"],
        } if last_ball else None,
    }


def _deterministic_ask(question: str, facts: Dict[str, Any]) -> str:
    q = question.lower().strip()

    if any(kw in q for kw in _UNANSWERABLE_KEYWORDS):
        return (
            "I can only answer questions from the stored live match data (scores, batters, bowlers, "
            "run rate, boundaries, wickets, and overs). I don't have data to answer that question."
        )

    if not facts or facts.get("totals", {}).get("balls_recorded", 0) == 0:
        return "No balls have been recorded in the current match cycle yet, so there are no stats to report."

    top_bat = facts.get("top_scorer")
    top_bowl = facts.get("top_wicket_taker")

    if any(k in q for k in ["top scorer", "highest scorer", "most runs", "leading run", "best batter", "best batsman"]):
        if not top_bat:
            return "There are no batting stats recorded yet."
        return (
            f"The top scorer so far is {top_bat['name']} ({top_bat['team']}) with "
            f"{top_bat['runs']} runs off {top_bat['balls']} balls "
            f"(SR {top_bat['strike_rate']}, {top_bat['fours']} fours, {top_bat['sixes']} sixes)."
        )

    if any(k in q for k in ["top bowler", "most wickets", "leading wicket", "best bowler", "highest wicket"]):
        if not top_bowl or top_bowl["wickets"] == 0:
            return "No wickets have fallen yet in the current match cycle, so no bowler leads on wickets."
        return (
            f"The leading wicket-taker is {top_bowl['name']} ({top_bowl['team']}) with "
            f"{top_bowl['wickets']} wicket(s) for {top_bowl['runs']} runs in {top_bowl['overs']} overs "
            f"(Econ {top_bowl['economy']})."
        )

    if any(k in q for k in ["run rate", "crr", "scoring rate"]):
        if facts.get("target") and facts["current_innings"] == 2:
            s2 = facts["innings_2"]
            needed = max(0, facts["target"] - s2["runs"])
            return (
                f"The current run rate is {facts['current_run_rate']} for {facts['current_batting_team']} "
                f"({facts['current_score']}), needing {needed} more to reach target {facts['target']}."
            )
        return (
            f"The current run rate for {facts['current_batting_team']} is {facts['current_run_rate']} "
            f"at {facts['current_score']}."
        )

    if any(k in q for k in ["six", "sixes", "four", "fours", "boundar"]):
        t = facts["totals"]
        return (
            f"So far in this match cycle there have been {t['fours']} fours and {t['sixes']} sixes "
            f"({t['fours'] + t['sixes']} total boundaries) across {t['balls_recorded']} deliveries."
        )

    if any(k in q for k in ["extra", "wide", "no ball", "noball"]):
        return f"There have been {facts['totals']['extras']} extra runs conceded so far in this match cycle."

    if any(k in q for k in ["target", "chase", "need"]):
        if facts.get("target"):
            s2 = facts["innings_2"]
            needed = max(0, facts["target"] - s2["runs"])
            return (
                f"The target is {facts['target']}. {facts['innings_2']['team']} is at "
                f"{s2['runs']}/{s2['wickets']} ({s2['overs']} overs) and needs {needed} more runs."
            )
        return (
            f"No target is set yet because it is still the 1st innings. "
            f"{facts['innings_1']['team']} is at {facts['innings_1']['runs']}/{facts['innings_1']['wickets']} "
            f"({facts['innings_1']['overs']} overs)."
        )

    if any(k in q for k in ["last ball", "previous ball", "recent ball", "what happened"]):
        lb = facts.get("last_ball")
        if lb:
            if lb["is_wicket"]:
                return f"Ball #{lb['seq']}: WICKET! {lb['batter']} was {lb['wicket_type']} by {lb['bowler']}."
            return f"Ball #{lb['seq']}: {lb['bowler']} to {lb['batter']} — {lb['total_runs']} run(s). Score is now {facts['current_score']}."

    if any(k in q for k in ["score", "wicket", "over", "match status", "summary"]):
        base = f"{facts['current_batting_team']} is at {facts['current_score']} (RR {facts['current_run_rate']})."
        if facts.get("target") and facts["current_innings"] == 2:
            base += f" Target: {facts['target']}."
        return base

    # Check if question names a specific batter or bowler
    for bat in facts.get("all_batters", []):
        last_name = bat["name"].split()[-1].lower()
        if last_name in q:
            return (
                f"{bat['name']} ({bat['team']}) has scored {bat['runs']} runs off {bat['balls']} balls "
                f"(SR {bat['strike_rate']}, {bat['fours']} fours, {bat['sixes']} sixes)."
            )
    for bowl in facts.get("all_bowlers", []):
        last_name = bowl["name"].split()[-1].lower()
        if last_name in q:
            return (
                f"{bowl['name']} ({bowl['team']}) has bowling figures of {bowl['wickets']}/{bowl['runs']} "
                f"in {bowl['overs']} overs (Econ {bowl['economy']})."
            )

    return (
        "I don't have stored match data to answer that specific question. "
        "Try asking about the score, top scorer, leading wicket-taker, run rate, target, extras, boundaries, or a specific player's figures."
    )


async def answer_match_question(match_id: str, question: str) -> Tuple[str, str]:
    """Answer strictly from SQLite match facts. Never invent stats; refuse unanswerable questions."""
    facts = build_match_facts(match_id)
    q_low = question.lower()
    if any(kw in q_low for kw in _UNANSWERABLE_KEYWORDS):
        return _deterministic_ask(question, facts), "grounded-guardrail"

    system = (
        "You are Krikbuzz Live's factual match analyst. Answer using ONLY the exact numbers and facts "
        "in the provided JSON. NEVER invent, estimate, or extrapolate any number, name, or external fact. "
        "If the JSON cannot answer the question, refuse politely in one sentence saying the stored match data "
        "does not contain that information. Keep answers concise (1-2 sentences)."
    )
    user = f"MATCH_FACTS_JSON:\n{json.dumps(facts)}\n\nQUESTION: {question}"
    llm_res = await _call_llm(system, user, max_tokens=120)
    if llm_res:
        return llm_res
    return _deterministic_ask(question, facts), "grounded-engine"


async def generate_innings_summary(
    match: Dict[str, Any], innings: int, innings_balls: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Generate G2 innings summary with 3 grounded highlights when an innings concludes."""
    state = compute_innings_state(innings_balls)
    team = match["team_a_short"] if innings == 1 else match["team_b_short"]
    bowling = match["team_b_short"] if innings == 1 else match["team_a_short"]

    top_bat = max(state["batters"], key=lambda x: (x["runs"], -x["balls"]), default=None)
    top_bowl = max(state["bowlers"], key=lambda x: (x["wickets"], -x["runs"]), default=None)
    best_over = max(state["over_runs"].items(), key=lambda kv: kv[1], default=None)

    highlights = [
        f"{team} finished on {state['runs']}/{state['wickets']} in {state['overs']} overs (RR {state['run_rate']})."
    ]
    if top_bat:
        highlights.append(
            f"Top batter: {top_bat['name']} scored {top_bat['runs']} ({top_bat['balls']}b, {top_bat['fours']}x4, {top_bat['sixes']}x6)."
        )
    if top_bowl:
        highlights.append(
            f"Pick of {bowling} bowlers: {top_bowl['name']} took {top_bowl['wickets']}/{top_bowl['runs']} ({top_bowl['overs']} ov)."
        )
    elif best_over:
        highlights.append(f"Biggest over: Over {best_over[0]} yielded {best_over[1]} runs.")

    while len(highlights) < 3:
        highlights.append(f"Total wickets lost: {state['wickets']} across {format_overs(state['legal_balls'])} overs.")

    summary_text = f"End of Innings {innings}: {team} posted {state['runs']}/{state['wickets']} ({state['overs']} overs)."
    source = "grounded-engine"

    if settings.gemini_api_key or settings.groq_api_key:
        payload = {
            "team": team,
            "innings": innings,
            "runs": state["runs"],
            "wickets": state["wickets"],
            "overs": state["overs"],
            "run_rate": state["run_rate"],
            "top_batter": top_bat,
            "top_bowler": top_bowl,
            "biggest_over": best_over,
        }
        system = (
            "Summarize this completed cricket innings in JSON with keys "
            '{"summary": "1 sentence", "highlights": ["h1", "h2", "h3"]}. '
            "Use ONLY the numbers provided. Do not invent facts."
        )
        llm_res = await _call_llm(system, json.dumps(payload), max_tokens=180)
        if llm_res:
            raw, provider = llm_res
            try:
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    if isinstance(parsed.get("highlights"), list) and len(parsed["highlights"]) == 3:
                        summary_text = str(parsed.get("summary") or summary_text)
                        highlights = [str(x) for x in parsed["highlights"]]
                        source = provider
            except Exception:
                pass

    return {
        "innings": innings,
        "team": team,
        "summary_text": summary_text,
        "highlights": highlights[:3],
        "source": source,
    }
