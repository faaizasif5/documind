"""Run the server over stdio: ``documind-mcp`` or ``python -m documind_mcp``."""

import asyncio
import logging
import os
import sys

from documind_mcp.api import DocuMindApi
from documind_mcp.config import Config, ConfigError, load_config
from documind_mcp.server import build_server


async def _serve(config: Config) -> None:
    async with DocuMindApi(config) as api:
        await build_server(api).run_stdio_async()


def main() -> int:
    # stdout carries the protocol, so everything meant for people goes to stderr.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        config = load_config(os.environ)
    except ConfigError as exc:
        print(f"documind-mcp: {exc}", file=sys.stderr)
        return 2
    try:
        asyncio.run(_serve(config))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
