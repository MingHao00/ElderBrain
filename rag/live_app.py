"""把已发布检索、千问和四个只读工具交给提问运行时。"""

from __future__ import annotations

from collections.abc import Callable

from admin_store import published_index_version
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
    """钉住已发布版本，接上千问、检索、网页搜索、记忆搜索和本场文件搜索。

    抓页不在这些工具里。网页搜索没有密钥时不会构造客户端。
    本场文件列表还是空的，上传接上之前搜不到正文。
    """
    retrieval = getattr(rag, "retrieval", None)
    database = getattr(auth, "db", None)
    if not isinstance(retrieval, PublishedHybridSearch) or database is None:
        raise ValueError(MISSING_RETRIEVAL)
    pinned = pin_published_index(lambda: published_index_version(database))
    return open_live_turn(
        pinned,
        published_parents(retrieval),
        KeyedWebSearch(),
        QwenChat(),
    )
