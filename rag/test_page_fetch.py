"""抓页客户端连到已核对的公网地址。失败时不把地址交回去。"""

from __future__ import annotations

import socket
import time
import http.client
from collections.abc import Callable

from pytest import MonkeyPatch

from page_fetch import (
    FETCH_BYTE_LIMIT,
    FETCH_TIMEOUT_SECONDS,
    HTTPS_PORT,
    NO_PAGE,
    HttpsPage,
)

PAGE_URL = "https://example.com/rules/fireball"
PAGE_HOST = "example.com"
PAGE_BODY = "火球术页面正文"
PUBLIC_IP = "93.184.216.34"
LOOPBACK_IP = "127.0.0.1"
SHARED_IP = "100.100.100.200"
MULTICAST_IP = "224.0.0.1"
OTHER_URL = "https://evil.example/next"
SITE_LOCAL_IP = "fec0::1"
SIXTO4_LOOPBACK = "2002:7f00:1::"
SIXTO4_PRIVATE = "2002:a00:1::"
SIXTO4_METADATA = "2002:a9fe:a9fe::"
SIXTO4_SHARED = "2002:6440:1::"
SIXTO4_PUBLIC = "2002:808:808::"
PROTOCOL_ASSIGNMENT_IP = "192.0.0.8"
SIXTO4_ANYCAST_IP = "192.88.99.1"
AS112_IP = "192.31.196.1"
AMT_RELAY_IP = "192.52.193.1"
DIRECT_DELEGATION_IP = "192.175.48.1"
SIXTO4_PROTOCOL = "2002:c000:8::"
BAD_PORT_URL = "https://example.com:99999/rules"
BAD_BRACKET_URL = "https://[example]/rules"
HOST_MARK = "example.com"
LOOKUP_PAUSE_SECONDS = 0.3
SHORT_TIMEOUT_SECONDS = 0.05
REDIRECT_STATUS = 302


class _Response:
    def __init__(self, status: int, raw: bytes) -> None:
        self.status = status
        self.raw = raw
        self.limit = 0

    def read(self, limit: int) -> bytes:
        self.limit = limit
        return self.raw[:limit]

    def close(self) -> None:
        return None


class _Connection:
    created: list[_Connection] = []

    def __init__(self, host: str, address: str, port: int, timeout: float) -> None:
        self.host = host
        self.address = address
        self.port = port
        self.timeout = timeout
        self.target = ""
        self.closed = False
        self.response = _Response(200, PAGE_BODY.encode("utf-8"))
        _Connection.created.append(self)

    def request(
        self,
        method: str,
        target: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        del method, headers
        self.target = target

    def getresponse(self) -> _Response:
        return self.response

    def close(self) -> None:
        self.closed = True


def _public_lookup(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (PUBLIC_IP, HTTPS_PORT))]


def _install(monkeypatch: MonkeyPatch, lookup: Callable[..., object]) -> None:
    _Connection.created = []
    monkeypatch.setattr("page_fetch.socket.getaddrinfo", lookup)
    monkeypatch.setattr("page_fetch._PinnedHTTPSConnection", _Connection)


def test_https_page_reads_a_capped_body_from_the_resolved_address(monkeypatch) -> None:
    """成功时连到解析出的公网地址，并限制字节数和超时。"""
    _install(monkeypatch, _public_lookup)
    assert HttpsPage().fetch(PAGE_URL) == PAGE_BODY
    connection = _Connection.created[0]
    assert connection.host == PAGE_HOST
    assert connection.address == PUBLIC_IP
    assert connection.port == HTTPS_PORT
    assert connection.timeout == FETCH_TIMEOUT_SECONDS
    assert connection.response.limit == FETCH_BYTE_LIMIT
    assert connection.closed


def test_https_page_does_not_open_other_schemes(monkeypatch) -> None:
    """不是 https 时不解析，也不建立连接。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    _install(monkeypatch, refuse)
    assert HttpsPage().fetch("http://example.com/a") == NO_PAGE
    assert _Connection.created == []


def test_private_and_shared_addresses_are_not_opened(monkeypatch) -> None:
    """回环、共享地址和多播都不连接。字面地址也不再解析。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    _install(monkeypatch, refuse)
    literal = HttpsPage().fetch("https://127.0.0.1/secret")
    shared = HttpsPage().fetch(f"https://{SHARED_IP}/latest")
    assert literal == NO_PAGE
    assert shared == NO_PAGE
    assert _Connection.created == []
    for address in (LOOPBACK_IP, SHARED_IP, MULTICAST_IP):
        _install(monkeypatch, _answers(address))
        assert HttpsPage().fetch(PAGE_URL) == NO_PAGE
        assert _Connection.created == []


