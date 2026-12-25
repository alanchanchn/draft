# -*- coding: utf-8 -*-

"""ChatBI FastAPI 应用入口。

本模块负责应用创建、全局配置、路由注册、静态资源挂载和健康检查。
具体业务接口由 routes 下的路由模块实现。
"""

import logging
import os

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from config.paths import STATIC_DIR

from .dependencies import get_graph_runner_instance
from .models import HealthResponse
from .routes.api_v1 import router as api_v1_router
from .routes.chart import router as chart_router
from .routes.stream import router as workflow_stream_router


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

logger = logging.getLogger("chatbi.api")


app = FastAPI(
    title="ChatBI API",
    description="企业级 ChatBI Text2SQL 服务",
    version="1.0.0",
)


# CORS 配置
# 多个来源使用英文逗号分隔。
cors_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 标准业务 API：同步 Chat 和第五篇文本流。
app.include_router(api_v1_router)

# 第七篇：LangGraph 工作流节点级 SSE。
app.include_router(workflow_stream_router)

# 第九篇：图表页面、数据、渲染和图表 SSE。
app.include_router(chart_router)


# 静态资源挂载。
if STATIC_DIR.is_dir():
    app.mount(
        "/static",
        StaticFiles(directory=str(STATIC_DIR)),
        name="static",
    )


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """存活检查：确认 FastAPI 进程可以响应。"""

    return HealthResponse(
        status="UP",
        service="chatbi",
        version="1.0.0",
    )


@app.get("/ready")
def ready(
    _runner=Depends(get_graph_runner_instance),
):
    """就绪检查：确认 GraphRunner 依赖可以正常获取。

    该检查不代表 MySQL、LLM、Embedding 等所有外部依赖均已连通。
    """

    return {
        "status": "READY",
        "workflow": "langgraph",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "apps.api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
    )