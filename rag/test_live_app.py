"""启动接线返回可调用的模型和工具，且不联网。"""

from __future__ import annotations

from types import SimpleNamespace

from live_app import open_attached
from modules.published_retrieval import PublishedHybridSearch

VERSION = "idx-test"


def test_open_attached_returns_callables(monkeypatch) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.setattr(
        "live_app.published_index_version",
        lambda _database: VERSION,
    )
    retrieval = PublishedHybridSearch.__new__(PublishedHybridSearch)
    model, tool = open_attached(
        SimpleNamespace(retrieval=retrieval),
        SimpleNamespace(db=object()),
    )
    assert callable(model)
    assert callable(tool)
