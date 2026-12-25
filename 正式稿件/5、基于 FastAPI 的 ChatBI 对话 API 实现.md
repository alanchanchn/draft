# 第5篇：**基于 FastAPI 的 ChatBI 对话 API 实现**

**本章目标**：在已完成 Retrieval Service、DeepSeek Client、Text2SQL Agent、SQL Validator、SQL Repair Agent、MySQL Service、Pipeline 的基础上，将 ChatBI 能力封装为 FastAPI HTTP API，提供同步 Chat 接口与流式 Chat 接口，并完成接口测试与验收。

**适用范围**：适用于已具备 Text2SQL Pipeline 的环境；多台机器部署时接口、目录和调用方式保持一致；本章产物可被后续 LangGraph、前端和 Agent 章节复用。

**前置条件**：已完成前序章节；虚拟环境 `/data/chatbi/venv` 可激活；Pipeline 可正常运行；DeepSeek API Key 已通过环境变量配置；MySQL 与检索服务可用；FastAPI、uvicorn 已安装或可安装。

**本章产出**：

- FastAPI 应用入口与 API 模块；
- `POST /api/v1/chat` 同步接口；
- `POST /api/v1/chat/stream` 流式接口；
- 请求/响应数据模型；
- 依赖注入与 Pipeline 单例管理；
- 接口测试方法与验收结果。

**说明**：本章重点是把已有 Pipeline 暴露为 HTTP API，不改变 Text2SQL 核心链路；接口默认不执行 SQL，仅做生成与验证，是否执行由请求参数控制。本章是教学简化实现，企业级还需补充鉴权、限流、审计、权限过滤和可观测性。本章流式接口只覆盖 SQL 生成阶段的流式输出，验证、修复、执行仍以同步链路为准；若需要全链路流式，需要后续扩展事件协议。

## 1. API 化总体设计

### 1.1 已完成能力与实现路径

截至本章开始，系统已具备以下能力：

- Retrieval Service 负责根据用户问题检索相关表结构；
- DeepSeek Client 负责调用大模型；
- Text2SQL Agent 负责检索、构建 Prompt 并生成 SQL；
- SQL Validator 负责语法、安全与 EXPLAIN/执行验证；
- SQL Repair Agent 负责在 SQL 无效时修复；
- MySQL Service 负责数据库连接与查询；
- Pipeline 负责串联上述步骤。

本章不重新实现 Text2SQL 链路，而是在 Pipeline 之上增加 HTTP 访问层。

整体实现路径为：用户问题 -> Pipeline -> Retrieval -> DeepSeek -> SQL Validator -> SQL Repair -> MySQL -> 结构化结果。

HTTP API 只是该链路的访问入口。

### 1.2 访问方式与整体调用链路

本章提供两个访问方式：

- 同步接口 `POST /api/v1/chat`，一次性返回完整 JSON；
- 流式接口 `POST /api/v1/chat/stream`，通过 SSE 逐步返回 SQL 生成内容。

整体链路为：HTTP 请求进入 FastAPI，FastAPI 通过依赖注入获取 Pipeline 实例，调用 Pipeline 执行 Text2SQL 流程，最后将结果组装为 JSON 或流式数据返回。

```text
HTTP
 │
 ▼
FastAPI
 │
 ▼
ChatBIPipeline
 │
 ├── RetrievalService
 │
 ├── PromptBuilder
 │
 ├── DeepSeekClient
 │
 ├── SQLValidator
 │
 ├── SQLRepairAgent
 │
 └── MySQLService
 │
 ▼
JSON
```

同步接口适合后台服务、脚本调用和前端一次性展示；流式接口适合需要实时展示 SQL 生成过程的场景。两者共用同一套请求模型与 Pipeline 能力。流式接口当前只调用生成阶段的流式方法，不包含验证、修复和执行。

### 1.3 工程目录结构

本章涉及的主要目录为 `/data/chatbi/apps/api/`，包括 `__init__.py`、`main.py`、`models.py`、`dependencies.py`。其中 `main.py` 是 FastAPI 应用入口，`models.py` 定义请求与响应数据模型，`dependencies.py` 负责 Pipeline 实例的依赖注入与单例管理，`__init__.py` 负责模块导出。

