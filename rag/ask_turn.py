"""把一轮模型步骤收成 SSE。工具名、参数和工具结果不进事件。"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator

import fastapi.sse
from ask_runtime import (
    EVENT_DELTA,
    EVENT_DONE,
    EVENT_ERROR,
    EVENT_PAUSED,
    EVENT_REPLACE,
    EVENT_STATUS,
    LEGACY_DONE,
    LEGACY_SENTENCE,
    LEGACY_VERSION,
    POLL_SECONDS,
    AskReady,
    thread_of,
)
from auth_constants import ERR_ANSWER_FAILED
from auth_session import now_seconds
from conversation_files import mark_introduced
from conversation_store import commit_turn, conversation_messages, conversation_owner
from turn_run import TOOL_CONTENT_TYPE, ModelStep, ToolObservation, TurnCheckpoint, TurnState

_TEXT = "text"
_PARTIAL = "partial"
_DETAIL = "detail"
STATUS_WRITING = "正在写回答"
STATUS_CALLING = "正在调用工具"
TOOL_NAME_SPLIT = "\x1f"
STATUS_BY_TOOL = (
    ("rag_search", "检索规则"),
    ("web_search", "搜索"),
    ("fetch_page", "抓页"),
    ("file_search", "搜索文件"),
)


def iter_legacy(ready: AskReady) -> Iterator[fastapi.sse.ServerSentEvent]:
    """旧的逐句结果改成 delta，结束时带上已经提交的正文。"""
    for item in _rows(ready.legacy_body or b""):
        if item.get("event") not in {LEGACY_VERSION, LEGACY_SENTENCE}:
            continue
        text = item.get(_TEXT)
        if isinstance(text, str):
            yield _sse(EVENT_DELTA, {_TEXT: text})
    yield _sse(EVENT_DONE, {_TEXT: _committed(ready)})


def iter_turn(ready: AskReady) -> Iterator[fastapi.sse.ServerSentEvent]:
    """按模型步骤推送。暂停发生在工具返回之前。"""
    try:
        yield from _steps(ready)
    except Exception:
        ready.runtime.gate.end(ready.held_id)
        yield _sse(EVENT_ERROR, {_DETAIL: ERR_ANSWER_FAILED})


def _steps(ready: AskReady) -> Iterator[fastapi.sse.ServerSentEvent]:
    model = ready.runtime.model
    tool = ready.runtime.tool
    if model is None or tool is None:
        raise RuntimeError(ERR_ANSWER_FAILED)
    visible = ready.visible
    messages = ready.user_messages
    tools = ready.tool_results
    while True:
        if _paused(ready):
            yield from _emit_pause(ready, visible, messages, tools)
            return
        state = _state(ready, messages, visible, tools)
        visible, step = yield from _take_step(model, state, visible)
        if not step.tool_name:
            yield from _finish(ready, visible, messages)
            return
        # 工具名和参数不能进事件，页面只看到这一拍的公开状态。
        yield _sse(EVENT_STATUS, {_TEXT: _tool_status(step.tool_name)})
        if _paused(ready):
            yield from _emit_pause(ready, visible, messages, tools)
            return
        found = _await_tool(ready, step.tool_name)
        if found is None:
            yield from _emit_pause(ready, visible, messages, tools)
            return
        tools = tools + (ToolObservation(step.tool_name, found),)
        yield _sse(EVENT_STATUS, {_TEXT: STATUS_WRITING})


def _take_step(
    model: object,
    state: TurnState,
    visible: str,
) -> Iterator[fastapi.sse.ServerSentEvent]:
    if hasattr(model, "stream_step"):
        shown, step = yield from _streamed(model, state, visible)
        return shown, step
    step = _called(model, state)
    shown = yield from _emit_planned(visible, step)
    return shown, step


def _called(model: object, state: TurnState) -> ModelStep:
    if not callable(model):
        raise RuntimeError(ERR_ANSWER_FAILED)
    step = model(state)
    if isinstance(step, ModelStep):
        return step
    raise RuntimeError(ERR_ANSWER_FAILED)


def _streamed(
    model: object,
    state: TurnState,
    visible: str,
) -> Iterator[fastapi.sse.ServerSentEvent]:
    pieces: list[str] = []
    found: ModelStep | None = None
    for item in _stream_items(model, state):
        if isinstance(item, str):
            if item:
                pieces.append(item)
                yield _sse(EVENT_DELTA, {_TEXT: item})
            continue
        if isinstance(item, ModelStep):
            found = item
    step = _require_step(found)
    if not pieces:
        shown = yield from _emit_planned(visible, step)
        return shown, step
    shown, extra = _after_pieces(visible, step, tuple(pieces))
    yield from _yield_events(extra)
    return shown, step


def _stream_items(model: object, state: TurnState) -> Iterator[object]:
    stream = getattr(model, "stream_step")
    yield from stream(state)


def _require_step(found: ModelStep | None) -> ModelStep:
    if found is None:
        raise RuntimeError(ERR_ANSWER_FAILED)
    return found


def _emit_planned(
    visible: str,
    step: ModelStep,
) -> Iterator[fastapi.sse.ServerSentEvent]:
    shown, events = _step_plan(visible, step)
    yield from _yield_events(events)
    return shown


def _yield_events(
    events: tuple[tuple[str, str], ...],
) -> Iterator[fastapi.sse.ServerSentEvent]:
    for kind, text in events:
        yield _sse(kind, {_TEXT: text})


def _finish(
    ready: AskReady,
    visible: str,
    messages: tuple[str, ...],
) -> Iterator[fastapi.sse.ServerSentEvent]:
    _commit(ready, messages, visible)
    ready.runtime.store.delete(thread_of(ready.conversation_id))
    ready.runtime.gate.end(ready.held_id)
    yield _sse(EVENT_DONE, {_TEXT: visible})


def _await_tool(ready: AskReady, name: str) -> str | None:
    # 流要在工具返回前发出暂停，所以工具放在旁边的线程里。
    box: dict[str, object] = {}
    worker = threading.Thread(target=_run_tool, args=(ready, name, box))
    worker.start()
    while worker.is_alive():
        if _paused(ready):
            return None
        worker.join(POLL_SECONDS)
    return _tool_text(box)


def _run_tool(ready: AskReady, name: str, box: dict[str, object]) -> None:
    tool = ready.runtime.tool
    if tool is None:
        box["error"] = RuntimeError(ERR_ANSWER_FAILED)
        return
    try:
        box["content"] = tool(name)
    except Exception as exc:
        box["error"] = exc


def _tool_text(box: dict[str, object]) -> str:
    if "error" in box:
        raise RuntimeError(ERR_ANSWER_FAILED)
    content = box.get("content")
    if not isinstance(content, str):
        raise TypeError(TOOL_CONTENT_TYPE)
    return content


def _emit_pause(
    ready: AskReady,
    visible: str,
    messages: tuple[str, ...],
    tools: tuple[ToolObservation, ...],
) -> Iterator[fastapi.sse.ServerSentEvent]:
    ready.runtime.store.save(_checkpoint(ready, visible, messages, tools))
    ready.runtime.gate.end(ready.held_id)
    yield _sse(EVENT_PAUSED, {_PARTIAL: visible})


def _checkpoint(
    ready: AskReady,
    visible: str,
    messages: tuple[str, ...],
    tools: tuple[ToolObservation, ...],
) -> TurnCheckpoint:
    return TurnCheckpoint(
        thread_id=thread_of(ready.conversation_id),
        turn_id=ready.turn_id or uuid.uuid4().hex,
        partial_text=visible,
        user_messages=messages,
        tool_results=tools,
        answer_committed=False,
    )


def _commit(ready: AskReady, messages: tuple[str, ...], final: str) -> None:
    question = messages[0] if messages else ""
    owner = conversation_owner(ready.auth.db, ready.conversation_id)
    stored_id = ready.conversation_id if owner == ready.user_id else None
    commit_turn(
        ready.auth.db,
        ready.user_id,
        stored_id,
        question,
        final,
        None,
        now_seconds(),
    )
    if stored_id is not None:
        mark_introduced(ready.auth.db, ready.user_id, ready.conversation_id)


def _committed(ready: AskReady) -> str:
    owner = conversation_owner(ready.auth.db, ready.conversation_id)
    if owner is None:
        return ""
    messages = conversation_messages(ready.auth.db, owner, ready.conversation_id)
    if not messages:
        return ""
    return str(messages[-1]["text"])


def _paused(ready: AskReady) -> bool:
    event = ready.runtime.gate.pause_event(ready.held_id)
    if event is None:
        return False
    return event.is_set()


def _state(
    ready: AskReady,
    messages: tuple[str, ...],
    visible: str,
    tools: tuple[ToolObservation, ...],
) -> TurnState:
    return TurnState(
        user_messages=messages,
        partial_text=visible,
        tool_results=tools,
        conversation_id=ready.conversation_id,
        history=ready.history,
    )


def _step_plan(
    visible: str,
    step: ModelStep,
) -> tuple[str, tuple[tuple[str, str], ...]]:
    pieces = _pieces(step)
    full = step.partial_text or "".join(pieces)
    # 新正文不是接在旧正文后面时，替换整段，避免两段叠在一起。
    if _rewritten(visible, full):
        return full, ((EVENT_REPLACE, full),)
    deltas = _fresh_deltas(visible, pieces, full)
    return _shown_text(visible, full, deltas), _delta_events(deltas)


def _pieces(step: ModelStep) -> tuple[str, ...]:
    if step.fragments:
        return step.fragments
    if step.partial_text:
        return (step.partial_text,)
    return ()


def _rewritten(visible: str, full: str) -> bool:
    if not visible or not full:
        return False
    return not full.startswith(visible)


def _fresh_deltas(
    visible: str,
    pieces: tuple[str, ...],
    full: str,
) -> tuple[str, ...]:
    joined = "".join(pieces)
    if joined == full:
        return _suffix_of(visible, pieces)
    if visible + joined == full:
        return tuple(piece for piece in pieces if piece)
    if full.startswith(visible):
        extra = full[len(visible):]
        return (extra,) if extra else ()
    return tuple(piece for piece in pieces if piece)


def _suffix_of(visible: str, pieces: tuple[str, ...]) -> tuple[str, ...]:
    cursor = ""
    found: list[str] = []
    for piece in pieces:
        extra, cursor = _piece_extra(visible, cursor, piece)
        if extra:
            found.append(extra)
    return tuple(found)


def _piece_extra(visible: str, cursor: str, piece: str) -> tuple[str, str]:
    if not piece:
        return "", cursor
    previous = cursor
    cursor = cursor + piece
    if len(cursor) <= len(visible):
        return "", cursor
    start = max(len(visible) - len(previous), 0)
    return piece[start:], cursor


def _shown_text(visible: str, full: str, deltas: tuple[str, ...]) -> str:
    if not full:
        return visible
    if not visible or full.startswith(visible):
        return full
    return visible + "".join(deltas)


def _delta_events(deltas: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((EVENT_DELTA, text) for text in deltas if text)


def _after_pieces(
    visible: str,
    step: ModelStep,
    pieces: tuple[str, ...],
) -> tuple[str, tuple[tuple[str, str], ...]]:
    added = "".join(pieces)
    appended = visible + added
    full = step.partial_text or appended
    if _stream_keeps(visible, full):
        shown = appended
        if not visible or full.startswith(visible):
            shown = full
        gap = ""
        if shown.startswith(appended):
            gap = shown[len(appended):]
        if gap:
            return shown, ((EVENT_DELTA, gap),)
        return shown, ()
    return full, ((EVENT_REPLACE, full),)


def _stream_keeps(visible: str, full: str) -> bool:
    """整段改写时不能当成续写，否则旧正文和新正文会粘在一起。"""
    if not full or not visible:
        return True
    return full.startswith(visible)


def _tool_status(raw_name: str) -> str:
    head = raw_name.split(TOOL_NAME_SPLIT, 1)[0].split(" ", 1)[0]
    for name, label in STATUS_BY_TOOL:
        if head == name:
            return label
    return STATUS_CALLING


def _rows(body: bytes) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for line in body.decode("utf-8").splitlines():
        if not line:
            continue
        item = json.loads(line)
        if isinstance(item, dict):
            found.append(item)
    return found


def _done_id(body: bytes) -> str:
    for item in _rows(body):
        if item.get("event") != LEGACY_DONE:
            continue
        raw = item.get("conversation_id")
        if isinstance(raw, str):
            return raw
    return ""


def _sse(event: str, data: dict[str, str]) -> fastapi.sse.ServerSentEvent:
    return fastapi.sse.ServerSentEvent(event=event, data=data)
