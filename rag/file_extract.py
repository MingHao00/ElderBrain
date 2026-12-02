"""把上传文件收成纯文本。文本直接读，文档交给 MinerU，图片只留识图文字。"""

from __future__ import annotations

import base64
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from generation_call import (
    EXPERIMENT_TEMPERATURE,
    MAX_TOKENS,
    QWEN_MODEL,
    qwen_body,
    qwen_client,
)

Extract = Callable[[str, bytes], str]

ERR_FILENAME = "请带上文件名。"
ERR_TYPE = "不接收这种文件。"
ERR_EMPTY = "文件是空的。"
ERR_EXTRACT = "抽不出文本。"
ERR_UTF8 = "这个文本文件不是 UTF-8。"
ERR_TOO_LARGE = "文件太大。"
FILE_MAX_BYTES = 8 * 1024 * 1024
NAME_LIMIT = 80
MINERU_TIMEOUT_SECONDS = 60
MINERU_TIER = "flash"
MINERU_TMP = Path(r"E:\MinerU\tmp")
IMAGE_INSTRUCTION = "只转写图中的文字。不要描述画面。"
TEXT_SUFFIXES = frozenset({".txt", ".md", ".markdown", ".rst", ".tex"})
IMAGE_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
})
DOCUMENT_SUFFIXES = frozenset({
    ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".rtf",
    ".odt", ".ods", ".odp", ".epub", ".html", ".htm", ".csv", ".tsv",
})
MEDIA_TYPES = {
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".csv": "text/csv; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
}
OCTET_TYPE = "application/octet-stream"


def display_name(raw: str) -> str:
    """只留最后一段名字，避免把路径写进库里。

    Args:
        raw: 请求头里的文件名，可以是百分号编码。

    Returns:
        去掉路径后的名字。

    Raises:
        ValueError: 没有可用的名字。
    """
    from urllib.parse import unquote

    text = unquote(raw).replace("\\", "/").split("/")[-1]
    text = text.replace("\r", "").replace("\n", "").replace('"', "").strip()
    if not text or text in {".", ".."}:
        raise ValueError(ERR_FILENAME)
    if len(text) > NAME_LIMIT:
        return text[-NAME_LIMIT:]
    return text


def media_type(filename: str) -> str:
    """按后缀给出保存时的类型。不认识的后缀交给调用方拒绝。"""
    return MEDIA_TYPES.get(_suffix(filename), OCTET_TYPE)


def extract_text(
    filename: str,
    raw: bytes,
    read_document: Extract,
    read_image: Extract,
) -> str:
    """按后缀抽出纯文本。不读磁盘上的其他文件。

    Args:
        filename: 已经去掉路径的名字。
        raw: 原文件字节。
        read_document: 文档抽文本。失败时抛出 ValueError。
        read_image: 图片识图，只返回文字。

    Returns:
        抽出的纯文本。图片没有字时可以是空字符串。

    Raises:
        ValueError: 空文件、不认识的类型，或文本不是 UTF-8。
    """
    if not raw:
        raise ValueError(ERR_EMPTY)
    suffix = _suffix(filename)
    if suffix in TEXT_SUFFIXES:
        return _decode_text(raw)
    if suffix in IMAGE_SUFFIXES:
        return read_image(filename, raw)
    if suffix in DOCUMENT_SUFFIXES:
        return read_document(filename, raw)
    raise ValueError(ERR_TYPE)


def read_document_text(filename: str, raw: bytes) -> str:
    """用 MinerU 的文字层读文档。不上传到远程，也不跑识图模型。

    Args:
        filename: 用来保留后缀。
        raw: 原文件字节。

    Returns:
        MinerU 打到标准输出的正文。

    Raises:
        ValueError: 命令失败、超时或没有正文。
    """
    suffix = _suffix(filename) or ".bin"
    folder = MINERU_TMP if MINERU_TMP.is_dir() else None
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        path = Path(temp) / f"upload{suffix}"
        path.write_bytes(raw)
        return _mineru_stdout(path)


def read_image_text(filename: str, raw: bytes) -> str:
    """把图片交给千问，只取转写文字。密钥仍从环境变量读取。

    Args:
        filename: 用来判断图片类型。
        raw: 原图字节。

    Returns:
        图中的文字。没有字时是空字符串。

    Raises:
        ValueError: 接口没有返回内容字段。
    """
    encoded = base64.b64encode(raw).decode("ascii")
    kind = media_type(filename)
    response = qwen_client().chat.completions.create(
        model=QWEN_MODEL,
        temperature=EXPERIMENT_TEMPERATURE,
        max_tokens=MAX_TOKENS,
        messages=[_image_message(kind, encoded)],
        extra_body=qwen_body(),
    )
    content = response.choices[0].message.content if response.choices else None
    if content is None:
        raise ValueError(ERR_EXTRACT)
    return content.strip()


def _image_message(kind: str, encoded: str) -> dict[str, object]:
    url = f"data:{kind};base64,{encoded}"
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": IMAGE_INSTRUCTION},
            {"type": "image_url", "image_url": {"url": url}},
        ],
    }


def _suffix(filename: str) -> str:
    return Path(filename).suffix.lower()


def _decode_text(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(ERR_UTF8) from exc


def _mineru_stdout(path: Path) -> str:
    try:
        completed = subprocess.run(
            ["mineru", "parse", str(path), "--tier", MINERU_TIER],
            check=False,
            capture_output=True,
            timeout=MINERU_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(ERR_EXTRACT) from exc
    if completed.returncode != 0:
        raise ValueError(ERR_EXTRACT)
    text = completed.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        raise ValueError(ERR_EXTRACT)
    return text
