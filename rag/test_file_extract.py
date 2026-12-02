"""上传抽取按后缀分流。测试不调用 MinerU，也不调用识图接口。"""

from __future__ import annotations

import pytest
from file_extract import ERR_TYPE, ERR_UTF8, display_name, extract_text

NAME = "火球.txt"
IMAGE_TEXT = "图中的火球术射程"


def test_plain_text_is_decoded_without_either_reader() -> None:
    """文本文件直接按 UTF-8 读，不交给文档或识图。"""
    text = extract_text(NAME, "甲".encode("utf-8"), _refuse, _refuse)
    assert text == "甲"


def test_image_uses_only_the_image_reader() -> None:
    """图片只走识图，返回的文字里没有原图字节。"""
    seen: list[bytes] = []
    text = extract_text("火球.png", b"png-bytes", _refuse, _image(seen))
    assert text == IMAGE_TEXT
    assert seen == [b"png-bytes"]


def test_document_uses_only_the_document_reader() -> None:
    """文档走文档抽取，不把原文件交给识图。"""
    seen: list[str] = []
    text = extract_text("火球.pdf", b"%PDF", _document(seen), _refuse)
    assert text == "抽出的正文"
    assert seen == ["火球.pdf"]


def test_unknown_suffix_and_bad_text_are_rejected() -> None:
    """不认识的类型和非法 UTF-8 都拒绝，不调用两边的读取器。"""
    with pytest.raises(ValueError, match=ERR_TYPE):
        extract_text("火球.exe", b"x", _refuse, _refuse)
    with pytest.raises(ValueError, match=ERR_UTF8):
        extract_text(NAME, b"\xff", _refuse, _refuse)


def test_display_name_drops_a_path() -> None:
    """文件名只留最后一段，百分号编码会解开。"""
    assert display_name("..%2F..%2Fsecret.txt") == "secret.txt"


def _refuse(filename: str, raw: bytes) -> str:
    raise AssertionError((filename, raw))


def _image(seen: list[bytes]):
    def read(filename: str, raw: bytes) -> str:
        del filename
        seen.append(raw)
        return IMAGE_TEXT

    return read


def _document(seen: list[str]):
    def read(filename: str, raw: bytes) -> str:
        del raw
        seen.append(filename)
        return "抽出的正文"

    return read
