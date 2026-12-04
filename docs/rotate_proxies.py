import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from curl_cffi import requests

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS = ROOT / "Volume" / "settings.json"
DEFAULT_KEYS_FILE = ROOT / "docs" / "key proxy.rtf"
DEFAULT_SERVER_URL = "http://127.0.0.1:5555"
ROTATE_URL_TEMPLATE = "https://proxyxoay.net/api/rotating-proxy/change-key-ip/{key}"
UUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
AUTH_MASK_PATTERN = re.compile(r"(://)([^/@\s]+)@")


def mask_proxy(proxy_url: str) -> str:
    return AUTH_MASK_PATTERN.sub(r"\1***:***@", proxy_url)


def mask_key(api_key: str) -> str:
    if len(api_key) <= 8:
        return "***"
    return f"{api_key[:4]}...{api_key[-4:]}"


def load_proxies(settings_path: Path) -> list[str]:
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    raw = data.get("proxy_tiktok")
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [item.strip() for item in raw if isinstance(item, str) and item.strip()]
    return []


def load_keys(keys_path: Path) -> list[str]:
    text = keys_path.read_text(encoding="utf-8", errors="ignore")
    return list(dict.fromkeys(UUID_PATTERN.findall(text)))


def get_ip_via_proxy(proxy_url: str, timeout: int = 10) -> str | None:
    try:
        res = requests.get(
            "https://api.ipify.org?format=json",
            proxy=proxy_url,
            timeout=timeout,
            verify=False,
        )
        if res.status_code == 200:
            return res.json().get("ip")
    except Exception:
        pass
    return None


def reset_server_session(server_url: str, proxy_url: str) -> str:
    if not server_url:
        return "skipped"
    try:
        res = requests.post(
            f"{server_url.rstrip('/')}/proxy/reset",
            json={"proxy": proxy_url},
            timeout=5,
        )
        if res.status_code == 200:
            closed = res.json().get("closed", 0)
            return f"reset({closed})"
        return f"http_{res.status_code}"
    except Exception:
        return "server_offline"


def rotate_one(
    idx: int,
    proxy_url: str,
    api_key: str,
    initial_wait: int = 8,
    max_retries: int = 8,
    retry_delay: int = 3,
    server_url: str = DEFAULT_SERVER_URL,
    known_old_ip: str | None = None,
    skip_ip_check: bool = False,
) -> dict:
    masked_p = mask_proxy(proxy_url)
    masked_k = mask_key(api_key)

    old_ip = None if skip_ip_check else (known_old_ip or get_ip_via_proxy(proxy_url))
    try:
        resp = requests.get(ROTATE_URL_TEMPLATE.format(key=api_key), timeout=15)
        rotate_ok = resp.status_code == 200
        rotate_msg = resp.text.strip()[:200]
    except Exception as exc:
        return {
            "idx": idx,
            "proxy": masked_p,
            "key": masked_k,
            "ok": False,
            "changed": False,
            "old_ip": old_ip,
            "new_ip": None,
            "msg": f"rotate request failed: {exc}",
            "server_reset": "skipped",
        }

    if not rotate_ok:
        return {
            "idx": idx,
            "proxy": masked_p,
            "key": masked_k,
            "ok": False,
            "changed": False,
            "old_ip": old_ip,
            "new_ip": None,
            "msg": f"HTTP {resp.status_code}: {rotate_msg}",
            "server_reset": "skipped",
        }

    if initial_wait > 0:
        time.sleep(initial_wait)

    if skip_ip_check:
        reset_status = reset_server_session(server_url, proxy_url)
        return {
            "idx": idx,
            "proxy": masked_p,
            "key": masked_k,
            "ok": True,
            "changed": True,
            "old_ip": old_ip,
            "new_ip": None,
            "msg": rotate_msg,
            "server_reset": reset_status,
        }

    new_ip = None
    for _ in range(max_retries):
        new_ip = get_ip_via_proxy(proxy_url)
        if new_ip and new_ip != old_ip:
            break
        time.sleep(retry_delay)

    reset_status = reset_server_session(server_url, proxy_url)
    changed = bool(new_ip and new_ip != old_ip)
    return {
        "idx": idx,
        "proxy": masked_p,
        "key": masked_k,
        "ok": bool(new_ip),
        "changed": changed,
        "old_ip": old_ip,
        "new_ip": new_ip,
        "msg": rotate_msg,
        "server_reset": reset_status,
    }


