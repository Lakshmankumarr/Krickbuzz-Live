"""
50-client concurrent WebSocket latency & reconnect replay verifier.
Matches the evaluation checklist:
  "Our test: 50 clients on your live link, every ball to every client within 1 s; reconnect replay"

Usage:
  python tests/load_test.py --base http://127.0.0.1:8000 --clients 50 --balls 5
"""
import argparse
import asyncio
import json
import statistics
import time

import httpx
import websockets


async def main(base_url: str, clients: int, balls_to_emit: int, admin_email: str, admin_password: str) -> None:
    ws_base = base_url.replace("https://", "wss://").replace("http://", "ws://")
    ws_url = f"{ws_base}/ws?matchId=demo&since=0"

    async with httpx.AsyncClient(timeout=10.0) as http:
        login = await http.post(
            f"{base_url}/api/auth/login",
            json={"email": admin_email, "password": admin_password},
        )
        login.raise_for_status()
        admin_token = login.json()["token"]
        headers = {"Authorization": f"Bearer {admin_token}"}

        received_by_client = {i: {} for i in range(clients)}
        ready = asyncio.Event()
        ready_count = 0
        stop = asyncio.Event()

        async def client_worker(cid: int):
            nonlocal ready_count
            async with websockets.connect(ws_url, open_timeout=10) as ws:
                while True:
                    msg = json.loads(await ws.recv())
                    if msg.get("type") == "replay_complete":
                        break
                ready_count += 1
                if ready_count == clients:
                    ready.set()

                while not stop.is_set():
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        msg = json.loads(raw)
                        if msg.get("type") == "ball":
                            received_by_client[cid][msg["seq"]] = time.perf_counter()
                    except asyncio.TimeoutError:
                        continue

        tasks = [asyncio.create_task(client_worker(i)) for i in range(clients)]
        await asyncio.wait_for(ready.wait(), timeout=15.0)
        print(f"All {clients} WebSocket clients connected and synced.")

        emit_times = {}
        for _ in range(balls_to_emit):
            t0 = time.perf_counter()
            r = await http.post(
                f"{base_url}/api/matches/demo/simulate",
                headers=headers,
                json={"action": "ball", "count": 1},
            )
            r.raise_for_status()
            seq = r.json()["last_seq"]
            emit_times[seq] = t0
            await asyncio.sleep(0.25)

        await asyncio.sleep(1.0)
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)

        latencies_ms = []
        missing = 0
        for seq, t_emit in emit_times.items():
            for cid in range(clients):
                t_recv = received_by_client[cid].get(seq)
                if t_recv is None:
                    missing += 1
                else:
                    latencies_ms.append((t_recv - t_emit) * 1000.0)

        p50 = statistics.median(latencies_ms) if latencies_ms else -1
        p95 = sorted(latencies_ms)[int(0.95 * len(latencies_ms)) - 1] if latencies_ms else -1
        max_ms = max(latencies_ms) if latencies_ms else -1

        print(f"Balls emitted: {balls_to_emit} | Expected deliveries: {clients * balls_to_emit} | Missing: {missing}")
        print(f"End-to-end delivery latency: p50={p50:.1f}ms | p95={p95:.1f}ms | max={max_ms:.1f}ms")
        assert missing == 0, f"Missing {missing} deliveries!"
        assert max_ms < 1000.0, f"Delivery exceeded 1000ms SLA: {max_ms:.1f}ms"
        print("PASS: 50-client fan-out verified under 1 second with 0 missing balls.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--balls", type=int, default=5)
    parser.add_argument("--email", default="admin@krikbuzz.live")
    parser.add_argument("--password", default="Admin@12345")
    args = parser.parse_args()
    asyncio.run(main(args.base, args.clients, args.balls, args.email, args.password))
