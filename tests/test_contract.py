import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
import websockets


class TestContractIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmpdir.name, "test.db")
        cls.port = 8765
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.ws_url = f"ws://127.0.0.1:{cls.port}/ws"

        env = os.environ.copy()
        env["DATABASE_PATH"] = cls.db_path
        env["SIM_ENABLED"] = "false"  # Deterministic control via admin /simulate
        env["GEMINI_API_KEY"] = ""
        env["GROQ_API_KEY"] = ""
        env["REDIS_URL"] = ""

        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(cls.port)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Wait for server ready
        for _ in range(50):
            try:
                r = httpx.get(f"{cls.base_url}/api/health", timeout=1.0)
                if r.status_code == 200:
                    return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("Server failed to start for contract tests")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()
        cls.tmpdir.cleanup()

    def test_01_health_and_matches(self):
        r = httpx.get(f"{self.base_url}/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"status": "ok"})

        m = httpx.get(f"{self.base_url}/api/matches")
        self.assertEqual(m.status_code, 200)
        ids = [x["id"] for x in m.json()["matches"]]
        self.assertIn("demo", ids)

    def test_02_auth_rbac_and_simulate(self):
        # Signup always gets fan role
        s = httpx.post(
            f"{self.base_url}/api/auth/signup",
            json={"email": "testfan@example.com", "password": "Password123", "name": "Test Fan"},
        )
        self.assertEqual(s.status_code, 201)
        fan_token = s.json()["token"]
        self.assertEqual(s.json()["user"]["role"], "fan")

        # Duplicate signup rejected
        dup = httpx.post(
            f"{self.base_url}/api/auth/signup",
            json={"email": "testfan@example.com", "password": "Password123", "name": "Test Fan"},
        )
        self.assertEqual(dup.status_code, 409)

        # Unauthenticated simulate -> 401
        r_noauth = httpx.post(f"{self.base_url}/api/matches/demo/simulate")
        self.assertEqual(r_noauth.status_code, 401)

        # Fan simulate -> 403
        r_fan = httpx.post(
            f"{self.base_url}/api/matches/demo/simulate",
            headers={"Authorization": f"Bearer {fan_token}"},
        )
        self.assertEqual(r_fan.status_code, 403)

        # Admin login -> 200 and simulate allowed
        a = httpx.post(
            f"{self.base_url}/api/auth/login",
            json={"email": "admin@krikbuzz.live", "password": "Admin@12345"},
        )
        self.assertEqual(a.status_code, 200)
        admin_token = a.json()["token"]
        self.assertEqual(a.json()["user"]["role"], "admin")

        # Predict Over 1 BEFORE any ball is bowled
        pred = httpx.post(
            f"{self.base_url}/api/matches/demo/predictions",
            headers={"Authorization": f"Bearer {fan_token}"},
            json={"innings": 1, "over": 1, "bucket": "6-10"},
        )
        self.assertEqual(pred.status_code, 201)

        # Double prediction for same over -> 409
        pred_dup = httpx.post(
            f"{self.base_url}/api/matches/demo/predictions",
            headers={"Authorization": f"Bearer {fan_token}"},
            json={"innings": 1, "over": 1, "bucket": "11+"},
        )
        self.assertEqual(pred_dup.status_code, 409)

        # Emit 1 ball via admin
        sim1 = httpx.post(
            f"{self.base_url}/api/matches/demo/simulate",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"action": "ball", "count": 1},
        )
        self.assertEqual(sim1.status_code, 200)
        self.assertEqual(sim1.json()["balls"][0]["seq"], 1)

        # Now Over 1 is LOCKED for new predictions
        login2 = httpx.post(
            f"{self.base_url}/api/auth/signup",
            json={"email": "latefan@example.com", "password": "Password123", "name": "Late Fan"},
        )
        late_token = login2.json()["token"]
        locked = httpx.post(
            f"{self.base_url}/api/matches/demo/predictions",
            headers={"Authorization": f"Bearer {late_token}"},
            json={"innings": 1, "over": 1, "bucket": "0-5"},
        )
        self.assertEqual(locked.status_code, 409)

        # Emit 10 more balls to finish over 1 cleanly even with wides/noballs
        httpx.post(
            f"{self.base_url}/api/matches/demo/simulate",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"action": "ball", "count": 10},
        )

        # Balls replay endpoint since=3 returns seq 4..11 in order
        balls_res = httpx.get(f"{self.base_url}/api/matches/demo/balls?since=3")
        self.assertEqual(balls_res.status_code, 200)
        seqs = [b["seq"] for b in balls_res.json()["balls"]]
        self.assertEqual(seqs, list(range(4, 12)))

        # Leaderboard now has scored entry for Test Fan
        lb = httpx.get(f"{self.base_url}/api/matches/demo/leaderboard")
        self.assertEqual(lb.status_code, 200)
        self.assertTrue(len(lb.json()["leaderboard"]) >= 1)

    def test_03_chat_rate_limit_and_moderation(self):
        s = httpx.post(
            f"{self.base_url}/api/auth/signup",
            json={"email": "chatter@example.com", "password": "Password123", "name": "Chatter"},
        )
        token = s.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Moderation blocks abuse with HTTP 422
        abuse = httpx.post(
            f"{self.base_url}/api/matches/demo/chat",
            headers=headers,
            json={"text": "You are a total idiot and bastard!"},
        )
        self.assertEqual(abuse.status_code, 422)

        # Next 4 allowed messages (total 5 counted in window)
        statuses = []
        for i in range(5):
            r = httpx.post(
                f"{self.base_url}/api/matches/demo/chat",
                headers=headers,
                json={"text": f"Go India! Cheering #{i}"},
            )
            statuses.append(r.status_code)
        self.assertEqual(statuses[:4], [201, 201, 201, 201])
        self.assertEqual(statuses[4], 429)

    def test_04_ask_the_match_grounded_and_refusal(self):
        q1 = httpx.post(f"{self.base_url}/api/matches/demo/ask", json={"question": "Who is the top scorer?"})
        self.assertEqual(q1.status_code, 200)
        self.assertIn("runs", q1.json()["answer"].lower())

        q_refuse = httpx.post(
            f"{self.base_url}/api/matches/demo/ask",
            json={"question": "What is the weather forecast tomorrow in London?"},
        )
        self.assertEqual(q_refuse.status_code, 200)
        self.assertIn("don't have data", q_refuse.json()["answer"].lower())

    def test_05_websocket_replay_in_order(self):
        async def run():
            async with websockets.connect(f"{self.ws_url}?matchId=demo&since=5") as ws:
                replayed = []
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                    if msg["type"] == "ball":
                        replayed.append(msg["seq"])
                    elif msg["type"] == "replay_complete":
                        break
                self.assertEqual(replayed, list(range(6, 12)))

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
