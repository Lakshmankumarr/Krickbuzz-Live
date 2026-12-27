import asyncio
import unittest

from app.ai import _ABUSIVE_RE, _UNANSWERABLE_KEYWORDS, deterministic_commentary
from app.cricket import (
    calc_run_rate,
    compute_innings_state,
    format_overs,
    runs_to_bucket,
    score_prediction_points,
)
from app.security import create_access_token, decode_access_token, hash_password, verify_password


class TestCricketUnit(unittest.TestCase):
    def test_format_overs_legal_balls_only(self):
        self.assertEqual(format_overs(0), "0.0")
        self.assertEqual(format_overs(5), "0.5")
        self.assertEqual(format_overs(6), "1.0")
        self.assertEqual(format_overs(14), "2.2")

    def test_run_rate(self):
        self.assertEqual(calc_run_rate(0, 0), 0.0)
        self.assertEqual(calc_run_rate(12, 6), 12.0)
        self.assertEqual(calc_run_rate(15, 10), 9.0)

    def test_compute_innings_state_ignores_wides_for_overs(self):
        balls = [
            {"over_number": 1, "is_legal": 1, "extra_type": None, "runs_off_bat": 4, "total_runs": 4, "is_wicket": 0, "batter": "A", "bowler": "X"},
            {"over_number": 1, "is_legal": 0, "extra_type": "wide", "runs_off_bat": 0, "total_runs": 1, "is_wicket": 0, "batter": "A", "bowler": "X"},
            {"over_number": 1, "is_legal": 0, "extra_type": "noball", "runs_off_bat": 1, "total_runs": 2, "is_wicket": 0, "batter": "A", "bowler": "X"},
            {"over_number": 1, "is_legal": 1, "extra_type": None, "runs_off_bat": 0, "total_runs": 0, "is_wicket": 1, "batter": "A", "bowler": "X"},
        ]
        state = compute_innings_state(balls)
        self.assertEqual(state["runs"], 7)
        self.assertEqual(state["wickets"], 1)
        self.assertEqual(state["legal_balls"], 2)
        self.assertEqual(state["overs"], "0.2")
        self.assertEqual(state["over_runs"][1], 7)
        # Wide does not count as ball faced by batter; noball & legal balls do
        self.assertEqual(state["batters"][0]["balls"], 3)
        self.assertEqual(state["batters"][0]["runs"], 5)

    def test_prediction_bucket_scoring(self):
        self.assertEqual(runs_to_bucket(0), "0-5")
        self.assertEqual(runs_to_bucket(5), "0-5")
        self.assertEqual(runs_to_bucket(6), "6-10")
        self.assertEqual(runs_to_bucket(10), "6-10")
        self.assertEqual(runs_to_bucket(11), "11+")

        self.assertEqual(score_prediction_points("0-5", 4), 10)
        self.assertEqual(score_prediction_points("0-5", 8), 3)
        self.assertEqual(score_prediction_points("0-5", 14), 0)
        self.assertEqual(score_prediction_points("6-10", 12), 3)
        self.assertEqual(score_prediction_points("11+", 15), 10)

    def test_security_password_and_jwt(self):
        h = hash_password("Secret@123")
        self.assertTrue(verify_password("Secret@123", h))
        self.assertFalse(verify_password("WrongPassword", h))

        token = create_access_token({"id": 7, "email": "u@example.com", "name": "Fan", "role": "fan"})
        payload = decode_access_token(token)
        self.assertEqual(payload["sub"], "7")
        self.assertEqual(payload["role"], "fan")

    def test_moderation_and_commentary(self):
        self.assertIsNotNone(_ABUSIVE_RE.search("you are an idiot"))
        self.assertIsNone(_ABUSIVE_RE.search("What a massive six by Kohli!"))
        self.assertIn("weather", _UNANSWERABLE_KEYWORDS)

        ball = {
            "batting_team": "IND",
            "batter": "V. Kohli",
            "bowler": "M. Starc",
            "runs_off_bat": 6,
            "total_runs": 6,
            "extra_type": None,
            "is_wicket": False,
            "wicket_type": None,
            "score": {"runs": 42, "wickets": 1, "overs": "3.2"},
        }
        line = deterministic_commentary(ball)
        self.assertIn("SIX!", line)
        self.assertIn("V. Kohli", line)
        self.assertIn("42/1", line)


if __name__ == "__main__":
    unittest.main()
