import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI

from src.application.main_server import APIServer
from src.extract import Extractor
from src.interface.comment_tiktok import CommentTikTok, ReplyTikTok
from src.interface.template import API
from src.storage.manager import RecordManager
from src.tools.session import ProxySessionPool


async def _post_json(app: FastAPI, path: str, payload: dict) -> tuple[int, dict]:
    body_bytes = json.dumps(payload).encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body_bytes)).encode("ascii")),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent = False
    status_code = 500
    response_chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
        elif message["type"] == "http.response.body":
            response_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, json.loads(b"".join(response_chunks).decode("utf-8"))


def _make_fake_params(pool: ProxySessionPool | None = None, default_proxy: str = "http://default-proxy:8000"):
    return SimpleNamespace(
        headers={},
        headers_tiktok={},
        logger=SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
        ),
        douyin_params=SimpleNamespace(sign_url=lambda *a, **k: "a=1"),
        tiktok_params=SimpleNamespace(sign_url=lambda *a, **k: "a=1"),
        console=SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
            print=lambda *a, **k: None,
        ),
        max_retry=0,
        timeout=5,
        max_pages=5,
        client=None,
        client_tiktok=None,
        impersonate="chrome136",
        impersonate_tiktok="chrome136",
        user_agent="UA",
        user_agent_tiktok="UA",
        date_format="%Y-%m-%d %H:%M:%S",
        CLEANER=SimpleNamespace(filter_name=lambda n, d="Data": n or d),
        download=False,
        original_quality=False,
        proxy_pool=pool or ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5),
        get_next_proxy=lambda tiktok=False: default_proxy,
    )


def _make_api_server(fake_params) -> APIServer:
    server = APIServer.__new__(APIServer)
    API.init_progress_object(True)
    server.parameter = fake_params
    server.console = fake_params.console
    server.logger = fake_params.logger
    server.extractor = Extractor(fake_params)
    server.record = RecordManager()
    server.server = FastAPI()
    server.setup_routes()
    return server


def _make_http_response(payload: dict):
    return SimpleNamespace(
        url="https://www.tiktok.com/api/comment/list/",
        status_code=200,
        headers={"content-type": "application/json"},
        raise_for_status=lambda: None,
        json=lambda: payload,
    )


