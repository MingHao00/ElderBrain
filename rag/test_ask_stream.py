"""提问、暂停、继续的 SSE。假模型和假工具由测试注入。"""

from __future__ import annotations

import sys
from pathlib import Path

_RAG_DIR = Path(__file__).resolve().parent
if str(_RAG_DIR) not in sys.path:
    sys.path.insert(0, str(_RAG_DIR))

from auth_constants import (
    EMPTY_QUESTION,
    ERR_FORBIDDEN,
    ERR_TURN_RUNNING,
    HTTP_CONFLICT,
    HTTP_FORBIDDEN,
    HTTP_OK,
    HTTP_UNPROCESSABLE,
    PATH_ASK,
    PATH_ASK_CONTINUE,
    PATH_ASK_PAUSE,
    PATH_CONVERSATIONS,
)
from fastapi.testclient import TestClient
from test_ask_stream_kit import (
    FIRST_TEXT,
    FINAL_TEXT,
    HOLD_RESULT,
    QUESTION,
    SNEAKY_QUESTION,
    SUFFIX_TEXT,
    TOOL_NAME,
    TOOL_PARAM,
    HoldTool,
    IdleRag,
    OpenStream,
    ReadyTool,
    ScriptModel,
    opened_auth,
    parse_sse,
    PRIOR_ANSWER,
    PRIOR_QUESTION,
    seed_conversation,
    session_headers,
)
from turn_run import ModelStep, TurnCheckpoint
from web_app import build_web_app

PRIOR_MESSAGES = 2
REWRITTEN_TEXT = "改写后的正文"


def test_round_streams_delta_replace_and_done_without_tool_bits() -> None:
    """正文按片段流出。工具前后有状态，接在后面的正文不再整段替换。"""
    steps = [
        ModelStep(FIRST_TEXT, f"{TOOL_NAME} {TOOL_PARAM}"),
        ModelStep(FINAL_TEXT, None),
    ]
    model = ScriptModel(steps)
    tool = ReadyTool(HOLD_RESULT)
    rag = IdleRag()
    with opened_auth() as auth:
        _account, headers = session_headers(auth, "ask-stream@example.com")
        app = build_web_app(rag, auth, model, tool)
        with TestClient(app) as client:
            response = client.post(
                PATH_ASK,
                content=_body({"question": QUESTION}),
                headers=headers,
            )
    events = parse_sse(response.content)
    blob = response.content.decode("utf-8")
    assert response.status_code == HTTP_OK
    assert "text/event-stream" in response.headers["content-type"]
    assert [name for name, _payload in events] == [
        "delta",
        "status",
        "status",
        "delta",
        "done",
    ]
    assert events[0][1] == {"text": FIRST_TEXT}
    assert events[1][1] == {"text": "正在调用工具"}
    assert events[2][1] == {"text": "正在写回答"}
    assert events[3][1] == {"text": SUFFIX_TEXT}
    assert events[4][1] == {"text": FINAL_TEXT}
    assert "replace" not in [name for name, _payload in events]
    assert TOOL_NAME not in blob
    assert TOOL_PARAM not in blob
    assert HOLD_RESULT not in blob
    assert rag.calls == 0
    assert tool.calls == 1


def test_file_search_status_hides_the_tool_name() -> None:
    """文件搜索的公开状态不包含工具名。"""
    steps = [
        ModelStep(FIRST_TEXT, "file_search"),
        ModelStep(FINAL_TEXT, None),
    ]
    with opened_auth() as auth:
        _account, headers = session_headers(auth, "ask-file@example.com")
        app = build_web_app(
            IdleRag(),
            auth,
            ScriptModel(steps),
            ReadyTool(HOLD_RESULT),
        )
        with TestClient(app) as client:
            response = client.post(
                PATH_ASK,
                content=_body({"question": QUESTION}),
                headers=headers,
            )
    events = parse_sse(response.content)
    blob = response.content.decode("utf-8")
    assert response.status_code == HTTP_OK
    assert events[1][1] == {"text": "搜索文件"}
    assert "file_search" not in blob


