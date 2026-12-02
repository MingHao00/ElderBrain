"""上传和下载本场文件。未登录不接收，原文件只有本人能打开。"""

from __future__ import annotations

from auth_app import AuthApp
from auth_constants import (
    ERR_FORBIDDEN,
    ERR_UNAUTHORIZED,
    HTTP_FORBIDDEN,
    HTTP_OK,
    HTTP_UNAUTHORIZED,
    HTTP_UNPROCESSABLE,
    PATH_CONVERSATIONS,
)
from auth_http import Incoming, Outgoing, csrf_ok, json_error, json_response
from auth_session import now_seconds, session_visitor
from conversation_files import read_original, save_file
from conversation_store import ensure_conversation, new_conversation_id
from file_extract import (
    ERR_EMPTY,
    ERR_EXTRACT,
    ERR_FILENAME,
    ERR_TYPE,
    ERR_UTF8,
    Extract,
    display_name,
    extract_text,
)

NEW_CONVERSATION_TITLE = "新对话"
FILENAME_HEADER = "x-filename"
KNOWN_ERRORS = frozenset({ERR_FILENAME, ERR_TYPE, ERR_EMPTY, ERR_EXTRACT, ERR_UTF8})
_FILES = "/files"


def handle_files(
    app: AuthApp,
    request: Incoming,
    read_document: Extract,
    read_image: Extract,
) -> Outgoing | None:
    """处理新建对话、上传和下载。不是这些路径就交给后面的路由。"""
    if request.method == "POST" and request.path == PATH_CONVERSATIONS:
        return _create(app, request)
    uploaded = _upload_id(request.path)
    if request.method == "POST" and uploaded is not None:
        return _upload(app, request, uploaded, read_document, read_image)
    downloaded = _download_ids(request.path)
    if request.method == "GET" and downloaded is not None:
        return _download(app, request, downloaded[0], downloaded[1])
    return None


def _create(app: AuthApp, request: Incoming) -> Outgoing:
    user_id = _user_id(app, request)
    if isinstance(user_id, Outgoing):
        return user_id
    conversation_id = new_conversation_id()
    ensure_conversation(
        app.db,
        user_id,
        conversation_id,
        NEW_CONVERSATION_TITLE,
        now_seconds(),
    )
    return json_response(HTTP_OK, {"conversation_id": conversation_id})


def _upload(
    app: AuthApp,
    request: Incoming,
    conversation_id: str,
    read_document: Extract,
    read_image: Extract,
) -> Outgoing:
    user_id = _user_id(app, request)
    if isinstance(user_id, Outgoing):
        return user_id
    try:
        filename = display_name(request.header(FILENAME_HEADER) or "")
        extracted = extract_text(filename, request.body, read_document, read_image)
    except ValueError as exc:
        return json_error(HTTP_UNPROCESSABLE, _known(exc))
    try:
        file_id = save_file(
            app.db,
            user_id,
            conversation_id,
            filename,
            request.body,
            extracted,
            now_seconds(),
        )
    except PermissionError:
        return json_error(HTTP_FORBIDDEN, ERR_FORBIDDEN)
    return json_response(HTTP_OK, {"file_id": file_id, "filename": filename})


def _download(
    app: AuthApp,
    request: Incoming,
    conversation_id: str,
    file_id: str,
) -> Outgoing:
    visitor = session_visitor(app, request, now_seconds())
    if visitor is None:
        return json_error(HTTP_UNAUTHORIZED, ERR_UNAUTHORIZED)
    found = read_original(app.db, visitor.user_id, conversation_id, file_id)
    if found is None:
        return json_error(HTTP_FORBIDDEN, ERR_FORBIDDEN)
    raw, media, filename = found
    header = ("Content-Disposition", _disposition(filename))
    return Outgoing(HTTP_OK, raw, media, (header,))


def _user_id(app: AuthApp, request: Incoming) -> str | Outgoing:
    visitor = session_visitor(app, request, now_seconds())
    if visitor is None:
        return json_error(HTTP_UNAUTHORIZED, ERR_UNAUTHORIZED)
    if not csrf_ok(request):
        return json_error(HTTP_FORBIDDEN, ERR_FORBIDDEN)
    return visitor.user_id


def _known(exc: ValueError) -> str:
    text = str(exc)
    if text in KNOWN_ERRORS:
        return text
    return ERR_EXTRACT


def _disposition(filename: str) -> str:
    """ASCII 回退加 UTF-8 文件名。响应头不能直接放非 latin-1 字符。"""
    from urllib.parse import quote

    cleaned = filename.replace('"', "").replace("\r", "").replace("\n", "")
    ascii_name = cleaned.encode("ascii", "ignore").decode("ascii") or "file"
    encoded = quote(cleaned)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


def _upload_id(path: str) -> str | None:
    prefix = PATH_CONVERSATIONS + "/"
    suffix = _FILES
    if not path.startswith(prefix) or not path.endswith(suffix):
        return None
    item = path[len(prefix):-len(suffix)]
    if not item or "/" in item:
        return None
    return item


def _download_ids(path: str) -> tuple[str, str] | None:
    prefix = PATH_CONVERSATIONS + "/"
    if not path.startswith(prefix):
        return None
    conversation_id, mark, file_id = path[len(prefix):].partition(_FILES + "/")
    if not mark or not conversation_id or not file_id:
        return None
    if "/" in conversation_id or "/" in file_id:
        return None
    return conversation_id, file_id
