"""本场上传文件。原字节落在账号库旁边，抽出的全文另存，供搜索使用。"""

from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path

from auth_db import AuthDb
from conversation_store import conversation_owner
from file_extract import media_type
from file_search import ConversationFile, keep_text_head

FILE_ID_PREFIX = "f_"
FILE_ID_BYTES = 16
FILE_DIR_NAME = "conversation-files"
INTRODUCED_NO = 0
INTRODUCED_YES = 1
HEAD_GAP = "\n\n"

_CREATE_FILES = f"""
CREATE TABLE IF NOT EXISTS conversation_files (
    file_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    media_type TEXT NOT NULL,
    extracted_text TEXT NOT NULL,
    introduced INTEGER NOT NULL DEFAULT {INTRODUCED_NO},
    created_at INTEGER NOT NULL
)
"""
_CREATE_FILE_INDEX = """
CREATE INDEX IF NOT EXISTS conversation_files_by_conversation
    ON conversation_files(conversation_id, created_at)
"""


def file_dir(db_path: Path) -> Path:
    """原文件目录。不放进网页目录。"""
    return db_path.parent / FILE_DIR_NAME


def save_file(
    db: AuthDb,
    user_id: str,
    conversation_id: str,
    filename: str,
    raw: bytes,
    extracted: str,
    now: int,
) -> str:
    """写入原文件和抽出的全文。对话不属于这个用户时拒绝。

    Args:
        db: 账号库。
        user_id: 当前用户。
        conversation_id: 本场对话。
        filename: 去掉路径后的名字。
        raw: 原文件字节。
        extracted: 抽出的纯文本。
        now: 写入时间，秒。

    Returns:
        新的文件编号。

    Raises:
        PermissionError: 这场对话不属于该用户。
    """
    if conversation_owner(db, conversation_id) != user_id:
        raise PermissionError(conversation_id)
    file_id = FILE_ID_PREFIX + secrets.token_hex(FILE_ID_BYTES)
    root = file_dir(db.path)
    root.mkdir(parents=True, exist_ok=True)
    path = _checked_path(root, file_id)
    path.write_bytes(raw)
    try:
        _insert(db, file_id, conversation_id, user_id, filename, extracted, now)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return file_id


def read_original(
    db: AuthDb,
    user_id: str,
    conversation_id: str,
    file_id: str,
) -> tuple[bytes, str, str] | None:
    """读本人的原文件。不是本人，或编号对不上，都返回 None。"""
    row = _owned_row(db, user_id, conversation_id, file_id)
    if row is None:
        return None
    path = _checked_path(file_dir(db.path), file_id)
    if not path.is_file():
        return None
    return path.read_bytes(), str(row["media_type"]), str(row["filename"])


def files_of(db: AuthDb, conversation_id: str) -> tuple[ConversationFile, ...]:
    """这场对话已抽出的全文，按上传顺序。工具只用对话号隔离。"""
    with db.immediate() as conn:
        _ensure(conn)
        rows = conn.execute(
            """
            SELECT filename, extracted_text FROM conversation_files
            WHERE conversation_id = ?
            ORDER BY created_at ASC, file_id ASC
            """,
            (conversation_id,),
        ).fetchall()
    return tuple(
        ConversationFile(conversation_id, str(row["filename"]), str(row["extracted_text"]))
        for row in rows
    )


def question_with_new_files(
    db: AuthDb,
    user_id: str,
    conversation_id: str,
    question: str,
) -> str:
    """还没进过对话的文件，只把开头接在这次问题上。不写后面没读。"""
    blocks = _new_blocks(db, user_id, conversation_id)
    if not blocks:
        return question
    return question + HEAD_GAP + HEAD_GAP.join(blocks)


def mark_introduced(db: AuthDb, user_id: str, conversation_id: str) -> None:
    """回答落盘后，这些开头不再重复放进后面的问题。"""
    with db.immediate() as conn:
        _ensure(conn)
        conn.execute(
            """
            UPDATE conversation_files
            SET introduced = ?
            WHERE conversation_id = ? AND user_id = ?
            """,
            (INTRODUCED_YES, conversation_id, user_id),
        )


def take_file_ids(conn: sqlite3.Connection, conversation_id: str) -> list[str]:
    """删掉这场的文件行，并返回原字节的编号。调用方在事务提交后删文件。"""
    _ensure(conn)
    rows = conn.execute(
        "SELECT file_id FROM conversation_files WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchall()
    conn.execute(
        "DELETE FROM conversation_files WHERE conversation_id = ?",
        (conversation_id,),
    )
    return [str(row["file_id"]) for row in rows]


def unlink_ids(db_path: Path, file_ids: list[str]) -> None:
    """删除原字节。编号不是我们生成的格式时跳过。"""
    root = file_dir(db_path)
    for file_id in file_ids:
        path = _existing_path(root, file_id)
        if path is not None:
            path.unlink(missing_ok=True)


def head_block(filename: str, text: str) -> str:
    """开头一段。过长时只留 TEXT_HEAD_LIMIT，不附加说明。"""
    head = keep_text_head(text)
    if not head:
        return filename
    return f"{filename}\n{head}"


def _insert(
    db: AuthDb,
    file_id: str,
    conversation_id: str,
    user_id: str,
    filename: str,
    extracted: str,
    now: int,
) -> None:
    with db.immediate() as conn:
        _ensure(conn)
        conn.execute(
            """
            INSERT INTO conversation_files (
                file_id, conversation_id, user_id, filename, media_type,
                extracted_text, introduced, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                file_id,
                conversation_id,
                user_id,
                filename,
                media_type(filename),
                extracted,
                INTRODUCED_NO,
                now,
            ),
        )


def _new_blocks(db: AuthDb, user_id: str, conversation_id: str) -> tuple[str, ...]:
    if conversation_owner(db, conversation_id) != user_id:
        return ()
    with db.immediate() as conn:
        _ensure(conn)
        rows = conn.execute(
            """
            SELECT filename, extracted_text FROM conversation_files
            WHERE conversation_id = ? AND user_id = ? AND introduced = ?
            ORDER BY created_at ASC, file_id ASC
            """,
            (conversation_id, user_id, INTRODUCED_NO),
        ).fetchall()
    return tuple(head_block(str(row["filename"]), str(row["extracted_text"])) for row in rows)


def _owned_row(
    db: AuthDb,
    user_id: str,
    conversation_id: str,
    file_id: str,
) -> sqlite3.Row | None:
    with db.immediate() as conn:
        _ensure(conn)
        return conn.execute(
            """
            SELECT media_type, filename FROM conversation_files
            WHERE file_id = ? AND conversation_id = ? AND user_id = ?
            """,
            (file_id, conversation_id, user_id),
        ).fetchone()


def _ensure(conn: sqlite3.Connection) -> None:
    conn.execute(_CREATE_FILES)
    conn.execute(_CREATE_FILE_INDEX)


def _checked_path(root: Path, file_id: str) -> Path:
    if not _known_id(file_id):
        raise ValueError(file_id)
    path = (root / file_id).resolve()
    if path.parent != root.resolve():
        raise ValueError(file_id)
    return path


def _existing_path(root: Path, file_id: str) -> Path | None:
    try:
        return _checked_path(root, file_id)
    except ValueError:
        return None


def _known_id(file_id: str) -> bool:
    if not file_id.startswith(FILE_ID_PREFIX):
        return False
    token = file_id[len(FILE_ID_PREFIX):]
    if len(token) != FILE_ID_BYTES * 2:
        return False
    return all(char in "0123456789abcdef" for char in token)