```bash
/data/chatbi/apps/
├── agent/
├── rag/
├── service/
├── validator/
├── workflow/
│   └── pipeline.py # 工作流控制
└── api/
    ├── __init__.py # 负责模块导出
    ├── main.py # FastAPI 应用入口
    ├── models.py # 定义请求与响应数据模型
    └── dependencies.py # 负责 Pipeline 实例的依赖注入与单例管理
```

如果有多台机器应保持相同目录结构，便于后续章节复用。API 层只依赖 `workflow/pipeline.py` 暴露的 Pipeline 能力，不直接操作检索、LLM、验证和数据库细节。

### 1.4 文件关系与调用流程

`main.py` 接收 `ChatRequest`，通过 `dependencies.py` 获取 Pipeline 实例，调用 `pipeline.run()`，再将结果组装为 `ChatResponse`。`models.py` 是 API 契约层，约束请求参数和响应字段。`dependencies.py` 使用单例方式管理 Pipeline，避免每次 HTTP 请求都重新加载 BGE-M3、FAISS 索引和 DeepSeek Client。

```bash
┌─────────────────────────────────────────────────────────────────┐
│                        main.py                                 │
│                   (FastAPI 应用入口)                            │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  /api/v1/chat                                          │   │
│  │  1. 接收 ChatRequest (来自 models.py)                  │   │
│  │  2. 通过 dependencies.py 获取 Pipeline 实例            │   │
│  │  3. 调用 pipeline.run()                                │   │
│  │  4. 返回 ChatResponse (来自 models.py)                 │   │
│  └─────────────────────────────────────────────────────────┘   │
│                              │                                  │
│                              ▼                                  │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │                    dependencies.py                      │   │
│  │              (依赖注入/单例管理)                         │   │
│  │  get_pipeline() → Text2SQLPipeline 单例                │   │
│  └─────────────────────────────────────────────────────────┘   │
│                              │                                  │
│                              ▼                                  │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │                      models.py                          │   │
│  │                 (数据模型定义)                           │   │
│  │  ChatRequest │ ChatResponse │ ValidationResult │ ...   │   │
│  └─────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────┘
```

调用流程为：用户发起 HTTP 请求 → `models.py` 校验请求参数 → `dependencies.py` 获取 Pipeline 单例 → `main.py` 调用 Pipeline → Pipeline 执行 Text2SQL 流程 → `main.py` 构建响应 → 返回 JSON 或流式数据。

```bash
用户 → HTTP POST /api/v1/chat
        ↓
    models.py: 验证请求参数 (ChatRequest)
        ↓
    dependencies.py: 获取 Pipeline 实例
        ↓
    main.py: 调用 pipeline.run()
        ↓
    workflow/pipeline.py: 执行 Text2SQL 流程
        ↓
    main.py: 构建响应 (ChatResponse)
        ↓
    返回 JSON 给用户
```



## 2. API 数据模型设计（models.py）

### 2.1 ChatRequest 请求模型

`ChatRequest` 用于约束用户请求参数。

核心字段包括：

- `question` 为用户自然语言问题，必填，长度建议 1 到 2000。具体视实际情况而定；
- `top_k` 为 Schema 检索数量，默认 5，范围 1 到 20。具体视实际情况而定；
- `execute` 表示是否执行生成的 SQL，默认 false；
- `do_validate` 表示是否验证 SQL，默认 true；
- `auto_repair` 表示是否自动修复无效 SQL，默认 true；
- `db_config_name` 为数据库配置名称，默认使用环境配置；
- `db_name` 为具体数据库名称，不指定时从检索结果中识别；
- `temperature` 为 LLM 温度，默认 0.3；
- `max_tokens` 为最大输出 token 数，默认 2000。

需要特别说明：在 Pydantic 模型中，字段名 `validate` 可能与 `BaseModel` 自带方法冲突，本章统一使用 `do_validate`。API 层调用 Pipeline 时，再将 `do_validate` 映射到 Pipeline 的 `validate` 参数。

### 2.2 ChatResponse 响应模型

`ChatResponse` 用于统一返回结果。

主要字段包括：

- `success` 表示整体是否成功；
- `question` 回显用户问题；
- `sql` 为生成的 SQL；
- `sql_display` 为展示用 SQL；
- `sql_raw` 为 LLM 原始响应；
- `is_valid` 表示 SQL 是否有效；
- `validation` 为验证结果；
- `databases` 为涉及数据库列表；
- `primary_database` 为主数据库；
- `tables` 为检索到的表信息；
- `repair` 为修复结果；
- `fixed_count` 为修复次数；
- `result` 为 SQL 执行结果；
- `model` 为模型名称；
- `usage` 为 Token 使用情况；
- `error` 为错误信息；
- `elapsed` 为耗时秒数。

