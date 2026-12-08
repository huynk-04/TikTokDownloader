from json.decoder import JSONDecodeError
from ssl import SSLError
from typing import TYPE_CHECKING, Union

from curl_cffi.requests.exceptions import HTTPError, RequestException, Timeout

from ..translation import _

if TYPE_CHECKING:
    from ..record import BaseLogger, LoggerManager

__all__ = [
    "capture_error_params",
    "capture_error_request",
]


def capture_error_params(function):
    async def inner(logger: Union["BaseLogger", "LoggerManager"], *args, **kwargs):
        try:
            return await function(logger, *args, **kwargs)
        except (
            JSONDecodeError,
            UnicodeDecodeError,
        ):
            logger.error("Response content is not valid JSON data")
        except HTTPError as e:
            logger.error(f"Unexpected HTTP status error: {e}")
        except Timeout as e:
            logger.error(f"Request timed out: {e}")
        except (
            RequestException,
            SSLError,
        ) as e:
            logger.error(f"Network/SSL error: {e}")
        return None

    return inner


def capture_error_request(function):
    async def inner(self, *args, **kwargs):
        try:
            return await function(self, *args, **kwargs)
        except (JSONDecodeError, UnicodeDecodeError):
            self.log.error(
                "Response body is not valid JSON; possible rate-limit or expired cookie."
            )
            if hasattr(self, "record_error"):
                self.record_error("rate_limited")
        except HTTPError as e:
            self.log.error(f"Unexpected HTTP status error: {e}")
            http_status = getattr(getattr(e, "response", None), "status_code", None)
            error_code = "rate_limited" if http_status == 429 else "upstream_error"
            if hasattr(self, "record_error"):
                self.record_error(error_code, upstream_status_code=http_status)
        except Timeout as e:
            self.log.error(f"Request timed out: {e}")
            if hasattr(self, "record_error"):
                self.record_error("upstream_error")
        except (
            RequestException,
            SSLError,
        ) as e:
            self.log.error(f"Network/SSL error: {e}")
            if hasattr(self, "record_error"):
                self.record_error("upstream_error")
        return None

    return inner
