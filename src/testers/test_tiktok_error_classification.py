import json
import os
import unittest
from json.decoder import JSONDecodeError
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from curl_cffi.requests.exceptions import Timeout
from fastapi import FastAPI

from src.application.main_server import APIServer
from src.extract import Extractor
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


def _make_fake_params(
    pool: ProxySessionPool | None = None,
    max_retry: int = 2,
    default_proxy: str = "http://default-proxy:8000",
):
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
        max_retry=max_retry,
        timeout=5,
        max_pages=5,
        client=None,
        client_tiktok=None,
        impersonate="chrome136",
        impersonate_tiktok="chrome136",
        user_agent="UA",
        user_agent_tiktok="UA",
        date_format="%Y-%m-%d %H:%M:%S",
        CLEANER=SimpleNamespace(
            filter_name=lambda n, default="Data": n or default,
            filter=lambda s: s,
            clear_spaces=lambda s: s,
        ),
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


class _NoopRecordLogger:
    field_keys: list[str] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def save(self, *args, **kwargs):
        pass

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _make_http_response(payload: dict | None = None, *, json_error: Exception | None = None):
    def _json():
        if json_error is not None:
            raise json_error
        return payload

    return SimpleNamespace(
        url="https://www.tiktok.com/api/",
        status_code=200,
        headers={"content-type": "application/json"},
        raise_for_status=lambda: None,
        json=_json,
    )