其中 `usage` 定义为宽松的字典类型，因为不同 LLM 返回的 usage 结构可能包含嵌套字段，例如缓存 token 明细。若定义过窄，会出现 Pydantic 校验错误。

### 2.3 ValidationResult / RepairResult / TableInfo 等辅助模型

`ValidationResult` 描述验证结果，包括 `valid`、`is_select`、`is_safe`、`validation_level`、`errors`、`sql_parsed`、`explain`、`execution`。`RepairResult` 描述修复结果，包括原始 SQL、修复后 SQL、尝试次数、是否有效、修复历史和是否达到最大尝试次数。`TableInfo` 描述检索到的表，包括数据库、表名、表注释、相似度分数和字段列表。

修复历史项中增加 `validation` 字段，用于保存每次修复后的验证结果，避免修复历史信息丢失。

### 2.4 模型字段与 API 契约说明

API 契约应明确：

- `execute=false` 时只生成与验证，不返回真实执行结果；传统 Pipeline 可能返回 `None`，LangGraph 可能返回 `{"skipped": true}`，以实际 Pipeline 返回为准；
- `execute=true` 时在验证通过后执行 SQL 并返回结果；
- `do_validate=false` 时跳过验证，但不建议生产使用；API 层会将该字段映射为 Pipeline 的 `validate` 参数；
- `auto_repair=false` 时验证失败直接返回；
- `top_k` 影响检索上下文，过大增加上下文长度，过小可能漏表；
- `db_config_name` 与 `db_name` 用于多库场景，未指定时由系统自动识别；
- `fixed_count` 优先取 Pipeline 返回的 `fixed_count`，若不存在则回退到 `repair_attempts`；
- `result` 字段对应 Pipeline 返回的 `execution`。

### 2.5 代码实现

```python
cat > /data/chatbi/apps/api/models.py << 'EOF'
"""
ChatBI API 数据模型
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """ChatBI 请求模型"""

    question: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="用户自然语言问题"
    )

    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Schema 检索数量"
    )

    execute: bool = Field(
        default=False,
        description="是否执行生成的 SQL（默认不执行，仅验证）"
    )

    do_validate: bool = Field(
        default=True,
        description="是否验证生成的 SQL"
    )

    auto_repair: bool = Field(
        default=True,
        description="是否自动修复无效的 SQL"
    )

    db_config_name: Optional[str] = Field(
        default=None,
        description="数据库配置名称（默认使用环境变量中的配置）"
    )

    db_name: Optional[str] = Field(
        default=None,
        description="具体数据库名称（如果不指定，自动从检索结果中识别）"
    )

    temperature: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="LLM 温度参数"
    )

    max_tokens: int = Field(
        default=2000,
        ge=100,
        le=8000,
        description="LLM 最大输出 token 数"
    )


class ValidationResult(BaseModel):
    """验证结果模型"""

    valid: bool = Field(..., description="是否有效")
    is_select: bool = Field(False, description="是否为 SELECT 查询")
    is_safe: bool = Field(False, description="是否安全")
    validation_level: Optional[str] = Field(None, description="验证级别")
    errors: List[str] = Field(default_factory=list, description="错误列表")
    sql_parsed: Optional[str] = Field(None, description="解析后的 SQL")
    explain: Optional[Dict[str, Any]] = Field(None, description="EXPLAIN 结果")
    execution: Optional[Dict[str, Any]] = Field(None, description="执行结果")


class RepairHistoryItem(BaseModel):
    """修复历史项"""

    attempt: int = Field(..., description="尝试次数")
    sql: str = Field(..., description="修复前的 SQL")
    error: str = Field(..., description="错误信息")
    fixed_sql: str = Field(..., description="修复后的 SQL")
    is_valid: bool = Field(..., description="是否有效")
    validation: Optional[Dict[str, Any]] = Field(None, description="本次修复后的验证结果")


class RepairResult(BaseModel):
    """修复结果模型"""

    original_sql: Optional[str] = Field(None, description="原始 SQL")
    fixed_sql: Optional[str] = Field(None, description="修复后的 SQL")
    attempts: int = Field(0, description="修复尝试次数")
    is_valid: bool = Field(False, description="最终是否有效")
    repair_history: Optional[List[RepairHistoryItem]] = Field(None, description="修复历史")
    max_attempts_reached: bool = Field(False, description="是否达到最大尝试次数")


class TableInfo(BaseModel):
    """表信息模型"""

    database: str = Field(..., description="数据库名称")
    table: str = Field(..., description="表名")
    table_comment: str = Field("", description="表注释")
    score: Optional[float] = Field(None, description="检索相似度分数")
    columns: Optional[List[Dict[str, Any]]] = Field(None, description="字段列表")


class ChatResponse(BaseModel):
    """ChatBI 响应模型"""

    success: bool = Field(..., description="是否成功")
    question: str = Field(..., description="用户问题")

    sql: Optional[str] = Field(None, description="生成的 SQL")
    sql_display: Optional[str] = Field(None, description="格式化显示的 SQL")
    sql_raw: Optional[str] = Field(None, description="LLM 原始响应")

    is_valid: bool = Field(False, description="SQL 是否有效")
    validation: Optional[ValidationResult] = Field(None, description="验证结果")

    databases: List[str] = Field(default_factory=list, description="涉及的数据库")
    primary_database: Optional[str] = Field(None, description="主数据库")
    tables: List[TableInfo] = Field(default_factory=list, description="检索到的表")

    repair: Optional[RepairResult] = Field(None, description="修复结果")
    fixed_count: int = Field(0, description="修复次数")

    result: Optional[Dict[str, Any]] = Field(None, description="SQL 执行结果")

    model: Optional[str] = Field(None, description="使用的 LLM 模型")
    usage: Optional[Dict[str, Any]] = Field(None, description="Token 使用情况，结构随 LLM 返回变化")

    error: Optional[str] = Field(None, description="错误信息")
    elapsed: Optional[float] = Field(None, description="耗时（秒）")


class HealthResponse(BaseModel):
    """健康检查响应"""

    status: str = Field(..., description="服务状态")
    service: str = Field(..., description="服务名称")
    version: str = Field(..., description="服务版本")
EOF
```



