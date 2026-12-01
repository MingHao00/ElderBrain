"""把对话模型和三个工具接成提问运行时的一步。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from agent_memory import MemoryArchive, memory_search
from generation_call import (
    EXPERIMENT_TEMPERATURE,
    MAX_TOKENS,
    QWEN_MODEL,
    qwen_body,
    qwen_client,
)
from modules.data_preparation import RagPiece
from modules.published_retrieval import (
    PublishedHybridSearch,
    parent_sections_from_chunks,
)
from rag_search import PinnedIndex, SearchParents, rag_search
from turn_run import ModelStep, TurnState
from web_agent import SYSTEM_PROMPT, TOOL_RUN_LIMIT
from web_tools import SearchClient, web_search

ARG_SEP = "\x1f"
QUERY_FIELD = "query"
RAG_TOOL = "rag_search"
WEB_TOOL = "web_search"
MEMORY_TOOL = "memory_search"
TOOL_NAMES = frozenset({RAG_TOOL, WEB_TOOL, MEMORY_TOOL})
ROLE_SYSTEM = "system"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
NO_WEB = "没有网页结果。"
NO_MEMORY = "这个对话还没有换下的原文。"
NO_TOOL = "没有这个工具。"
EMPTY_REPLY = "生成接口没有返回正文"
RESULT_CHAR_LIMIT = 4000
TRUNCATED = "结果已截断。"
TAVILY_API_KEY = "TAVILY_API_KEY"
TOOL_CHOICE_AUTO = "auto"


@dataclass(frozen=True)
class ChatReply:
    """模型这一步的正文。tool_name 为空表示不再调用工具。"""

    text: str
    tool_name: str
    arguments: str


class ChatClient:
    """一步对话。测试注入脚本，进程里用千问。"""

    def complete(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, object]],
    ) -> ChatReply:
        """根据消息和工具名单返回一步。"""
        raise NotImplementedError


class LiveSession:
    """一轮里的模型和工具。参数按记号分开保存，避免两轮串线。"""

    def __init__(
        self,
        pinned: PinnedIndex,
        search_parents: SearchParents,
        search_client: SearchClient,
        chat: ChatClient,
        archive: MemoryArchive,
    ) -> None:
        self._pinned = pinned
        self._search_parents = search_parents
        self._search_client = search_client
        self._chat = chat
        self._archive = archive
        self._pending: dict[str, tuple[str, str]] = {}
        self._issued = 0

    def step(self, state: TurnState) -> ModelStep:
        """问一次模型。已满 5 次就不再提供工具。"""
        allow_tools = len(state.tool_results) < TOOL_RUN_LIMIT
        tools = _specs() if allow_tools else []
        reply = self._chat.complete(_messages(state), tools)
        if not allow_tools or reply.tool_name not in TOOL_NAMES:
            return _text_step(reply.text)
        token = self._token()
        self._pending[token] = _stored_query(reply.arguments, state)
        name = f"{reply.tool_name}{ARG_SEP}{token}"
        return ModelStep(reply.text, name)

    def run(self, raw_name: str) -> str:
        """执行这一步点名的工具。抓页不在名单里。"""
        name, _mark, token = raw_name.partition(ARG_SEP)
        query, question = self._pending.pop(token, ("", ""))
        if name == RAG_TOOL:
            return _clip(_rag_text(self._pinned, self._search_parents, query, question))
        if name == WEB_TOOL:
            return _clip(_web_text(query, self._search_client))
        if name == MEMORY_TOOL:
            return _clip(_memory_text(self._archive, query))
        return NO_TOOL

    def _token(self) -> str:
        self._issued += 1
        return str(self._issued)


class QwenChat:
    """千问的一步。密钥只从环境变量读取。"""

    def complete(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, object]],
    ) -> ChatReply:
        response = qwen_client().chat.completions.create(**_qwen_request(messages, tools))
        return _from_response(response)


def open_live_turn(
    pinned: PinnedIndex,
    search_parents: SearchParents,
    search_client: SearchClient,
    chat: ChatClient,
    archive: MemoryArchive | None = None,
) -> tuple[Callable[[TurnState], ModelStep], Callable[[str], str]]:
    """返回同一会话的模型和工具。"""
    session = LiveSession(
        pinned,
        search_parents,
        search_client,
        chat,
        archive if archive is not None else MemoryArchive(),
    )
    return session.step, session.run


def published_parents(retrieval: PublishedHybridSearch) -> SearchParents:
    """用这次读到的已发布块拼父节。版本号由钉住的索引事先检查。"""

    def search(query: str, index_version: str) -> Sequence[RagPiece]:
        del index_version
        hits, chunks = retrieval.search_with_published(query)
        return parent_sections_from_chunks(chunks, hits)

    return search


def _messages(state: TurnState) -> list[dict[str, str]]:
    question = state.user_messages[-1] if state.user_messages else ""
    rows = [
        {"role": ROLE_SYSTEM, "content": SYSTEM_PROMPT},
        {"role": ROLE_USER, "content": question},
    ]
    for item in state.tool_results:
        rows.append({
            "role": ROLE_USER,
            "content": f"工具 {_public_name(item.name)} 的结果：{item.content}",
        })
    if state.partial_text:
        rows.append({"role": ROLE_ASSISTANT, "content": state.partial_text})
    return rows


def _public_name(raw: str) -> str:
    name, _mark, _token = raw.partition(ARG_SEP)
    return name


def _text_step(text: str) -> ModelStep:
    if not text.strip():
        raise ValueError(EMPTY_REPLY)
    return ModelStep(text, None)


def _stored_query(arguments: str, state: TurnState) -> tuple[str, str]:
    question = state.user_messages[-1] if state.user_messages else ""
    query = _argument_query(arguments)
    if not query:
        return question, question
    return query, question


def _argument_query(arguments: str) -> str:
    try:
        payload = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return ""
    if not isinstance(payload, dict):
        return ""
    query = payload.get(QUERY_FIELD, "")
    if isinstance(query, str):
        return query.strip()
    return ""


def _rag_text(
    pinned: PinnedIndex,
    search_parents: SearchParents,
    query: str,
    question: str,
) -> str:
    hits = rag_search(pinned, search_parents, query, question)
    rows = [
        {"entry_id": hit.entry_id, "title": hit.title, "text": hit.text, "score": hit.score}
        for hit in hits
    ]
    if not rows:
        return "没有父节。"
    return json.dumps(rows, ensure_ascii=False)


def _web_text(query: str, client: SearchClient) -> str:
    # 没有密钥时不调用客户端。Tavily 会在构造时读取这个变量。
    if not os.getenv(TAVILY_API_KEY, "").strip():
        return NO_WEB
    hits = web_search(query, client)
    if not hits:
        return NO_WEB
    return json.dumps(hits, ensure_ascii=False)


def _qwen_request(
    messages: list[dict[str, str]],
    tools: list[dict[str, object]],
) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": QWEN_MODEL,
        "temperature": EXPERIMENT_TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "messages": messages,
        "extra_body": qwen_body(),
    }
    if not tools:
        return payload
    return {**payload, "tools": tools, "tool_choice": TOOL_CHOICE_AUTO}


def _memory_text(archive: MemoryArchive, query: str) -> str:
    found = memory_search(archive, "", query)
    if not found:
        return NO_MEMORY
    return json.dumps(found, ensure_ascii=False)


def _clip(text: str) -> str:
    if len(text) <= RESULT_CHAR_LIMIT:
        return text
    return text[:RESULT_CHAR_LIMIT] + TRUNCATED


def _specs() -> list[dict[str, object]]:
    return [
        _spec(RAG_TOOL, "检索已发布规则，只返回父节。"),
        _spec(WEB_TOOL, "搜索网页。"),
        _spec(MEMORY_TOOL, "搜索本对话里被压缩换下的原文。"),
    ]


def _spec(name: str, description: str) -> dict[str, object]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {QUERY_FIELD: {"type": "string"}},
                "required": [QUERY_FIELD],
            },
        },
    }


def _from_response(response: object) -> ChatReply:
    choices = getattr(response, "choices", None) or []
    message = choices[0].message if choices else None
    if message is None:
        return ChatReply("", "", "")
    calls = getattr(message, "tool_calls", None) or []
    text = message.content if isinstance(message.content, str) else ""
    if not calls:
        return ChatReply(text, "", "")
    function = calls[0].function
    arguments = function.arguments if isinstance(function.arguments, str) else "{}"
    name = function.name if isinstance(function.name, str) else ""
    return ChatReply(text, name, arguments)