def rotate_with_same_ip_retry(
    idx: int,
    proxy_url: str,
    api_key: str,
    initial_wait: int = 8,
    max_retries: int = 8,
    retry_delay: int = 3,
    server_url: str = DEFAULT_SERVER_URL,
    retry_same_ip: bool = True,
    cooldown: int = 62,
) -> dict:
    """Rotate a single proxy; if provider returns SAME_IP, wait cooldown and retry once for this proxy only."""
    t_call = time.monotonic()
    result = rotate_one(
        idx,
        proxy_url,
        api_key,
        initial_wait=initial_wait,
        max_retries=max_retries,
        retry_delay=retry_delay,
        server_url=server_url,
    )
    if result["ok"] and not result["changed"] and retry_same_ip:
        elapsed = time.monotonic() - t_call
        wait_sec = max(0.0, cooldown - elapsed)
        print(
            f"[{idx}] {result['proxy']} returned SAME_IP ({result['new_ip']}); "
            f"waiting {wait_sec:.0f}s cooldown to retry this proxy only..."
        )
        if wait_sec > 0:
            time.sleep(wait_sec)
        result = rotate_one(
            idx,
            proxy_url,
            api_key,
            initial_wait=initial_wait,
            max_retries=max_retries,
            retry_delay=retry_delay,
            server_url=server_url,
            known_old_ip=result["new_ip"] or result["old_ip"],
        )
    return result


def parse_indices(raw: str | None, total: int) -> list[int]:
    if not raw:
        return list(range(1, total + 1))
    selected = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        idx = int(part)
        if idx < 1 or idx > total:
            raise SystemExit(f"Proxy index {idx} out of range (1..{total})")
        if idx not in selected:
            selected.append(idx)
    return selected


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Rotate IP for configured TikTok proxies concurrently (with per-proxy SAME_IP retry)."
    )
    parser.add_argument("--settings", type=Path, default=DEFAULT_SETTINGS)
    parser.add_argument("--keys-file", type=Path, default=DEFAULT_KEYS_FILE)
    parser.add_argument("--server-url", default=DEFAULT_SERVER_URL)
    parser.add_argument(
        "--index",
        default="",
        help="Comma-separated 1-based proxy indices to rotate (e.g. '1' or '1,3'). Default: all",
    )
    parser.add_argument("--wait", type=int, default=8, help="Initial wait after rotate API (s)")
    parser.add_argument("--retries", type=int, default=8, help="IP check attempts")
    parser.add_argument("--retry-delay", type=int, default=3, help="Delay between IP checks (s)")
    parser.add_argument(
        "--no-retry-same-ip",
        action="store_true",
        help="Do not wait cooldown and retry individually when a proxy returns SAME_IP",
    )
    parser.add_argument(
        "--cooldown",
        type=int,
        default=62,
        help="Cooldown seconds before retrying a proxy that returned SAME_IP (default: 62)",
    )
    args = parser.parse_args()

    proxies = load_proxies(args.settings)
    keys = load_keys(args.keys_file)
    if not proxies:
        raise SystemExit(f"No proxy_tiktok found in {args.settings}")
    if len(keys) < len(proxies):
        raise SystemExit(
            f"Found {len(keys)} key(s) in {args.keys_file}, but {len(proxies)} proxies in {args.settings}"
        )

    indices = parse_indices(args.index, len(proxies))
    print(f"Rotating {len(indices)} proxy/proxies: {indices}...")
    results = []
    with ThreadPoolExecutor(max_workers=len(indices)) as ex:
        futures = [
            ex.submit(
                rotate_with_same_ip_retry,
                idx,
                proxies[idx - 1],
                keys[idx - 1],
                args.wait,
                args.retries,
                args.retry_delay,
                args.server_url,
                not args.no_retry_same_ip,
                args.cooldown,
            )
            for idx in indices
        ]
        for fut in as_completed(futures):
            results.append(fut.result())

    for r in sorted(results, key=lambda x: x["idx"]):
        status = "CHANGED" if r.get("changed") else ("SAME_IP" if r["ok"] else "FAILED")
        print(
            f"[{r['idx']}] {r['proxy']} (key {r['key']}): {status} | "
            f"{r['old_ip']} -> {r['new_ip']} | pool={r['server_reset']} | api={r['msg']}"
        )


if __name__ == "__main__":
    main()
