from typing import TYPE_CHECKING, Union

from src.extract import Extractor
from src.interface.comment import Comment, Reply
from src.interface.template import APITikTok
from src.translation import _

if TYPE_CHECKING:
    from src.config import Parameter
    from src.testers import Params


class CommentTikTok(Comment, APITikTok):
    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        detail_id: str = ...,
        pages: int = None,
        cursor=0,
        count=20,
        count_reply=3,
        reply: bool = False,
    ):
        super().__init__(
            params, cookie, proxy, detail_id, pages, cursor, count, count_reply, reply
        )
        if not self.proxy and callable(
            next_proxy := getattr(params, "get_next_proxy", None)
        ):
            self.proxy = next_proxy(tiktok=True)
        self.api = f"{self.domain}api/comment/list/"
        self.text = _("作品评论")
        self.has_valid_response: bool = False
        self.has_more: bool = False
        self.total: int | None = None
        self.raw_pages: list[dict] = []

    def generate_params(
        self,
    ) -> dict:
        return self.params | {
            "aweme_id": self.item_id,
            "count": self.count,
            "cursor": self.cursor,
            "enter_from": "tiktok_web",
            "is_non_personalized": "false",
            "fromWeb": "1",
            "from_page": "video",
        }

    def _check_tiktok_response(
        self,
        data_dict: dict,
        data_key: str,
        error_text="",
        cursor="cursor",
        has_more="has_more",
    ) -> None:
        if not isinstance(data_dict, dict):
            self.log.error(
                _("数据解析失败，请告知作者处理: {data}").format(data=data_dict)
            )
            if not self.last_error_code:
                self.record_error("upstream_error")
            self.finished = True
            return

        status_code = data_dict.get("status_code")
        if status_code not in (None, 0):
            parsed_code, status_msg = self.extract_tiktok_status(data_dict)
            error_code = self.classify_tiktok_status(
                parsed_code,
                not_found_codes=self.ITEM_NOT_FOUND_CODES,
                private_codes=self.ITEM_PRIVATE_CODES,
            )
            self.record_error(
                error_code,
                parsed_code,
                status_msg,
                terminal=error_code in self.TERMINAL_ERROR_CODES,
            )
            self.log.warning(
                _("TikTok 接口返回异常状态码: {code}, data={data}").format(
                    code=status_code,
                    data=data_dict,
                )
            )
            self.finished = True
            return

        has_valid_shape = data_key in data_dict or (
            status_code == 0 and (has_more in data_dict or "total" in data_dict)
        )
        if not has_valid_shape:
            self.log.error(
                _("数据解析失败，请告知作者处理: {data}").format(data=data_dict)
            )
            if not self.last_error_code:
                self.record_error("upstream_error")
            self.finished = True
            return

        self.has_valid_response = True
        self.raw_pages.append(data_dict)
        if cursor in data_dict and data_dict[cursor] is not None:
            self.cursor = data_dict[cursor]
        if "total" in data_dict and data_dict["total"] is not None:
            self.total = data_dict["total"]

        if not (d := data_dict.get(data_key)):
            self.log.info(error_text)
            self.current_page = []
            self.has_more = False
            self.finished = True
        else:
            self.current_page = d
            self.append_response(d)
            self.has_more = bool(data_dict.get(has_more, False))
            self.finished = not self.has_more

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
        self._check_tiktok_response(data_dict, data_key, error_text, cursor, has_more)

    async def run_reply(self):
        if not self.reply or not self.current_page:
            return
        reply_ids = Extractor.extract_reply_ids(self.current_page)
        for reply_id in reply_ids:
            reply = ReplyTikTok(
                self.params_object,
                self.cookie,
                self.proxy,
                self.item_id,
                reply_id,
                max(self.pages, 1),
                cursor=0,
                count=self.count_reply,
                progress=self.progress,
                task_id=self.task_id,
            )
            self.response.extend(await reply.run())
            if (p := reply.pages) > 1:
                self.pages = p
            else:
                break

    def build_source_payload(self) -> dict:
        if len(self.raw_pages) == 1 and not getattr(self, "reply", False):
            return self.raw_pages[0]
        if self.raw_pages:
            return {
                **self.raw_pages[-1],
                "comments": self.response,
                "cursor": self.cursor,
                "has_more": self.has_more,
                "total": self.total,
                "raw_pages": self.raw_pages,
            }
        return {
            "comments": self.response,
            "cursor": self.cursor,
            "has_more": self.has_more,
            "total": self.total,
        }


class ReplyTikTok(Reply, CommentTikTok, APITikTok):
    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        detail_id: str = "",
        comment_id: str = "",
        pages: int = None,
        cursor=0,
        count=3,
        progress=None,
        task_id=None,
    ):
        super().__init__(
            params,
            cookie,
            proxy,
            detail_id,
            comment_id,
            pages,
            cursor,
            count,
            progress,
            task_id,
        )
        if not self.proxy and callable(
            next_proxy := getattr(params, "get_next_proxy", None)
        ):
            self.proxy = next_proxy(tiktok=True)
        self.api = f"{self.domain}api/comment/list/reply/"
        self.has_valid_response: bool = False
        self.has_more: bool = False
        self.total: int | None = None
        self.raw_pages: list[dict] = []

    def generate_params(
        self,
    ) -> dict:
        return self.params | {
            "comment_id": self.comment_id,
            "count": self.count,
            "cursor": self.cursor,
            "fromWeb": "1",
            "from_page": "video",
            "item_id": self.item_id,
        }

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
        self._check_tiktok_response(data_dict, data_key, error_text, cursor, has_more)


async def test():
    from src.testers import Params

    async with Params() as params:
        CommentTikTok.params["msToken"] = params.ms_token_tiktok
        ReplyTikTok.params["msToken"] = params.ms_token_tiktok
        i = CommentTikTok(
            params,
            detail_id="",
        )
        print(await i.run())
        i = ReplyTikTok(
            params,
            detail_id="",
            comment_id="",
        )
        print(await i.run())


if __name__ == "__main__":
    from asyncio import run

    run(test())