class TestTikTokCommentAPI(unittest.IsolatedAsyncioTestCase):
    async def test_tiktok_comment_source_per_request_proxy_and_pages(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        fake_params = _make_fake_params(pool=pool)
        server = _make_api_server(fake_params)

        raw_payload = {
            "status_code": 0,
            "comments": [
                {
                    "cid": "7001",
                    "text": "nice video",
                    "create_time": 1700000000,
                    "digg_count": 5,
                    "reply_comment_total": 1,
                    "reply_id": "0",
                    "reply_to_reply_id": "0",
                    "user": {
                        "uid": "123",
                        "sec_uid": "sec_123",
                        "unique_id": "alice",
                        "nickname": "Alice",
                        "signature": "",
                    },
                }
            ],
            "cursor": 20,
            "has_more": 1,
            "total": 50,
        }
        fake_session = SimpleNamespace(
            get=AsyncMock(return_value=_make_http_response(raw_payload)),
            close=AsyncMock(),
        )
        acquire_spy = AsyncMock(return_value=fake_session)

        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", acquire_spy),
            patch.object(RecordManager, "run", side_effect=AssertionError("Must not write to disk in server mode")),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/comment",
                {
                    "detail_id": "7588888888888888888",
                    "proxy": "http://req-proxy:8080",
                    "source": True,
                    "pages": 1,
                    "count": 20,
                },
            )

        self.assertEqual(status_code, 200)
        self.assertEqual(body["data"], raw_payload)
        self.assertEqual(body["data"]["cursor"], 20)
        self.assertEqual(body["data"]["has_more"], 1)
        self.assertEqual(body["data"]["total"], 50)
        fake_session.get.assert_awaited_once()
        acquire_spy.assert_awaited_once_with(
            "http://req-proxy:8080",
            "chrome136",
            timeout=5,
        )

    async def test_tiktok_reply_source_per_request_proxy(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        fake_params = _make_fake_params(pool=pool)
        server = _make_api_server(fake_params)

        raw_payload = {
            "status_code": 0,
            "comments": [
                {
                    "cid": "8001",
                    "text": "thanks!",
                    "create_time": 1700000100,
                    "digg_count": 2,
                    "reply_comment_total": 0,
                    "reply_id": "7001",
                    "reply_to_reply_id": "0",
                    "user": {
                        "uid": "456",
                        "sec_uid": "sec_456",
                        "unique_id": "bob",
                        "nickname": "Bob",
                        "signature": "",
                    },
                }
            ],
            "cursor": 10,
            "has_more": 1,
            "total": 15,
        }
        fake_session = SimpleNamespace(
            get=AsyncMock(return_value=_make_http_response(raw_payload)),
            close=AsyncMock(),
        )
        acquire_spy = AsyncMock(return_value=fake_session)

        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", acquire_spy),
            patch.object(RecordManager, "run", side_effect=AssertionError("Must not write to disk in server mode")),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/reply",
                {
                    "detail_id": "7588888888888888888",
                    "comment_id": "7001",
                    "proxy": "http://req-proxy:8080",
                    "source": True,
                    "pages": 1,
                    "count": 10,
                },
            )

        self.assertEqual(status_code, 200)
        self.assertEqual(body["data"], raw_payload)
        self.assertEqual(body["data"]["cursor"], 10)
        self.assertEqual(body["data"]["has_more"], 1)
        fake_session.get.assert_awaited_once()
        acquire_spy.assert_awaited_once_with(
            "http://req-proxy:8080",
            "chrome136",
            timeout=5,
        )

    async def test_tiktok_comment_zero_comments_returns_empty_list_not_failed(self):
        for empty_comments in (None, []):
            pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
            fake_params = _make_fake_params(pool=pool)
            server = _make_api_server(fake_params)

            empty_payload = {
                "status_code": 0,
                "comments": empty_comments,
                "cursor": 0,
                "has_more": 0,
                "total": 0,
            }
            fake_session = SimpleNamespace(
                get=AsyncMock(return_value=_make_http_response(empty_payload)),
                close=AsyncMock(),
            )

            with (
                patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
                patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
                patch.object(RecordManager, "run", side_effect=AssertionError("Must not write to disk in server mode")),
            ):
                status_extracted, body_extracted = await _post_json(
                    server.server,
                    "/tiktok/comment",
                    {
                        "detail_id": "7588888888888888888",
                        "proxy": "http://req-proxy:8080",
                        "source": False,
                        "pages": 1,
                        "count": 20,
                    },
                )
                status_source, body_source = await _post_json(
                    server.server,
                    "/tiktok/comment",
                    {
                        "detail_id": "7588888888888888888",
                        "proxy": "http://req-proxy:8080",
                        "source": True,
                        "pages": 1,
                        "count": 20,
                    },
                )

            self.assertEqual(status_extracted, 200)
            self.assertEqual(body_extracted["data"], [])
            self.assertNotEqual(
                body_extracted["message"],
                server.failed_response(SimpleNamespace(model_dump=lambda: {})).message,
            )

            self.assertEqual(status_source, 200)
            self.assertEqual(body_source["data"]["cursor"], 0)
            self.assertEqual(body_source["data"]["has_more"], 0)

    async def test_tiktok_comment_network_error_or_block_returns_failed(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        fake_params = _make_fake_params(pool=pool)
        server = _make_api_server(fake_params)

        # Case 1: TikTok block (status_code != 0)
        blocked_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response({"status_code": 10000, "status_msg": "verify"})
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=blocked_session)),
        ):
            status_blocked, body_blocked = await _post_json(
                server.server,
                "/tiktok/comment",
                {"detail_id": "7588888888888888888", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_blocked, 200)
        self.assertIsNone(body_blocked["data"])

        # Case 2: Network failure (request_data returns None)
        with patch.object(CommentTikTok, "request_data", AsyncMock(return_value=None)):
            status_net, body_net = await _post_json(
                server.server,
                "/tiktok/comment",
                {"detail_id": "7588888888888888888", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_net, 200)
        self.assertIsNone(body_net["data"])

    def test_per_request_proxy_vs_rotation_fallback(self):
        fake_params = _make_fake_params(default_proxy="http://rotated-proxy:9000")

        c_explicit = CommentTikTok(fake_params, proxy="http://req-proxy:8080", detail_id="123")
        c_empty = CommentTikTok(fake_params, proxy="", detail_id="123")
        c_none = CommentTikTok(fake_params, proxy=None, detail_id="123")
        self.assertEqual(c_explicit.proxy, "http://req-proxy:8080")
        self.assertEqual(c_empty.proxy, "http://rotated-proxy:9000")
        self.assertEqual(c_none.proxy, "http://rotated-proxy:9000")

        r_explicit = ReplyTikTok(fake_params, proxy="http://req-proxy:8080", detail_id="123", comment_id="456")
        r_empty = ReplyTikTok(fake_params, proxy="", detail_id="123", comment_id="456")
        r_none = ReplyTikTok(fake_params, proxy=None, detail_id="123", comment_id="456")
        self.assertEqual(r_explicit.proxy, "http://req-proxy:8080")
        self.assertEqual(r_empty.proxy, "http://rotated-proxy:9000")
        self.assertEqual(r_none.proxy, "http://rotated-proxy:9000")


if __name__ == "__main__":
    unittest.main()