## 3. 依赖注入与单例管理（dependencies.py）

### 3.1 需要 Pipeline 单例

Pipeline 初始化会加载 BGE-M3 模型、FAISS 索引、DeepSeek Client 和修复 Agent。若每次 HTTP 请求都重新初始化，会造成模型重复加载、索引重复读取、首请求延迟高和资源浪费。因此必须使用单例方式管理 Pipeline。

Pipeline 采用单进程内缓存方式管理。首次调用依赖注入函数时创建 Pipeline，后续请求复用同一实例。实际部署时可以通过 `/ready` 主动触发初始化，以便在正式接收业务请求前确认 Pipeline 能够正常创建。

这里使用：

```Plain Text
@lru_cache()
```

**目的是不要每次 HTTP 请求都重新加载：**

```Plain Text
BGE-M3
FAISS
DeepSeek Client
```

否则一个请求就可能重新初始化一次模型和索引。正确方式是：

```Plain Text
FastAPI启动
    ↓
Pipeline初始化一次
    ↓
后续请求复用
```

需要说明：`@lru_cache()` 只保证单进程内单例。教学环境建议单 worker 启动；若使用多 worker，每个 worker 都会重复加载模型和索引，生产环境应通过启动预加载、独立推理服务或控制 worker 数解决。

### 3.2 依赖注入与 FastAPI Depends

`dependencies.py` 负责创建 Pipeline 单例，并通过 FastAPI `Depends` 注入到路由函数中。路由函数不直接创建 Pipeline，也不直接操作检索、LLM 和数据库，只调用 Pipeline 暴露的方法。这样 API 层与业务层解耦，后续替换为 LangGraph Runner 时只需调整依赖注入。

### 3.3 环境变量与运行参数读取

依赖注入阶段从环境变量读取 `LLM_PROVIDER`、`TOP_K`、`AUTO_REPAIR`、`MAX_REPAIR_ATTEMPTS`、`DEEPSEEK_API_KEY` 等配置。API Key 不写入代码和文档，统一通过环境变量或密钥管理提供。若缺少必要环境变量，应在启动或首次请求时快速失败，并给出明确错误。

