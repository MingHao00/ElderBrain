"""借鉴按行匹配（标准库 re 逐行查找）只交回命中行，而不是把整份文件塞回上下文。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

# 只留开头一段，量级与抓页正文一致，避免整份文档进入上下文。
TEXT_HEAD_LIMIT = 8000
# 只交回少量命中行，条数与网页搜索上限一致。
MATCH_LIMIT = 5


@dataclass(frozen=True, slots=True)
class ConversationFile:
    """一场对话里用户发来的文件。text 是已经抽出的纯文本。"""

    conversation_id: str
    filename: str
    text: str


@dataclass(frozen=True, slots=True)
class FileSnippet:
    """一行命中。不含该文件的其余行。"""

    filename: str
    text: str


def keep_text_head(text: str) -> str:
    """抽出的纯文本过长时只保留开头，不附加截断说明。

    长度不超过 TEXT_HEAD_LIMIT 时原样返回。超出时只取前 TEXT_HEAD_LIMIT 个字符。
    不抛异常。

    Args:
        text: 文档抽出的纯文本。

    Returns:
        开头一段。短文与原文相同。长文不包含「后面没读」一类说明。
    """
    if len(text) <= TEXT_HEAD_LIMIT:
        return text
    return text[:TEXT_HEAD_LIMIT]


def search_conversation_files(
    conversation_id: str,
    query: str,
    files: Sequence[ConversationFile],
) -> list[FileSnippet]:
    """在调用方传入的本场文件里按行做字面匹配。

    不读磁盘，不调用 shell。conversation_id 不同的记录会被跳过。
    查询去掉首尾空白后为空时不抛异常，返回空列表。
    结果按文件顺序和行顺序排列，条数不超过 MATCH_LIMIT。
    每条只含命中的那一行。

    Args:
        conversation_id: 这一场对话的编号。
        query: 要查找的原文。点号和加号按字面匹配，不当成正则。
        files: 已带对话号、文件名和抽出文本的记录。

    Returns:
        命中片段。没有命中时为空列表。
    """
    term = query.strip()
    if not term:
        return []
    # 用户查询是原文。转义后再查找，避免把点号和加号当成正则。
    pattern = re.compile(re.escape(term))
    return _snippets_for(conversation_id, pattern, files)


def _snippets_for(
    conversation_id: str,
    pattern: re.Pattern[str],
    files: Sequence[ConversationFile],
) -> list[FileSnippet]:
    found: list[FileSnippet] = []
    for record in files:
        if record.conversation_id != conversation_id:
            continue
        found = _append_line_hits(
            found,
            pattern,
            record.filename,
            record.text,
        )
        if len(found) >= MATCH_LIMIT:
            return found[:MATCH_LIMIT]
    return found


def _append_line_hits(
    found: list[FileSnippet],
    pattern: re.Pattern[str],
    filename: str,
    text: str,
) -> list[FileSnippet]:
    hits = list(found)
    for line in text.splitlines():
        if len(hits) >= MATCH_LIMIT:
            break
        if pattern.search(line) is None:
            continue
        hits.append(FileSnippet(filename=filename, text=line))
    return hits
