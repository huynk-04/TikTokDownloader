from typing import TYPE_CHECKING, Union

from src.interface.template import APITikTok
from src.translation import _

if TYPE_CHECKING:
    from src.config import Parameter
    from src.testers import Params


class InfoTikTok(APITikTok):
    def __init__(
        self,
        params: Union["Parameter", "Params"],
        cookie: str = "",
        proxy: str | None = None,
        unique_id: Union[str] = "",
        sec_user_id: Union[str] = "",
        *args,
        **kwargs,
    ):
        super().__init__(params, cookie, proxy, *args, **kwargs)
        self.api = f"{self.domain}api/user/detail/"
        self.unique_id = unique_id
        self.sec_user_id = sec_user_id
        self.text = _("账号简略")

    async def run(
        self,
        # first=True,
        *args,
        **kwargs,
    ) -> dict | list[dict]:
        self.set_referer()
        await self.run_single()
        return self.response[0] if self.response else {}

    async def run_single(
        self,
        *args,
        **kwargs,
    ):
        await super().run_single(
            "",
        )

    @staticmethod
    def _is_non_empty_str(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip())

    @staticmethod
    def _is_non_empty_id(value: object) -> bool:
        if value is None or isinstance(value, bool):
            return False
        text = str(value).strip()
        return bool(text) and text != "0"

    @staticmethod
    def _extract_raw_user(data_dict: object) -> dict | None:
        if (
            isinstance(data_dict, dict)
            and isinstance((d := data_dict.get("userInfo")), dict)
            and isinstance((user := d.get("user")), dict)
            and user
        ):
            return user
        return None

    @classmethod
    def _is_valid_user(cls, user: object) -> bool:
        if not isinstance(user, dict):
            return False
        return cls._is_non_empty_str(user.get("uniqueId")) and (
            cls._is_non_empty_id(user.get("id"))
            or cls._is_non_empty_str(user.get("secUid"))
        )

    @classmethod
    def _has_valid_user_info(cls, data_dict: object) -> bool:
        if not isinstance(data_dict, dict):
            return False
        status_code, _ = APITikTok.extract_tiktok_status(data_dict)
        if status_code not in (None, 0):
            return False
        return cls._is_valid_user(cls._extract_raw_user(data_dict))

    def _classify_empty_response(self, data_dict: object) -> bool:
        if not isinstance(data_dict, dict):
            self.record_error("rate_limited")
            return False
        status_code, status_msg = self.extract_tiktok_status(data_dict)
        if status_code not in (None, 0):
            error_code = self.classify_tiktok_status(
                status_code,
                not_found_codes=self.USER_NOT_FOUND_CODES,
                private_codes=self.USER_PRIVATE_CODES,
            )
        elif self._extract_raw_user(data_dict) is not None:
            error_code = "upstream_error"
        else:
            error_code = self.classify_tiktok_status(
                status_code,
                not_found_codes=self.USER_NOT_FOUND_CODES,
                private_codes=self.USER_PRIVATE_CODES,
            )
        terminal = error_code in self.TERMINAL_ERROR_CODES
        self.record_error(error_code, status_code, status_msg, terminal=terminal)
        return terminal

    def _handle_json_response(self, data_dict: object):
        if self._has_valid_user_info(data_dict):
            self.reset_error_state()
            return data_dict
        terminal = self._classify_empty_response(data_dict)
        return data_dict if terminal else None

    def check_response(
        self,
        data_dict: dict,
        *args,
        **kwargs,
    ):
        if self._has_valid_user_info(data_dict):
            self.reset_error_state()
            self.append_response(data_dict["userInfo"])
        else:
            self._classify_empty_response(data_dict)
            self.log.warning(
                f"Failed to fetch TikTok user info (error_code={self.last_error_code}, status_code={self.last_upstream_status_code})"
            )

    def append_response(
        self,
        data: dict,
        *args,
        **kwargs,
    ) -> None:
        self.response.append(data)

    def generate_params(
        self,
    ) -> dict:
        return self.params | {
            "abTestVersion": "[object Object]",
            "appType": "m",
            "secUid": self.sec_user_id,
            "uniqueId": self.unique_id,
            "user": "[object Object]",
        }


async def test():
    from src.testers import Params

    async with Params() as params:
        InfoTikTok.params["msToken"] = params.ms_token_tiktok
        i = InfoTikTok(
            params,
            unique_id="",
            sec_user_id="",
        )
        print(await i.run())


if __name__ == "__main__":
    from asyncio import run

    run(test())