def test_empty_question_and_missing_id_stay_http() -> None:
    """空问题、暂停和继续缺对话号都在流开始前拒绝。"""
    with opened_auth() as auth:
        _account, headers = session_headers(auth, "ask-empty@example.com")
        app = build_web_app(IdleRag(), auth, ScriptModel([]), ReadyTool(HOLD_RESULT))
        with TestClient(app) as client:
            empty = client.post(
                PATH_ASK,
                content=_body({"question": "  "}),
                headers=headers,
            )
            missing_pause = client.post(PATH_ASK_PAUSE, content=_body({}), headers=headers)
            missing_continue = client.post(
                PATH_ASK_CONTINUE,
                content=_body({"question": SNEAKY_QUESTION}),
                headers=headers,
            )
    assert empty.status_code == HTTP_UNPROCESSABLE
    assert empty.json()["error"] == EMPTY_QUESTION
    assert "event-stream" not in empty.headers["content-type"]
    assert missing_pause.status_code == HTTP_UNPROCESSABLE
    assert missing_continue.status_code == HTTP_UNPROCESSABLE
    assert "event-stream" not in missing_pause.headers["content-type"]
    assert "event-stream" not in missing_continue.headers["content-type"]


def test_other_user_cannot_ask_pause_continue_or_read_partial() -> None:
    """别人的对话号不能提问、暂停、继续，GET 里也没有半截正文。"""
    with opened_auth() as auth:
        owner, headers = session_headers(auth, "ask-owner@example.com")
        _other, foreign = session_headers(auth, "ask-other@example.com")
        conversation_id = seed_conversation(auth, owner.user_id)
        app = build_web_app(IdleRag(), auth, ScriptModel([]), ReadyTool(HOLD_RESULT))
        _plant_partial(app, conversation_id)
        with TestClient(app) as client:
            asked = client.post(
                PATH_ASK,
                content=_body({"question": QUESTION, "conversation_id": conversation_id}),
                headers=foreign,
            )
            paused = client.post(
                PATH_ASK_PAUSE,
                content=_body({"conversation_id": conversation_id}),
                headers=foreign,
            )
            continued = client.post(
                PATH_ASK_CONTINUE,
                content=_body({"conversation_id": conversation_id}),
                headers=foreign,
            )
            hidden = client.get(_conversation_path(conversation_id), headers=foreign)
            visible = client.get(_conversation_path(conversation_id), headers=headers)
    assert asked.status_code == HTTP_FORBIDDEN
    assert asked.json()["error"] == ERR_FORBIDDEN
    assert "event-stream" not in asked.headers["content-type"]
    assert paused.status_code == HTTP_FORBIDDEN
    assert paused.json()["error"] == ERR_FORBIDDEN
    assert continued.status_code == HTTP_FORBIDDEN
    assert continued.json()["error"] == ERR_FORBIDDEN
    assert hidden.status_code == HTTP_FORBIDDEN
    assert FIRST_TEXT not in hidden.text
    assert visible.status_code == HTTP_OK
    assert visible.json()["paused"] is True
    assert visible.json()["partial"] == FIRST_TEXT
    assert len(visible.json()["messages"]) == PRIOR_MESSAGES
    assert all(item["text"] != FIRST_TEXT for item in visible.json()["messages"])


def test_running_turn_rejects_a_second_ask() -> None:
    """同一条对话有一轮未结束时，再提问得到 409，不开第二条流。"""
    model = ScriptModel([
        ModelStep(FIRST_TEXT, TOOL_NAME),
        ModelStep(FINAL_TEXT, None),
        ModelStep(FINAL_TEXT, None),
    ])
    tool = HoldTool(HOLD_RESULT)
    with opened_auth() as auth:
        owner, headers = session_headers(auth, "ask-busy@example.com")
        conversation_id = seed_conversation(auth, owner.user_id)
        app = build_web_app(IdleRag(), auth, model, tool)
        with TestClient(app) as client:
            stream = OpenStream(client, PATH_ASK, _ask_body(conversation_id), headers)
            stream.start()
            assert tool.started.wait(2)
            again = client.post(
                PATH_ASK,
                content=_body(_ask_body(conversation_id)),
                headers=headers,
            )
            tool.release.set()
            status, kind, body = stream.finish()
            later = client.post(
                PATH_ASK,
                content=_body(_ask_body(conversation_id)),
                headers=headers,
            )
    assert again.status_code == HTTP_CONFLICT
    assert again.json()["error"] == ERR_TURN_RUNNING
    assert "event-stream" not in again.headers["content-type"]
    assert status == HTTP_OK
    assert "text/event-stream" in kind
    assert [name for name, _payload in parse_sse(body)][-1] == "done"
    assert later.status_code == HTTP_OK
    assert "text/event-stream" in later.headers["content-type"]


