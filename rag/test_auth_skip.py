"""本机跳过登录只给回环地址签发会话。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from admin_routes import handle_admin
from auth_app import AuthApp
from auth_constants import (
    HTTP_FORBIDDEN,
    PATH_ADMIN_REVIEW_QUEUE,
    PATH_SESSION,
    SESSION_COOKIE,
)
from auth_db import AuthDb
from auth_login import show_session
from auth_skip import ENV_SKIP_LOGIN, SKIP_LOGIN_ON, install_local_session, prefer_local_session
from auth_testkit import auth_env, cookie_header, make_request, read_body, set_cookie

_LOOPBACK = "127.0.0.1"
_PUBLIC = "203.0.113.9"
_DB_NAME = "auth.sqlite"


class SkipLoginTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env = auth_env({ENV_SKIP_LOGIN: None})
        self._env.__enter__()
        self._dir = tempfile.TemporaryDirectory()
        self.app = AuthApp(
            AuthDb(Path(self._dir.name) / _DB_NAME),
            _unused_mail,
            None,
        )

    def tearDown(self) -> None:
        self._dir.cleanup()
        self._env.__exit__(None, None, None)

    def test_loopback_stays_logged_out_without_the_switch(self) -> None:
        self.assertIsNone(prefer_local_session(self.app, _session(_LOOPBACK)))
        opened = show_session(self.app, _session(_LOOPBACK))
        body = read_body(opened)
        self.assertEqual(body["logged_in"], False)
        self.assertEqual(set_cookie(opened, SESSION_COOKIE), "")

    def test_loopback_receives_a_session_when_the_switch_is_on(self) -> None:
        with auth_env({ENV_SKIP_LOGIN: SKIP_LOGIN_ON}):
            opened = prefer_local_session(self.app, _session(_LOOPBACK))
        self.assertIsNotNone(opened)
        assert opened is not None
        body = read_body(opened)
        self.assertEqual(body["logged_in"], True)
        self.assertEqual(body["role"], "user")
        self.assertNotIn("local@", opened.body.decode("utf-8"))
        token = set_cookie(opened, SESSION_COOKIE)
        self.assertTrue(token)
        again = show_session(
            self.app,
            make_request("GET", PATH_SESSION, headers={"cookie": cookie_header(token)}),
        )
        self.assertEqual(read_body(again)["logged_in"], True)
        import auth_routes
        original = auth_routes.route_api
        install_local_session()
        try:
            with auth_env({ENV_SKIP_LOGIN: SKIP_LOGIN_ON}):
                routed = auth_routes.route_api(
                    self.app,
                    _session(_LOOPBACK),
                    _unused_answer,
                    None,
                )
        finally:
            auth_routes.route_api = original
        self.assertEqual(read_body(routed)["logged_in"], True)

    def test_public_address_stays_logged_out_when_the_switch_is_on(self) -> None:
        with auth_env({ENV_SKIP_LOGIN: SKIP_LOGIN_ON}):
            opened = prefer_local_session(self.app, _session(_PUBLIC))
        self.assertIsNone(opened)

    def test_local_session_cannot_open_the_admin_queue(self) -> None:
        with auth_env({ENV_SKIP_LOGIN: SKIP_LOGIN_ON}):
            opened = prefer_local_session(self.app, _session(_LOOPBACK))
        self.assertIsNotNone(opened)
        assert opened is not None
        token = set_cookie(opened, SESSION_COOKIE)
        queued = handle_admin(
            self.app,
            make_request(
                "GET",
                PATH_ADMIN_REVIEW_QUEUE,
                headers={"cookie": cookie_header(token)},
                client_ip=_LOOPBACK,
            ),
        )
        self.assertIsNotNone(queued)
        assert queued is not None
        self.assertEqual(queued.status, HTTP_FORBIDDEN)


def _session(client_ip: str):
    return make_request("GET", PATH_SESSION, client_ip=client_ip)


def _unused_mail(_recipient: str, _code: str) -> None:
    raise AssertionError("跳过登录不应该发信")


def _unused_answer(_question: str, _card: object) -> str:
    raise AssertionError("本机会话不应该调用回答")
