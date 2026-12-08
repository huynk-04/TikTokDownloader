from typing import TYPE_CHECKING, Callable, Coroutine, Type, Union

from src.interface.account import Account
from src.interface.template import APITikTok

if TYPE_CHECKING:
    from src.config import Parameter
    from src.testers import Params


class AccountTikTok(
    Account,
    APITikTok,
):
    post_api = f"{APITikTok.domain}api/post/item_list/"
    favorite_api = f"{APITikTok.domain}api/favorite/item_list/"

    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        sec_user_id: str = ...,
        tab="post",
        earliest: str | float | int = "",
        latest: str | float | int = "",
        pages: int = None,
        cursor=0,
        count=16,
        *args,
        **kwargs,
    ):
        super().__init__(
            params,
            cookie,
            proxy,
            sec_user_id,
            tab,
            earliest,
            latest,
            pages,
            cursor,
            count,
            *args,
            **kwargs,
        )

    async def run(
        self,
        referer: str = None,
        single_page=False,
        data_key: str = "itemList",
        error_text="",
        cursor="cursor",
        has_more="hasMore",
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
                    error_text=error_text,
                    cursor=cursor,
                    has_more=has_more,
                    params=params,
                    data=data,
                    method=method,
                    headers=headers,
                    *args,
                    **kwargs,
                )
                return self.response
            case False:
                await self.run_batch(
                    data_key,
                    error_text=error_text,
                    cursor=cursor,
                    has_more=has_more,
                    params=params,
                    data=data,
                    method=method,
                    headers=headers,
                    *args,
                    **kwargs,
                )
                return self.response, self.earliest, self.latest
        raise ValueError

    async def run_batch(
        self,
        data_key: str = "itemList",
        error_text="",
        cursor="cursor",
        has_more="hasMore",
        params: Callable = lambda: {},
        data: Callable = lambda: {},
        method="GET",
        headers: dict = None,
        callback: Type[Coroutine] = None,
        *args,
        **kwargs,
    ):
        await super().run_batch(
            data_key=data_key,
            error_text=error_text,
            cursor=cursor,
            has_more=has_more,
            params=params,
            data=data,
            method=method,
            headers=headers,
            callback=callback,
            *args,
            **kwargs,
        )

    def _classify_empty_response(self, data_dict: object) -> bool:
        if not isinstance(data_dict, dict):
            self.record_error("rate_limited")
            return False
        status_code, status_msg = self.extract_tiktok_status(data_dict)
        error_code = self.classify_tiktok_status(
            status_code,
            not_found_codes=self.USER_NOT_FOUND_CODES,
            private_codes=self.USER_PRIVATE_CODES,
        )
        terminal = error_code in self.TERMINAL_ERROR_CODES
        self.record_error(error_code, status_code, status_msg, terminal=terminal)
        return terminal

    def _handle_json_response(self, data_dict: object):
        if not isinstance(data_dict, dict):
            self.record_error("rate_limited")
            return None
        status_code, status_msg = self.extract_tiktok_status(data_dict)
        if status_code not in (None, 0):
            terminal = self._classify_empty_response(data_dict)
            return data_dict if terminal else None
        item_list = data_dict.get("itemList")
        if isinstance(item_list, list) and len(item_list) > 0:
            self.reset_error_state()
            return data_dict
        if self.response and isinstance(item_list, list):
            return data_dict
        self.record_error("rate_limited", status_code, status_msg, terminal=False)
        return None

    def check_response(
        self,
        data_dict: dict,
        data_key: str = "itemList",
        error_text="",
        cursor="cursor",
        has_more="hasMore",
        *args,
        **kwargs,
    ):
        if isinstance(data_dict, dict) and (d := data_dict.get(data_key)):
            self.reset_error_state()
            self.cursor = data_dict.get(cursor, self.cursor)
            self.append_response(d)
            self.finished = not data_dict.get(has_more, False)
        else:
            if not self.response:
                self._classify_empty_response(data_dict)
            self.log.warning(
                f"Failed to fetch TikTok account items (error_code={self.last_error_code}, status_code={self.last_upstream_status_code})"
            )
            self.finished = True

    def generate_favorite_params(self) -> dict:
        return self.generate_post_params()

    def generate_post_params(self) -> dict:
        return self.params | {
            "secUid": self.sec_user_id,
            "count": self.count,
            "cursor": self.cursor,
            "coverFormat": "2",
            "post_item_list_request_type": "0",
            "needPinnedItemIds": "true",
            "video_encoding": "dash",
        }


async def test():
    from src.testers import Params

    async with Params() as params:
        AccountTikTok.params["msToken"] = params.ms_token_tiktok
        i = AccountTikTok(
            params,
            sec_user_id="",
            earliest=15,
        )
        print(await i.run())


if __name__ == "__main__":
    from asyncio import run

    run(test())
