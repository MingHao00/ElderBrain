"""注入的模型按一步返回。工具含检索、网页搜索、记忆搜索、本场文件搜索和抓页。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage

from agent_memory import KEEP_TAIL, MemoryArchive, memory_search
from file_search import ConversationFile
from live_turn import (
    ARG_SEP,
    MEMORY_TOOL,
    RAG_TOOL,
    WEB_TOOL,
    ChatReply,
    LiveSession,
    QwenChat,
    open_live_turn,
)
from modules.data_preparation import RagPiece
from rag_search import PinnedIndex
from turn_run import ModelStep, ToolObservation, TurnState
from web_tools import FETCH_DENIED, URL_FIELD
from web_agent import RULES_SKILL, SYSTEM_PROMPT, TOOL_RUN_LIMIT

PARENT_TEXT = "射程 150 尺。"
ENTRY_ID = "fireball"
QUESTION = "火球术射程是多少"
QUERY = "火球术 射程"
FINAL_TEXT = "火球术射程见原文。"
VERSION = "idx-test"
THIS_CONVERSATION = "conv-this"
OTHER_CONVERSATION = "conv-other"
THIS_MEMORY = "本场记下的火球术射程"
OTHER_MEMORY = "别场记下的火球术射程"
FILE_TOOL_NAME = "file_search"
FILE_NAME = "火球.txt"
HIT_LINE = "火球术射程 150 尺。"
REST_LINE = "后面的施法时间不该返回。"
OTHER_LINE = "别场文件里的火球术射程"
MISS_LINE = "只有施法时间。"
NO_FILE_TEXT = "这个对话还没有可搜索的文件。"
NO_HIT_TEXT = "没有命中的行。"
FETCH_TOOL_NAME = "fetch_page"
PAGE_URL = "https://example.com/rules/fireball"
PAGE_BODY = "火球术页面正文"
BLOCKED_URL = "https://127.0.0.1/secret"
LONG_SNIPPET_CHARS = 800
SEARCH_ROW_COUNT = 5
STREAM_HEAD = "火球"
STREAM_TAIL = "术射程见原文。"
EARLY_A = "被换下的火球术规则甲"
EARLY_B = "被换下的火球术规则乙"
RECENT_TEXT = "尾部原文保留"
SUMMARY_TEXT = "这是摘要"
HISTORY_WINDOW = 100
EARLY_TOKENS = 40
RECENT_TOKENS = 8
QUESTION_TOKENS = 2
LONG_QUESTION = "这一问比尾部预算长"
LONG_QUESTION_TOKENS = 30
TOKEN_BY_TEXT = {
    EARLY_A: EARLY_TOKENS,
    EARLY_B: EARLY_TOKENS,
    RECENT_TEXT: RECENT_TOKENS,
    QUESTION: QUESTION_TOKENS,
    LONG_QUESTION: LONG_QUESTION_TOKENS,
}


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


class RecordingPage:
    """记下抓页地址。测试里不访问网络。"""

    def __init__(self, body: str) -> None:
        self._body = body
        self.calls: list[str] = []

    def fetch(self, url: str) -> str:
        self.calls.append(url)
        return self._body


class _FixedSearch:
    """返回预先写好的搜索结果。"""

    def __init__(self, hits: list[dict[str, str]]) -> None:
        self._hits = hits

    def search(
        self,
        query: str,
        max_results: int,
    ) -> dict[str, list[dict[str, str]]]:
        del query, max_results
        return {"results": self._hits}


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


def test_memory_search_returns_only_this_conversation() -> None:
    """存档里有两场原文时，工具只返回本场命中的那一条。"""
    archive = MemoryArchive([
        (THIS_CONVERSATION, THIS_MEMORY),
        (OTHER_CONVERSATION, OTHER_MEMORY),
    ])
    stepped = _memory_hit(archive, stream=False)
    streamed = _memory_hit(archive, stream=True)
    assert THIS_MEMORY in stepped
    assert OTHER_MEMORY not in stepped
    assert THIS_MEMORY in streamed
    assert OTHER_MEMORY not in streamed


def test_file_search_is_offered_with_the_other_tools() -> None:
    """本场文件搜索和规则、网页、记忆一起交给模型。"""
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
    )
    session.step(TurnState((QUESTION,), "", ()))
    names = [item["function"]["name"] for item in chat.tool_lists[0]]
    assert FILE_TOOL_NAME in names


def test_fetch_page_is_offered_with_a_url_argument() -> None:
    """抓页和另外四个工具一起交给模型，参数是地址。"""
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    session = _session(chat)
    session.step(TurnState((QUESTION,), "", ()))
    spec = _named_spec(chat.tool_lists[0], FETCH_TOOL_NAME)
    assert spec["function"]["parameters"]["required"] == ["url"]


def test_fetch_page_reads_a_url_from_the_question() -> None:
    """用户原文里的 https 会抓一次，正文交回这一步。"""
    page = RecordingPage(PAGE_BODY)
    chat = ScriptChat([
        ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: PAGE_URL})),
    ])
    session = _session(chat, page)
    found = _run_fetch(session, f"请看 {PAGE_URL}")
    assert page.calls == [PAGE_URL]
    assert found == PAGE_BODY


def test_fetch_page_reads_a_url_from_this_turns_search() -> None:
    """本轮搜索结果里的地址可以抓，原文里没有也行。"""
    page = RecordingPage(PAGE_BODY)
    chat = ScriptChat([
        ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: PAGE_URL})),
    ])
    session = _session(chat, page)
    prior = ToolObservation(
        WEB_TOOL + ARG_SEP + "1",
        json.dumps([{URL_FIELD: PAGE_URL, "title": "标题", "content": "摘要"}]),
    )
    found = _run_fetch(session, QUESTION, (prior,))
    assert page.calls == [PAGE_URL]
    assert PAGE_BODY in found


def test_fetch_page_keeps_a_url_from_a_long_search_result(monkeypatch) -> None:
    """搜索结果很长时仍是完整 JSON，里面的地址可以抓。"""
    monkeypatch.setenv("TAVILY_API_KEY", "present")
    page = RecordingPage(PAGE_BODY)
    target = "https://example.com/rules/long"
    snippet = "甲" * LONG_SNIPPET_CHARS
    hits = [
        {
            URL_FIELD: f"https://example.com/rules/{index}",
            "title": "标题",
            "content": snippet,
        }
        for index in range(SEARCH_ROW_COUNT)
    ]
    hits[0][URL_FIELD] = target
    chat = ScriptChat([
        ChatReply("", WEB_TOOL, json.dumps({"query": QUERY})),
        ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: target})),
    ])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        _FixedSearch(hits),
        chat,
        MemoryArchive(),
        page_client=page,
    )
    first = session.step(TurnState((QUESTION,), "", (), THIS_CONVERSATION))
    assert first.tool_name is not None
    found = session.run(first.tool_name)
    rows = json.loads(found)
    assert rows[0][URL_FIELD] == target
    second = session.step(TurnState(
        (QUESTION,),
        "",
        (ToolObservation(first.tool_name, found),),
        THIS_CONVERSATION,
    ))
    assert second.tool_name is not None
    assert PAGE_BODY in session.run(second.tool_name)
    assert page.calls == [target]


def test_fetch_page_rejects_a_malformed_url_without_calling() -> None:
    """坏端口不会让这一步抛错，也不会调用客户端。"""
    page = RecordingPage(PAGE_BODY)
    bad = "https://example.com:99999/rules"
    chat = ScriptChat([
        ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: bad})),
    ])
    found = _run_fetch(_session(chat, page), f"请看 {bad} 以及 {PAGE_URL}")
    assert page.calls == []
    assert found == FETCH_DENIED


def test_fetch_page_still_reads_a_real_url_beside_a_malformed_one() -> None:
    """原文里另有一条坏地址时，合法地址仍能抓。"""
    page = RecordingPage(PAGE_BODY)
    bad = "https://example.com:99999/rules"
    chat = ScriptChat([
        ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: PAGE_URL})),
    ])
    found = _run_fetch(_session(chat, page), f"请看 {PAGE_URL} 以及 {bad}")
    assert page.calls == [PAGE_URL]
    assert found == PAGE_BODY


def test_fetch_page_without_a_client_does_not_fetch() -> None:
    """没有抓页客户端时直接拒绝，不访问网络。"""
    chat = ScriptChat([
        ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: PAGE_URL})),
    ])
    found = _run_fetch(_session(chat), f"请看 {PAGE_URL}")
    assert found == FETCH_DENIED


def test_fetch_page_skips_unseen_and_blocked_urls() -> None:
    """没出现过的地址和内网地址都不调用客户端。"""
    page = RecordingPage(PAGE_BODY)
    unseen = _session(
        ScriptChat([ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: PAGE_URL}))]),
        page,
    )
    blocked = _session(
        ScriptChat([
            ChatReply("", FETCH_TOOL_NAME, json.dumps({URL_FIELD: BLOCKED_URL})),
        ]),
        page,
    )
    unseen_text = _run_fetch(unseen, QUESTION)
    blocked_text = _run_fetch(blocked, f"请看 {BLOCKED_URL}")
    assert page.calls == []
    assert unseen_text == FETCH_DENIED
    assert blocked_text == FETCH_DENIED


def test_file_search_returns_only_this_conversations_matching_line() -> None:
    """只返回本场命中的那一行，不带回整份文件，也不带回别场。"""
    files = (
        ConversationFile(THIS_CONVERSATION, FILE_NAME, f"{HIT_LINE}\n{REST_LINE}"),
        ConversationFile(OTHER_CONVERSATION, FILE_NAME, OTHER_LINE),
    )
    found = _file_hit(files, "火球术")
    payload = json.loads(found)
    assert payload == [{"filename": FILE_NAME, "text": HIT_LINE}]
    assert REST_LINE not in found
    assert OTHER_LINE not in found


def test_file_lookup_reads_the_stored_text_not_the_startup_list() -> None:
    """上传后的查询函数优先于启动时的空列表，后文仍能命中。"""
    stored = ConversationFile(THIS_CONVERSATION, FILE_NAME, f"{HIT_LINE}\n{REST_LINE}")
    startup = ConversationFile(THIS_CONVERSATION, FILE_NAME, MISS_LINE)
    chat = ScriptChat([
        ChatReply("", FILE_TOOL_NAME, json.dumps({"query": "火球术"})),
    ])

    def lookup(conversation_id: str) -> tuple[ConversationFile, ...]:
        if conversation_id == THIS_CONVERSATION:
            return (stored,)
        return ()

    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
        files=(startup,),
        file_lookup=lookup,
    )
    step = session.step(TurnState((QUESTION,), "", (), THIS_CONVERSATION))
    assert step.tool_name is not None
    found = session.run(step.tool_name)
    assert json.loads(found) == [{"filename": FILE_NAME, "text": HIT_LINE}]
    assert MISS_LINE not in found


def test_file_search_without_files_says_the_conversation_has_none() -> None:
    """这一场没有文件时，工具说明没有可搜索的文件。"""
    found = _file_hit((), "火球术")
    assert found == NO_FILE_TEXT


def test_file_search_miss_says_no_line() -> None:
    """本场有文件但没有命中时，工具只说明没有命中的行。"""
    files = (ConversationFile(THIS_CONVERSATION, FILE_NAME, MISS_LINE),)
    found = _file_hit(files, "火球术")
    assert found == NO_HIT_TEXT
    assert MISS_LINE not in found


def test_short_history_is_sent_without_a_summary() -> None:
    """没到压缩线时，前文原文直接送给模型，不调用摘要。"""
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
        summarize=_refuse_summary,
    )
    session.step(TurnState(
        (QUESTION,),
        "",
        (),
        THIS_CONVERSATION,
        (("user", EARLY_A), ("assistant", RECENT_TEXT)),
    ))
    contents = [row["content"] for row in chat.messages]
    assert EARLY_A in contents
    assert RECENT_TEXT in contents
    assert contents[-1] == QUESTION
    assert SUMMARY_TEXT not in contents


def test_long_history_keeps_summary_and_recent_text() -> None:
    """超过窗口后模型只看到摘要和最近原文，换下的句子留在本场存档。"""
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    archive = MemoryArchive()
    seen: list[list[str]] = []
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        archive,
        window_tokens=HISTORY_WINDOW,
        count_tokens=_history_tokens,
        summarize=lambda replaced: _record_summary(replaced, seen),
    )
    session.step(TurnState(
        (QUESTION,),
        "",
        (),
        THIS_CONVERSATION,
        (("user", EARLY_A), ("assistant", EARLY_B), ("user", RECENT_TEXT)),
    ))
    contents = [row["content"] for row in chat.messages]
    assert seen == [[EARLY_A, EARLY_B]]
    assert SUMMARY_TEXT in contents
    assert RECENT_TEXT in contents
    assert contents[-1] == QUESTION
    assert EARLY_A not in contents
    assert EARLY_B not in contents
    assert memory_search(archive, THIS_CONVERSATION, "火球术规则") == [EARLY_A, EARLY_B]


def test_long_question_stays_verbatim_past_the_tail_budget() -> None:
    """当前问题比尾部预算更长时，仍原样送给模型，不进摘要也不进存档。"""
    assert LONG_QUESTION_TOKENS > HISTORY_WINDOW * KEEP_TAIL
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    archive = MemoryArchive()
    seen: list[list[str]] = []
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        archive,
        window_tokens=HISTORY_WINDOW,
        count_tokens=_history_tokens,
        summarize=lambda replaced: _record_summary(replaced, seen),
    )
    session.step(TurnState(
        (LONG_QUESTION,),
        "",
        (),
        THIS_CONVERSATION,
        (("user", EARLY_A), ("assistant", EARLY_B), ("user", RECENT_TEXT)),
    ))
    contents = [row["content"] for row in chat.messages]
    replaced = [text for batch in seen for text in batch]
    assert contents[-1] == LONG_QUESTION
    assert LONG_QUESTION not in replaced
    assert SUMMARY_TEXT in contents
    assert RECENT_TEXT in contents
    assert memory_search(archive, THIS_CONVERSATION, "尾部预算") == []


def test_system_message_includes_prompt_and_rules_skill() -> None:
    """送给模型的系统消息同时包含通用助手提示和规则技能。"""
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    model, _tool = open_live_turn(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
    )
    model(TurnState((QUESTION,), "", ()))
    content = chat.messages[0]["content"]
    assert content.startswith(SYSTEM_PROMPT)
    assert RULES_SKILL in content


def test_script_chat_stream_step_uses_complete() -> None:
    """脚本模型没有流式接口时，stream_step 仍一次完成。"""
    chat = ScriptChat([ChatReply(FINAL_TEXT, "", "")])
    model, _tool = open_live_turn(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
    )
    items = list(model.stream_step(TurnState((QUESTION,), "", ())))
    assert len(chat.tool_lists) == 1
    assert isinstance(items[-1], ModelStep)
    assert items[-1].partial_text == FINAL_TEXT
    assert not any(isinstance(item, str) for item in items[:-1])


def test_qwen_stream_collects_fragments_without_network(monkeypatch) -> None:
    """千问打开流式请求，正文片段写进 ModelStep，不连接真实接口。"""
    seen: dict[str, object] = {}
    chunks = [_content_chunk(STREAM_HEAD), _content_chunk(STREAM_TAIL)]
    monkeypatch.setattr("live_turn.qwen_client", lambda: _fake_qwen(chunks, seen))
    chat = QwenChat()
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
    )
    items = list(session.stream_step(TurnState((QUESTION,), "", ())))
    step = items[-1]
    assert seen["stream"] is True
    assert items[0] == STREAM_HEAD
    assert items[1] == STREAM_TAIL
    assert isinstance(step, ModelStep)
    assert step.fragments == (STREAM_HEAD, STREAM_TAIL)
    assert step.partial_text == FINAL_TEXT
    assert step.tool_name is None


def test_qwen_stream_keeps_the_tool_call(monkeypatch) -> None:
    """流式工具调用仍能点名检索，文本片段单独留下。"""
    seen: dict[str, object] = {}
    chunks = [
        _content_chunk("先看规则。"),
        _tool_chunk(0, RAG_TOOL, ""),
        _tool_chunk(0, None, json.dumps({"query": QUERY})),
    ]
    monkeypatch.setattr("live_turn.qwen_client", lambda: _fake_qwen(chunks, seen))
    chat = QwenChat()
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
    )
    items = list(session.stream_step(TurnState((QUESTION,), "", ())))
    step = items[-1]
    assert seen["stream"] is True
    assert isinstance(step, ModelStep)
    assert step.fragments == ("先看规则。",)
    assert step.tool_name is not None
    assert step.tool_name.startswith(RAG_TOOL + ARG_SEP)


def test_overlapping_conversations_keep_their_own_memory() -> None:
    """两场都已点名记忆搜索后，先执行后一场也不会让先一场搜错原文。"""
    archive = MemoryArchive([
        (THIS_CONVERSATION, THIS_MEMORY),
        (OTHER_CONVERSATION, OTHER_MEMORY),
    ])
    chat = ScriptChat([
        ChatReply("", MEMORY_TOOL, json.dumps({"query": "火球术"})),
        ChatReply("", MEMORY_TOOL, json.dumps({"query": "火球术"})),
    ])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        archive,
    )
    first = session.step(TurnState((QUESTION,), "", (), THIS_CONVERSATION))
    second = session.step(TurnState((QUESTION,), "", (), OTHER_CONVERSATION))
    assert first.tool_name is not None
    assert second.tool_name is not None
    later = session.run(second.tool_name)
    earlier = session.run(first.tool_name)
    assert THIS_MEMORY in earlier
    assert OTHER_MEMORY not in earlier
    assert OTHER_MEMORY in later
    assert THIS_MEMORY not in later


def test_split_tool_arguments_rebuild_the_query(monkeypatch) -> None:
    """工具参数分到两个片段时，拼回去的查询仍能命中本场原文。"""
    payload = json.dumps({"query": "火球术"})
    midpoint = len(payload) // 2
    chunks = [
        _tool_chunk(0, MEMORY_TOOL, payload[:midpoint]),
        _tool_chunk(0, None, payload[midpoint:]),
    ]
    monkeypatch.setattr(
        "live_turn.qwen_client",
        lambda: _fake_qwen(chunks, {}),
    )
    archive = MemoryArchive([(THIS_CONVERSATION, THIS_MEMORY)])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        QwenChat(),
        archive,
    )
    step = list(session.stream_step(TurnState((QUESTION,), "", (), THIS_CONVERSATION)))[-1]
    assert isinstance(step, ModelStep)
    assert step.tool_name is not None
    assert THIS_MEMORY in session.run(step.tool_name)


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


def _session(chat: ScriptChat, page: RecordingPage | None = None) -> LiveSession:
    return LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
        page_client=page,
    )


def _named_spec(tools: list[dict[str, object]], name: str) -> dict[str, object]:
    for item in tools:
        function = item["function"]
        if isinstance(function, dict) and function.get("name") == name:
            return item
    raise AssertionError(name)


def _run_fetch(
    session: LiveSession,
    question: str,
    tools: tuple[ToolObservation, ...] = (),
) -> str:
    step = session.step(TurnState((question,), "", tools, THIS_CONVERSATION))
    assert step.tool_name is not None
    return session.run(step.tool_name)


def _file_hit(files: tuple[ConversationFile, ...], query: str) -> str:
    chat = ScriptChat([
        ChatReply("", FILE_TOOL_NAME, json.dumps({"query": query})),
    ])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        MemoryArchive(),
        files=files,
    )
    step = session.step(TurnState((QUESTION,), "", (), THIS_CONVERSATION))
    assert step.tool_name is not None
    assert FILE_TOOL_NAME in step.tool_name
    return session.run(step.tool_name)


def _memory_hit(archive: MemoryArchive, stream: bool) -> str:
    chat = ScriptChat([
        ChatReply("", MEMORY_TOOL, json.dumps({"query": "火球术"})),
    ])
    session = LiveSession(
        PinnedIndex(VERSION),
        _parents([]),
        RecordingSearch(),
        chat,
        archive,
    )
    state = TurnState((QUESTION,), "", (), THIS_CONVERSATION)
    if stream:
        step = list(session.stream_step(state))[-1]
    else:
        step = session.step(state)
    assert isinstance(step, ModelStep)
    assert step.tool_name is not None
    return session.run(step.tool_name)


def _fake_qwen(chunks: list[object], seen: dict[str, object]) -> SimpleNamespace:
    def create(**kwargs: object) -> object:
        seen["stream"] = kwargs.get("stream")
        return iter(chunks)

    completions = SimpleNamespace(create=create)
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def _content_chunk(text: str) -> SimpleNamespace:
    delta = SimpleNamespace(content=text, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _tool_chunk(index: int, name: str | None, arguments: str) -> SimpleNamespace:
    function = SimpleNamespace(name=name, arguments=arguments)
    call = SimpleNamespace(index=index, function=function)
    delta = SimpleNamespace(content=None, tool_calls=[call])
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _parents(seen: list[str]):
    def search(query: str, index_version: str) -> list[RagPiece]:
        assert index_version == VERSION
        seen.append(query)
        return [_parent()]

    return search


def _refuse_summary(replaced: Sequence[BaseMessage]) -> AIMessage:
    del replaced
    raise AssertionError("短对话不应摘要")


def _history_tokens(messages: Sequence[BaseMessage]) -> int:
    total = 0
    for message in messages:
        content = message.content
        if not isinstance(content, str):
            raise AssertionError("测试消息必须是字符串")
        total += TOKEN_BY_TEXT[content]
    return total


def _record_summary(replaced: Sequence[BaseMessage], seen: list[list[str]]) -> AIMessage:
    seen.append([
        message.content
        for message in replaced
        if isinstance(message.content, str)
    ])
    return AIMessage(content=SUMMARY_TEXT)


def _parent() -> RagPiece:
    return RagPiece(
        PARENT_TEXT,
        {
            "doc_type": "parent",
            "entry_id": ENTRY_ID,
            "title": "火球术",
        },
    )
