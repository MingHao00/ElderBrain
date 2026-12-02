"""登录用户上传本场文件。未登录拒绝，原文件只有本人能下载。"""

from __future__ import annotations

import json
from urllib.parse import quote

from auth_constants import (
    ERR_FORBIDDEN,
    ERR_UNAUTHORIZED,
    HTTP_FORBIDDEN,
    HTTP_OK,
    HTTP_UNAUTHORIZED,
    HTTP_UNPROCESSABLE,
    PATH_ASK,
    PATH_CONVERSATIONS,
)
from agent_memory import MemoryArchive
from conversation_files import file_dir, files_of
from fastapi.testclient import TestClient
from file_extract import ERR_EMPTY, ERR_TYPE
from file_search import TEXT_HEAD_LIMIT, search_conversation_files
from live_turn import FILE_TOOL, ChatReply, LiveSession
from rag_search import PinnedIndex
from test_live_turn import RecordingSearch, ScriptChat
from test_ask_stream_kit import (
    FINAL_TEXT,
    IdleRag,
    ScriptModel,
    opened_auth,
    session_headers,
)
from turn_run import ModelStep, TurnState
from web_app import build_web_app

TAIL = "只有后文才有的火球术射程"
QUESTION = "这段后面写了什么"
FOLLOW_UP = "再问一次"
NOTE_NAME = "火球.txt"
UNREAD_NOTE = "后面没读"


def test_stranger_cannot_upload_or_download() -> None:
    """未登录不能上传。别人不能下载原文件。"""
    with opened_auth() as auth:
        owner, headers = session_headers(auth, "file-owner@example.com")
        _other, other_headers = session_headers(auth, "file-other@example.com")
        app = build_web_app(IdleRag(), auth, ScriptModel([]), _tool(), **_readers())
        with TestClient(app) as client:
            anonymous = client.post(
                _files("c_missing"),
                content="甲".encode("utf-8"),
                headers=_file_headers({}),
            )
            conversation_id = _create(client, headers)
            saved = _upload(client, headers, conversation_id, NOTE_NAME, "甲".encode("utf-8"))
            stolen = client.get(
                _file_path(conversation_id, saved["file_id"]),
                headers=other_headers,
            )
            own = client.get(_file_path(conversation_id, saved["file_id"]), headers=headers)
    assert anonymous.status_code == HTTP_UNAUTHORIZED
    assert anonymous.json()["error"] == ERR_UNAUTHORIZED
    assert stolen.status_code == HTTP_FORBIDDEN
    assert stolen.json()["error"] == ERR_FORBIDDEN
    assert own.status_code == HTTP_OK
    assert own.content == "甲".encode("utf-8")
    del owner


def test_long_text_puts_only_the_head_into_the_first_question() -> None:
    """第一次问题只带开头。后文留给搜索，第二问不再重复开头。"""
    body = ("甲" * TEXT_HEAD_LIMIT + TAIL).encode("utf-8")
    steps = [ModelStep(FINAL_TEXT, None), ModelStep(FINAL_TEXT, None)]
    model = ScriptModel(steps)
    with opened_auth() as auth:
        _owner, headers = session_headers(auth, "file-head@example.com")
        app = build_web_app(IdleRag(), auth, model, _tool(), **_readers())
        with TestClient(app) as client:
            conversation_id = _create(client, headers)
            _upload(client, headers, conversation_id, NOTE_NAME, body)
            first = client.post(PATH_ASK, content=_ask(conversation_id, QUESTION), headers=headers)
            second = client.post(
                PATH_ASK,
                content=_ask(conversation_id, FOLLOW_UP),
                headers=headers,
            )
            listed = client.get(f"{PATH_CONVERSATIONS}/{conversation_id}", headers=headers)
            client.delete(f"{PATH_CONVERSATIONS}/{conversation_id}", headers=headers)
            folder = file_dir(auth.db.path)
            removed = list(folder.glob("*")) if folder.exists() else []
    assert removed == []
    assert first.status_code == HTTP_OK
    assert second.status_code == HTTP_OK
    opening = model.seen[0].user_messages[0]
    assert NOTE_NAME in opening
    assert "甲" in opening
    assert TAIL not in opening
    assert UNREAD_NOTE not in opening
    assert model.seen[1].user_messages == (FOLLOW_UP,)
    stored = [item["text"] for item in listed.json()["messages"]]
    assert any(NOTE_NAME in text and TAIL not in text for text in stored)
    assert FOLLOW_UP in stored


