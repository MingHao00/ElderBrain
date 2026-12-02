"""临时入口。本机打开页面就带上会话，并装上千问和四个工具。

停掉这个进程即恢复登录。demo_server.main 仍不传模型，所以不要改回那个入口。
"""

from __future__ import annotations

import os

os.environ["SKIP_LOGIN"] = "1"

from auth_skip import install_local_session

install_local_session()

from demo_server import HOST, PORT, _chunk_count, open_published_demo, serve_web_app
from live_app import open_attached
from web_app import build_web_app


def main() -> None:
    """本机端口提供页面。提问走现场循环，不走整段检索。"""
    rag, auth = open_published_demo()
    model, tool = open_attached(rag, auth)
    app = build_web_app(rag, auth, model, tool)
    count = _chunk_count(rag)
    print(f"已装入 {count} 个检索块，模型和四个工具已接上")
    print(f"http://{HOST}:{PORT}")
    serve_web_app(app)


if __name__ == "__main__":
    main()
