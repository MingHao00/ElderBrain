"""本机暂时不走邮箱登录。只在开关打开且来自回环地址时签发会话。"""

from __future__ import annotations

import os

from auth_app import AuthApp
from auth_constants import HTTP_OK, PATH_SESSION
from auth_db import Account
from auth_http import Incoming, Outgoing, ensure_csrf, json_response, session_cookie
from auth_identity import hash_ip, ip_salt
from auth_session import issue_for, now_seconds, session_visitor

GET_METHOD = "GET"

ENV_SKIP_LOGIN = "SKIP_LOGIN"
SKIP_LOGIN_ON = "1"
LOCAL_LOGIN_EMAIL = "local@127.0.0.1"
# 注册名额按 IP 哈希计。这个固定值不占用访客自己的名额。
SKIP_LOGIN_IP = "skip-login"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def install_local_session() -> None:
    """让总入口先尝试本机会话。原来的登录接口仍处理其余请求。"""
    import auth_routes
    from auth_gate import AnswerFn, FailFn

    original = auth_routes.route_api

    def _open_local_first(
        app: AuthApp,
        request: Incoming,
        answer: AnswerFn,
        on_failure: FailFn | None,
    ) -> Outgoing:
        opened = prefer_local_session(app, request)
        if opened is not None:
            return opened
        return original(app, request, answer, on_failure)

    auth_routes.route_api = _open_local_first


def prefer_local_session(app: AuthApp, request: Incoming) -> Outgoing | None:
    """已有会话或开关关闭时交给原来的登录接口。"""
    if request.method != GET_METHOD or request.path != PATH_SESSION:
        return None
    if session_visitor(app, request, now_seconds()) is not None:
        return None
    return open_local_session(app, request)


def open_local_session(app: AuthApp, request: Incoming) -> Outgoing | None:
    """没有会话时给本机发一枚。开关关闭或不是回环地址则什么都不做。"""
    if not _enabled(request.client_ip):
        return None
    account = _account(app)
    if account is None:
        return None
    issued = issue_for(account, now_seconds())
    if issued is None:
        return None
    return _issued(request, issued)


def _enabled(client_ip: str) -> bool:
    if os.getenv(ENV_SKIP_LOGIN, "").strip() != SKIP_LOGIN_ON:
        return False
    return client_ip in LOOPBACK_HOSTS


def _account(app: AuthApp) -> Account | None:
    salt = ip_salt()
    if salt is None:
        return None
    found = app.db.login_email(LOCAL_LOGIN_EMAIL, hash_ip(SKIP_LOGIN_IP, salt), now_seconds())
    if not isinstance(found, Account):
        return None
    return found


def _issued(request: Incoming, issued: tuple[str, str]) -> Outgoing:
    token, role = issued
    cookies = [session_cookie(token)]
    csrf = ensure_csrf(request.header("cookie"))
    if csrf is not None:
        cookies.append(csrf)
    payload: dict[str, object] = {"logged_in": True, "role": role}
    return json_response(HTTP_OK, payload, tuple(cookies))