class TestTikTokErrorClassification(unittest.IsolatedAsyncioTestCase):
    async def test_tiktok_info_not_found_stops_retry_immediately(self):
        for code in (10202, 10221):
            pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
            server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
            fake_session = SimpleNamespace(
                get=AsyncMock(
                    return_value=_make_http_response(
                        {"statusCode": code, "statusMsg": "user doesn't exist"}
                    )
                ),
                close=AsyncMock(),
            )
            with (
                patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
                patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
            ):
                status_code, body = await _post_json(
                    server.server,
                    "/tiktok/info",
                    {"unique_id": "nonexistent_user", "proxy": "http://req-proxy:8080"},
                )

            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], "not_found")
            self.assertEqual(body["upstream_status_code"], code)
            self.assertEqual(body["upstream_status_msg"], "user doesn't exist")
            fake_session.get.assert_awaited_once()

    async def test_tiktok_info_private_stops_retry_immediately(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
        fake_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response(
                    {"statusCode": 10222, "statusMsg": "private account"}
                )
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/info",
                {"unique_id": "private_user", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "private_or_unavailable")
        self.assertEqual(body["upstream_status_code"], 10222)
        self.assertEqual(body["upstream_status_msg"], "private account")
        fake_session.get.assert_awaited_once()

    async def test_tiktok_info_soft_block_empty_user_info_retries_and_is_rate_limited(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
        fake_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response(
                    {"statusCode": 0, "statusMsg": "", "userInfo": {}}
                )
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/info",
                {"unique_id": "soft_blocked", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "rate_limited")
        self.assertEqual(body["upstream_status_code"], 0)
        self.assertNotEqual(body["error_code"], "not_found")
        self.assertEqual(fake_session.get.await_count, 3)

    async def test_tiktok_info_non_json_retries_and_is_rate_limited(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
        fake_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response(
                    json_error=JSONDecodeError("Expecting value", "<html>waf</html>", 0)
                )
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/info",
                {"unique_id": "waf_blocked", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "rate_limited")
        self.assertEqual(fake_session.get.await_count, 3)

    async def test_tiktok_detail_not_found_and_private_and_soft_block(self):
        for code, expected_error in (
            (10204, "not_found"),
            (10217, "not_found"),
            (10216, "private_or_unavailable"),
        ):
            pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
            server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
            fake_session = SimpleNamespace(
                get=AsyncMock(
                    return_value=_make_http_response(
                        {"statusCode": code, "statusMsg": "item unavailable"}
                    )
                ),
                close=AsyncMock(),
            )
            with (
                patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
                patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
                patch.object(RecordManager, "run", return_value=(None, {}, _NoopRecordLogger)),
            ):
                status_code, body = await _post_json(
                    server.server,
                    "/tiktok/detail",
                    {"detail_id": "7588888888888888888", "proxy": "http://req-proxy:8080"},
                )

            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], expected_error)
            self.assertEqual(body["upstream_status_code"], code)
            fake_session.get.assert_awaited_once()

        # Soft block: statusCode=0 but empty itemInfo -> rate_limited + retries
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
        soft_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response({"statusCode": 0, "itemInfo": {}})
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=soft_session)),
            patch.object(RecordManager, "run", return_value=(None, {}, _NoopRecordLogger)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/detail",
                {"detail_id": "7588888888888888888", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "rate_limited")
        self.assertEqual(soft_session.get.await_count, 3)

    async def test_tiktok_account_not_found_and_private_stop_retry(self):
        for code, expected_error in (
            (10201, "not_found"),
            (10202, "not_found"),
            (100002, "not_found"),
            (10222, "private_or_unavailable"),
        ):
            pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
            server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
            fake_session = SimpleNamespace(
                get=AsyncMock(
                    return_value=_make_http_response(
                        {"statusCode": code, "statusMsg": "account unavailable"}
                    )
                ),
                close=AsyncMock(),
            )
            with (
                patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
                patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
            ):
                status_code, body = await _post_json(
                    server.server,
                    "/tiktok/account",
                    {"sec_user_id": "MS4wLjABAAAA_test", "proxy": "http://req-proxy:8080"},
                )

            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], expected_error)
            self.assertEqual(body["upstream_status_code"], code)
            fake_session.get.assert_awaited_once()

    async def test_tiktok_account_login_required(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
        fake_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response(
                    {"statusCode": 2483, "statusMsg": "login required"}
                )
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/account",
                {"sec_user_id": "MS4wLjABAAAA_test", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "login_required")
        self.assertEqual(body["upstream_status_code"], 2483)

    async def test_tiktok_comment_not_found_and_private(self):
        for code, expected_error, msg in (
            (10204, "not_found", "item not found"),
            (10216, "private_or_unavailable", "item private"),
        ):
            pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
            server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
            fake_session = SimpleNamespace(
                get=AsyncMock(
                    return_value=_make_http_response(
                        {"status_code": code, "status_msg": msg}
                    )
                ),
                close=AsyncMock(),
            )
            with (
                patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
                patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
            ):
                status_code, body = await _post_json(
                    server.server,
                    "/tiktok/comment",
                    {"detail_id": "7588888888888888888", "proxy": "http://req-proxy:8080"},
                )

            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], expected_error)
            self.assertEqual(body["upstream_status_code"], code)

    async def test_tiktok_info_success_keeps_error_fields_none(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=2))
        fake_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response(
                    {
                        "statusCode": 0,
                        "userInfo": {
                            "user": {
                                "uniqueId": "alice",
                                "nickname": "Alice",
                                "id": "123",
                                "secUid": "sec_123",
                                "signature": "hi",
                                "verified": True,
                                "privateAccount": False,
                            },
                            "stats": {
                                "followerCount": 100,
                                "followingCount": 10,
                                "heartCount": 500,
                                "videoCount": 5,
                                "diggCount": 20,
                                "friendCount": 2,
                            },
                        },
                    }
                )
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/info",
                {"unique_id": "alice", "proxy": "http://req-proxy:8080"},
            )

        self.assertEqual(status_code, 200)
        self.assertIsNotNone(body["data"])
        self.assertEqual(body["data"]["unique_id"], "alice")
        self.assertIn("message", body)
        self.assertIn("params", body)
        self.assertIn("time", body)
        self.assertIsNone(body["error_code"])
        self.assertIsNone(body["upstream_status_code"])
        self.assertIsNone(body["upstream_status_msg"])

    async def test_security_masks_credentials_and_truncates_status_msg(self):
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=0))
        long_msg = "x" * 300
        fake_session = SimpleNamespace(
            get=AsyncMock(
                return_value=_make_http_response(
                    {"statusCode": 10202, "statusMsg": long_msg}
                )
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
        ):
            status_code, body = await _post_json(
                server.server,
                "/tiktok/info",
                {
                    "unique_id": "missing",
                    "proxy": "http://user:secretpass@1.2.3.4:8080",
                    "cookie": "sessionid=supersecret",
                },
            )

        self.assertEqual(status_code, 200)
        self.assertEqual(len(body["upstream_status_msg"]), 200)
        serialized = json.dumps(body)
        self.assertNotIn("secretpass", serialized)
        self.assertNotIn("supersecret", serialized)
        self.assertEqual(body["params"]["cookie"], "***")

        # Network exception containing proxy URL must not leak into upstream_status_msg
        timeout_session = SimpleNamespace(
            get=AsyncMock(
                side_effect=Timeout("connect via http://user:secretpass@1.2.3.4:8080 failed")
            ),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=timeout_session)),
        ):
            status_net, body_net = await _post_json(
                server.server,
                "/tiktok/info",
                {
                    "unique_id": "neterr",
                    "proxy": "http://user:secretpass@1.2.3.4:8080",
                },
            )

        self.assertEqual(status_net, 200)
        self.assertEqual(body_net["error_code"], "upstream_error")
        self.assertIsNone(body_net["upstream_status_msg"])
        self.assertNotIn("secretpass", json.dumps(body_net))

    async def _post_tiktok_endpoint(
        self,
        path: str,
        request_payload: dict,
        upstream_payload: dict,
        *,
        max_retry: int = 2,
    ) -> tuple[int, dict, AsyncMock]:
        pool = ProxySessionPool(max_size=4, idle_ttl=60.0, timeout=5)
        server = _make_api_server(_make_fake_params(pool=pool, max_retry=max_retry))
        fake_session = SimpleNamespace(
            get=AsyncMock(return_value=_make_http_response(upstream_payload)),
            close=AsyncMock(),
        )
        with (
            patch.dict(os.environ, {"TTD_WAIT_AVG": "0"}),
            patch.object(pool, "acquire", AsyncMock(return_value=fake_session)),
            patch.object(RecordManager, "run", return_value=(None, {}, _NoopRecordLogger)),
        ):
            status_code, body = await _post_json(server.server, path, request_payload)
        return status_code, body, fake_session.get

    async def test_tiktok_detail_rejects_empty_stub_item_struct(self):
        for create_time in (0, "0"):
            for source_flag in (False, True):
                stub_payload = {
                    "statusCode": 0,
                    "statusMsg": "",
                    "itemInfo": {
                        "itemStruct": {
                            "id": "7718558345510063380",
                            "createTime": create_time,
                            "desc": "",
                            "author": {},
                            "stats": {},
                            "statsV2": {},
                            "video": {},
                            "music": {},
                        }
                    },
                }
                status_code, body, get_mock = await self._post_tiktok_endpoint(
                    "/tiktok/detail",
                    {
                        "detail_id": "7718558345510063380",
                        "source": source_flag,
                        "proxy": "http://req-proxy:8080",
                    },
                    stub_payload,
                )
                self.assertEqual(status_code, 200)
                self.assertIsNone(body["data"])
                self.assertEqual(body["error_code"], "upstream_error")
                self.assertEqual(body["upstream_status_code"], 0)
                self.assertEqual(get_mock.await_count, 3)

    async def test_tiktok_detail_rejects_stub_with_positive_create_time_but_empty_core_fields(self):
        stub_payload = {
            "statusCode": 0,
            "itemInfo": {
                "itemStruct": {
                    "id": "7718558345510063380",
                    "createTime": 1710000000,
                    "desc": "   ",
                    "author": None,
                    "stats": {},
                    "video": {},
                    "imagePost": None,
                }
            },
        }
        status_code, body, _ = await self._post_tiktok_endpoint(
            "/tiktok/detail",
            {"detail_id": "7718558345510063380", "proxy": "http://req-proxy:8080"},
            stub_payload,
        )
        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "upstream_error")

    async def test_tiktok_detail_rejects_item_struct_when_status_code_nonzero(self):
        stub_item = {
            "id": "7718558345510063380",
            "createTime": 1710000000,
            "desc": "stub",
            "author": {"uniqueId": "u1", "id": "1"},
            "stats": {"playCount": 1},
            "video": {"id": "v1", "playAddr": "https://example.com/v.mp4"},
        }
        for code, expected_error, expected_calls in (
            (10204, "not_found", 1),
            (10217, "not_found", 1),
            (10216, "private_or_unavailable", 1),
            (10222, "private_or_unavailable", 1),
            (10223, "private_or_unavailable", 1),
            (10229, "private_or_unavailable", 1),
            (10231, "private_or_unavailable", 1),
            (2483, "login_required", 3),
        ):
            status_code, body, get_mock = await self._post_tiktok_endpoint(
                "/tiktok/detail",
                {"detail_id": "7718558345510063380", "proxy": "http://req-proxy:8080"},
                {
                    "statusCode": code,
                    "statusMsg": f"error_{code}",
                    "itemInfo": {"itemStruct": stub_item},
                },
            )
            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], expected_error)
            self.assertEqual(body["upstream_status_code"], code)
            self.assertEqual(body["upstream_status_msg"], f"error_{code}")
            self.assertEqual(get_mock.await_count, expected_calls)

    async def test_tiktok_detail_rejects_filter_detail(self):
        payload = {
            "statusCode": 0,
            "filter_detail": {
                "notice": "Video is private",
                "filter_reason": "private",
            },
            "itemInfo": {
                "itemStruct": {
                    "id": "7718558345510063380",
                    "createTime": 0,
                }
            },
        }
        status_code, body, get_mock = await self._post_tiktok_endpoint(
            "/tiktok/detail",
            {"detail_id": "7718558345510063380", "proxy": "http://req-proxy:8080"},
            payload,
        )
        self.assertEqual(status_code, 200)
        self.assertIsNone(body["data"])
        self.assertEqual(body["error_code"], "private_or_unavailable")
        self.assertEqual(body["upstream_status_msg"], "Video is private")
        get_mock.assert_awaited_once()

    async def test_tiktok_detail_accepts_valid_video_and_image_post(self):
        valid_video = {
            "statusCode": 0,
            "itemInfo": {
                "itemStruct": {
                    "id": "7718558345510063380",
                    "createTime": 1710000000,
                    "desc": "Valid video",
                    "author": {
                        "id": "1001",
                        "uniqueId": "creator1",
                        "nickname": "Creator 1",
                        "secUid": "sec_1001",
                    },
                    "stats": {
                        "playCount": 100,
                        "diggCount": 10,
                        "commentCount": 2,
                        "shareCount": 1,
                    },
                    "video": {
                        "id": "v1",
                        "duration": 15,
                        "playAddr": "https://example.com/play.mp4",
                        "cover": "https://example.com/cover.jpg",
                    },
                }
            },
        }
        valid_image_post = {
            "statusCode": 0,
            "itemInfo": {
                "itemStruct": {
                    "id": "7718558345510063381",
                    "createTime": 1710000001,
                    "desc": "Valid photo post",
                    "author": {
                        "id": "1002",
                        "uniqueId": "creator2",
                    },
                    "stats": {"playCount": 50},
                    "imagePost": {
                        "images": [
                            {"imageURL": {"urlList": ["https://example.com/1.jpg"]}}
                        ]
                    },
                }
            },
        }
        for payload in (valid_video, valid_image_post):
            for source_flag in (True, False):
                if not source_flag and "imagePost" in payload["itemInfo"]["itemStruct"]:
                    continue
                status_code, body, _ = await self._post_tiktok_endpoint(
                    "/tiktok/detail",
                    {
                        "detail_id": payload["itemInfo"]["itemStruct"]["id"],
                        "source": source_flag,
                        "proxy": "http://req-proxy:8080",
                    },
                    payload,
                )
                self.assertEqual(status_code, 200)
                self.assertIsNotNone(body["data"])
                self.assertIsNone(body["error_code"])

    async def test_tiktok_info_rejects_stub_user_missing_unique_id(self):
        for user_stub in (
            {"id": "12345", "uniqueId": None, "nickname": ""},
            {"id": "12345", "uniqueId": "", "nickname": "NoHandle"},
            {"nickname": "EmptyStub"},
        ):
            status_code, body, get_mock = await self._post_tiktok_endpoint(
                "/tiktok/info",
                {"unique_id": "target_user", "proxy": "http://req-proxy:8080"},
                {
                    "statusCode": 0,
                    "statusMsg": "",
                    "userInfo": {
                        "user": user_stub,
                        "stats": {"followerCount": 0},
                    },
                },
            )
            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], "upstream_error")
            self.assertEqual(body["upstream_status_code"], 0)
            self.assertEqual(get_mock.await_count, 3)

    async def test_tiktok_info_rejects_user_when_status_code_nonzero(self):
        valid_looking_user = {
            "id": "12345",
            "uniqueId": "alice",
            "secUid": "sec_12345",
        }
        for code, expected_error in (
            (10202, "not_found"),
            (10222, "private_or_unavailable"),
        ):
            status_code, body, get_mock = await self._post_tiktok_endpoint(
                "/tiktok/info",
                {"unique_id": "alice", "proxy": "http://req-proxy:8080"},
                {
                    "statusCode": code,
                    "statusMsg": f"user_err_{code}",
                    "userInfo": {"user": valid_looking_user},
                },
            )
            self.assertEqual(status_code, 200)
            self.assertIsNone(body["data"])
            self.assertEqual(body["error_code"], expected_error)
            self.assertEqual(body["upstream_status_code"], code)
            self.assertEqual(body["upstream_status_msg"], f"user_err_{code}")
            get_mock.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
