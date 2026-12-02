"""把已发布检索、千问和五个只读工具交给提问运行时。"""

from __future__ import annotations

from collections.abc import Callable

from admin_store import published_index_version
from auth_db import AuthDb
from conversation_files import files_of
from file_search import ConversationFile
from keyed_search import KeyedWebSearch
from live_turn import QwenChat, open_live_turn, published_parents
from modules.published_retrieval import PublishedHybridSearch
from rag_search import pin_published_index
from turn_run import ModelStep, TurnState

MISSING_RETRIEVAL = "请先装上已发布检索"


def open_attached(
    rag: object,
    auth: object,
) -> tuple[Callable[[TurnState], ModelStep], Callable[[str], str]]:
    """钉住已发布版本，接上千问、检索、网页搜索、记忆搜索、本场文件搜索和抓页。

    抓页只抓本轮已经出现过的 https，并且不跟随重定向。
    网页搜索没有密钥时不会构造客户端。
    本场文件搜索读取已经上传并抽出的全文。
    """
    retrieval = getattr(rag, "retrieval", None)
    database = getattr(auth, "db", None)
    if not isinstance(retrieval, PublishedHybridSearch) or database is None:
        raise ValueError(MISSING_RETRIEVAL)
    pinned = pin_published_index(lambda: published_index_version(database))
    lookup = _file_lookup(database)
    return open_live_turn(
        pinned,
        published_parents(retrieval),
        KeyedWebSearch(),
        QwenChat(),
        file_lookup=lookup,
    )


def _file_lookup(
    database: object,
) -> Callable[[str], tuple[ConversationFile, ...]]:
    """只按对话号读取已抽出的全文。没有账号库时没有文件。"""
    if not isinstance(database, AuthDb):
        return _no_files

    def lookup(conversation_id: str) -> tuple[ConversationFile, ...]:
        return files_of(database, conversation_id)

    return lookup


def _no_files(conversation_id: str) -> tuple[ConversationFile, ...]:
    del conversation_id
    return ()