### 3.4 代码实现

```python
cat > /data/chatbi/apps/api/dependencies.py << 'EOF'
"""
ChatBI API 依赖注入
"""

import os
import sys
from functools import lru_cache

# 确保项目路径在 sys.path 中
sys.path.insert(0, '/data/chatbi/apps')
sys.path.insert(0, '/data/chatbi/apps/workflow')

from workflow.pipeline import Text2SQLPipeline


@lru_cache()
def get_pipeline() -> Text2SQLPipeline:
    """
    获取 Pipeline 实例（单进程内单例）

    Returns:
        Text2SQLPipeline: 配置好的 Pipeline 实例
    """
    llm_provider = os.getenv("LLM_PROVIDER", "deepseek")
    top_k = int(os.getenv("TOP_K", "5"))
    auto_repair = os.getenv("AUTO_REPAIR", "true").lower() == "true"
    max_repair_attempts = int(os.getenv("MAX_REPAIR_ATTEMPTS", "3"))
    api_key = os.getenv("DEEPSEEK_API_KEY")

    return Text2SQLPipeline(
        llm_provider=llm_provider,
        api_key=api_key,
        top_k=top_k,
        auto_repair=auto_repair,
        max_repair_attempts=max_repair_attempts
    )


def get_pipeline_instance() -> Text2SQLPipeline:
    """获取 Pipeline 实例（用于 FastAPI Depends）"""
    return get_pipeline()
EOF
```



## 4. FastAPI 应用入口（main.py）

### 4.1 应用初始化与 CORS 配置

`main.py` 创建 FastAPI 应用，设置标题、描述和版本，并配置 CORS。教学环境可允许常见跨域请求；生产环境应收敛 `allow_origins`，不要长期使用通配符，也不要在允许任意来源的同时开启 credentials。应用启动时配置日志格式，记录请求问题、耗时和异常信息；生产环境应对问题文本和错误信息做脱敏。

### 4.2 健康检查 `/health`

健康检查用于判断服务进程是否存活，返回服务状态、服务名称和版本。该接口不触发 Pipeline 初始化，适合负载均衡和监控探活。预期返回状态为 UP。

### 4.3 就绪检查 `/ready`

就绪检查通过依赖注入获取 Pipeline，确认 Pipeline 可初始化。该接口用于判断服务是否已经具备处理请求的条件。若 Pipeline 初始化失败，应返回非就绪状态或明确错误。

### 4.4 同步 Chat 接口 `/api/v1/chat`

同步接口接收 `ChatRequest`，调用 Pipeline 执行完整流程，并返回 `ChatResponse`。

处理逻辑包括：

- 记录开始时间；
- 调用 Pipeline，传入问题、top_k、execute、auto_repair、db_config_name、db_name 等参数，并将 API 的 `do_validate` 映射为 Pipeline 的 `validate`；
- 组装 SQL、验证结果、检索表、修复次数、执行结果、模型、usage 和耗时；
- 捕获异常并返回 `success=false` 与错误信息。

该接口默认 `execute=false`，即只生成和验证 SQL，不执行查询。若用户显式设置 `execute=true`，则在验证通过后执行 SQL 并返回结果。接口应保证即使发生异常，也返回结构化响应，而不是直接抛出未处理异常。

### 4.5 流式 Chat 接口 `/api/v1/chat/stream`

流式接口使用 SSE，媒体类型为 `text/event-stream`，逐块返回 SQL 生成内容。实现上调用 Pipeline 的流式生成能力，将每个 chunk 以 `data:` 形式发送，结束时发送 `[DONE]`，异常时发送脱敏后的 `[ERROR]` 信息，并在服务端记录异常日志。响应头应包含 `Cache-Control: no-cache` 和 `Connection: keep-alive`。

流式接口当前只覆盖 SQL 生成阶段，不包含验证、修复和执行。生产环境还需考虑心跳、超时、断线重连、错误码和背压。

### 4.6 代码实现

