from asyncio import CancelledError, run
from sys import argv

from src.application import TikTokDownloader


async def main():
    server_mode = "--server" in argv[1:]
    async with TikTokDownloader() as downloader:
        try:
            await downloader.run(server_mode=server_mode)
        except (
            KeyboardInterrupt,
            CancelledError,
        ):
            return


if __name__ == "__main__":
    run(main())
