"""只抓 https，并连到解析出来的公网地址。失败时返回固定短句，不带地址。"""

from __future__ import annotations

import socket
import ssl
import threading
import http.client
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import SplitResult, urlsplit

FETCH_TIMEOUT_SECONDS = 15
FETCH_BYTE_LIMIT = 32768
HTTPS_PORT = 443
HTTP_OK = 200
HTTP_REDIRECT = 300
CONTROL_CHAR_MAX = 32
NO_PAGE = "没有抓到正文。"
HTTPS_SCHEME = "https"
USER_AGENT_HEADER = "User-Agent"
USER_AGENT = "ElderBrain"
# Python 3.11 把这些协议分配和任播网段标成公网。
SPECIAL_USE_NETWORKS = (
    ip_network("192.0.0.0/24"),
    ip_network("192.88.99.0/24"),
    ip_network("192.31.196.0/24"),
    ip_network("192.52.193.0/24"),
    ip_network("192.175.48.0/24"),
)
IpAddress = IPv4Address | IPv6Address


class HttpsPage:
    """生产用抓页客户端。不读取密钥。"""

    def fetch(self, url: str) -> str:
        """抓取这一条 https。失败时不带出地址。

        Args:
            url: 已经由调用方核对过的地址。

        Returns:
            正文，最多读取固定字节数。失败时返回固定短句。
        """
        try:
            if not _is_https(url):
                return NO_PAGE
            return _read_https(url)
        except Exception:
            return NO_PAGE


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """连到这次解析到的地址。证书仍按原来的主机名校验。"""

    def __init__(self, host: str, address: str, port: int, timeout: float) -> None:
        super().__init__(
            host,
            port=port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        self._address = address

    def connect(self) -> None:
        sock = socket.create_connection((self._address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def _is_https(url: str) -> bool:
    if _has_control(url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() != HTTPS_SCHEME or _port(parts) is None:
        return False
    return _host_text(parts) is not None


def _has_control(url: str) -> bool:
    return any(ord(char) <= CONTROL_CHAR_MAX for char in url)


def _read_https(url: str) -> str:
    parts = urlsplit(url)
    host = _host_text(parts)
    port = _port(parts)
    if host is None or port is None:
        return NO_PAGE
    address = _public_address(host)
    if address is None:
        return NO_PAGE
    raw = _read_pinned(host, address, port, _request_target(parts))
    if raw is None:
        return NO_PAGE
    return raw.decode("utf-8", errors="replace")


def _port(parts: SplitResult) -> int | None:
    """不合法的端口不算可抓，调用方据此跳过解析。"""
    try:
        if parts.port is None:
            return HTTPS_PORT
        return parts.port
    except ValueError:
        return None


def _host_text(parts: SplitResult) -> str | None:
    try:
        return parts.hostname
    except ValueError:
        return None


def _request_target(parts: SplitResult) -> str:
    path = parts.path or "/"
    if parts.query:
        return f"{path}?{parts.query}"
    return path


def _public_address(host: str) -> str | None:
    """有任何一个地址不是公网，就整段放弃。"""
    literal = _literal_address(host)
    if literal is not None:
        if _is_public_ip(literal):
            return literal
        return None
    addresses = _lookup(host)
    if not addresses or any(not _is_public_ip(item) for item in addresses):
        return None
    return addresses[0]


def _literal_address(host: str) -> str | None:
    try:
        return str(ip_address(host))
    except ValueError:
        return None


def _is_public_ip(text: str) -> bool:
    try:
        addr = ip_address(text)
    except ValueError:
        return False
    if _in_special_use_network(addr) or not _is_global_unicast(addr):
        return False
    return _embedded_is_public(addr)


def _in_special_use_network(addr: IpAddress) -> bool:
    if not isinstance(addr, IPv4Address):
        return False
    return any(addr in network for network in SPECIAL_USE_NETWORKS)


def _is_global_unicast(addr: IpAddress) -> bool:
    if addr.is_multicast or addr.is_private or addr.is_loopback:
        return False
    if addr.is_link_local or addr.is_reserved or addr.is_unspecified:
        return False
    if getattr(addr, "is_site_local", False):
        return False
    return bool(addr.is_global)


def _embedded_is_public(addr: IpAddress) -> bool:
    """6to4 要再看嵌进去的 IPv4，避免中继把它转到内网。"""
    embedded = getattr(addr, "sixtofour", None)
    if embedded is None:
        return True
    return _is_public_ip(str(embedded))


def _lookup(host: str) -> tuple[str, ...]:
    found: list[tuple[str, ...]] = []

    def work() -> None:
        try:
            infos = socket.getaddrinfo(host, HTTPS_PORT, type=socket.SOCK_STREAM)
        except OSError:
            return
        found.append(tuple(str(item[4][0]) for item in infos))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(FETCH_TIMEOUT_SECONDS)
    if thread.is_alive() or not found:
        return ()
    return found[0]


def _read_pinned(host: str, address: str, port: int, target: str) -> bytes | None:
    connection = _PinnedHTTPSConnection(host, address, port, FETCH_TIMEOUT_SECONDS)
    try:
        return _response_bytes(connection, target)
    except Exception:
        return None
    finally:
        connection.close()


def _response_bytes(
    connection: http.client.HTTPSConnection,
    target: str,
) -> bytes | None:
    connection.request("GET", target, headers={USER_AGENT_HEADER: USER_AGENT})
    response = connection.getresponse()
    try:
        if response.status < HTTP_OK or response.status >= HTTP_REDIRECT:
            return None
        return response.read(FETCH_BYTE_LIMIT)
    finally:
        response.close()
