"""Agent tool input errors that never reach the database (no Postgres needed)."""

import uuid
from typing import Any

import pytest

from app.services.agent_tools import AGENT_TOOLS, AgentToolbox
from app.services.providers.base import ToolCall


class _NoDatabase:
    def __call__(self) -> Any:
        raise AssertionError("the database must not be touched")


class _NoEmbedder:
    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise AssertionError("must not embed")

    async def embed_query(self, text: str) -> list[float]:
        raise AssertionError("must not embed")


def _toolbox() -> AgentToolbox:
    return AgentToolbox(_NoDatabase(), _NoEmbedder(), uuid.uuid4())  # type: ignore[arg-type]


async def test_unparseable_arguments_are_reported_to_the_model() -> None:
    call = ToolCall(id="c", name="search_documents", arguments=None, raw_arguments="{bad")

    result = await _toolbox().run(call)

    assert result.content == "Error: the arguments for search_documents were not valid JSON."


async def test_unknown_tool_is_reported() -> None:
    call = ToolCall(id="c", name="delete_everything", arguments={}, raw_arguments="{}")

    assert (
        await _toolbox().run(call)
    ).content == "Error: there is no tool named 'delete_everything'."


async def test_search_needs_a_query() -> None:
    call = ToolCall(id="c", name="search_documents", arguments={"query": " "}, raw_arguments="{}")

    assert (await _toolbox().run(call)).content == (
        "Error: search_documents needs a non-empty 'query'."
    )


@pytest.mark.parametrize(
    ("tool", "arguments", "named"),
    [
        ("search_documents", {}, "query"),
        ("search_documents", {"query": 5}, "query"),
        ("search_documents", {"query": "q", "document": 2}, "document"),
        ("read_page", {}, "document, page"),
        ("read_page", {"document": "D1", "page": "two"}, "page"),
        ("read_page", {"document": "D1", "page": True}, "page"),
        ("read_page", {"document": "D1", "page": None}, "page"),
    ],
)
async def test_invalid_arguments_are_named_for_the_model(
    tool: str, arguments: dict[str, Any], named: str
) -> None:
    call = ToolCall(id="c", name=tool, arguments=arguments, raw_arguments="{}")

    assert (await _toolbox().run(call)).content == (
        f"Error: {tool} got missing or invalid arguments: {named}."
    )


def test_tool_names_are_unique_and_documented() -> None:
    names = [tool.name for tool in AGENT_TOOLS]

    assert len(set(names)) == len(names) == 3
    assert all(tool.description for tool in AGENT_TOOLS)