```python
cat > /data/chatbi/apps/api/main.py << 'EOF'
"""
ChatBI FastAPI 应用入口
"""

import logging
import time
import sys
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

# 确保项目路径在 sys.path 中
sys.path.insert(0, '/data/chatbi/apps')

from .dependencies import get_pipeline_instance
from .models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    TableInfo,
    ValidationResult,
    RepairResult
)

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)

logger = logging.getLogger("chatbi.api")

# 创建 FastAPI 应用
app = FastAPI(
    title="ChatBI API",
    description="企业级 ChatBI Text2SQL 服务",
    version="1.0.0"
)

# 示例：生产环境应收敛 allow_origins，避免通配符与 credentials 同时使用
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """健康检查"""
    return HealthResponse(
        status="UP",
        service="chatbi",
        version="1.0.0"
    )


@app.get("/ready")
def ready(pipeline=Depends(get_pipeline_instance)):
    """就绪检查"""
    return {"status": "READY"}


@app.post(
    "/api/v1/chat",
    response_model=ChatResponse
)
def chat(
    request: ChatRequest,
    pipeline=Depends(get_pipeline_instance)
) -> ChatResponse:
    """
    ChatBI 对话接口

    接收自然语言问题，生成并可选执行 SQL
    """
    start_time = time.time()

    logger.info("收到 ChatBI 请求: %s", request.question)

    try:
        # 调用 Pipeline；API 字段 do_validate 映射到 Pipeline 的 validate
        result = pipeline.run(
            question=request.question,
            top_k=request.top_k,
            temperature=request.temperature,
            max_tokens=request.max_tokens,
            validate=request.do_validate,
            execute=request.execute,
            auto_repair=request.auto_repair,
            db_config_name=request.db_config_name,
            db_name=request.db_name
        )

        elapsed = time.time() - start_time

        logger.info("ChatBI 请求完成, elapsed=%.3fs", elapsed)

        # 构建响应
        response = ChatResponse(
            success=result.get("success", False),
            question=request.question,
            sql=result.get("sql"),
            sql_display=result.get("sql_display", result.get("sql")),
            sql_raw=result.get("sql_raw"),
            is_valid=result.get("is_valid", False),
            databases=result.get("databases", []),
            primary_database=result.get("primary_database"),
            fixed_count=result.get("fixed_count", result.get("repair_attempts", 0)),
            result=result.get("execution"),
            model=result.get("model"),
            usage=result.get("usage"),
            elapsed=elapsed
        )

        # 处理验证结果
        if result.get("validation"):
            v = result["validation"]
            response.validation = ValidationResult(
                valid=v.get("valid", False),
                is_select=v.get("is_select", False),
                is_safe=v.get("is_safe", False),
                validation_level=v.get("validation_level"),
                errors=v.get("errors", []),
                sql_parsed=v.get("sql_parsed"),
                explain=v.get("explain"),
                execution=v.get("execution")
            )

        # 处理表信息
        if result.get("tables"):
            response.tables = [
                TableInfo(
                    database=t.get("database", ""),
                    table=t.get("table", ""),
                    table_comment=t.get("table_comment", ""),
                    score=t.get("score"),
                    columns=t.get("columns")
                )
                for t in result["tables"]
            ]

        # 处理修复结果
        if result.get("repair"):
            response.repair = RepairResult(**result["repair"])

        return response

    except Exception as e:
        logger.exception("ChatBI 请求失败")

        elapsed = time.time() - start_time

        return ChatResponse(
            success=False,
            question=request.question,
            error=str(e),
            elapsed=elapsed
        )


@app.post("/api/v1/chat/stream")
async def chat_stream(
    request: ChatRequest,
    pipeline=Depends(get_pipeline_instance)
):
    """
    ChatBI 流式对话接口（SSE）

    当前只流式返回 SQL 生成阶段内容，不包含验证、修复和执行
    """
    from fastapi.responses import StreamingResponse

    def generate():
        try:
            for chunk in pipeline.stream_run(
                question=request.question,
                top_k=request.top_k,
                temperature=request.temperature,
                max_tokens=request.max_tokens
            ):
                yield f"data: {chunk}\n\n"
            yield "data: [DONE]\n\n"
        except Exception:
            logger.exception("ChatBI 流式请求失败")
            yield "data: [ERROR] 流式生成失败，请查看服务端日志\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        }
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=True
    )
EOF
```



## 5. API 模块初始化（`__init__.py`）

`apps/api/__init__.py` 负责导出核心数据模型，便于外部以模块方式导入。模块初始化不应触发重量级资源加载，也不应在包初始化时导入 `main.py`，避免导入副作用和启动告警。应用启动统一通过 uvicorn 字符串或 `python -m api.main` 完成。

