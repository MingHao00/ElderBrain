"""把对话模型和五个只读工具接成提问运行时的一步。"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from agent_memory import (
    CountTokens,
    MemoryArchive,
    Summarize,
    compress_messages,
    memory_search,
)
from generation_call import (
    EXPERIMENT_TEMPERATURE,
    MAX_TOKENS,
    QWEN_MODEL,
    QWEN_TIER_256K,
    qwen_body,
    qwen_client,
)
from modules.data_preparation import RagPiece
from modules.published_retrieval import (
    PublishedHybridSearch,
    parent_sections_from_chunks,
)
from file_search import ConversationFile, search_conversation_files
from page_fetch import HttpsPage
from rag_search import PinnedIndex, SearchParents, rag_search
from turn_run import ModelStep, ToolObservation, TurnState
from web_agent import RULES_SKILL, SYSTEM_PROMPT, TOOL_RUN_LIMIT
from web_tools import (
    CONTENT_FIELD,
    FETCH_DENIED,
    URL_FIELD,
    PageClient,
    SearchClient,
    fetch_page,
    web_search,
)

ARG_SEP = "\x1f"
QUERY_FIELD = "query"
RAG_TOOL = "rag_search"
WEB_TOOL = "web_search"
MEMORY_TOOL = "memory_search"
FILE_TOOL = "file_search"
FETCH_TOOL = "fetch_page"
TOOL_NAMES = frozenset({RAG_TOOL, WEB_TOOL, MEMORY_TOOL, FILE_TOOL, FETCH_TOOL})
FETCH_DESCRIPTION = "抓取本轮用户原文或本轮网页搜索结果里已经出现过的一条 https。"
ROLE_SYSTEM = "system"
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"
NO_WEB = "没有网页结果。"
NO_MEMORY = "这个对话还没有换下的原文。"
NO_FILE = "这个对话还没有可搜索的文件。"
NO_FILE_HIT = "没有命中的行。"
NO_TOOL = "没有这个工具。"
EMPTY_REPLY = "生成接口没有返回正文"
SUMMARY_INSTRUCTION = "把这些较早的对话收成一段摘要，保留问题、数字和结论。不要调用工具。"
SUMMARY_FALLBACK = "较早的对话已收成摘要。"
RESULT_CHAR_LIMIT = 4000
TRUNCATED = "结果已截断。"
TAVILY_API_KEY = "TAVILY_API_KEY"
TOOL_CHOICE_AUTO = "auto"
FileLookup = Callable[[str], Sequence[ConversationFile]]


@dataclass(frozen=True)
class _PendingCall:
    """这一步的工具参数。抓页另外记下地址和本轮搜索结果。"""

    query: str
    question: str
    conversation_id: str
    page_url: str
    search_hits: tuple[dict[str, str], ...]


_NO_CALL = _PendingCall("", "", "", "", ())


@dataclass(frozen=True)
class ChatReply:
    """模型这一步的正文。tool_name 为空表示不再调用工具。"""

    text: str
    tool_name: str
    arguments: str
    fragments: tuple[str, ...] = ()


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
        *,
        window_tokens: int = QWEN_TIER_256K,
        count_tokens: CountTokens | None = None,
        summarize: Summarize | None = None,
        files: Sequence[ConversationFile] = (),
        file_lookup: FileLookup | None = None,
        page_client: PageClient | None = None,
    ) -> None:
        self._pinned = pinned
        self._search_parents = search_parents
        self._search_client = search_client
        self._chat = chat
        self._archive = archive
        self._window = window_tokens
        self._count = count_tokens or _count_chars
        self._summarize = summarize
        self._files = tuple(files)
        self._lookup = file_lookup
        self._page = page_client
        self._pending: dict[str, _PendingCall] = {}
        self._issued = 0
        self._issue_lock = threading.Lock()

    def step(self, state: TurnState) -> ModelStep:
        """问一次模型。已满 5 次就不再提供工具。"""
        allow_tools = len(state.tool_results) < TOOL_RUN_LIMIT
        reply = self._chat.complete(self._prompt(state), _offered(allow_tools))
        return self._as_step(reply, allow_tools, state)

    def stream_step(self, state: TurnState) -> Iterator[str | ModelStep]:
        """有流式接口就逐片产出，否则一次完成。对话号跟这一步的记号一起存。

        Args:
            state: 当前轮，包含本场对话号。

        Yields:
            正文片段，最后一项是 ModelStep。
        """
        if not hasattr(self._chat, "stream_step"):
            yield self.step(state)
            return
        yield from self._stream_chat(state)

    def _stream_chat(self, state: TurnState) -> Iterator[str | ModelStep]:
        allow_tools = len(state.tool_results) < TOOL_RUN_LIMIT
        pieces: list[str] = []
        reply = ChatReply("", "", "")
        streamed = self._chat.stream_step(self._prompt(state), _offered(allow_tools))
        for item in streamed:
            if isinstance(item, str):
                if item:
                    pieces.append(item)
                    yield item
                continue
            reply = item
        stored = ChatReply(reply.text, reply.tool_name, reply.arguments, tuple(pieces))
        yield self._as_step(stored, allow_tools, state)

    def _as_step(self, reply: ChatReply, allow_tools: bool, state: TurnState) -> ModelStep:
        if not allow_tools or reply.tool_name not in TOOL_NAMES:
            return _text_step(reply.text, reply.fragments)
        token = self._token()
        query, question = _stored_query(reply.arguments, state)
        self._pending[token] = _PendingCall(
            query,
            question,
            state.conversation_id,
            _argument_text(reply.arguments, URL_FIELD),
            _search_hits(state.tool_results),
        )
        name = f"{reply.tool_name}{ARG_SEP}{token}"
        return ModelStep(reply.text, name, reply.fragments)

    def run(self, raw_name: str) -> str:
        """执行这一步点名的工具。抓页只抓本轮已经出现过的 https。"""
        name, _mark, token = raw_name.partition(ARG_SEP)
        call = self._pending.pop(token, _NO_CALL)
        if name == RAG_TOOL:
            return _clip(_rag_text(
                self._pinned, self._search_parents, call.query, call.question,
            ))
        if name == WEB_TOOL:
            return _clip(_web_text(call.query, self._search_client))
        if name == MEMORY_TOOL:
            return _clip(_memory_text(self._archive, call.conversation_id, call.query))
        if name == FILE_TOOL:
            files = self._known_files(call.conversation_id)
            return _clip(_file_text(call.conversation_id, call.query, files))
        if name == FETCH_TOOL:
            return _clip(_page_text(call, self._page))
        return NO_TOOL

    def _known_files(self, conversation_id: str) -> Sequence[ConversationFile]:
        """上传之后按对话号现查。没有查询函数时用构造时传入的列表。"""
        if self._lookup is None:
            return self._files
        return self._lookup(conversation_id)

    def _token(self) -> str:
        """记号只在这一把锁里增加，避免两场同时组工具名时撞车。"""
        with self._issue_lock:
            self._issued += 1
            return str(self._issued)

    def _prompt(self, state: TurnState) -> list[dict[str, str]]:
        """压缩只改送给模型的副本。页面上的原话不在这里删。"""
        summarize = self._summarize or _chat_summary(self._chat)
        spoken = _fit_spoken(state, self._archive, self._window, self._count, summarize)
        return _messages(state, spoken)


class QwenChat:
    """千问的一步。密钥只从环境变量读取。"""

    def complete(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, object]],
    ) -> ChatReply:
        """聚合流式响应。请求失败时异常原样抛出。"""
        pieces: list[str] = []
        reply = ChatReply("", "", "")
        for item in self.stream_step(messages, tools):
            if isinstance(item, str):
                pieces.append(item)
                continue
            reply = item
        return ChatReply(reply.text, reply.tool_name, reply.arguments, tuple(pieces))

    def stream_step(
        self,
        messages: list[dict[str, str]],
        tools: list[dict[str, object]],
    ) -> Iterator[str | ChatReply]:
        """打开流式响应，逐片产出正文，最后产出整步。

        Args:
            messages: 已经拼好的对话消息。
            tools: 这一步允许的工具名单。空名单表示不再调用工具。

        Yields:
            正文片段，最后一项是 ChatReply。

        Raises:
            Exception: 请求失败时原样抛出。
        """
        response = qwen_client().chat.completions.create(
            **_qwen_request(messages, tools, stream=True),
        )
        yield from _read_qwen_stream(response)


class BoundTurn:
    """同一场会话的模型。可以直接调用，也可以流式取一步。"""

    def __init__(self, session: LiveSession) -> None:
        self._session = session

    def __call__(self, state: TurnState) -> ModelStep:
        """按当前轮状态完成一步。

        Args:
            state: 用户消息、半截正文、工具结果和对话号。

        Returns:
            这一步的正文、可选工具名和片段。
        """
        return self._session.step(state)

    def stream_step(self, state: TurnState) -> Iterator[str | ModelStep]:
        """逐片产出正文，最后产出 ModelStep。

        Args:
            state: 用户消息、半截正文、工具结果和对话号。

        Returns:
            先是正文片段，最后一项是这一步。
        """
        return self._session.stream_step(state)


def open_live_turn(
    pinned: PinnedIndex,
    search_parents: SearchParents,
    search_client: SearchClient,
    chat: ChatClient,
    archive: MemoryArchive | None = None,
    file_lookup: FileLookup | None = None,
    page_client: PageClient | None = None,
) -> tuple[BoundTurn, Callable[[str], str]]:
    """返回同一会话的模型和工具。模型既能整步调用，也有 stream_step。"""
    session = LiveSession(
        pinned,
        search_parents,
        search_client,
        chat,
        archive if archive is not None else MemoryArchive(),
        file_lookup=file_lookup,
        page_client=page_client if page_client is not None else HttpsPage(),
    )
    return BoundTurn(session), session.run


def published_parents(retrieval: PublishedHybridSearch) -> SearchParents:
    """用这次读到的已发布块拼父节。版本号由钉住的索引事先检查。"""

    def search(query: str, index_version: str) -> Sequence[RagPiece]:
        del index_version
        hits, chunks = retrieval.search_with_published(query)
        return parent_sections_from_chunks(chunks, hits)

    return search


def _messages(
    state: TurnState,
    spoken: Sequence[BaseMessage] | None = None,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = [
        {"role": ROLE_SYSTEM, "content": _system_content()},
    ]
    if spoken is None:
        question = state.user_messages[-1] if state.user_messages else ""
        rows.append({"role": ROLE_USER, "content": question})
    else:
        rows.extend(_spoken_rows(spoken))
    for item in state.tool_results:
        rows.append({
            "role": ROLE_USER,
            "content": f"工具 {_public_name(item.name)} 的结果：{item.content}",
        })
    if state.partial_text:
        rows.append({"role": ROLE_ASSISTANT, "content": state.partial_text})
    return rows


def _fit_spoken(
    state: TurnState,
    archive: MemoryArchive,
    window_tokens: int,
    count_tokens: CountTokens,
    summarize: Summarize,
) -> list[BaseMessage]:
    """只压缩已落盘前文。当前问题始终原样接在后面，不占尾部预算。"""
    prior = _compress_history(state, archive, window_tokens, count_tokens, summarize)
    question = state.user_messages[-1] if state.user_messages else ""
    if not question:
        return prior
    return [*prior, HumanMessage(content=question)]


def _compress_history(
    state: TurnState,
    archive: MemoryArchive,
    window_tokens: int,
    count_tokens: CountTokens,
    summarize: Summarize,
) -> list[BaseMessage]:
    messages = [_as_message(role, text) for role, text in state.history]
    if not messages:
        return []
    return compress_messages(
        messages,
        conversation_id=state.conversation_id,
        window_tokens=window_tokens,
        count_tokens=count_tokens,
        summarize=summarize,
        archive=archive,
    )


def _spoken_rows(spoken: Sequence[BaseMessage]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for message in spoken:
        text = message.content if isinstance(message.content, str) else ""
        if not text:
            continue
        role = ROLE_USER if isinstance(message, HumanMessage) else ROLE_ASSISTANT
        rows.append({"role": role, "content": text})
    return rows


def _as_message(role: str, text: str) -> BaseMessage:
    if role == ROLE_ASSISTANT:
        return AIMessage(content=text)
    return HumanMessage(content=text)


def _count_chars(messages: Sequence[BaseMessage]) -> int:
    """没有分词器时按字符计，避免把中文估少。"""
    total = 0
    for message in messages:
        content = message.content
        if isinstance(content, str):
            total += len(content)
    return total


def _chat_summary(chat: ChatClient) -> Summarize:
    def summarize(replaced: Sequence[BaseMessage]) -> AIMessage:
        return _summarize_replaced(chat, replaced)

    return summarize


def _summarize_replaced(chat: ChatClient, replaced: Sequence[BaseMessage]) -> AIMessage:
    """只在压缩发生时调用。不带工具，避免摘要本身再去检索。"""
    body = "\n".join(_plain(message) for message in replaced)
    reply = chat.complete(
        [
            {"role": ROLE_SYSTEM, "content": SUMMARY_INSTRUCTION},
            {"role": ROLE_USER, "content": body},
        ],
        [],
    )
    text = reply.text.strip() or SUMMARY_FALLBACK
    return AIMessage(content=text)


def _plain(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return ""


def _public_name(raw: str) -> str:
    name, _mark, _token = raw.partition(ARG_SEP)
    return name


def _system_content() -> str:
    return f"{SYSTEM_PROMPT}\n{RULES_SKILL}"


def _offered(allow_tools: bool) -> list[dict[str, object]]:
    if allow_tools:
        return _specs()
    return []


def _text_step(text: str, fragments: tuple[str, ...] = ()) -> ModelStep:
    if not text.strip():
        raise ValueError(EMPTY_REPLY)
    return ModelStep(text, None, fragments)


def _stored_query(arguments: str, state: TurnState) -> tuple[str, str]:
    question = state.user_messages[-1] if state.user_messages else ""
    query = _argument_query(arguments)
    if not query:
        return question, question
    return query, question


def _argument_query(arguments: str) -> str:
    return _argument_text(arguments, QUERY_FIELD)


def _argument_text(arguments: str, field: str) -> str:
    value = _object_payload(arguments).get(field, "")
    if isinstance(value, str):
        return value.strip()
    return ""


def _object_payload(arguments: str) -> dict[str, object]:
    try:
        payload = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {}
    if isinstance(payload, dict):
        return payload
    return {}


def _search_hits(
    results: tuple[ToolObservation, ...],
) -> tuple[dict[str, str], ...]:
    """只认本轮网页搜索交回的 JSON。别的工具结果里的地址不算出现过。"""
    found: list[dict[str, str]] = []
    for item in results:
        if _public_name(item.name) != WEB_TOOL:
            continue
        found.extend(_hit_rows(item.content))
    return tuple(found)


def _hit_rows(content: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for item in _json_list(content):
        row = _hit_row(item)
        if row is not None:
            rows.append(row)
    return rows


def _json_list(content: str) -> list[object]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return []
    if isinstance(payload, list):
        return payload
    return []


def _hit_row(row: object) -> dict[str, str] | None:
    if not isinstance(row, dict):
        return None
    url = row.get(URL_FIELD, "")
    if isinstance(url, str) and url:
        return {URL_FIELD: url}
    return None


def _page_text(call: _PendingCall, client: PageClient | None) -> str:
    """没有客户端时直接拒绝，避免在这里发起网络。"""
    if client is None:
        return FETCH_DENIED
    return fetch_page(call.page_url, client, call.question, call.search_hits)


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
    return json.dumps(_fit_hits(hits), ensure_ascii=False)


def _fit_hits(hits: list[dict[str, str]]) -> list[dict[str, str]]:
    """缩短摘要，让整段 JSON 仍不超过上限，地址保持完整。"""
    kept: list[dict[str, str]] = []
    for hit in hits:
        if _within_limit([*kept, hit]):
            kept.append(hit)
            continue
        shortened = _shrink_hit(kept, hit)
        if shortened is not None:
            kept.append(shortened)
        break
    return kept


def _within_limit(hits: list[dict[str, str]]) -> bool:
    return len(json.dumps(hits, ensure_ascii=False)) <= RESULT_CHAR_LIMIT


def _shrink_hit(
    kept: list[dict[str, str]],
    hit: dict[str, str],
) -> dict[str, str] | None:
    content = hit.get(CONTENT_FIELD, "")
    size = _longest_prefix(kept, hit, content)
    if size is None:
        return None
    text = content[:size]
    if size < len(content) and _note_fits(kept, hit, text):
        text = text + TRUNCATED
    return {**hit, CONTENT_FIELD: text}


def _note_fits(kept: list[dict[str, str]], hit: dict[str, str], text: str) -> bool:
    return _within_limit([*kept, {**hit, CONTENT_FIELD: text + TRUNCATED}])


def _longest_prefix(
    kept: list[dict[str, str]],
    hit: dict[str, str],
    content: str,
) -> int | None:
    low = 0
    high = len(content)
    best: int | None = None
    while low <= high:
        mid = (low + high) // 2
        if _within_limit([*kept, {**hit, CONTENT_FIELD: content[:mid]}]):
            best = mid
            low = mid + 1
            continue
        high = mid - 1
    return best


def _qwen_request(
    messages: list[dict[str, str]],
    tools: list[dict[str, object]],
    stream: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": QWEN_MODEL,
        "temperature": EXPERIMENT_TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "messages": messages,
        "extra_body": qwen_body(),
    }
    if stream:
        payload["stream"] = True
    if not tools:
        return payload
    return {**payload, "tools": tools, "tool_choice": TOOL_CHOICE_AUTO}


def _file_text(
    conversation_id: str,
    query: str,
    files: Sequence[ConversationFile],
) -> str:
    """只交回本场命中行。没有文件和没有命中要分开说。"""
    own = [item for item in files if item.conversation_id == conversation_id]
    if not own:
        return NO_FILE
    hits = search_conversation_files(conversation_id, query, own)
    if not hits:
        return NO_FILE_HIT
    rows = [{"filename": hit.filename, "text": hit.text} for hit in hits]
    return json.dumps(rows, ensure_ascii=False)


def _memory_text(archive: MemoryArchive, conversation_id: str, query: str) -> str:
    found = memory_search(archive, conversation_id, query)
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
        _spec(FILE_TOOL, "搜索本场用户发来的文件，只返回命中的行。"),
        _spec(FETCH_TOOL, FETCH_DESCRIPTION, URL_FIELD),
    ]


def _spec(
    name: str,
    description: str,
    field: str = QUERY_FIELD,
) -> dict[str, object]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {field: {"type": "string"}},
                "required": [field],
            },
        },
    }


def _read_qwen_stream(stream: object) -> Iterator[str | ChatReply]:
    parts: list[str] = []
    calls: dict[int, dict[str, str]] = {}
    for chunk in stream:
        delta = _chunk_delta(chunk)
        if delta is None:
            continue
        text = _delta_text(delta)
        if text:
            parts.append(text)
            yield text
        _take_tool_calls(delta, calls)
    yield _reply_from_parts("".join(parts), calls)


def _chunk_delta(chunk: object) -> object | None:
    choices = getattr(chunk, "choices", None) or []
    if not choices:
        return None
    return getattr(choices[0], "delta", None)


def _delta_text(delta: object) -> str:
    content = getattr(delta, "content", None)
    if isinstance(content, str):
        return content
    return ""


def _take_tool_calls(delta: object, calls: dict[int, dict[str, str]]) -> None:
    raw = getattr(delta, "tool_calls", None)
    if not raw:
        return
    for item in raw:
        _merge_tool_call(item, calls)


def _merge_tool_call(item: object, calls: dict[int, dict[str, str]]) -> None:
    index = getattr(item, "index", 0) or 0
    slot = calls.setdefault(int(index), {"name": "", "arguments": ""})
    function = getattr(item, "function", None)
    if function is None:
        return
    name = getattr(function, "name", None)
    arguments = getattr(function, "arguments", None)
    if isinstance(name, str) and name:
        slot["name"] = name
    if isinstance(arguments, str) and arguments:
        slot["arguments"] += arguments


def _reply_from_parts(text: str, calls: dict[int, dict[str, str]]) -> ChatReply:
    if not calls:
        return ChatReply(text, "", "")
    first = calls[min(calls)]
    arguments = first["arguments"] or "{}"
    return ChatReply(text, first["name"], arguments)
