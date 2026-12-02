"""本场上传文件：短文保留、长文只留开头、按行检索且不越出场。"""

from __future__ import annotations

import sys
from pathlib import Path

_RAG_DIR = Path(__file__).resolve().parent
if str(_RAG_DIR) not in sys.path:
    sys.path.insert(0, str(_RAG_DIR))

from file_search import (
    MATCH_LIMIT,
    TEXT_HEAD_LIMIT,
    ConversationFile,
    FileSnippet,
    keep_text_head,
    search_conversation_files,
)

THIS_CONVERSATION = "conv-this"
OTHER_CONVERSATION = "conv-other"
QUERY = "火球"
SHORT_TEXT = "这是一篇很短的笔记。"
HEAD_CHAR = "甲"
TAIL_MARKER = "尾部标记-不该留下"
TRUNCATION_NOTICES = (
    "后面没读",
    "后面没有读",
    "未读完",
    "已截断",
    "正文已截断",
)
EXTRA_MATCHES = 3
NOTES_NAME = "notes.txt"
OTHER_NAME = "other.txt"
MANY_NAME = "many.txt"
BEFORE_LINE = "无关的开头"
HIT_LINE = f"本场记录了{QUERY}的伤害"
AFTER_LINE = "无关的结尾"
LITERAL_QUERY = "file.txt"
LITERAL_LINE = "请打开 file.txt 再看"
LITERAL_MISS = "请打开 fileXtxt 再看"


def test_short_text_is_kept_whole() -> None:
    assert len(SHORT_TEXT) < TEXT_HEAD_LIMIT
    assert keep_text_head(SHORT_TEXT) == SHORT_TEXT


def test_text_at_the_limit_is_kept_whole() -> None:
    text = HEAD_CHAR * TEXT_HEAD_LIMIT
    assert keep_text_head(text) == text


def test_long_text_keeps_only_the_head_without_a_notice() -> None:
    head = HEAD_CHAR * TEXT_HEAD_LIMIT
    kept = keep_text_head(head + TAIL_MARKER)
    assert kept == head
    assert TAIL_MARKER not in kept
    for notice in TRUNCATION_NOTICES:
        assert notice not in kept


def test_search_hits_files_in_this_conversation() -> None:
    files = (
        ConversationFile(
            conversation_id=OTHER_CONVERSATION,
            filename=OTHER_NAME,
            text=f"别场也有{QUERY}",
        ),
        ConversationFile(
            conversation_id=THIS_CONVERSATION,
            filename=NOTES_NAME,
            text="\n".join((BEFORE_LINE, HIT_LINE, AFTER_LINE)),
        ),
    )
    found = search_conversation_files(THIS_CONVERSATION, QUERY, files)
    assert found == [FileSnippet(filename=NOTES_NAME, text=HIT_LINE)]


def test_search_skips_other_conversations() -> None:
    files = (
        ConversationFile(
            conversation_id=OTHER_CONVERSATION,
            filename=OTHER_NAME,
            text=f"别场也有{QUERY}",
        ),
    )
    found = search_conversation_files(THIS_CONVERSATION, QUERY, files)
    assert found == []


def test_empty_query_returns_no_hits() -> None:
    files = (
        ConversationFile(
            conversation_id=THIS_CONVERSATION,
            filename=NOTES_NAME,
            text=HIT_LINE,
        ),
    )
    assert search_conversation_files(THIS_CONVERSATION, "", files) == []


def test_hit_count_does_not_exceed_limit() -> None:
    lines = [
        f"{QUERY}-{index}"
        for index in range(MATCH_LIMIT + EXTRA_MATCHES)
    ]
    files = (
        ConversationFile(
            conversation_id=THIS_CONVERSATION,
            filename=MANY_NAME,
            text="\n".join(lines),
        ),
    )
    found = search_conversation_files(THIS_CONVERSATION, QUERY, files)
    assert len(found) == MATCH_LIMIT
    assert [hit.text for hit in found] == lines[:MATCH_LIMIT]


def test_blank_query_returns_no_hits() -> None:
    """首尾空白去掉后为空。行内容与查询相同，才能拦住漏掉 strip 的实现。"""
    blank = " \t"
    files = (
        ConversationFile(
            conversation_id=THIS_CONVERSATION,
            filename=NOTES_NAME,
            text=blank,
        ),
    )
    assert search_conversation_files(THIS_CONVERSATION, blank, files) == []


def test_unknown_conversation_returns_no_hits() -> None:
    files = (
        ConversationFile(
            conversation_id=THIS_CONVERSATION,
            filename=NOTES_NAME,
            text=HIT_LINE,
        ),
    )
    assert search_conversation_files("conv-missing", QUERY, files) == []


def test_limit_counts_only_this_conversation_across_files() -> None:
    first_lines = [f"{QUERY}-前{index}" for index in range(3)]
    other_lines = [f"{QUERY}-别场{index}" for index in range(MATCH_LIMIT + EXTRA_MATCHES)]
    second_lines = [f"{QUERY}-后{index}" for index in range(4)]
    files = (
        ConversationFile(THIS_CONVERSATION, "first.txt", "\n".join(first_lines)),
        ConversationFile(OTHER_CONVERSATION, OTHER_NAME, "\n".join(other_lines)),
        ConversationFile(THIS_CONVERSATION, "second.txt", "\n".join(second_lines)),
    )
    found = search_conversation_files(THIS_CONVERSATION, QUERY, files)
    assert [hit.text for hit in found] == first_lines + second_lines[:2]


def test_plus_sign_is_literal() -> None:
    files = (
        ConversationFile(THIS_CONVERSATION, NOTES_NAME, "a+\nC++\naaa"),
    )
    found = search_conversation_files(THIS_CONVERSATION, "a+", files)
    assert found == [FileSnippet(filename=NOTES_NAME, text="a+")]


def test_search_uses_the_full_text_not_the_head() -> None:
    """开头只用于放进对话。搜索必须看到被裁掉的后文。"""
    head = HEAD_CHAR * TEXT_HEAD_LIMIT
    tail_line = f"后文里的{QUERY}"
    full = head + "\n" + tail_line
    assert TAIL_MARKER not in keep_text_head(full + TAIL_MARKER)
    files = (ConversationFile(THIS_CONVERSATION, NOTES_NAME, full),)
    found = search_conversation_files(THIS_CONVERSATION, QUERY, files)
    assert found == [FileSnippet(filename=NOTES_NAME, text=tail_line)]


def test_query_is_matched_as_literal_text() -> None:
    files = (
        ConversationFile(
            conversation_id=THIS_CONVERSATION,
            filename=NOTES_NAME,
            text="\n".join((LITERAL_MISS, LITERAL_LINE)),
        ),
    )
    found = search_conversation_files(
        THIS_CONVERSATION,
        LITERAL_QUERY,
        files,
    )
    assert found == [FileSnippet(filename=NOTES_NAME, text=LITERAL_LINE)]