```python
cat > /data/chatbi/apps/api/__init__.py << 'EOF'
"""
ChatBI API 模块
"""

from .models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    ValidationResult,
    RepairResult,
    TableInfo
)

__all__ = [
    "ChatRequest",
    "ChatResponse",
    "HealthResponse",
    "ValidationResult",
    "RepairResult",
    "TableInfo"
]
EOF
```



## 6. 启动服务

### 6.1 环境变量准备

启动前激活虚拟环境，并设置 `DEEPSEEK_API_KEY` 等必要环境变量。

### 6.2 启动命令与 uvicorn 启动方式

在 `/data/chatbi/apps` 目录下启动服务，保证 `api` 包可被导入。教学环境可使用 `--reload`，生产环境不建议开启自动重载。启动后应观察日志，确认 Pipeline 初始化成功、端口监听正常。

```bash
cd /data/chatbi
source venv/bin/activate

export DEEPSEEK_API_KEY="<YOUR_API_KEY>"

cd /data/chatbi/apps

# 方式一：模块启动
python -m api.main

# 方式二：uvicorn 启动
uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
```

## 7. API 测试与验证

### 7.1 健康检查

向 `/health` 发起 GET 请求，预期返回服务状态 UP、服务名称和版本。该测试不依赖 Pipeline，用于确认服务进程已启动。

```bash
# 健康检查
curl http://localhost:8000/health
# 运行结果
{
  "status": "UP",
  "service": "chatbi"
}
```

### 7.2 就绪检查

向 `/ready` 发起 GET 请求，预期返回 READY。若失败，检查 Pipeline 初始化、模型路径、FAISS 索引、数据库配置和 API Key。

```bash
# 就绪检查
curl http://localhost:8000/ready
# 运行结果
{"status":"READY"}
```

### 7.3 Chat 接口测试（不执行 SQL）

向 `/api/v1/chat` 发送问题“统计每人项目管理的个数”，设置 `top_k=5`、`execute=false`、`do_validate=true`。预期返回 `success`、`sql`、`validation`、`tables`、`primary_database` 等字段；`result` 可能为 `null` 或 `{"skipped": true}`，以实际 Pipeline 返回为准。重点检查 SQL 是否可生成、验证是否通过、检索表是否合理。

```bash
# Chat 接口
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "do_validate": true,
    "auto_repair": true
  }'
```

示例响应结构（字段值仅作示意）：

```json
{
  "success": true,
  "question": "统计每人项目管理的个数",
  "sql": "SELECT ...",
  "sql_display": "SELECT ...",
  "sql_raw": null,
  "is_valid": true,
  "validation": {
    "valid": true,
    "is_select": true,
    "is_safe": true,
    "validation_level": "full_validated",
    "errors": [],
    "sql_parsed": "SELECT ...",
    "explain": {"valid": true, "error": null, "explain_result": []},
    "execution": {"valid": true, "error": null, "row_count": 1, "result_preview": []}
  },
  "databases": ["smp"],
  "primary_database": "smp",
  "tables": [
    {
      "database": "smp",
      "table": "dms_hour_project_t",
      "table_comment": "工时项目表",
      "score": 0.57,
      "columns": []
    }
  ],
  "repair": null,
  "fixed_count": 0,
  "result": null,
  "model": "deepseek-chat",
  "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
  "error": null,
  "elapsed": 12.3
}
```



### 7.4 Chat 接口测试（执行 SQL）

将 `execute` 设为 true 后再次请求。预期在验证通过后返回执行结果，包括 `row_count` 和结果预览。若 SQL 验证失败且 `auto_repair=true`，应看到修复次数和最终 SQL。需要确认执行开关、修复开关和验证开关均按请求参数生效。

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "execute": true,
    "do_validate": true
  }'
```

示例响应中的执行结果字段：

```json
{
  "result": {
    "success": true,
    "row_count": 2,
    "result": [
      [null, 46],
      [0, 61]
    ]
  },
  "fixed_count": 1
}
```



### 7.5 流式接口测试

向 `/api/v1/chat/stream` 发送问题，观察是否持续返回 `data:` 分块，最后返回 `[DONE]`。若出现 `[ERROR]`，检查 Pipeline 流式方法、LLM 连接和异常处理。流式接口当前只覆盖 SQL 生成阶段，不包含验证、修复和执行，验收时应按此口径判断。

示例：

```
data: SELECT
data:  pm_id,
data:  COUNT(*) AS project_count
data: [DONE]
```

### 7.6 Swagger 文档访问

访问 `/docs` 查看 FastAPI 自动生成的接口文档，确认请求模型、响应模型和字段说明可见。可通过 Swagger 直接发起同步和流式请求，便于联调。生产环境应限制文档访问或关闭。

```bash
# 健康检查
curl http://192.168.xxx.xxx:8000/health
# 运行结果
{
  "status": "UP",
  "service": "chatbi"
}

