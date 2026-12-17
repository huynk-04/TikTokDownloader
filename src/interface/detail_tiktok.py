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

    _STAT_KEYS = (
        "playCount",
        "diggCount",
        "commentCount",
        "shareCount",
        "collectCount",
        "play_count",
        "digg_count",
        "comment_count",
        "share_count",
    )
    _MEDIA_STR_KEYS = (
        "id",
        "playAddr",
        "downloadAddr",
        "cover",
        "originCover",
        "dynamicCover",
    )

    @staticmethod
    def _is_non_empty_id(value: object) -> bool:
        if value is None or isinstance(value, bool):
            return False
        text = str(value).strip()
        return bool(text) and text != "0"

    @staticmethod
    def _has_positive_create_time(item: dict) -> bool:
        raw = item.get("createTime")
        if raw is None or raw == "":
            raw = item.get("create_time")
        if raw is None or isinstance(raw, bool):
            return False
        try:
            create_time = int(raw)
        except (TypeError, ValueError):
            return False
        return create_time > 0

    @classmethod
    def _has_core_content(cls, item: dict) -> bool:
        author = item.get("author")
        if isinstance(author, dict):
            for key in ("uniqueId", "id", "secUid", "nickname"):
                val = author.get(key)
                if key == "id":
                    if cls._is_non_empty_id(val):
                        return True
                elif isinstance(val, str) and val.strip():
                    return True

        for stats_key in ("stats", "statsV2", "statistics"):
            stats = item.get(stats_key)
            if isinstance(stats, dict) and any(
                stats.get(k) not in (None, "") for k in cls._STAT_KEYS
            ):
                return True

        video = item.get("video")
        if isinstance(video, dict):
            if any(
                isinstance(video.get(k), str) and video.get(k).strip()
                for k in cls._MEDIA_STR_KEYS
            ):
                return True
            duration = video.get("duration")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0:
                return True
            if any(video.get(k) for k in ("bitrateInfo", "PlayAddrStruct", "play_addr")):
                return True

        image_post = item.get("imagePost")
        if (
            isinstance(image_post, dict)
            and isinstance((images := image_post.get("images")), list)
            and len(images) > 0
        ):
            return True

        desc = item.get("desc")
        return isinstance(desc, str) and bool(desc.strip())

    @classmethod
    def _is_valid_item_struct(cls, item: object) -> bool:
        if not isinstance(item, dict):
            return False
        raw_id = item.get("id")
        if raw_id in (None, ""):
            raw_id = item.get("aweme_id")
        return (
            cls._is_non_empty_id(raw_id)
            and cls._has_positive_create_time(item)
            and cls._has_core_content(item)
        )

    @staticmethod
    def _extract_raw_item_struct(data_dict: object) -> dict | None:
        if (
            isinstance(data_dict, dict)
            and isinstance((item_info := data_dict.get("itemInfo")), dict)
            and isinstance((item := item_info.get("itemStruct")), dict)
            and item
        ):
            return item
        return None

    @classmethod
    def _extract_filter_detail(cls, data_dict: dict) -> dict | None:
        top_filter = data_dict.get("filter_detail")
        if isinstance(top_filter, dict) and top_filter:
            return top_filter
        raw_item = cls._extract_raw_item_struct(data_dict)
        if raw_item and isinstance((item_filter := raw_item.get("filter_detail")), dict) and item_filter:
            return item_filter
        return None

    @classmethod
    def _extract_item_struct(cls, data_dict: object) -> dict | None:
        if not isinstance(data_dict, dict):
            return None
        status_code, _ = APITikTok.extract_tiktok_status(data_dict)
        if status_code not in (None, 0):
            return None
        if cls._extract_filter_detail(data_dict):
            return None
        raw_item = cls._extract_raw_item_struct(data_dict)
        if cls._is_valid_item_struct(raw_item):
            return raw_item
        return None

    def _classify_empty_response(self, data_dict: object) -> bool:
        if not isinstance(data_dict, dict):
            self.record_error("rate_limited")
            return False
        status_code, status_msg = self.extract_tiktok_status(data_dict)
        filter_detail = self._extract_filter_detail(data_dict)
        if status_msg is None and filter_detail:
            raw_filter_msg = (
                filter_detail.get("detail_msg")
                or filter_detail.get("notice")
                or filter_detail.get("filter_reason")
            )
            status_msg = self._sanitize_status_msg(raw_filter_msg)

        if status_code not in (None, 0):
            error_code = self.classify_tiktok_status(
                status_code,
                not_found_codes=self.ITEM_NOT_FOUND_CODES,
                private_codes=self.ITEM_PRIVATE_CODES,
            )
        elif filter_detail:
            combined = " ".join(
                str(filter_detail.get(k) or "")
                for k in ("filter_reason", "notice", "detail_msg")
            ).lower()
            if any(
                kw in combined
                for kw in ("delete", "not_found", "not found", "removed")
            ):
                error_code = "not_found"
            else:
                error_code = "private_or_unavailable"
        elif self._extract_raw_item_struct(data_dict) is not None:
            error_code = "upstream_error"
        else:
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