def test_uploaded_tail_is_found_by_file_search() -> None:
    """开头之后单独成行的后文不进问题，本场搜索仍能从库里命中它。"""
    body = ("甲" * TEXT_HEAD_LIMIT + "\n" + TAIL).encode("utf-8")
    with opened_auth() as auth:
        _owner, headers = session_headers(auth, "file-tail@example.com")
        app = build_web_app(IdleRag(), auth, ScriptModel([]), _tool(), **_readers())
        with TestClient(app) as client:
            conversation_id = _create(client, headers)
            _upload(client, headers, conversation_id, NOTE_NAME, body)
        stored = files_of(auth.db, conversation_id)
        hits = search_conversation_files(conversation_id, "火球术射程", stored)
        found = _search_stored(auth.db, conversation_id)
    assert [hit.text for hit in hits] == [TAIL]
    assert TAIL in found
    assert "甲" not in found


def test_upload_into_another_conversation_is_forbidden() -> None:
    """登录用户不能把文件写进别人的对话。"""
    with opened_auth() as auth:
        _owner, headers = session_headers(auth, "file-host@example.com")
        _other, other_headers = session_headers(auth, "file-guest@example.com")
        app = build_web_app(IdleRag(), auth, ScriptModel([]), _tool(), **_readers())
        with TestClient(app) as client:
            conversation_id = _create(client, headers)
            denied = _upload(
                client,
                other_headers,
                conversation_id,
                NOTE_NAME,
                "甲".encode("utf-8"),
                expect=HTTP_FORBIDDEN,
            )
        folder = file_dir(auth.db.path)
        assert denied.json()["error"] == ERR_FORBIDDEN
        assert files_of(auth.db, conversation_id) == ()
        assert not folder.exists() or not any(folder.iterdir())


def test_bad_upload_does_not_store_a_file() -> None:
    """空文件和不认识的类型都拒绝，目录里不留下字节。"""
    with opened_auth() as auth:
        _owner, headers = session_headers(auth, "file-bad@example.com")
        app = build_web_app(IdleRag(), auth, ScriptModel([]), _tool(), **_readers())
        with TestClient(app) as client:
            conversation_id = _create(client, headers)
            empty = _upload(
                client,
                headers,
                conversation_id,
                NOTE_NAME,
                b"",
                expect=HTTP_UNPROCESSABLE,
            )
            unknown = _upload(
                client,
                headers,
                conversation_id,
                "火球.exe",
                b"x",
                expect=HTTP_UNPROCESSABLE,
            )
        folder = file_dir(auth.db.path)
    assert empty.json()["error"] == ERR_EMPTY
    assert unknown.json()["error"] == ERR_TYPE
    assert not folder.exists() or not any(folder.iterdir())


def _readers() -> dict[str, object]:
    return {"read_document": _refuse, "read_image": _refuse}


def _refuse(filename: str, raw: bytes) -> str:
    raise AssertionError((filename, raw))


def _tool():
    from test_ask_stream_kit import ReadyTool
    return ReadyTool("hidden-result")


def _create(client: TestClient, headers: dict[str, str]) -> str:
    response = client.post(PATH_CONVERSATIONS, headers=headers)
    assert response.status_code == HTTP_OK
    return str(response.json()["conversation_id"])


def _upload(
    client: TestClient,
    headers: dict[str, str],
    conversation_id: str,
    filename: str,
    raw: bytes,
    expect: int = HTTP_OK,
):
    response = client.post(
        _files(conversation_id),
        content=raw,
        headers=_file_headers(headers, filename),
    )
    assert response.status_code == expect
    return response if expect != HTTP_OK else response.json()


def _files(conversation_id: str) -> str:
    return f"{PATH_CONVERSATIONS}/{conversation_id}/files"


def _file_path(conversation_id: str, file_id: str) -> str:
    return f"{_files(conversation_id)}/{file_id}"


def _file_headers(headers: dict[str, str], filename: str = NOTE_NAME) -> dict[str, str]:
    return {
        **headers,
        "x-filename": quote(filename),
        "content-type": "application/octet-stream",
    }


def _search_stored(db: object, conversation_id: str) -> str:
    chat = ScriptChat([
        ChatReply("", FILE_TOOL, json.dumps({"query": "火球术射程"})),
    ])

    def lookup(requested: str):
        return files_of(db, requested)

    session = LiveSession(
        PinnedIndex("idx-test"),
        _unused_parents,
        RecordingSearch(),
        chat,
        MemoryArchive(),
        file_lookup=lookup,
    )
    step = session.step(TurnState((QUESTION,), "", (), conversation_id))
    assert step.tool_name is not None
    return session.run(step.tool_name)


def _unused_parents(query: str, index_version: str) -> list[object]:
    del query, index_version
    return []


def _ask(conversation_id: str, question: str) -> bytes:
    payload = {"question": question, "conversation_id": conversation_id}
    return json.dumps(payload).encode("utf-8")
