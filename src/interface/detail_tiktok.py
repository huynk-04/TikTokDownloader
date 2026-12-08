from typing import TYPE_CHECKING, Callable, Union

from src.interface.template import APITikTok
from src.translation import _

if TYPE_CHECKING:
    from src.config import Parameter
    from src.testers import Params


class DetailTikTok(APITikTok):
    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        detail_id: str = ...,
    ):
        super().__init__(params, cookie, proxy)
        self.detail_id = detail_id
        self.api = f"{self.domain}/api/item/detail/"
        self.text = _("作品")

    def generate_params(
        self,
    ) -> dict:
        return self.params | {
            "itemId": self.detail_id,
        }

    async def run(
        self,
        referer: str = None,
        single_page=True,
        data_key: str = None,
        error_text="",
        cursor=None,
        has_more=None,
        params: Callable = lambda: {},
        data: Callable = lambda: {},
        method="GET",
        headers: dict = None,
        *args,
        **kwargs,
    ):
        return await super().run(
            referer,
            single_page,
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

    @staticmethod
    def _extract_item_struct(data_dict: object) -> dict | None:
        if (
            isinstance(data_dict, dict)
            and isinstance((item_info := data_dict.get("itemInfo")), dict)
            and (item := item_info.get("itemStruct"))
        ):
            return item
        return None

    def _classify_empty_response(self, data_dict: object) -> bool:
        if not isinstance(data_dict, dict):
            self.record_error("rate_limited")
            return False
        status_code, status_msg = self.extract_tiktok_status(data_dict)
        error_code = self.classify_tiktok_status(
            status_code,
            not_found_codes=self.ITEM_NOT_FOUND_CODES,
            private_codes=self.ITEM_PRIVATE_CODES,
        )
        terminal = error_code in self.TERMINAL_ERROR_CODES
        self.record_error(error_code, status_code, status_msg, terminal=terminal)
        return terminal

    def _handle_json_response(self, data_dict: object):
        if self._extract_item_struct(data_dict):
            self.reset_error_state()
            return data_dict
        terminal = self._classify_empty_response(data_dict)
        return data_dict if terminal else None

    def check_response(
        self,
        data_dict: dict,
        data_key: str = None,
        error_text="",
        cursor=None,
        has_more=None,
        *args,
        **kwargs,
    ):
        if item := self._extract_item_struct(data_dict):
            self.reset_error_state()
            self.response = item
        else:
            self._classify_empty_response(data_dict)
            self.log.warning(
                f"Failed to fetch TikTok video detail (error_code={self.last_error_code}, status_code={self.last_upstream_status_code})"
            )


async def test():
    from src.testers import Params

    async with Params() as params:
        DetailTikTok.params["msToken"] = params.ms_token_tiktok
        i = DetailTikTok(
            params,
            detail_id="",
        )
        print(await i.run())


if __name__ == "__main__":
    from asyncio import run

    run(test())