def test_pause_before_tool_returns_then_get_and_continue() -> None:
    """工具还没返回就暂停。GET 看到同一段 partial，继续不把正文当新问题。"""
    model = ScriptModel([
        ModelStep(FIRST_TEXT, f"{TOOL_NAME} {TOOL_PARAM}"),
        ModelStep(FINAL_TEXT, None),
    ])
    tool = HoldTool(HOLD_RESULT)
    with opened_auth() as auth:
        owner, headers = session_headers(auth, "ask-pause@example.com")
        conversation_id = seed_conversation(auth, owner.user_id)
        app = build_web_app(IdleRag(), auth, model, tool)
        with TestClient(app) as client:
            before = client.get(_conversation_path(conversation_id), headers=headers)
            stream = OpenStream(client, PATH_ASK, _ask_body(conversation_id), headers)
            stream.start()
            assert tool.started.wait(2)
            try:
                paused = client.post(
                    PATH_ASK_PAUSE,
                    content=_body({"conversation_id": conversation_id}),
                    headers=headers,
                )
                status, kind, body = stream.finish()
            finally:
                tool.release.set()
            opened = client.get(_conversation_path(conversation_id), headers=headers)
            continued = client.post(
                PATH_ASK_CONTINUE,
                content=_body({
                    "conversation_id": conversation_id,
                    "question": SNEAKY_QUESTION,
                }),
                headers=headers,
            )
            finished = client.get(_conversation_path(conversation_id), headers=headers)
    _assert_paused(before, paused, status, kind, body, opened)
    _assert_continued(model, continued, finished)


def _assert_paused(
    before: object,
    paused: object,
    status: int,
    kind: str,
    body: bytes,
    opened: object,
) -> None:
    events = parse_sse(body)
    blob = body.decode("utf-8")
    assert "paused" not in before.json()
    assert "partial" not in before.json()
    assert paused.status_code == HTTP_OK
    assert status == HTTP_OK
    assert "text/event-stream" in kind
    assert [name for name, _payload in events] == ["delta", "status", "paused"]
    assert events[0][1] == {"text": FIRST_TEXT}
    assert events[1][1] == {"text": "正在调用工具"}
    assert events[2][1] == {"partial": FIRST_TEXT}
    assert "replace" not in [name for name, _payload in events]
    assert TOOL_NAME not in blob
    assert TOOL_PARAM not in blob
    assert HOLD_RESULT not in blob
    assert opened.json()["paused"] is True
    assert opened.json()["partial"] == FIRST_TEXT
    assert len(opened.json()["messages"]) == len(before.json()["messages"])
    assert all(item["text"] != FIRST_TEXT for item in opened.json()["messages"])


def test_two_fragments_in_one_step_emit_two_deltas() -> None:
    """同一步的两段正文各发一次 delta，不把整段再替换一遍。"""
    steps = [ModelStep(FINAL_TEXT, None, (FIRST_TEXT, SUFFIX_TEXT))]
    events = _ask_events(steps, "ask-fragments@example.com")
    assert [name for name, _payload in events] == ["delta", "delta", "done"]
    assert events[0][1] == {"text": FIRST_TEXT}
    assert events[1][1] == {"text": SUFFIX_TEXT}
    assert events[2][1] == {"text": FINAL_TEXT}


def test_rewritten_body_emits_replace() -> None:
    """新正文不是接在旧正文后面时，用 replace 换掉整段。"""
    steps = [
        ModelStep(FIRST_TEXT, TOOL_NAME),
        ModelStep(REWRITTEN_TEXT, None),
    ]
    events = _ask_events(steps, "ask-rewrite@example.com")
    assert [name for name, _payload in events] == [
        "delta",
        "status",
        "status",
        "replace",
        "done",
    ]
    assert events[3][1] == {"text": REWRITTEN_TEXT}
    assert events[4][1] == {"text": REWRITTEN_TEXT}


