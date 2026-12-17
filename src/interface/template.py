import re
from ssl import SSLError
from time import time
from typing import TYPE_CHECKING, Callable, Coroutine, Type, Union

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException
from rich.progress import (
    BarColumn,
    Progress,
    TextColumn,
    TimeElapsedColumn,
)

from ..custom import PROGRESS, wait
from ..tools import (
    DownloaderError,
    FakeProgress,
    Retry,
    capture_error_request,
    cookie_str_to_dict,
    get_shared_proxy_pool,
)
from ..translation import _

if TYPE_CHECKING:
    from ..config import Parameter
    from ..encrypt import DouYinParams, TikTokParams
    from ..testers import Params

__all__ = [
    "API",
    "APITikTok",
]


class API:
    domain = "https://www.douyin.com/"
    short_domain = "https://www.iesdouyin.com/"
    referer = f"{domain}?recommend=1"
    params = {
        "device_platform": "webapp",
        "aid": "6383",
        "channel": "channel_pc_web",
        "update_version_code": "170400",
        "pc_client_type": "1",
        "pc_libra_divert": "Mac",
        "support_h265": "1",
        "support_dash": "1",
        "version_code": "290100",
        "version_name": "29.1.0",
        "cookie_enabled": "true",
        "screen_width": "1536",
        "screen_height": "864",
        "browser_language": "zh-CN",
        "browser_platform": "MacIntel",
        "browser_name": "Chrome",
        "browser_version": "146.0.0.0",
        "browser_online": "true",
        "engine_name": "Blink",
        "engine_version": "146.0.0.0",
        "os_name": "Mac OS",
        "os_version": "10.15.7",
        "cpu_core_num": "16",
        "device_memory": "8",
        "platform": "PC",
        "downlink": "10",
        "effective_type": "4g",
        "round_trip_time": "200",
        # "webid": "",
        "uifid": "",
        "msToken": "",
    }
    progress_object: Callable

    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        *args,
        **kwargs,
    ):
        self.headers = params.headers.copy()
        self.log = params.logger
        self.douyin_params: "DouYinParams" = params.douyin_params
        self.console = params.console
        self.api = ""
        self.proxy = proxy
        self.max_retry = params.max_retry
        self.timeout = params.timeout
        self.proxy_pool = getattr(params, "proxy_pool", None) or get_shared_proxy_pool(
            timeout=self.timeout
        )
        self.cookie = cookie
        self.client: AsyncSession = params.client
        self.impersonate = params.impersonate
        self.user_agent = params.user_agent
        self.params = type(self).params.copy()
        self.pages = 99999
        self.cursor = 0
        self.response = []
        self.finished = False
        self.text = ""
        self.last_error_code: str | None = None
        self.last_upstream_status_code: int | None = None
        self.last_upstream_status_msg: str | None = None
        self.stop_retry: bool = False
        self.set_temp_cookie(cookie)
        if not self.proxy and callable(
            next_proxy := getattr(params, "get_next_proxy", None)
        ):
            self.proxy = next_proxy(tiktok=isinstance(self, APITikTok))

    def reset_error_state(self) -> None:
        self.last_error_code = None
        self.last_upstream_status_code = None
        self.last_upstream_status_msg = None
        self.stop_retry = False

    @staticmethod
    def _sanitize_status_msg(raw_msg: object) -> str | None:
        if raw_msg is None:
            return None
        text = str(raw_msg).strip()
        if not text:
            return None
        text = re.sub(
            r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@",
            r"\1***@",
            text,
        )
        return text[:200] or None

    def record_error(
        self,
        error_code: str | None,
        upstream_status_code: int | None = None,
        upstream_status_msg: object = None,
        *,
        terminal: bool = False,
    ) -> None:
        self.last_error_code = error_code
        self.last_upstream_status_code = upstream_status_code
        self.last_upstream_status_msg = self._sanitize_status_msg(upstream_status_msg)
        if terminal:
            self.stop_retry = True
            self.finished = True

    def get_error_info(self) -> dict:
        return {
            "error_code": self.last_error_code,
            "upstream_status_code": self.last_upstream_status_code,
            "upstream_status_msg": self.last_upstream_status_msg,
        }

    def _handle_json_response(self, data_dict: object):
        return data_dict

    def set_temp_cookie(self, cookie: str = ""):
        if cookie:
            self.headers["Cookie"] = cookie
            uifid = next(
                (
                    value
                    for key, value in cookie_str_to_dict(cookie).items()
                    if key.lower() == "uifid"
                ),
                "",
            )
            if uifid:
                self.headers["uifid"] = uifid

    def generate_params(
        self,
    ) -> dict:
        return self.params

    def __generate_params(
        self,
    ) -> dict:
        params = self.generate_params()
        params["msToken"] = params.pop("msToken")
        return params

    def generate_data(self, *args, **kwargs) -> dict:
        return {}

    async def run(
        self,
        referer: str = None,
        single_page=False,
        data_key: str = "",
        error_text="",
        cursor="cursor",
        has_more="has_more",
        params: Callable = lambda: {},
        data: Callable = lambda: {},
        method="GET",
        headers: dict = None,
        *args,
        **kwargs,
    ):
        self.set_referer(referer)
        match single_page:
            case True:
                await self.run_single(
                    data_key,
                    error_text,
                    cursor,
                    has_more,
                    params,
                    data,
                    method,
                    headers,
                    *args,
                    **kwargs,
                )
            case False:
                await self.run_batch(
                    data_key,
                    error_text,
                    cursor,
                    has_more,
                    params,
                    data,
                    method,
                    headers,
                    *args,
                    **kwargs,
                )
            case _:
                raise DownloaderError
        return self.response

    async def run_single(
        self,
        data_key: str,
        error_text="",
        cursor="cursor",
        has_more="has_more",
        params: Callable = lambda: {},
        data: Callable = lambda: {},
        method="GET",
        headers: dict = None,
        *args,
        **kwargs,
    ):
        if data := await self.request_data(
            self.api,
            params=params() or self.__generate_params(),
            data=data() or self.generate_data(),
            method=method,
            headers=headers,
            finished=True,
        ):
            self.check_response(
                data, data_key, error_text, cursor, has_more, *args, **kwargs
            )
        else:
            self.log.warning(f"Failed to fetch {self.text} data")

    async def run_batch(
        self,
        data_key: str,
        error_text="",
        cursor="cursor",
        has_more="has_more",
        params: Callable = lambda: {},
        data: Callable = lambda: {},
        method="GET",
        headers: dict = None,
        callback: Type[Coroutine] = None,
        *args,
        **kwargs,
    ):
        with self.progress_object() as progress:
            task_id = progress.add_task(
                _("正在获取{text}数据").format(text=self.text),
                total=None,
            )
            while not self.finished and self.pages > 0:
                progress.update(task_id)
                await self.run_single(
                    data_key,
                    error_text,
                    cursor,
                    has_more,
                    params,
                    data,
                    method,
                    headers,
                    *args,
                    **kwargs,
                )
                self.pages -= 1
                if callback:
                    await callback()

    def check_response(
        self,
        data_dict: dict,
        data_key: str,
        error_text="",
        cursor="cursor",
        has_more="has_more",
        *args,
        **kwargs,
    ):
        try:
            if not (d := data_dict[data_key]):
                self.log.warning(error_text)
                self.finished = True
            else:
                self.cursor = data_dict[cursor]
                self.append_response(d)
                self.finished = not data_dict[has_more]
        except KeyError:
            self.log.error(f"Failed to parse response data: {data_dict}")
            self.finished = True

    def set_referer(self, url: str = None) -> None:
        self.headers["Referer"] = url or self.referer

    async def request_data(
        self,
        url: str,
        params: dict = None,
        data: dict = None,
        method="GET",
        headers: dict = None,
        finished=False,
        **kwargs,
    ):
        params = self.deal_url_params(
            url,
            params,
            data,
            method,
        )
        match (method, bool(self.proxy)):
            case ("GET", False):
                return await self.request_data_get(
                    url,
                    params,
                    headers or self.headers,
                    finished=finished,
                    **kwargs,
                )
            case ("GET", True):
                return await self.request_data_get_proxy(
                    url,
                    params,
                    headers or self.headers,
                    finished=finished,
                    **kwargs,
                )
            case ("POST", False):
                return await self.request_data_post(
                    url,
                    params,
                    data,
                    headers or self.headers,
                    finished=finished,
                    **kwargs,
                )
            case ("POST", True):
                return await self.request_data_post_proxy(
                    url,
                    params,
                    data,
                    headers or self.headers,
                    finished=finished,
                    **kwargs,
                )
            case _:
                raise DownloaderError

    @Retry.retry
    @capture_error_request
    async def request_data_get(
        self,
        url: str,
        params: str,
        headers: dict,
        finished=False,
        **kwargs,
    ):
        self.__record_request_messages(
            url,
            params,
            None,
            headers,
            **kwargs,
        )
        response = await self.client.get(
            f"{url}?{params}",
            headers=headers,
            **kwargs,
        )
        return await self.__return_response(response)

    @Retry.retry
    @capture_error_request
    async def request_data_get_proxy(
        self,
        url: str,
        params: str,
        headers: dict,
        finished=False,
        **kwargs,
    ):
        self.__record_request_messages(
            url,
            params,
            None,
            headers,
            **kwargs,
        )
        session = await self.proxy_pool.acquire(
            self.proxy,
            self.impersonate,
            timeout=self.timeout,
        )
        try:
            response = await session.get(
                f"{url}?{params}",
                headers=headers,
                allow_redirects=True,
                timeout=self.timeout,
                **kwargs,
            )
            return await self.__return_response(response)
        except (RequestException, SSLError):
            await self.proxy_pool.invalidate(self.proxy, self.impersonate)
            raise

    @Retry.retry
    @capture_error_request
    async def request_data_post(
        self, url: str, params: str, data: dict, headers: dict, finished=False, **kwargs
    ):
        self.__record_request_messages(
            url,
            params,
            data,
            headers,
            **kwargs,
        )
        response = await self.client.post(
            f"{url}?{params}",
            data=data,
            headers=headers,
            **kwargs,
        )
        return await self.__return_response(response)

    @Retry.retry
    @capture_error_request
    async def request_data_post_proxy(
        self, url: str, params: str, data: dict, headers: dict, finished=False, **kwargs
    ):
        self.__record_request_messages(
            url,
            params,
            data,
            headers,
            **kwargs,
        )
        session = await self.proxy_pool.acquire(
            self.proxy,
            self.impersonate,
            timeout=self.timeout,
        )
        try:
            response = await session.post(
                f"{url}?{params}",
                data=data,
                headers=headers,
                allow_redirects=True,
                timeout=self.timeout,
                **kwargs,
            )
            return await self.__return_response(response)
        except (RequestException, SSLError):
            await self.proxy_pool.invalidate(self.proxy, self.impersonate)
            raise

    async def __return_response(self, response):
        self.log.info(f"Response URL: {response.url}", False)
        self.log.info(f"Response Code: {response.status_code}", False)
        self.log.info(f"Response Headers: {dict(response.headers)}", False)
        # 记录请求体数据会导致日志文件体积过大，仅在必要时记录
        # self.log.info(f"Response Content: {response.content}", False)
        response.raise_for_status()
        await wait()
        # if response.status_code != 200:
        #     self.log.error(f"请求 {url} 失败，响应码 {response.status_code}")
        #     return
        data = response.json()
        return self._handle_json_response(data)

    def __record_request_messages(
        self,
        url: str,
        params: str | None,
        data: dict | None,
        headers: dict,
        **kwargs,
    ):
        self.log.info(f"URL: {url}", False)
        self.log.info(f"Params: {params}", False)
        self.log.info(f"Data: {data}", False)
        # 请求头脱敏处理，不记录 Cookie
        desensitize = {k: v for k, v in headers.items() if k != "Cookie"}
        self.log.info(f"Headers: {desensitize}", False)
        self.log.info(f"Other: {kwargs}", False)

    def deal_url_params(
        self,
        url: str,
        params: dict,
        data: dict | None = None,
        method="GET",
        **kwargs,
    ) -> str:
        if params:
            return self.douyin_params.sign_url(
                url, params, data, method, user_agent=self.user_agent
            )
        return ""

    def summary_works(
        self,
    ) -> None:
        self.log.info(f"Fetched {len(self.response)} {self.text} item(s)")

    @classmethod
    def init_progress_object(
        cls,
        server_mode: bool = False,
    ) -> None:
        if server_mode:
            cls._progress_factory = cls.__fake_progress_object
        else:
            cls._progress_factory = cls.__general_progress_object

    def progress_object(self):
        factory = getattr(self, "_progress_factory", self.__general_progress_object)
        return factory()

    def __general_progress_object(self):
        return Progress(
            TextColumn(
                "[progress.description]{task.description}",
                style=PROGRESS,
                justify="left",
            ),
            "•",
            BarColumn(),
            "•",
            TimeElapsedColumn(),
            console=self.console,
            transient=True,
            expand=True,
        )

    @staticmethod
    def __fake_progress_object(*args, **kwargs):
        return FakeProgress()

    def append_response(
        self,
        data: list[dict],
        start: int = None,
        end: int = None,
        *args,
        **kwargs,
    ) -> None:
        for item in data[start:end]:
            self.response.append(item)
        # self.response.extend(data[start:end])