def test_site_local_and_private_sixtofour_are_not_opened(monkeypatch) -> None:
    """站点本地地址，以及嵌着内网地址的 6to4，都不连接。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    blocked = (
        SITE_LOCAL_IP,
        SIXTO4_LOOPBACK,
        SIXTO4_PRIVATE,
        SIXTO4_METADATA,
        SIXTO4_SHARED,
    )
    _install(monkeypatch, refuse)
    for address in blocked:
        assert HttpsPage().fetch(f"https://[{address}]/local") == NO_PAGE
        assert _Connection.created == []
    for address in blocked:
        _install(monkeypatch, _answers(address))
        assert HttpsPage().fetch(PAGE_URL) == NO_PAGE
        assert _Connection.created == []


def test_special_use_addresses_are_not_opened(monkeypatch) -> None:
    """Python 仍标成公网的协议地址和任播地址也不连接。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    blocked = (
        PROTOCOL_ASSIGNMENT_IP,
        SIXTO4_ANYCAST_IP,
        AS112_IP,
        AMT_RELAY_IP,
        DIRECT_DELEGATION_IP,
        SIXTO4_PROTOCOL,
    )
    _install(monkeypatch, refuse)
    for address in blocked:
        target = address if ":" not in address else f"[{address}]"
        assert HttpsPage().fetch(f"https://{target}/local") == NO_PAGE
        assert _Connection.created == []
    for address in blocked:
        _install(monkeypatch, _answers(address))
        assert HttpsPage().fetch(PAGE_URL) == NO_PAGE
        assert _Connection.created == []


def test_public_sixtofour_still_opens(monkeypatch) -> None:
    """6to4 里嵌的是公网地址时，仍连到这个 IPv6。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    _install(monkeypatch, refuse)
    text = HttpsPage().fetch(f"https://[{SIXTO4_PUBLIC}]/dns")
    assert text == PAGE_BODY
    assert _Connection.created[0].address == SIXTO4_PUBLIC


def test_malformed_url_returns_the_fixed_sentence(monkeypatch) -> None:
    """坏端口和坏方括号不建连，返回值里也没有地址。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    _install(monkeypatch, refuse)
    port_text = HttpsPage().fetch(BAD_PORT_URL)
    bracket_text = HttpsPage().fetch(BAD_BRACKET_URL)
    assert port_text == NO_PAGE
    assert bracket_text == NO_PAGE
    assert "99999" not in port_text
    assert HOST_MARK not in bracket_text
    assert _Connection.created == []


def test_lookup_timeout_does_not_open(monkeypatch) -> None:
    """解析超过时限就放弃，不建立连接。"""
    def slow(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
        time.sleep(LOOKUP_PAUSE_SECONDS)
        return _public_lookup()

    _install(monkeypatch, slow)
    monkeypatch.setattr("page_fetch.FETCH_TIMEOUT_SECONDS", SHORT_TIMEOUT_SECONDS)
    assert HttpsPage().fetch(PAGE_URL) == NO_PAGE
    assert _Connection.created == []


def test_https_page_hides_the_url_when_open_fails(monkeypatch) -> None:
    """连接失败时只返回固定短句，短句里没有主机。"""
    class _Broken(_Connection):
        def request(
            self,
            method: str,
            target: str,
            headers: dict[str, str] | None = None,
        ) -> None:
            del method, target, headers
            raise http.client.InvalidURL(f"bad host {PAGE_URL}")

    _install(monkeypatch, _public_lookup)
    monkeypatch.setattr("page_fetch._PinnedHTTPSConnection", _Broken)
    text = HttpsPage().fetch(PAGE_URL)
    assert text == NO_PAGE
    assert HOST_MARK not in text
    assert PAGE_URL not in text


def test_redirect_does_not_open_the_next_url(monkeypatch) -> None:
    """30x 停在当前响应，不打开 Location。"""
    _install(monkeypatch, _public_lookup)
    _Connection.created = []

    class _Redirect(_Connection):
        def __init__(self, host: str, address: str, port: int, timeout: float) -> None:
            super().__init__(host, address, port, timeout)
            self.response = _Response(REDIRECT_STATUS, OTHER_URL.encode("utf-8"))

    monkeypatch.setattr("page_fetch._PinnedHTTPSConnection", _Redirect)
    text = HttpsPage().fetch(PAGE_URL)
    assert text == NO_PAGE
    assert OTHER_URL not in text
    assert len(_Redirect.created) == 1


def test_control_characters_are_not_looked_up(monkeypatch) -> None:
    """主机名里的控制字符不算可抓地址。"""
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("不应解析")

    _install(monkeypatch, refuse)
    text = HttpsPage().fetch("https://example.com\r.evil.com/a")
    assert text == NO_PAGE
    assert _Connection.created == []


def _answers(address: str) -> Callable[..., list[tuple[object, ...]]]:
    def lookup(*_args: object, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, HTTPS_PORT))]

    return lookup