def test_known_tools_status_hides_internal_names() -> None:
    """已知工具只显示公开状态，参数和内部名不进事件。"""
    steps = [
        ModelStep("甲", "rag_search\x1f9"),
        ModelStep("甲乙", "web_search hidden-param"),
        ModelStep("甲乙丙", "fetch_page"),
        ModelStep("甲乙丙丁", None),
    ]
    events, blob = _ask_events_and_blob(steps, "ask-status@example.com")
    statuses = [payload["text"] for name, payload in events if name == "status"]
    deltas = [payload["text"] for name, payload in events if name == "delta"]
    assert statuses == [
        "检索规则",
        "正在写回答",
        "搜索",
        "正在写回答",
        "抓页",
        "正在写回答",
    ]
    assert deltas == ["甲", "乙", "丙", "丁"]
    assert "replace" not in [name for name, _payload in events]
    assert "rag_search" not in blob
    assert "web_search" not in blob
    assert "fetch_page" not in blob
    assert "hidden-param" not in blob


def test_streamed_rewrite_replaces_instead_of_joining() -> None:
    """流式新正文接不上旧正文时发 replace，done 里不能留下两段粘在一起。"""
    model = _RewriteModel()
    events = _ask_with_model(model, ReadyTool(HOLD_RESULT), "ask-stream-rewrite@example.com")
    assert [name for name, _payload in events] == [
        "delta",
        "status",
        "status",
        "delta",
        "replace",
        "done",
    ]
    assert events[-1][1] == {"text": REWRITTEN_TEXT}
    assert FIRST_TEXT + REWRITTEN_TEXT not in events[-1][1]["text"]


def test_stream_step_emits_each_piece_before_the_step_ends() -> None:
    """有 stream_step 时，片段在整步返回前就作为 delta 发出。"""
    model = _PieceModel()
    events = _ask_with_model(model, ReadyTool(HOLD_RESULT), "ask-pieces@example.com")
    assert [name for name, _payload in events] == ["delta", "delta", "done"]
    assert events[0][1] == {"text": FIRST_TEXT}
    assert events[1][1] == {"text": SUFFIX_TEXT}
    assert events[2][1] == {"text": FINAL_TEXT}
    assert model.calls == 1


def test_model_sees_conversation_id() -> None:
    """构造给模型的状态带上这一场的对话号。"""
    model = ScriptModel([ModelStep(FINAL_TEXT, None)])
    with opened_auth() as auth:
        owner, headers = session_headers(auth, "ask-conversation@example.com")
        conversation_id = seed_conversation(auth, owner.user_id)
        app = build_web_app(IdleRag(), auth, model, ReadyTool(HOLD_RESULT))
        with TestClient(app) as client:
            response = client.post(
                PATH_ASK,
                content=_body(_ask_body(conversation_id)),
                headers=headers,
            )
    assert response.status_code == HTTP_OK
    assert model.seen[0].conversation_id == conversation_id


def test_model_receives_prior_transcript_while_page_keeps_it() -> None:
    """模型看到已落盘的前文，页面仍列出全部原话。"""
    model = ScriptModel([ModelStep(FINAL_TEXT, None)])
    with opened_auth() as auth:
        owner, headers = session_headers(auth, "ask-history@example.com")
        conversation_id = seed_conversation(auth, owner.user_id)
        app = build_web_app(IdleRag(), auth, model, ReadyTool(HOLD_RESULT))
        with TestClient(app) as client:
            response = client.post(
                PATH_ASK,
                content=_body(_ask_body(conversation_id)),
                headers=headers,
            )
            listed = client.get(_conversation_path(conversation_id), headers=headers)
    assert response.status_code == HTTP_OK
    assert model.seen[0].user_messages == (QUESTION,)
    assert model.seen[0].history == (
        ("user", PRIOR_QUESTION),
        ("assistant", PRIOR_ANSWER),
    )
    texts = [item["text"] for item in listed.json()["messages"]]
    assert PRIOR_QUESTION in texts
    assert PRIOR_ANSWER in texts
    assert QUESTION in texts
    assert FINAL_TEXT in texts


