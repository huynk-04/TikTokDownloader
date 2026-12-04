import argparse
import json
import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib import error, request

from rotate_proxies import (
    DEFAULT_KEYS_FILE,
    DEFAULT_SERVER_URL,
    DEFAULT_SETTINGS,
    get_ip_via_proxy,
    load_keys,
    load_proxies,
    mask_proxy,
    rotate_one,
)


@dataclass
class ProxyLane:
    idx: int
    proxy_url: str
    api_key: str
    masked: str
    current_ip: str | None = None
    requests_on_ip: int = 0
    consecutive_fails: int = 0
    last_rotate_at: float = 0.0
    cooldown_until: float = 0.0
    in_flight: int = 0
    rotating: bool = False
    rotations: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def can_accept(self, now: float) -> bool:
        return (
            not self.rotating
            and self.in_flight == 0
            and now >= self.cooldown_until
        )


def call_info_api(server_url: str, target: str, proxy_url: str, timeout: int = 60) -> tuple[bool, str, float]:
    t0 = time.perf_counter()
    req = request.Request(
        f"{server_url.rstrip('/')}/tiktok/info",
        data=json.dumps(
            {"unique_id": target, "proxy": proxy_url, "source": False}
        ).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        elapsed = time.perf_counter() - t0
        data = body.get("data") or {}
        if isinstance(data, dict) and data.get("unique_id"):
            return True, data["unique_id"], elapsed
        return False, body.get("message") or "empty data", elapsed
    except error.HTTPError as exc:
        return False, f"HTTP {exc.code}", time.perf_counter() - t0
    except Exception as exc:
        return False, str(exc), time.perf_counter() - t0


def rotate_lane_background(
    lane: ProxyLane,
    server_url: str,
    cooldown_sec: int,
    reason: str,
) -> None:
    try:
        now = time.monotonic()
        wait_cooldown = max(0.0, (lane.last_rotate_at + cooldown_sec) - now)
        if wait_cooldown > 0:
            print(
                f"[Lane {lane.idx}] {lane.masked} queued for rotation ({reason}); "
                f"waiting {wait_cooldown:.0f}s cooldown..."
            )
            time.sleep(wait_cooldown)

        print(f"[Lane {lane.idx}] {lane.masked} rotating IP ({reason})...")
        lane.last_rotate_at = time.monotonic()
        res = rotate_one(
            lane.idx,
            lane.proxy_url,
            lane.api_key,
            initial_wait=12,
            server_url=server_url,
            skip_ip_check=True,
        )
        with lane.lock:
            lane.rotations += 1
            if res.get("changed"):
                lane.current_ip = res["new_ip"]
                lane.requests_on_ip = 0
                lane.consecutive_fails = 0
                lane.cooldown_until = 0.0
                print(
                    f"[Lane {lane.idx}] {lane.masked} rotated OK: "
                    f"{res['old_ip']} -> {res['new_ip']} ({res['server_reset']})"
                )
            else:
                # SAME_IP or failed: wait only until 60s has elapsed since last_rotate_at
                lane.current_ip = res.get("new_ip") or lane.current_ip
                lane.consecutive_fails = 0
                lane.cooldown_until = lane.last_rotate_at + cooldown_sec
                rem = max(0.0, lane.cooldown_until - time.monotonic())
                print(
                    f"[Lane {lane.idx}] {lane.masked} got SAME_IP/fail ({res.get('new_ip')}); "
                    f"next rotate allowed in {rem:.0f}s (60s from last rotate)"
                )
    finally:
        with lane.lock:
            lane.rotating = False


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Smart multi-lane crawler with per-lane request caps, failure rotation, and SAME_IP skip."
    )
    parser.add_argument("input_file", type=Path, help="File with creator URLs/handles (one per line)")
    parser.add_argument("--server-url", default=DEFAULT_SERVER_URL)
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    parser.add_argument("--keys-file", type=Path, default=DEFAULT_KEYS_FILE)
    parser.add_argument(
        "--max-reqs-per-ip",
        type=int,
        default=0,
        help="Optional cap to rotate lane after N requests (0 = disabled, rotate on failure only)",
    )
    parser.add_argument("--fail-threshold", type=int, default=2, help="Rotate lane after N consecutive failures")
    parser.add_argument("--max-target-retries", type=int, default=2, help="Retries per creator on other lanes")
    parser.add_argument("--cooldown", type=int, default=60, help="Min seconds between two rotate calls (default: 60)")
    args = parser.parse_args()

    targets = [
        line.strip()
        for line in args.input_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    proxies = load_proxies(args.settings)
    keys = load_keys(args.keys_file)
    if len(keys) < len(proxies):
        raise SystemExit("Not enough rotation keys for configured proxies.")

    lanes = [
        ProxyLane(
            idx=i,
            proxy_url=p,
            api_key=k,
            masked=mask_proxy(p),
            current_ip=get_ip_via_proxy(p),
        )
        for i, (p, k) in enumerate(zip(proxies, keys), 1)
    ]
    print(f"Loaded {len(targets)} creators across {len(lanes)} proxy lanes:")
    for lane in lanes:
        print(f"  Lane {lane.idx}: {lane.masked} (initial IP: {lane.current_ip})")

    task_q: queue.Queue[tuple[int, str, int]] = queue.Queue()
    for idx, t in enumerate(targets, 1):
        task_q.put((idx, t, 0))

    results: list[dict] = []
    results_lock = threading.Lock()
    stop_event = threading.Event()
    t_start = time.perf_counter()

    def trigger_rotation(lane: ProxyLane, reason: str) -> None:
        with lane.lock:
            if lane.rotating:
                return
            lane.rotating = True
        threading.Thread(
            target=rotate_lane_background,
            args=(lane, args.server_url, args.cooldown, reason),
            daemon=True,
        ).start()

    def worker(lane: ProxyLane) -> None:
        while not stop_event.is_set():
            now = time.monotonic()
            with lane.lock:
                ready = lane.can_accept(now)
                if not ready and not lane.rotating and now >= lane.cooldown_until and lane.cooldown_until > 0:
                    pass
            if not ready:
                # If lane was parked due to SAME_IP and cooldown just expired, rotate it
                with lane.lock:
                    if not lane.rotating and lane.cooldown_until > 0 and time.monotonic() >= lane.cooldown_until:
                        lane.cooldown_until = 0.0
                        need_retry_rotate = True
                    else:
                        need_retry_rotate = False
                if need_retry_rotate:
                    trigger_rotation(lane, "retry after SAME_IP cooldown")
                time.sleep(0.3)
                continue

            try:
                item_idx, target, attempt = task_q.get(timeout=0.5)
            except queue.Empty:
                if task_q.unfinished_tasks == 0:
                    return
                continue

            with lane.lock:
                lane.in_flight += 1

            ok, detail, elapsed = call_info_api(args.server_url, target, lane.proxy_url)

            should_rotate_reason = ""
            with lane.lock:
                lane.in_flight -= 1
                lane.requests_on_ip += 1
                if ok:
                    lane.consecutive_fails = 0
                    if (
                        args.max_reqs_per_ip > 0
                        and lane.requests_on_ip >= args.max_reqs_per_ip
                    ):
                        should_rotate_reason = f"reached {lane.requests_on_ip} reqs"
                else:
                    lane.consecutive_fails += 1
                    if lane.consecutive_fails >= args.fail_threshold:
                        should_rotate_reason = f"{lane.consecutive_fails} fail(s): {detail}"

            if ok:
                with results_lock:
                    results.append({"idx": item_idx, "input": target, "ok": True, "sec": elapsed, "lane": lane.idx})
            elif attempt < args.max_target_retries:
                task_q.put((item_idx, target, attempt + 1))
            else:
                with results_lock:
                    results.append({"idx": item_idx, "input": target, "ok": False, "sec": elapsed, "error": detail, "lane": lane.idx})

            task_q.task_done()
            if should_rotate_reason:
                trigger_rotation(lane, should_rotate_reason)

    threads = [threading.Thread(target=worker, args=(lane,), daemon=True) for lane in lanes]
    for th in threads:
        th.start()

    task_q.join()
    stop_event.set()
    for th in threads:
        th.join(timeout=2)

    total_sec = time.perf_counter() - t_start
    ok_count = sum(1 for r in results if r["ok"])
    fail_rows = [r for r in results if not r["ok"]]
    print("\n=== SUMMARY ===")
    print(f"TOTAL: {len(results)} | OK: {ok_count} | FAIL: {len(fail_rows)} | WALL_SEC: {total_sec:.2f}s")
    for lane in lanes:
        print(f"  Lane {lane.idx}: rotations={lane.rotations}, final_ip={lane.current_ip}")
    if fail_rows:
        print("FAILED ITEMS (after retries):")
        for r in sorted(fail_rows, key=lambda x: x["idx"])[:20]:
            print(f"  #{r['idx']} {r['input']} -> {r.get('error')}")


if __name__ == "__main__":
    main()