class APITikTok(API):
    domain = "https://www.tiktok.com/"
    short_domain = ""
    referer = f"{domain}explore"
    TERMINAL_ERROR_CODES = frozenset({"not_found", "private_or_unavailable"})
    USER_NOT_FOUND_CODES = frozenset({10201, 10202, 10221, 100002, 19881007})
    USER_PRIVATE_CODES = frozenset({10222, 10223})
    ITEM_NOT_FOUND_CODES = frozenset({10204, 10217, 10202, 10221})
    ITEM_PRIVATE_CODES = frozenset({10216, 10222, 10223, 10229, 10231})
    LOGIN_REQUIRED_CODES = frozenset({2483})
    RATE_LIMIT_STATUS_CODES = frozenset({10000})
    params = {
        "WebIdLastTime": int(time()),
        "aid": "1988",
        "app_language": "en",
        "app_name": "tiktok_web",
        "browser_language": "zh-SG",
        "browser_name": "Mozilla",
        "browser_online": "true",
        "browser_platform": "MacIntel",
        "browser_version": "5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36",
        "channel": "tiktok_web",
        "cookie_enabled": "true",
        "data_collection_enabled": "true",
        "device_id": "",
        "device_platform": "web_pc",
        "enable_cache": "true",
        "focus_state": "true",
        "from_page": "user",
        "history_len": "4",
        "is_fullscreen": "false",
        "is_page_visible": "true",
        "language": "en",
        "os": "mac",
        "priority_region": "US",
        "referer": "",
        "region": "US",
        "screen_height": "864",
        "screen_width": "1536",
        "tz_name": "Asia/Shanghai",
        "user_is_login": "true",
        "webcast_language": "en",
        "msToken": "",
    }

    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        *args,
        **kwargs,
    ):
        super().__init__(params, cookie, proxy, *args, **kwargs)
        self.tiktok_params: "TikTokParams" = params.tiktok_params
        self.headers = params.headers_tiktok.copy()
        self.cookie = cookie
        self.client: AsyncSession = params.client_tiktok
        self.impersonate = params.impersonate_tiktok
        self.user_agent_tiktok = params.user_agent_tiktok
        self.set_temp_cookie(cookie)

    @staticmethod
    def extract_tiktok_status(data_dict: dict) -> tuple[int | None, str | None]:
        raw_code = data_dict.get("statusCode")
        if raw_code is None:
            raw_code = data_dict.get("status_code")
        status_code: int | None = None
        if raw_code is not None and not isinstance(raw_code, bool):
            try:
                status_code = int(raw_code)
            except (TypeError, ValueError):
                status_code = None
        raw_msg = data_dict.get("statusMsg")
        if raw_msg is None:
            raw_msg = data_dict.get("status_msg")
        return status_code, API._sanitize_status_msg(raw_msg)

    @classmethod
    def classify_tiktok_status(
        cls,
        status_code: int | None,
        *,
        not_found_codes: frozenset[int],
        private_codes: frozenset[int],
    ) -> str:
        if status_code in not_found_codes:
            return "not_found"
        if status_code in private_codes:
            return "private_or_unavailable"
        if status_code in cls.LOGIN_REQUIRED_CODES:
            return "login_required"
        if status_code in cls.RATE_LIMIT_STATUS_CODES or status_code in (None, 0):
            return "rate_limited"
        return "upstream_error"

    async def request_data(
        self,
        url: str,
        params: dict = None,
        data: dict = None,
        method="GET",
        headers: dict = None,
        finished=False,
        **kwargs,
    ):
        return await super().request_data(
            url=url,
            params=params,
            data=data,
            method=method,
            headers=headers,
            finished=finished,
            **kwargs,
        )

    def deal_url_params(
        self,
        url: str,
        params: dict,
        data: dict | None = None,
        method="GET",
        **kwargs,
    ) -> str:
        if params:
            return self.tiktok_params.sign_url(
                url,
                params,
                data,
                method,
                user_agent=self.user_agent_tiktok,
                ms_token=self.params.get("msToken", ""),
            )
        return ""
