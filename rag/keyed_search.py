"""没有网页搜索密钥时不构造 Tavily。"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence

TAVILY_API_KEY = "TAVILY_API_KEY"


class KeyedWebSearch:
    """有密钥才创建搜索客户端。没有密钥时返回空结果。"""

    def __init__(self, build: Callable[[int], object] | None = None) -> None:
        self._build = build or _tavily

    def search(
        self,
        query: str,
        max_results: int,
    ) -> Mapping[str, Sequence[Mapping[str, object]]]:
        """按查询词搜索。密钥为空时不调用 build。"""
        if not os.getenv(TAVILY_API_KEY, "").strip():
            return {"results": []}
        raw = self._build(max_results).invoke({"query": query})
        if isinstance(raw, Mapping):
            return raw
        return {"results": []}


def _tavily(max_results: int) -> object:
    from langchain_tavily import TavilySearch

    return TavilySearch(max_results=max_results)