def _assert_continued(model: ScriptModel, continued: object, finished: object) -> None:
    continued_events = parse_sse(continued.content)
    blob = continued.content.decode("utf-8")
    assert continued.status_code == HTTP_OK
    assert "text/event-stream" in continued.headers["content-type"]
    assert continued_events[-1] == ("done", {"text": FINAL_TEXT})
    assert model.seen[-1].user_messages == (QUESTION,)
    assert SNEAKY_QUESTION not in model.seen[-1].user_messages
    assert TOOL_NAME not in blob
    assert TOOL_PARAM not in blob
    assert HOLD_RESULT not in blob
    assert "paused" not in finished.json()
    assert "partial" not in finished.json()
    texts = [item["text"] for item in finished.json()["messages"]]
    assert FINAL_TEXT in texts
    assert SNEAKY_QUESTION not in texts


class _RewriteModel:
    """第一拍流出旧正文并调用工具，第二拍流出一整段新正文。"""

    def __init__(self) -> None:
        self._round = 0

    def __call__(self, state: object) -> ModelStep:
        del state
        raise AssertionError("有 stream_step 时不应整步调用")

    def stream_step(self, state: object):
        del state
        self._round += 1
        if self._round == 1:
            yield FIRST_TEXT
            yield ModelStep(FIRST_TEXT, TOOL_NAME, (FIRST_TEXT,))
            return
        yield REWRITTEN_TEXT
        yield ModelStep(REWRITTEN_TEXT, None, (REWRITTEN_TEXT,))


class _PieceModel:
    """按片段交出正文，最后才给整步。直接调用就算走错了路径。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, state: object) -> ModelStep:
        del state
        raise AssertionError("有 stream_step 时不应整步调用")

    def stream_step(self, state: object):
        del state
        self.calls += 1
        yield FIRST_TEXT
        yield SUFFIX_TEXT
        yield ModelStep(FINAL_TEXT, None, (FIRST_TEXT, SUFFIX_TEXT))


def _ask_events(steps: list[ModelStep], email: str) -> list[tuple[str, dict[str, object]]]:
    events, _blob = _ask_events_and_blob(steps, email)
    return events


def _ask_events_and_blob(
    steps: list[ModelStep],
    email: str,
) -> tuple[list[tuple[str, dict[str, object]]], str]:
    events, blob = _post_ask(ScriptModel(steps), ReadyTool(HOLD_RESULT), email)
    return events, blob


def _ask_with_model(
    model: object,
    tool: ReadyTool,
    email: str,
) -> list[tuple[str, dict[str, object]]]:
    events, _blob = _post_ask(model, tool, email)
    return events


def _post_ask(
    model: object,
    tool: ReadyTool,
    email: str,
) -> tuple[list[tuple[str, dict[str, object]]], str]:
    with opened_auth() as auth:
        _account, headers = session_headers(auth, email)
        app = build_web_app(IdleRag(), auth, model, tool)
        with TestClient(app) as client:
            response = client.post(
                PATH_ASK,
                content=_body({"question": QUESTION}),
                headers=headers,
            )
    assert response.status_code == HTTP_OK
    return parse_sse(response.content), response.content.decode("utf-8")


def _body(payload: dict[str, object]) -> bytes:
    from auth_testkit import json_bytes

    return json_bytes(payload)


def _ask_body(conversation_id: str) -> dict[str, object]:
    return {"question": QUESTION, "conversation_id": conversation_id}


def _conversation_path(conversation_id: str) -> str:
    return PATH_CONVERSATIONS + "/" + conversation_id


def _plant_partial(app: object, conversation_id: str) -> None:
    from agent_memory import CONFIGURABLE_KEY, THREAD_ID_KEY, thread_config

    config = thread_config(conversation_id)
    store = app.state.runtime.store
    store.save(TurnCheckpoint(
        thread_id=config[CONFIGURABLE_KEY][THREAD_ID_KEY],
        turn_id="planted-turn",
        partial_text=FIRST_TEXT,
        user_messages=(QUESTION,),
        tool_results=(),
        answer_committed=False,
    ))
