"""The real process over stdio."""

import os
import subprocess
import sys

from mcp import Client, StdioServerParameters, stdio_client


def _env(**extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("DOCUMIND_")}
    return env | extra


def test_missing_key_exits_with_a_hint_and_clean_stdout() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "documind_mcp"],
        env=_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 2
    assert "DOCUMIND_API_KEY" in result.stderr
    assert result.stdout == ""


async def test_stdio_handshake_and_tool_error() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "documind_mcp"],
        # Nothing listens on port 1, so the call fails without leaving this computer.
        env=_env(DOCUMIND_API_KEY="dm_test", DOCUMIND_API_URL="http://127.0.0.1:1/api/v1"),
    )
    async with Client(stdio_client(params)) as client:
        tools = (await client.list_tools()).tools
        result = await client.call_tool("list_documents", {})
    assert len(tools) == 3
    assert result.is_error is True
