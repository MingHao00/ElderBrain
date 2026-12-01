---
name: fastapi
description: >-
  FastAPI 的路由、Pydantic 模型、依赖注入、请求体限制、流式响应和前端静态资源写法。
  编写或修改 FastAPI、APIRouter、Depends、Pydantic、Server-Sent Events 或
  EventSourceResponse 时使用。数据访问分层用 backend-patterns。认证、限流和密钥用
  security-review。
---

# FastAPI

这份技能整理自 FastAPI 0.165.0 附带的官方技能。升级 FastAPI 后，对照已安装包里的 `fastapi/.agents/skills/fastapi` 更新这里。

数据访问与业务逻辑分开、批量查询、事务、缓存和重试，用 `backend-patterns`。认证、限流和密钥，用 `security-review`。命名、短函数和具名常量，用 `coding-standards`。

## 参数和依赖

参数和依赖都用 `Annotated`。可复用的依赖做成类型别名。同一个 `Depends(...)` 对象才共享并发上限。

```python
from typing import Annotated

from fastapi import Depends, FastAPI, Path, Query

app = FastAPI()


def get_current_user() -> dict[str, str]:
    return {"username": "ada"}


CurrentUserDep = Annotated[dict[str, str], Depends(get_current_user)]


@app.get("/items/{item_id}")
async def read_item(
    item_id: Annotated[int, Path(ge=1)],
    current_user: CurrentUserDep,
    q: Annotated[str | None, Query(max_length=50)] = None,
) -> dict[str, str]:
    return {"item_id": str(item_id), "user": current_user["username"]}
```

必填路径参数、查询参数和模型字段不写 `...`。

依赖需要清理时用 `yield`。默认 `scope="request"`，响应发出后再执行退出代码。需要在响应发出前清理时用 `scope="function"`。

共享资源可能被打满时，把 `max_concurrency` 放在持有该资源的依赖上，并复用同一个类型别名。限额按该资源还能分出的容量填写。FastAPI 不读取连接池大小。每个 worker 进程各自计数。`yield` 依赖占着名额直到清理结束。一个请求会同时占住多个名额时，先拆开资源依赖，再加限制。

需要类时，写普通函数依赖并返回实例。路径函数的参数不要写成 `Annotated[SomeClass, Depends()]`。

## 模型、响应和路由

公开响应能直接标注时，写返回类型，用来校验、过滤、生成文档和序列化。序列化交给这个返回类型，不用 `ORJSONResponse` 或 `UJSONResponse`。

内部对象比公开响应对多字段时，在装饰器上写 `response_model`。公开模型里只放可以离开服务的字段。

带约束的裸类型写成 `Annotated[list[int], Field(min_length=1), Body()]`。不用 `RootModel`。

`prefix`、`tags` 和路由级 `dependencies` 写在 `APIRouter(...)` 上，再 `include_router(router)`。一个函数只处理一种 HTTP 方法。

## 请求体和参数模型

限制整段请求体的字节数时用 `max_body_size`，可以放在应用、路由器或单个路径上。更具体的配置可以高于或低于外层。`None` 表示继承，`0` 表示只允许空体。未配置时不限制。上限包含上传文件和 multipart 开销。路由之前就读取请求体的中间件使用应用级上限。

表单解析用 `form_limits` 的 `max_fields`、`max_files` 和 `max_part_size`。每一项单独继承。`max_part_size` 只约束文本字段。

多组查询、请求头、Cookie 或表单用 `Annotated[Model, Query()]`，位置参数换成 `Header()`、`Cookie()` 或 `Form()`。请求字段保持扁平，不要为了装进模型再包一层依赖。一组可选时写成 `Model | None`，默认值 `None`。只写 `| None` 时这一组仍然必填。默认 `extra="ignore"`，多组才能共存。`extra="forbid"` 会拒绝同位置的其他字段。`extra="allow"` 会把同位置的其他字段算进这组，可选组也会因此变成已提交。同名或同别名字段由每个声明了它的模型各自校验，类型和约束要兼容。

表单上传安装 `python-multipart`，文件用 `multipart/form-data`。联合类型给每个模型一个不同的 `Literal`，并传 `discriminator`。空字符串算字段已提交。未勾选的 HTML 复选框按 `False` 处理。

## 异步和流式

调用链全程可 await、不会阻塞时，路径函数和依赖才用 `async def`。不确定时用普通 `def`，由线程池执行。

必须在 `async` 函数里调用阻塞代码时，用 Asyncer 的 `asyncify`。在同步函数里调用异步代码时，用 `syncify`。

JSON Lines 声明 `AsyncIterable[Item]` 并 `yield`。

Server-Sent Events 设置 `response_class=EventSourceResponse`。普通对象作为 `data` 做 JSON。需要 `event`、`id`、`retry` 或 `comment` 时 yield `ServerSentEvent`。已经格式化的文本用 `raw_data`。

字节流继承 `StreamingResponse`，设置 `media_type`，用 `response_class` 声明后 `yield`。

## 前端、进程和相关库

托管已构建的前端目录用 `app.frontend("/", directory="dist")`。前端属于某个路由器时用 `router.frontend`，前缀随该路由器。接口路由先匹配，前端文件和客户端路由回退在后。

开发服务用 `fastapi dev`，生产服务用 `fastapi run`。入口写在 `pyproject.toml`：

```toml
[tool.fastapi]
entrypoint = "my_app.main:app"
```

部署到 FastAPI Cloud 时用 `uv run fastapi deploy`。日志、环境变量和 Cloud 技能按当前安装的 Cloud 文档执行。用户已经选定部署目标时，保持该目标。

追踪、指标和日志用 FastAPI 自带的 OpenTelemetry。安装 `fastapi[standard]`。需要自动导出时设置 `FASTAPI_OTEL_AUTO_CONFIGURE`、`OTEL_SERVICE_NAME` 和 `OTEL_EXPORTER_OTLP_ENDPOINT`。需要认证时设置 `OTEL_EXPORTER_OTLP_HEADERS`。

有 uv、Ruff、ty 时，用它们管理依赖、检查格式和类型。可以打开 Ruff 的 FastAPI 规则。SQL 用 SQLModel。调用其他 HTTP 接口用 HTTPX。

客户端从该应用的 OpenAPI 生成。接口变更后重新生成，不手改生成文件。
