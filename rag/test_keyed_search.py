"""没有密钥时不构造网页搜索客户端。"""

from __future__ import annotations

from keyed_search import TAVILY_API_KEY, KeyedWebSearch

QUERY = "火球术"
MAX_RESULTS = 5


class _Tool:
    def __init__(self) -> None:
        self.payloads: list[dict[str, str]] = []

    def invoke(self, payload: dict[str, str]) -> dict[str, list[dict[str, str]]]:
        self.payloads.append(payload)
        return {"results": []}


def test_missing_key_does_not_build(monkeypatch) -> None:
    monkeypatch.delenv(TAVILY_API_KEY, raising=False)

    def build(max_results: int) -> _Tool:
        raise AssertionError(max_results)

    found = KeyedWebSearch(build).search(QUERY, MAX_RESULTS)
    assert found == {"results": []}


def test_present_key_invokes_the_tool(monkeypatch) -> None:
    monkeypatch.setenv(TAVILY_API_KEY, "present")
    tool = _Tool()
    found = KeyedWebSearch(lambda _max_results: tool).search(QUERY, MAX_RESULTS)
    assert found == {"results": []}
    assert tool.payloads == [{"query": QUERY}]