# 就绪检查
curl http://192.168.xxx.xxx:8000/ready

# Chat 接口
curl -X POST http://192.168.xxx.xxx:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "do_validate": true,
    "auto_repair": true
  }'

# 流式接口
curl -X POST http://192.168.xxx.xxx:8000/api/v1/chat/stream \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数"
  }'

# 通过 FastAPI Swagger 访问
http://192.168.xxx.xxx:8000/docs
```

## 8. 常见问题与处理

常见问题包括：

- 服务启动失败，检查依赖安装、端口占用、工作目录和环境变量；应在 `/data/chatbi/apps` 下启动，保证 `api` 包可导入；
- Pipeline 重复初始化，检查是否使用单例依赖注入；
- 多 worker 场景下每个 worker 仍会独立初始化，需要控制 worker 数或使用独立推理服务；
- `validate` 字段与 Pydantic 冲突，本章已统一使用 `do_validate`，调用 Pipeline 时再映射为 `validate`；
- `usage` 嵌套结构导致响应校验失败，本章已将 `usage` 定义为宽松字典；
- 流式接口无输出，检查 Pipeline 流式方法、SSE 格式和结束标记；
- 流式接口只覆盖生成阶段；
- 请求超时，检查模型加载、LLM 网络和 SQL 执行耗时；
- 执行开关不生效，检查 `execute` 是否传递到 Pipeline，以及 `result` 是否映射自 `execution`；
- 修复次数显示异常，检查 `fixed_count` 是否按 `fixed_count` 优先、`repair_attempts` 回退的规则读取；
- API Key 缺失，检查环境变量是否在启动进程可见。

## 9. 本章验收标准

完成本章后应满足：

- 服务可在 `/data/chatbi/apps` 下启动；`/health` 与 `/ready` 可访问；
- 同步接口可返回 SQL、验证结果和检索表；
- `execute` 开关可控制是否执行 SQL；`execute=false` 时 `result` 为 `null` 或跳过标记；
- `do_validate` 字段可正确映射到 Pipeline 的 `validate` 参数；
- 流式接口可返回 SSE 数据并以 `[DONE]` 结束，且明确只覆盖生成阶段；
- Pipeline 单进程内单例复用，不因每次请求重复加载模型；
- 异常时返回结构化错误，流式错误不暴露异常细节；
- 接口返回字段与直接调用 Pipeline 的返回字段可对照：`sql`、`validation`、`tables`、`repair_attempts`/`fixed_count`、`execution`/`result` 映射一致；
- Swagger 文档可访问。

## 10. 与下一章的衔接

本章完成了“Pipeline → FastAPI → HTTP API”的闭环，使 ChatBI 具备同步与流式访问能力。但当前 Pipeline 仍是传统顺序流程，节点、路由和修复循环尚未显式编排。下一章将在此基础上接入 LangGraph，把生成、验证、修复、执行抽象为工作流节点，实现可编排、可路由、可扩展的 ChatBI V2。

```bash
192.168.xxx.xxx:8000
        ↓
POST /api/v1/chat
        ↓
"统计每人项目管理的个数"
        ↓
Retrieval
        ↓
DeepSeek
        ↓
SQL Validator
        ↓
SQL Repair（必要时）
        ↓
MySQL
        ↓
JSON结果
```

### 附录：本章 API 能力边界与后续演进

本章覆盖同步接口、流式生成接口、请求响应模型、依赖注入、健康检查、就绪检查和基础测试。

本章未覆盖鉴权、限流、审计、多租户、权限过滤、生产级监控、灰度发布和 API 网关；流式接口未覆盖验证、修复、执行阶段的事件流。

后续可在 API 层增加鉴权与权限过滤，在 Pipeline 层接入 LangGraph，在运维层补充指标、日志和追踪。
