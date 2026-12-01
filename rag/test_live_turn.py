"""注入的模型按一步返回，工具只执行检索、网页搜索和记忆搜索。"""

from __future__ import annotations

import json

from agent_memory import MemoryArchive
from live_turn import (
    ARG_SEP,
    MEMORY_TOOL,
    RAG_TOOL,
    WEB_TOOL,
    ChatReply,
    LiveSession,
    open_live_turn,
)
from modules.data_preparation import RagPiece
from rag_search import PinnedIndex
from turn_run import ToolObservation, TurnState
from web_agent import TOOL_RUN_LIMIT

PARENT_TEXT = "射程 150 尺。"
ENTRY_ID = "fireball"
QUESTION = "火球术射程是多少"
QUERY = "火球术 射程"
FINAL_TEXT = "火球术射程见原文。"
VERSION = "idx-test"


class ScriptChat:
    """按预先写好的回复回答，并记下每次是否带上工具。"""

    def __init__(self, replies: list[ChatReply]) -> None:
        self._replies = list(replies)
        self.tool_lists: list[list[dict[str, object]]] = []

    def complete(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, object]],
    ) -> ChatReply:
        self.tool_lists.append(tools)
        self.messages = messages
        return self._replies.pop(0)


class RecordingSearch:
    """记下查询词。没有密钥时不该被调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def search(self, query: str, max_results: int) -> dict[str, list[dict[str, str]]]:
        self.calls.append((query, max_results))
        return {"results": []}


def test_one_search_then_the_final_sentence() -> None:
    chat = ScriptChat([
        ChatReply("", RAG_TOOL, json.dumps({"query": QUERY})),
        ChatReply(FINAL_TEXT, "", ""),
    ])
    seen: list[str] = []
    model, tool = open_live_turn(
        PinnedIndex(VERSION),
        _parents(seen),
        RecordingSearch(),
        chat,
    )
    state = TurnState((QUESTION,), "", ())
    step = model(state)
    assert step.tool_name is not None
    assert step.tool_name.startswith(RAG_TOOL + ARG_SEP)
    found = tool(step.tool_name)
    assert PARENT_TEXT in found
    assert seen == [QUERY]
    done = model(TurnState((QUESTION,), "", (ToolObservation(step.tool_name, found),)))
    assert done.tool_name is None
    assert done.partial_text == FINAL_TEXT
    assert RAG_TOOL in chat.messages[-1]["content"]
    assert ARG_SEP not in chat.messages[-1]["content"]


def test_the_sixth_call_is_not_offered_a_tool() -> None:
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    prior = tuple(ToolObservation(RAG_TOOL, "已有") for _ in range(TOOL_RUN_LIMIT))
    model, _tool = open_live_turn(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
    )
    step = model(TurnState((QUESTION,), "", prior))
    assert step.tool_name is None
    assert chat.tool_lists == [[]]


def test_web_search_without_a_key_does_not_call_the_client(monkeypatch) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    chat = ScriptChat([
        ChatReply("", WEB_TOOL, json.dumps({"query": QUERY})),
    ])
    client = RecordingSearch()
    session = LiveSession(PinnedIndex(VERSION), _parents([]), client, chat, MemoryArchive())
    step = session.step(TurnState((QUESTION,), "", ()))
    assert step.tool_name is not None
    found = session.run(step.tool_name)
    assert client.calls == []
    assert found == "没有网页结果。"


def test_memory_search_without_a_conversation_is_empty() -> None:
    chat = ScriptChat([
        ChatReply("", MEMORY_TOOL, json.dumps({"query": QUERY})),
    ])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
    )
    step = session.step(TurnState((QUESTION,), "", ()))
    assert step.tool_name is not None
    assert session.run(step.tool_name) == "这个对话还没有换下的原文。"


def _parents(seen: list[str]):
    def search(query: str, index_version: str) -> list[RagPiece]:
        assert index_version == VERSION
        seen.append(query)
        return [_parent()]

    return search


def _parent() -> RagPiece:
    return RagPiece(
        PARENT_TEXT,
        {
            "doc_type": "parent",
            "entry_id": ENTRY_ID,
            "title": "火球术",
        },
    )
