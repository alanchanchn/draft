# 第7篇：**FastAPI 架构完善与 LangGraph 流式接口集成**

**本章目标**：在第六章已经完成 LangGraph 核心工作流、SQL 校验、自动修复和执行安全控制的基础上，将工作流稳定接入 FastAPI；统一依赖注入、请求与响应模型；保留已有的流式接口，并新增基于 LangGraph 节点更新的 SSE 接口，使客户端能够获得 SQL 生成、校验、修复和执行过程中的阶段性信息。

**适用范围**：已完成第六章，项目能够通过 `Text2SQLPipeline` 执行 LangGraph 工作流，并已具备 `ChatBIGraphRunner` 基础封装。

**前置条件**：

1. 第六章的 `apps/workflow/state.py`、`graph.py`、`pipeline.py` 和 `graph_runner.py` 已存在。
2. `Text2SQLPipeline` 在初始化时创建并编译工作流，工作流执行入口为 `self.app`。
3. `Text2SQLPipeline.run()` 已负责构建初始状态、调用 `self.app.invoke()`、整理结果，并统一处理 `top_k`、`do_validate`、`execute`、`auto_repair` 等运行参数。
4. `DEEPSEEK_API_KEY` 等必要配置已通过环境变量或项目配置文件提供。
5. 已安装 FastAPI、Uvicorn、Pydantic，以及项目运行所需的 LangGraph、数据库和检索依赖。

**本章产出**：

- 重构 `apps/api/dependencies.py`，统一通过 GraphRunner 提供依赖；
- 更新 `apps/api/models.py`，使请求默认值能够继承服务端配置，并准确表达“未校验”状态；
- 扩展 `apps/workflow/graph_runner.py`，提供节点级异步流式调用；
- 更新 `apps/api/main.py`，保留原同步接口和第五章文本流式接口；
- 新增 `apps/api/routes/stream.py`，提供独立的 LangGraph 节点级 SSE 接口；
- 更新 `apps/api/__init__.py`；
- 增加 API 与 SSE 验证脚本。

**重要边界**：

- 第六章已经完成的 `graph.py` 业务节点、条件路由和 SQL 执行安全限制不在本章重写。
- 工作流仍由 `Text2SQLPipeline` 创建和编译；`ChatBIGraphRunner` 不再创建第二份 `StateGraph`，也不重复调用 `compile()`。
- `max_repair_attempts` 在第六章中由 `Text2SQLPipeline` 初始化配置，当前 `Text2SQLPipeline.run()` 不提供单次请求覆盖该参数的接口。因此，本章不把 `max_repair_attempts` 加入 HTTP 请求模型，也不在 API 层伪造该能力。若未来需要单请求覆盖，应先同步扩展 Pipeline 的初始状态构建和运行接口，再扩展 API。
- 已有的 `/api/v1/chat/stream` 是文本生成流。本章保留该路径及其语义，新增节点级接口使用 `/api/v1/chat/workflow/stream`，避免两个路由重复注册、互相覆盖或造成客户端协议不兼容。
- 本章只把原始 SQL 执行结果传递给 API，不做结果分析、总结或业务解释；这些属于后续章节。

## 1. 当前版本与升级目标

### 1.1 当前 V1 结构

第六章完成后，项目已经具备 LangGraph 工作流。`Text2SQLPipeline` 初始化时执行 `create_workflow()` 并编译得到 `self.app`，`run()` 通过 `self.app.invoke(initial_state)` 执行完整流程。

当前 `ChatBIGraphRunner` 已经包装 `Text2SQLPipeline`，但它主要提供同步 `run()`。与此同时，API 层仍需要统一依赖入口、规范请求和响应字段，并提供节点级进度推送。

当前主要调用关系如下：

```mermaid
flowchart TB
    A["浏览器 / 前端 / Postman"]
    B["FastAPI 应用<br/>apps/api/main.py"]

    A --> B

    B --> C["POST /api/v1/chat<br/>同步接口"]
    B --> D["POST /api/v1/chat/stream<br/>第五章文本流式接口（保留）"]

    C --> E["get_graph_runner_instance()"]
    D --> F["get_pipeline()"]

    E --> G["ChatBIGraphRunner"]
    F --> H["ChatBIGraphRunner.pipeline"]

    G --> I["Text2SQLPipeline"]
    H --> I

    I --> J["pipeline.app<br/>LangGraph 编译后的工作流"]

    J --> K["generate_sql"]
    K --> L{"是否需要校验"}
    L -->|"是"| M["validate"]
    L -->|"否"| Z["结束"]

    M --> N{"校验结果"}
    N -->|"通过且需要执行"| O["execute"]
    N -->|"通过且不执行"| Z
    N -->|"失败且允许修复"| P["repair"]
    N -->|"失败且不允许修复"| Z

    P --> Q{"修复是否终止"}
    Q -->|"否"| M
    Q -->|"是"| Z

    O --> Z
```

**注意：** 这张图是第六章完成后的当前 V1 架构图，保留原有结构，只明确第五章文本流接口。第七章新增的节点级 SSE 接口只出现在第 1.2 节目标架构图中，不应提前画入当前 V1 架构图。

需要解决的问题：

| 问题                       | 具体表现                                                     | 本章处理方式                                                 |
| :------------------------- | :----------------------------------------------------------- | :----------------------------------------------------------- |
| API 依赖入口不统一         | 当前同步接口通过 `get_graph_runner_instance()` 获取 Runner，文本流接口通过 `get_pipeline()` 获取 Pipeline。两者虽然复用同一个 Runner 实例，但依赖入口和调用方式不同 | 保留统一 Runner 单例，将节点级 SSE 接口也纳入统一依赖管理，明确 Runner 与 Pipeline 的调用边界 |
| 请求默认值覆盖服务端配置   | 请求模型若将 `top_k` 固定为 5、`auto_repair` 固定为 True，即使客户端未传值，也会覆盖环境配置 | 将 `top_k`、`auto_repair` 设为 Optional，缺省时传递 None     |
| 响应状态表达不准确         | 当前响应模型已经能够表达未校验状态，但请求模型的默认值仍可能覆盖服务端配置，且新增 SSE 接口需要统一事件数据结构 | 保留 `is_valid` 的 Optional 语义，重点调整请求参数默认值，并明确节点级 SSE 事件协议 |
| 缺少节点级进度             | 传统文本流只能展示模型文本，不能完整反映验证、修复和执行阶段 | 新增 LangGraph `astream()` 驱动的 SSE 接口                   |
| 流式结束状态不完整         | 只依据某个节点名判断工作流完成，无法覆盖跳过校验、校验失败、修复终止等分支 | 以异步迭代正常结束作为工作流完成依据，统一发送 `complete` 和 `done` |
| 工作流编译职责需要保持统一 | 当前由 `Text2SQLPipeline` 创建并编译工作流，`ChatBIGraphRunner` 负责封装调用。后续扩展节点级流式能力时，如果 Runner 再次创建或编译工作流，就会形成重复的工作流实例和执行入口 | Runner 统一复用 `pipeline.app`，只扩展调用能力，不重新创建或编译工作流 |

### 1.2 升级目标

本章完成后的总体调用关系：

```mermaid
flowchart TB
    A["浏览器 / 前端 / Postman"]
    B["FastAPI 应用<br/>apps/api/main.py"]

    A --> B

    subgraph API["FastAPI API 层"]
        direction TB

        C["POST /api/v1/chat<br/>同步接口"]
        D["POST /api/v1/chat/stream<br/>第五章文本流式接口（保留）"]

        E["app.include_router(stream_router)"]
        F["apps/api/routes/stream.py<br/>节点级 SSE 路由"]
        G["POST /api/v1/chat/workflow/stream"]

        E --> F
        F --> G
    end

    B --> C
    B --> D
    B -. "路由注册" .-> E

    C --> H["apps/api/dependencies.py<br/>get_graph_runner_instance()"]
    G --> H

    D --> I["apps/api/dependencies.py<br/>get_pipeline()"]

    H --> J["ChatBIGraphRunner"]
    I --> K["Text2SQLPipeline"]

    J -->|"持有并复用"| K

    K --> L["pipeline.app<br/>LangGraph 编译后的工作流"]

    J -->|"同步执行 / 节点级流式执行"| L
    K -->|"第五章文本流式执行"| L

    L --> M["generate_sql"]

    M --> N{"do_validate"}
    N -->|"False"| Z["工作流结束"]
    N -->|"True"| O["validate"]

    O --> P{"校验结果"}

    P -->|"通过且 execute=True"| Q["execute"]
    P -->|"通过且 execute=False"| Z
    P -->|"失败且允许修复、未达上限"| R["repair"]
    P -->|"失败且不允许修复或达到上限"| Z

    R --> S{"是否终止或 SQL 为空"}
    S -->|"否：存在非空 SQL，继续校验"| O
    S -->|"是：终止或 SQL 为空"| Z

    Q --> Z
```

三个接口均通过 `apps/api/dependencies.py` 获取执行对象，但具体依赖入口有所区别。同步接口和节点级 SSE 接口通过 `get_graph_runner_instance()` 获取 `ChatBIGraphRunner`；第五章文本流式接口通过 `get_pipeline()` 获取 `Text2SQLPipeline`。其中，`get_pipeline()` 实际返回 `get_graph_runner().pipeline`，即 Runner 内部持有的 Pipeline，而不是 Runner 本身。两个依赖入口最终都通过 `get_graph_runner()` 获取同一个缓存的 Runner 实例，因此共享同一个 `Text2SQLPipeline` 和 `pipeline.app`，避免重复初始化业务组件和编译工作流。

## 2. FastAPI 接入设计

### 2.1 分层与职责边界

| 层          | 文件                                 | 职责                                                         | 不应承担的职责                            |
| ----------- | ------------------------------------ | ------------------------------------------------------------ | ----------------------------------------- |
| 应用入口层  | `apps/api/main.py`                   | 创建 FastAPI 应用、配置中间件、注册路由、提供同步接口及第五章文本流式接口 | 创建 Pipeline、编译工作流、直接访问数据库 |
| 路由层      | `apps/api/routes/stream.py`          | 定义节点级 SSE 接口、调用 GraphRunner 流式方法、累计节点状态、组织 SSE 事件 | 创建 Pipeline、编译工作流、直接访问数据库 |
| 装配层      | `apps/api/dependencies.py`           | 读取服务端配置、创建并缓存 GraphRunner、提供 Depends 入口    | SQL 生成、SQL 校验、修复和执行            |
| 执行入口层  | `apps/workflow/graph_runner.py`      | 封装同步执行和节点级异步流式执行                             | 解析 HTTP 请求、依赖 FastAPI/Pydantic     |
| 工作流层    | `apps/workflow/graph.py`、`state.py` | 定义状态、节点、条件路由和工作流                             | 感知 HTTP 请求和 SSE 协议                 |
| Pipeline 层 | `apps/workflow/pipeline.py`          | 初始化业务组件、创建并编译工作流、执行工作流、整理最终结果   | 处理 HTTP 请求和 SSE 事件                 |

依赖方向：

```mermaid
flowchart TB
    A["apps/api/main.py"]
    B["apps/api/routes/stream.py"]

    A --> C["apps/api/dependencies.py"]
    B --> C

    C --> D["get_graph_runner()"]
    C --> E["get_graph_runner_instance()"]
    C --> F["get_pipeline()"]

    E --> D
    F --> D

    D --> G["ChatBIGraphRunner"]
    G --> H["Text2SQLPipeline"]
    H --> I["pipeline.app"]
    I --> J["apps/workflow/graph.py"]
    J --> K["apps/workflow/state.py"]
```

`main.py` 和 `routes/stream.py` 可以依赖 `models.py` 与 `dependencies.py`；工作流层不能反向导入 API 层。

### 2.2 请求与响应数据契约

#### 2.2.1 ChatRequest

`top_k` 和 `auto_repair` 属于可由单次请求覆盖的运行参数。为避免 API 请求模型的默认值覆盖 Pipeline 初始化时的服务端配置，两个字段在 `ChatRequest` 中均定义为可选参数，默认值为 `None`。

参数处理统一遵循以下规则：

1. 客户端未传入参数，或参数值为 `None` 时，使用 `Text2SQLPipeline` 初始化时保存的服务端配置。
2. 客户端显式传入参数时，使用请求参数覆盖对应的服务端配置，仅影响当前请求，不修改 Pipeline 的初始化配置。
3. `auto_repair=False` 属于客户端显式传入的有效值，不能将其误判为未传入参数。
4. 参数解析由 Runner/Pipeline 调用链统一完成。`ChatBIGraphRunner` 不重复定义业务默认值，`Text2SQLPipeline` 负责根据请求参数和初始化配置确定本次运行的最终参数。API 层只负责接收和传递请求参数，不另外维护一套配置默认值。

因此，`apps/api/models.py` 中的 `top_k` 和 `auto_repair` 应定义为 `Optional` 类型且默认值为 `None`；`apps/workflow/pipeline.py` 应在执行工作流前完成参数解析，确保未传入的参数继续使用服务端初始化配置，显式传入的参数才覆盖对应配置。

| 字段             | 类型             | 默认值  | 说明                                                         |
| :--------------- | :--------------- | :------ | :----------------------------------------------------------- |
| `question`       | `str`            | 必填    | 用户自然语言问题，长度 1～2000                               |
| `top_k`          | `Optional[int]`  | `None`  | Schema 检索数量；`None` 表示使用 `Text2SQLPipeline` 初始化时保存的服务端配置 |
| `execute`        | `bool`           | `False` | 是否执行最终 SQL                                             |
| `do_validate`    | `bool`           | `True`  | 是否执行 SQL 校验；不能命名为 `validate`，以避免与 Pydantic 模型方法发生名称冲突 |
| `auto_repair`    | `Optional[bool]` | `None`  | 是否自动修复；`None` 表示使用 `Text2SQLPipeline` 初始化时保存的服务端配置 |
| `db_config_name` | `Optional[str]`  | `None`  | 数据库连接配置名称                                           |
| `db_name`        | `Optional[str]`  | `None`  | 指定目标数据库名称                                           |
| `temperature`    | `float`          | `0.3`   | LLM 温度参数                                                 |
| `max_tokens`     | `int`            | `2000`  | LLM 最大输出 Token 数                                        |

**本章不提供 `max_repair_attempts` 单次请求参数。**第六章 `Text2SQLPipeline.run()` 将 `self.max_repair_attempts` 写入工作流初始状态，Runner 的现有调用接口也没有单次覆盖该值的参数。HTTP 模型若先行增加该字段而底层不支持，会形成“接口接受了参数但实际不生效”的错误契约。

#### 2.2.2 ChatResponse

响应模型以第六章 `Text2SQLPipeline.run()` 实际返回的数据为基础：

| 字段               | 来源                         | 说明                                                         |
| :----------------- | :--------------------------- | :----------------------------------------------------------- |
| `success`          | `result["success"]`          | 工作流业务结果是否成功                                       |
| `question`         | 请求中的 `question`          | 原始问题                                                     |
| `sql`              | `result["sql"]`              | 最终 SQL                                                     |
| `sql_display`      | `result["sql_display"]`      | 展示用 SQL                                                   |
| `sql_raw`          | `result.get("sql_raw")`      | LLM 原始响应。源于 `Text2SQLPipeline.run()` 返回的 `sql_raw` 字段，表示 LLM 的原始响应。与最终 SQL 和展示用 SQL 分别对应，三者含义不同。 |
| `is_valid`         | `result["is_valid"]`         | True/False/None；None 表示跳过校验                           |
| `validation`       | `result["validation"]`       | SQL 校验详情；跳过校验时为 None                              |
| `databases`        | `result["databases"]`        | 检索涉及的数据库                                             |
| `primary_database` | `result["primary_database"]` | 主数据库                                                     |
| `tables`           | `result["tables"]`           | 检索到的表结构                                               |
| `repair`           | 根据 `repair_history` 组织   | 修复摘要；没有修复历史时为 None                              |
| `fixed_count`      | `result["repair_attempts"]`  | 修复尝试次数                                                 |
| `result`           | `result["execution"]`        | SQL 实际执行结果；未执行时为 None                            |
| `model`            | `result["model"]`            | LLM 模型名称                                                 |
| `usage`            | `result["usage"]`            | Token 使用信息，允许嵌套结构                                 |
| `error`            | `result["error"]`            | 工作流错误信息                                               |
| `elapsed`          | API 层计时                   | 请求耗时，单位秒                                             |

**成功状态语义沿用第六章 Pipeline：**

- `do_validate=False`：不执行校验和 SQL 执行；如果成功生成 SQL，`success=True`，`is_valid=None`，Pipeline 内部的校验状态标记为 `skipped`。
- `do_validate=True` 且校验失败：`success=False`，`is_valid=False`。
- 校验通过且 `execute=False`：`success=True`，`is_valid=True`。
- 校验通过且 `execute=True`：以实际执行结果的 `execution.success` 为准。
- 当 `do_validate=False` 且 `execute=True` 时，该参数组合不允许执行 SQL。应沿用第六章 Pipeline 的参数校验机制拒绝请求，不得因为跳过校验而直接进入执行节点。

### 2.3 目录结构

本章改动集中在 `apps/api/`，另在 `apps/workflow/` 与 `tests/` 各动少量文件。

```
/data/chatbi/
├── apps/
│   ├── __init__.py
│   ├── api/
│   │   ├── __init__.py
│   │   ├── dependencies.py
│   │   ├── main.py
│   │   ├── models.py
│   │   └── routes/
│   │       ├── __init__.py
│   │       └── stream.py
│   └── workflow/
│       ├── __init__.py
│       ├── graph.py
│       ├── graph_runner.py
│       ├── pipeline.py
│       └── state.py
└── tests/
    ├── test_graph_runner.py
    ├── test_graph_runner_execute.py
    ├── test_repair_disabled.py
    ├── test_repair_limit.py
    ├── test_repair_scenario.py
    └── verify_api.py
```

其中：

- `graph.py`、`state.py`、`pipeline.py` 沿用第六章已经完成的业务实现，本章不为了流式输出而重写节点。
- `api/routes/stream.py` 是本章新增的节点级 SSE 路由。
- `tests/verify_api.py` 是本章新增的 HTTP 验证脚本；如果尚未创建，应按本章代码创建。
- `test_repair_types.py` 不作为本章必需文件。本章不再通过临时修改正式 `graph.py`、`state.py` 来注入测试错误类型，避免测试代码污染生产工作流。



## 3. 接口层实现

### 3.1 重构 `dependencies.py`

#### 3.1.1 设计说明

依赖注入层只创建一个 `ChatBIGraphRunner` 实例。Runner 内部创建一个 `Text2SQLPipeline`，Pipeline 再初始化 Agent、RepairAgent、数据库配置管理器并编译 LangGraph。

第五章的文本流式接口仍需要调用 `Pipeline.stream_run()`。因此，`get_pipeline()` 不再单独创建 Pipeline，而是返回已经缓存的 Runner 内部 Pipeline，避免重复加载检索模型和重复初始化 LLM。

最终关系：

```text
get_graph_runner()
       │
       ▼
ChatBIGraphRunner
       │
       ▼
Text2SQLPipeline
       ▲
       │
get_pipeline()
（兼容旧文本流接口）
```

#### 3.1.2 完整代码

文件：`/data/chatbi/apps/api/dependencies.py`

```python
# -*- coding: utf-8 -*-
"""
ChatBI API 依赖注入

统一创建并缓存 ChatBIGraphRunner。
API 层通过 Depends 获取 Runner，不直接创建 Pipeline 或工作流。
"""

import os
from functools import lru_cache

from apps.workflow.graph_runner import ChatBIGraphRunner


def _env_bool(name: str, default: bool) -> bool:
    """读取布尔型环境变量。"""
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in {
        "1", "true", "yes", "on"
    }


@lru_cache(maxsize=1)
def get_graph_runner() -> ChatBIGraphRunner:
    """
    获取 ChatBIGraphRunner 单例。

    第一次调用时初始化 Runner；
    后续请求复用同一个实例。
    """

    llm_provider = os.getenv(
        "LLM_PROVIDER",
        "deepseek"
    )

    llm_model = os.getenv("LLM_MODEL")
    api_key = os.getenv("DEEPSEEK_API_KEY")

    top_k = int(
        os.getenv("TOP_K", "5")
    )

    auto_repair = _env_bool(
        "AUTO_REPAIR",
        True
    )

    max_repair_attempts = int(
        os.getenv("MAX_REPAIR_ATTEMPTS", "3")
    )

    if max_repair_attempts < 0:
        raise ValueError(
            "MAX_REPAIR_ATTEMPTS 不能小于 0"
        )

    return ChatBIGraphRunner(
        llm_provider=llm_provider,
        llm_model=llm_model,
        api_key=api_key,
        top_k=top_k,
        auto_repair=auto_repair,
        max_repair_attempts=max_repair_attempts
    )


def get_graph_runner_instance() -> ChatBIGraphRunner:
    """FastAPI Depends 使用的依赖入口。"""
    return get_graph_runner()


def get_pipeline():
    """
    兼容第五章已有的文本流式接口。

    不再单独创建 Pipeline，而是复用 GraphRunner 内部实例。
    """
    return get_graph_runner().pipeline
```

**说明**：

1. 使用 `@lru_cache(maxsize=1)` 缓存 Runner，避免每个 HTTP 请求都初始化一次 RAG、LLM 和工作流。
2. `get_pipeline()` 只是兼容入口，不应再使用第二个 `@lru_cache` 创建 Pipeline。
3. 项目统一采用 `apps.workflow...` 导入路径，不再通过 `sys.path.insert()` 拼接多个子目录后使用 `from workflow...` 的导入方式。
4. 修改环境变量后，已经初始化的单例不会自动重新读取配置。需要重启 API 进程，或在受控测试中调用 `get_graph_runner.cache_clear()` 后重新初始化。

#### 3.1.3 验证功能

在项目根目录执行：

```bash
cd /data/chatbi
source venv/bin/activate

python - <<'PY'
from apps.api.dependencies import (
    get_graph_runner,
    get_graph_runner_instance,
    get_pipeline,
)

runner1 = get_graph_runner()
runner2 = get_graph_runner_instance()
pipeline = get_pipeline()

assert runner1 is runner2
assert pipeline is runner1.pipeline

print("GraphRunner 单例验证通过")
print("Pipeline 复用验证通过")
PY
```

运行结果节选

```bash
# 运行结果
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|███████████████████████████████████████████████████████| 391/391 [00:00<00:00, 5797.91it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
GraphRunner 单例验证通过
Pipeline 复用验证通过
```

该验证会触发真实组件初始化，可能加载 Embedding 模型并连接所需配置。只有命令实际执行成功后，才能记录为通过。

### 3.2 重构`models.py`

#### 3.2.1 修改原则

请求模型需要区分“客户端未传参数”和“客户端明确传入默认值”。

例如：

- `top_k=None`：使用服务端 Runner 的默认检索数量；
- `top_k=5`：客户端明确要求检索 5 张表；
- `auto_repair=None`：使用服务端 `AUTO_REPAIR` 配置；
- `auto_repair=False`：客户端明确关闭自动修复。

因此，`top_k` 和 `auto_repair` 应使用 Optional 类型并以 None 为默认值。

同时，`is_valid` 必须允许 None：

- True：校验通过；
- False：校验失败；
- None：没有执行校验。

`usage` 使用 `Dict[str, Any]`，因为 LLM 返回的 Token 使用信息可能包含嵌套对象，例如 `prompt_tokens_details`。

#### 3.2.2 完整代码

文件：`/data/chatbi/apps/api/models.py`

```python
# -*- coding: utf-8 -*-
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

    top_k: Optional[int] = Field(
        default=None,
        ge=1,
        le=20,
        description="Schema 检索数量；不传则使用服务端配置"
    )

    execute: bool = Field(
        default=False,
        description="是否执行通过校验的 SQL"
    )

    do_validate: bool = Field(
        default=True,
        description="是否执行 SQL 校验"
    )

    auto_repair: Optional[bool] = Field(
        default=None,
        description="是否自动修复；不传则使用服务端配置"
    )

    db_config_name: Optional[str] = Field(
        default=None,
        description="数据库连接配置名称"
    )

    db_name: Optional[str] = Field(
        default=None,
        description="具体数据库名称；不指定时由工作流识别"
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
        description="LLM 最大输出 Token 数"
    )


class ValidationResult(BaseModel):
    """SQL 校验结果"""

    valid: bool = Field(
        ...,
        description="SQL 是否通过校验"
    )

    is_select: bool = Field(
        False,
        description="是否为 SELECT 查询"
    )

    is_safe: bool = Field(
        False,
        description="SQL 是否安全"
    )

    validation_level: Optional[str] = Field(
        None,
        description="验证级别"
    )

    errors: List[str] = Field(
        default_factory=list,
        description="错误列表"
    )

    sql_parsed: Optional[str] = Field(
        None,
        description="解析后的 SQL"
    )

    explain: Optional[Dict[str, Any]] = Field(
        None,
        description="EXPLAIN 结果"
    )

    execution: Optional[Dict[str, Any]] = Field(
        None,
        description="验证阶段执行结果；当前工作流通常为 None"
    )


class TableInfo(BaseModel):
    """Schema 检索表信息"""

    database: str = Field(
        ...,
        description="数据库名称"
    )

    table: str = Field(
        ...,
        description="表名"
    )

    table_comment: str = Field(
        "",
        description="表注释"
    )

    score: Optional[float] = Field(
        None,
        description="检索相似度分数"
    )

    columns: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="字段列表"
    )


class ChatResponse(BaseModel):
    """ChatBI 响应模型"""

    success: bool = Field(
        ...,
        description="工作流业务结果是否成功"
    )

    question: str = Field(
        ...,
        description="用户问题"
    )

    sql: Optional[str] = Field(
        None,
        description="最终 SQL"
    )

    sql_display: Optional[str] = Field(
        None,
        description="格式化显示的 SQL"
    )

    sql_raw: Optional[str] = Field(
        None,
        description="LLM 原始响应；当前 Pipeline 结果未提供时为 None"
    )

    is_valid: Optional[bool] = Field(
        None,
        description="SQL 是否有效；未执行校验时为 None"
    )

    validation: Optional[ValidationResult] = Field(
        None,
        description="SQL 校验结果；跳过校验时为 None"
    )

    databases: List[str] = Field(
        default_factory=list,
        description="涉及的数据库"
    )

    primary_database: Optional[str] = Field(
        None,
        description="主数据库"
    )

    tables: List[TableInfo] = Field(
        default_factory=list,
        description="Schema 检索结果"
    )

    repair: Optional[Dict[str, Any]] = Field(
        None,
        description="SQL 自动修复摘要"
    )

    fixed_count: int = Field(
        0,
        description="SQL 修复尝试次数"
    )

    result: Optional[Dict[str, Any]] = Field(
        None,
        description="实际 SQL 执行结果"
    )

    model: Optional[str] = Field(
        None,
        description="使用的 LLM 模型"
    )

    usage: Optional[Dict[str, Any]] = Field(
        None,
        description="Token 使用情况，允许嵌套对象"
    )

    error: Optional[str] = Field(
        None,
        description="错误信息"
    )

    elapsed: Optional[float] = Field(
        None,
        description="请求耗时，单位秒"
    )


class HealthResponse(BaseModel):
    """健康检查响应"""

    status: str = Field(
        ...,
        description="服务状态"
    )

    service: str = Field(
        ...,
        description="服务名称"
    )

    version: str = Field(
        ...,
        description="服务版本"
    )
```

#### 3.2.3 验证数据模型

```bash
cd /data/chatbi
source venv/bin/activate

python - <<'PY'
from apps.api.models import ChatRequest, ChatResponse

request = ChatRequest(question="测试")
assert request.top_k is None
assert request.auto_repair is None
assert request.do_validate is True

request2 = ChatRequest(
    question="测试",
    top_k=8,
    auto_repair=False,
    execute=False
)
assert request2.top_k == 8
assert request2.auto_repair is False

response = ChatResponse(
    success=True,
    question="测试",
    is_valid=None,
    validation=None,
    usage={
        "total_tokens": 100,
        "prompt_tokens_details": {
            "cached_tokens": 20
        }
    }
)
assert response.is_valid is None
assert response.usage["prompt_tokens_details"]["cached_tokens"] == 20

print("ChatRequest 默认值验证通过")
print("ChatRequest 自定义值验证通过")
print("ChatResponse 未校验状态验证通过")
print("usage 嵌套结构验证通过")
PY
```

验证

```Bash
# 运行结果
ChatRequest 默认值验证通过
ChatRequest 自定义值验证通过
ChatResponse 未校验状态验证通过
usage 嵌套结构验证通过
```

### 3.3 重构`graph_runner.py`

#### 3.3.1 修改原则

第六章已经确定：

- `Text2SQLPipeline` 负责创建和编译 LangGraph；
- `Text2SQLPipeline.run()` 负责构建初始 State、调用 `self.app.invoke()` 和整理最终结果；
- `ChatBIGraphRunner` 是 Pipeline 面向上层的统一调用封装。

因此，本章不能在 Runner 中再次执行：

```python
workflow = create_workflow()
self.graph = workflow.compile()
```

这会造成 Runner 和 Pipeline 分别维护工作流实例，破坏第六章确定的职责边界。

本章只在 Runner 中增加节点级异步流式方法，复用 `self.pipeline.app`。流式执行需要构造与 `Text2SQLPipeline.run()` 一致的初始 State。为避免参数不一致，以下代码将状态构建集中在 `_build_stream_initial_state()`，同步 `run()` 仍委托给 Pipeline，流式方法则将同一组参数写入初始状态后调用 `pipeline.app.astream()`。

LangGraph `astream(..., stream_mode="updates")` 返回的是节点更新，不是完整 State。因此必须在 Runner 内累计更新，不能把某一个节点的局部字典直接当成完整最终结果。

#### 3.3.2 完整代码

文件：`/data/chatbi/apps/workflow/graph_runner.py`

```python
# -*- coding: utf-8 -*-
"""
ChatBI LangGraph Runner

职责：
1. 初始化或持有 Text2SQLPipeline；
2. 为 API 层提供同步 run()；
3. 为 SSE 接口提供 LangGraph 节点级异步流；
4. 累计节点更新，整理最终工作流结果。

工作流的创建和编译由 Text2SQLPipeline 负责。
Runner 不重复创建或编译 StateGraph。
"""

from typing import Optional, Dict, Any, AsyncGenerator

from .pipeline import Text2SQLPipeline


class ChatBIGraphRunner:
    """ChatBI LangGraph 工作流执行器"""

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        db_config_name: Optional[str] = None,
        auto_repair: bool = True,
        max_repair_attempts: int = 3,
        **kwargs
    ):
        print("初始化 ChatBI LangGraph Runner...")

        self.pipeline = Text2SQLPipeline(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            top_k=top_k,
            db_config_name=db_config_name,
            auto_repair=auto_repair,
            max_repair_attempts=max_repair_attempts,
            **kwargs
        )

        self.top_k = top_k
        self.db_config_name = db_config_name
        self.auto_repair = auto_repair
        self.max_repair_attempts = max_repair_attempts

        print("ChatBI LangGraph Runner 初始化完成")

    def run(
        self,
        question: str,
        top_k: Optional[int] = None,
        execute: bool = False,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        auto_repair: Optional[bool] = None,
        do_validate: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
    ) -> Dict[str, Any]:
        """
        同步执行工作流。

        具体状态构建、工作流调用和结果整理由 Pipeline 负责。
        """

        return self.pipeline.run(
            question=question,
            top_k=(
                top_k
                if top_k is not None
                else self.top_k
            ),
            temperature=temperature,
            max_tokens=max_tokens,
            validate=do_validate,
            execute=execute,
            auto_repair=auto_repair,
            db_config_name=(
                db_config_name
                or self.db_config_name
            ),
            db_name=db_name
        )
        
    @staticmethod
    def _public_repair_history(history):
        """仅保留允许对外返回的修复历史字段。"""

        public_fields = (
            "attempt",
            "original_sql",
            "fixed_sql",
            "syntax_valid",
            "is_valid",
            "validation",
            "error",
        )

        return [
            {
                key: item.get(key)
                for key in public_fields
            }
            for item in (history or [])
            if isinstance(item, dict)
        ]
    
    def _build_stream_initial_state(
        self,
        question: str,
        top_k: Optional[int] = None,
        execute: bool = False,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        auto_repair: Optional[bool] = None,
        do_validate: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
    ) -> Dict[str, Any]:
        """
        构建与 Text2SQLPipeline.run() 对齐的工作流初始状态。

        注意：max_repair_attempts 使用 Pipeline 初始化时的配置；
        本章不支持单次 HTTP 请求覆盖最大修复次数。
        """
        if execute and not do_validate:
            raise ValueError(
                "execute=True 时必须同时设置 do_validate=True"
        )
            
        repair_enabled = (
            auto_repair
            if auto_repair is not None
            else self.auto_repair
        )

        actual_top_k = (
            top_k
            if top_k is not None
            else self.top_k
        )

        actual_db_config = (
            db_config_name
            or self.db_config_name
            or self.pipeline.default_db_config
        )

        return {
            "question": question,
            "pipeline": self.pipeline,

            "top_k": actual_top_k,
            "temperature": temperature,
            "max_tokens": max_tokens,

            "db_config_name": actual_db_config,
            "db_name": db_name,

            "do_validate": do_validate,
            "execute": execute,

            "repair_enabled": repair_enabled,
            "max_repair_attempts": self.pipeline.max_repair_attempts,
            "repair_attempts": 0,
            "repair_history": [],
            "repair_terminated": False,

            "current_step": "start",
            "error": None,
        }

    @staticmethod
    def _build_stream_result(
        state: Dict[str, Any],
        do_validate: bool,
        execute: bool
    ) -> Dict[str, Any]:
        """
        按 Text2SQLPipeline.run() 的语义整理流式执行最终结果。

        保持 success、validation_status 和 is_valid 的语义一致。
        """

        sql = state.get("sql")
        is_valid = state.get("is_valid", False)
        execution = state.get("execution")

        if not do_validate:
            validation_status = "skipped"
            success = bool(sql)
            response_is_valid = None

        elif not is_valid:
            validation_status = "failed"
            success = False
            response_is_valid = False

        else:
            validation_status = "passed"
            response_is_valid = True

            if not execute:
                success = True
            else:
                success = bool(
                    execution
                    and execution.get("success", False)
                )

        return {
            "question": state.get("question"),
            "success": success,

            "sql": sql,
            "sql_display": sql,
            "sql_raw": state.get("sql_raw"),

            "validation": state.get("validation"),
            "validation_status": validation_status,
            "is_valid": response_is_valid,

            "databases": state.get("databases", []),
            "primary_database": state.get("primary_database"),
            "tables": state.get("tables", []),

            "execution": execution,

            "repair_attempts": state.get(
                "repair_attempts", 0
            ),
            #"repair_history": state.get(
            #    "repair_history", []
            #),
            "repair_history": ChatBIGraphRunner._public_repair_history(
                state.get("repair_history")
            ),

            "model": state.get("model"),
            "usage": state.get("usage"),

            "current_step": state.get("current_step"),
            "error": state.get("error"),
        }

    @staticmethod
    def _public_stream_state(
        state: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        只提取允许发送给客户端的状态字段。

        不向 SSE 暴露 Pipeline 对象、schema_context 等内部对象。
        """

        return {
            "question": state.get("question"),
            "sql": state.get("sql"),
            "sql_raw": state.get("sql_raw"),
            "is_valid": state.get("is_valid"),
            "validation": state.get("validation"),

            "databases": state.get("databases", []),
            "primary_database": state.get("primary_database"),
            "tables": state.get("tables", []),

            "repair_attempts": state.get(
                "repair_attempts", 0
            ),
            # "repair_history": state.get(
            #     "repair_history", []
            # ),
            "repair_history": (
                ChatBIGraphRunner._public_repair_history(
                    state.get("repair_history")
                )
            ),

            "execution": state.get("execution"),
            "current_step": state.get("current_step"),
            "error": state.get("error"),
        }

    async def astream_with_metadata(
        self,
        question: str,
        top_k: Optional[int] = None,
        execute: bool = False,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        auto_repair: Optional[bool] = None,
        do_validate: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        以 LangGraph 节点更新为单位执行工作流。

        每个普通事件包含：
            node：节点名称
            step：节点执行阶段
            data：当前节点返回的局部更新
            state：累计后的公开状态

        工作流正常结束后，额外产生 type=complete 的最终结果事件。
        """

        initial_state = self._build_stream_initial_state(
            question=question,
            top_k=top_k,
            execute=execute,
            db_config_name=db_config_name,
            db_name=db_name,
            auto_repair=auto_repair,
            do_validate=do_validate,
            temperature=temperature,
            max_tokens=max_tokens
        )

        # updates 模式返回每个节点本轮产生的状态更新。
        # 必须累计，才能得到跨节点的完整状态。
        accumulated_state = dict(initial_state)

        async for update in self.pipeline.app.astream(
            initial_state,
            stream_mode="updates"
        ):
            if not isinstance(update, dict):
                continue

            for node_name, node_update in update.items():
                if not isinstance(node_update, dict):
                    continue

                accumulated_state.update(node_update)

                yield {
                    "type": "node",
                    "node": node_name,
                    "step": node_update.get(
                        "current_step",
                        node_name
                    ),
                    "data": node_update,
                    "state": self._public_stream_state(
                        accumulated_state
                    )
                }

        # 不通过某个特定节点判断完成。
        # 无论正常结束于校验失败、跳过校验、修复终止还是执行节点，
        # 只要 astream 正常耗尽，就统一构建最终结果。
        final_result = self._build_stream_result(
            accumulated_state,
            do_validate=do_validate,
            execute=execute
        )

        yield {
            "type": "complete",
            "node": None,
            "step": "complete",
            "data": final_result,
            "state": self._public_stream_state(
                accumulated_state
            ),
            "result": final_result
        }
```

#### 3.3.3 实现说明

1. `run()` 仍委托给 `Text2SQLPipeline.run()`，同步接口的结果语义不变。
2. `astream_with_metadata()` 直接调用 `self.pipeline.app.astream()`，复用第六章已编译的工作流。
3. `stream_mode="updates"` 返回节点级更新。单次更新不等于完整工作流状态，因此代码通过 `accumulated_state.update(node_update)` 累计状态。
4. 流式完成不依赖 `execute` 节点。校验失败、关闭自动修复、达到最大修复次数、跳过校验等情况都可能不进入 `execute` 节点。
5. `complete` 事件只在 `astream()` 正常结束后产生。异常由 API 路由捕获并转换为 `error` 事件。
6. 当前节点事件中的 `data` 是本节点局部更新；`state` 是累计后的公开状态。客户端若需要最终完整结果，应使用 `complete` 事件中的 `result`。
7. `graph.py` 和 `state.py` 不需要为了支持 `astream()` 而改写节点。LangGraph 对已经编译的图提供异步流式执行入口。

验证

```bash
cd /data/chatbi
source /data/chatbi/venv/bin/activate

python -c "
import sys
sys.path.insert(0, '/data/chatbi/apps')

from workflow.graph_runner import ChatBIGraphRunner
from workflow.pipeline import Text2SQLPipeline

print(' graph_runner.py 导入成功')

# 测试直接创建
runner1 = ChatBIGraphRunner()
print(' 直接创建 GraphRunner 成功')

# 测试传入 pipeline
pipeline = Text2SQLPipeline()
runner2 = ChatBIGraphRunner(pipeline=pipeline)
print(' 传入 Pipeline 创建 GraphRunner 成功')
"

# 运行结果
 graph_runner.py 导入成功
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 7174.24it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
 直接创建 GraphRunner 成功
初始化检索服务...
Loading weights: 100%|█████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 5625.28it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6591.85it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
 传入 Pipeline 创建 GraphRunner 成功
```

### 3.4 重构`main.py`

#### 3.4.1 修改原则

`main.py` 保留三个职责：

- `/health`：进程存活检查，不初始化工作流；
- `/ready`：通过依赖注入确认 GraphRunner 能够初始化；
- `/api/v1/chat`：同步调用 GraphRunner 并映射 `ChatResponse`。

第五章已有的 `/api/v1/chat/stream` 继续保留，仍调用 `Pipeline.stream_run()` 输出模型文本。本章的节点级 SSE 路由放到独立的 `routes/stream.py`，路径为 `/api/v1/chat/workflow/stream`。

#### 3.4.2 完整代码

文件：`/data/chatbi/apps/api/main.py`

```python
# -*- coding: utf-8 -*-
"""
ChatBI FastAPI 应用入口

同步 Chat 接口通过 ChatBIGraphRunner 调用 LangGraph 工作流。
第五章文本流式接口继续保留。
"""

import logging
import time

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from .dependencies import (
    get_graph_runner_instance,
    get_pipeline
)

from .models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    TableInfo,
    ValidationResult
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)

logger = logging.getLogger("chatbi.api")


app = FastAPI(
    title="ChatBI API",
    description="企业级 ChatBI Text2SQL 服务",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get(
    "/health",
    response_model=HealthResponse
)
def health() -> HealthResponse:
    """
    存活检查。

    只确认 FastAPI 进程可以响应，不初始化 RAG、Embedding 和 LLM。
    """
    return HealthResponse(
        status="UP",
        service="chatbi",
        version="1.0.0"
    )


@app.get("/ready")
def ready(
    runner=Depends(get_graph_runner_instance)
):
    """
    就绪检查。

    能够获取 GraphRunner，说明 Runner 初始化过程已完成。
    但这不等于已经检查 MySQL、LLM 等全部外部依赖的连通性。
    """
    return {
        "status": "READY",
        "workflow": "langgraph"
    }


@app.post(
    "/api/v1/chat",
    response_model=ChatResponse
)
def chat(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance)
) -> ChatResponse:
    """同步 ChatBI 接口。"""

    start_time = time.time()

    logger.info(
        "收到 ChatBI 请求: %s",
        request.question
    )

    try:
        result = runner.run(
            question=request.question,
            top_k=request.top_k,
            execute=request.execute,
            db_config_name=request.db_config_name,
            db_name=request.db_name,
            auto_repair=request.auto_repair,
            do_validate=request.do_validate,
            temperature=request.temperature,
            max_tokens=request.max_tokens
        )

        elapsed = time.time() - start_time

        logger.info(
            "ChatBI 请求完成, elapsed=%.3fs, "
            "success=%s, current_step=%s",
            elapsed,
            result.get("success"),
            result.get("current_step")
        )

        # -------------------------------
        # Validation 映射
        # -------------------------------
        validation_data = result.get("validation")
        validation_response = None

        if isinstance(validation_data, dict):
            validation_response = ValidationResult(
                valid=validation_data.get("valid", False),
                is_select=validation_data.get("is_select", False),
                is_safe=validation_data.get("is_safe", False),
                validation_level=validation_data.get(
                    "validation_level"
                ),
                errors=validation_data.get("errors") or [],
                sql_parsed=validation_data.get("sql_parsed"),
                explain=validation_data.get("explain"),
                execution=validation_data.get("execution")
            )

        # -------------------------------
        # Schema 表信息映射
        # -------------------------------
        tables_data = result.get("tables") or []

        tables_response = [
            TableInfo(
                database=table.get("database", ""),
                table=table.get("table", ""),
                table_comment=table.get("table_comment", ""),
                score=table.get("score"),
                columns=table.get("columns")
            )
            for table in tables_data
        ]

        # -------------------------------
        # 修复历史映射
        # -------------------------------
        repair_history = result.get("repair_history") or []
        repair_response = None

        if repair_history:
            repair_response = {
                "original_sql": repair_history[0].get(
                    "original_sql"
                ),
                "fixed_sql": repair_history[-1].get(
                    "fixed_sql"
                ),
                "attempts": result.get(
                    "repair_attempts",
                    len(repair_history)
                ),
                "is_valid": result.get("is_valid"),
                "repair_history": repair_history
            }

        # -------------------------------
        # ChatResponse
        # -------------------------------
        return ChatResponse(
            success=result.get("success", False),
            question=request.question,

            sql=result.get("sql"),
            sql_display=result.get("sql_display"),
            # 第六章 Pipeline.run() 当前未返回 sql_raw，
            # 因此这里不从不存在的键推断原始 LLM 响应。
            sql_raw=result.get("sql_raw"),

            is_valid=result.get("is_valid"),
            validation=validation_response,

            databases=result.get("databases") or [],
            primary_database=result.get("primary_database"),
            tables=tables_response,

            repair=repair_response,
            fixed_count=result.get("repair_attempts", 0),

            result=result.get("execution"),

            model=result.get("model"),
            usage=result.get("usage"),

            error=result.get("error"),
            elapsed=elapsed
        )

    except Exception as exc:
        logger.exception("ChatBI 请求失败")

        return ChatResponse(
            success=False,
            question=request.question,
            error=str(exc),
            elapsed=time.time() - start_time
        )


@app.post("/api/v1/chat/stream")
async def chat_stream(
    request: ChatRequest,
    pipeline=Depends(get_pipeline)
):
    """
    第五章已有的文本流式接口。

    该接口仍然使用 Pipeline.stream_run()，
    输出 SQL 生成阶段的模型文本，不是节点级 LangGraph SSE。
    """

    def generate():
        try:
            for chunk in pipeline.stream_run(
                question=request.question,
                top_k=(
                    request.top_k
                    if request.top_k is not None
                    else pipeline.top_k
                ),
                temperature=request.temperature,
                max_tokens=request.max_tokens
            ):
                yield f"data: {chunk}\n\n"

            yield "data: [DONE]\n\n"

        except Exception:
            logger.exception("文本流式请求失败")
            yield (
                "event: error\n"
                "data: 文本流式生成失败，请查看服务端日志\n\n"
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "apps.api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False
    )
```

#### 3.4.3 关于 `sql_raw`

第六章 Text2SQLAgent 在 SQL 生成过程中会保留模型原始响应，并通过工作流状态中的 `sql_raw` 字段传递。Text2SQLPipeline 在整理最终结果时，应同时保留 `sql`、`sql_display` 和 `sql_raw`。

| 字段          | 含义                 | 当前来源 |
| ------------- | -------------------- | -------- |
| `sql`         | 工作流最终确定的 SQL | Pipeline |
| `sql_display` | 展示用 SQL           | Pipeline |
| `sql_raw`     | LLM 原始响应         | Pipeline |

三个字段不能相互替代。

本章同步接口通过 GraphRunner 获取 Pipeline 最终结果，并将 `sql_raw` 映射到 ChatResponse。如果没有生成原始响应，该字段允许为 None。

### 3.5 文件关系说明

本节完成后，各模块关系如下：

```text
                         FastAPI
                            │
              ┌─────────────┴─────────────┐
              │                           │
         /api/v1/chat              /workflow/stream
              │                           │
              ▼                           ▼
        GraphRunner.run()       GraphRunner.astream_with_metadata()
              │                           │
              └─────────────┬─────────────┘
                            ▼
                     Text2SQLPipeline
                            │
                            ▼
                     pipeline.app
                     LangGraph 编译图
                            │
           ┌────────────────┼────────────────┐
           ▼                ▼                ▼
      generate_sql       validate          repair
                                               │
                                               ▼
                                            validate
                                               │
                                               ▼
                                            execute
```

`/api/v1/chat/stream` 是保留的旧文本流接口，调用 Pipeline 的 `stream_run()`，不属于上图的节点级 SSE 调用链。

## 4.错误 SQL 修复场景验证

### 4.1 测试目标

第六章已经从工作流层验证 SQL 自动修复，包括：

- 校验失败后进入修复节点；
- 修复成功后重新进入数据库校验；
- 修复失败或返回空 SQL 时终止；
- 达到最大修复次数后终止；
- 关闭自动修复时不进入修复节点。

第七章不重复改写这些业务测试，也不通过修改正式 `graph.py`、`state.py` 的方式构造测试错误。第七章重点验证：**工作流层已有的修复结果是否能通过 GraphRunner 和 FastAPI 正确传递给 HTTP 客户端。**

### 4.2 不修改正式工作流文件

本章不执行以下操作：

- 不临时给 `ChatBIState` 增加测试专用字段；
- 不临时改写 `route_after_validation()`；
- 不在 `graph.py` 中硬编码错误 SQL；
- 不用修改生产节点的方式注入测试错误；
- 不在测试结束后依赖人工恢复备份文件。

这些方式会使测试过程与生产代码混杂，并可能因异常中断而遗留被修改的工作流文件。

第六章已有的修复测试继续保留，例如：

```bash
cd /data/chatbi
source venv/bin/activate

python tests/test_sql_repair_workflow.py
# 运行结果汇总
======================================================================
测试汇总
======================================================================
总测试数: 6
通过数量: 6
失败数量: 0

所有 SQL Repair 工作流测试通过。

python tests/test_repair_scenario.py
# 运行结果汇总
================================================================================
自动修复验证：通过
修复次数： 1
最终 SQL 已通过校验，本次未执行查询
================================================================================

python tests/test_repair_limit.py
# 运行结果汇总
================================================================================
最大修复次数测试结果
================================================================================
repair_attempts: 3
repair_call_count: 3
is_valid: False
current_step: validate
execution: None

测试通过：最大修复次数限制有效
================================================================================

python tests/test_repair_disabled.py
# 运行结果汇总
================================================================================
测试通过：关闭自动修复后，工作流正常结束
================================================================================
```

实际执行时应以项目当前测试文件的入口和依赖为准。只有运行日志明确显示测试断言通过，才能将其记录为通过。

### 4.3 API 层修复结果检查

API 响应中的修复信息由以下字段承载：

- `fixed_count`：Pipeline 返回的 `repair_attempts`；
- `repair`：由 `repair_history` 组织的修复摘要；
- `repair.repair_history`：每轮修复的详细记录；
- `sql`：最终 SQL；
- `is_valid`：最终 SQL 的校验状态；
- `validation`：最终校验详情。

修复成功的判断不能只看 `fixed_count > 0`。至少应同时检查：

1. `fixed_count` 大于 0；
2. `repair.repair_history` 中存在修复记录；
3. 最终 `sql` 非空；
4. `is_valid` 为 True；
5. `validation.valid` 为 True。

如果请求中的问题没有触发 SQL 错误，`fixed_count=0` 是正常结果，不能据此判定自动修复功能失败。

#### 4.3.1 测试目标

本节通过 FastAPI `TestClient` 验证同步接口 `/api/v1/chat` 的修复结果映射。

测试不重新验证 SQL 修复算法，而是通过模拟 `ChatBIGraphRunner` 返回不同的 Pipeline 结果，检查 API 是否正确完成以下工作：

- 将 `repair_attempts` 映射为 `fixed_count`；
- 将 `repair_history` 组织为 `repair` 响应对象；
- 正确提取第一轮修复的 `original_sql`；
- 正确提取最后一轮修复的 `fixed_sql`；
- 保留每轮修复的完整历史记录；
- 正确返回最终 SQL、校验状态和校验详情；
- 修复失败时仍然返回已经产生的修复历史。

测试通过 FastAPI 依赖覆盖注入 Mock Runner，不调用真实 LLM 和数据库，也不修改正式工作流文件。

#### 4.3.2 测试用例

新增测试文件：`tests/test_api_repair_response.py`

```python
# -*- coding: utf-8 -*-
"""
测试 FastAPI 同步接口的 SQL 修复结果映射。

测试范围：
1. SQL 修复成功后，API 是否正确返回修复信息。
2. 没有触发 SQL 修复时，API 是否正确返回空修复信息。
3. SQL 修复后仍然校验失败时，API 是否正确返回失败状态和修复历史。
4. 多轮 SQL 修复后，API 是否完整返回修复记录。

说明：
1. 使用 Mock Runner，不调用真实 LLM 和数据库。
2. 不修改正式 graph.py、state.py。
3. 只验证 API 层的数据传递和响应映射。
"""

import pytest

from fastapi.testclient import TestClient

from apps.api.main import app
from apps.api.dependencies import get_graph_runner_instance


# ============================================================
# 1. 模拟 GraphRunner
# ============================================================

class MockGraphRunner:
    """
    模拟 ChatBIGraphRunner。

    run() 返回预先构造的 Pipeline 结果，
    用于验证 API 层的响应映射。
    """

    def __init__(self, result):
        self.result = result
        self.call_kwargs = None

    def run(self, **kwargs):
        self.call_kwargs = kwargs
        return self.result


# ============================================================
# 2. 测试数据构造
# ============================================================

def build_validation(valid):
    """
    构造 Pipeline 返回的 validation 数据。
    """

    if valid:
        return {
            "valid": True,
            "is_select": True,
            "is_safe": True,
            "validation_level": "full",
            "errors": [],
            "sql_parsed": (
                "SELECT id, name FROM users LIMIT 1000"
            ),
            "explain": None,
            "execution": None
        }

    return {
        "valid": False,
        "is_select": True,
        "is_safe": False,
        "validation_level": "full",
        "errors": [
            "SQL 中存在无效字段"
        ],
        "sql_parsed": None,
        "explain": None,
        "execution": None
    }


def build_api_result(
    success,
    sql,
    is_valid,
    repair_attempts=0,
    repair_history=None
):
    """
    构造 Text2SQLPipeline.run() 返回的数据。

    字段结构按照当前同步 API 的响应映射构造。
    """

    return {
        "success": success,

        "sql": sql,
        "sql_display": sql,
        "sql_raw": None,

        "is_valid": is_valid,
        "validation": (
            build_validation(is_valid)
            if is_valid is not None
            else None
        ),

        "databases": ["test_db"],
        "primary_database": "test_db",
        "tables": [],

        "repair_attempts": repair_attempts,
        "repair_history": repair_history or [],

        "execution": None,

        "model": "mock-model",
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150
        },

        "error": None,
        "current_step": "end"
    }


# ============================================================
# 3. TestClient Fixture
# ============================================================

@pytest.fixture
def client():
    """
    创建测试客户端。

    每个测试通过依赖覆盖注入自己的 Mock Runner，
    测试结束后恢复依赖配置，避免影响其他测试。
    """

    original_overrides = app.dependency_overrides.copy()

    try:
        with TestClient(app) as test_client:
            yield test_client

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(
            original_overrides
        )


def install_mock_runner(result):
    """
    注入 Mock Runner。

    返回 Mock 实例，便于检查 API 是否正确传递参数。
    """

    runner = MockGraphRunner(result)

    app.dependency_overrides[
        get_graph_runner_instance
    ] = lambda: runner

    return runner


# ============================================================
# 4. 测试：SQL 修复成功
# ============================================================

def test_api_repair_success(client):
    """
    场景：

    1. 初始 SQL 校验失败。
    2. 工作流执行一次 SQL 修复。
    3. 修复后的 SQL 重新校验通过。
    4. API 将修复结果正确返回客户端。
    """

    original_sql = (
        "SELECT id, user_name FROM users"
    )

    fixed_sql = (
        "SELECT id, name FROM users LIMIT 1000"
    )

    repair_history = [
        {
            "attempt": 1,
            "original_sql": original_sql,
            "fixed_sql": fixed_sql,
            "success": True,
            "error": None
        }
    ]

    pipeline_result = build_api_result(
        success=True,
        sql=fixed_sql,
        is_valid=True,
        repair_attempts=1,
        repair_history=repair_history
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    # --------------------------------------------------------
    # 4.1 工作流最终状态
    # --------------------------------------------------------

    assert data["success"] is True
    assert data["sql"] == fixed_sql
    assert data["is_valid"] is True

    # --------------------------------------------------------
    # 4.2 修复次数
    # --------------------------------------------------------

    assert data["fixed_count"] == 1

    # --------------------------------------------------------
    # 4.3 修复摘要
    # --------------------------------------------------------

    repair = data["repair"]

    assert repair is not None

    assert repair["original_sql"] == original_sql
    assert repair["fixed_sql"] == fixed_sql
    assert repair["attempts"] == 1
    assert repair["is_valid"] is True

    # --------------------------------------------------------
    # 4.4 完整修复历史
    # --------------------------------------------------------

    assert len(repair["repair_history"]) == 1

    history_item = repair["repair_history"][0]

    assert history_item["attempt"] == 1
    assert history_item["original_sql"] == original_sql
    assert history_item["fixed_sql"] == fixed_sql

    # --------------------------------------------------------
    # 4.5 最终校验详情
    # --------------------------------------------------------

    assert data["validation"] is not None
    assert data["validation"]["valid"] is True
    assert data["validation"]["errors"] == []

    print("\n[PASS] API 修复成功结果传递测试通过")


# ============================================================
# 5. 测试：没有触发 SQL 修复
# ============================================================

def test_api_without_repair(client):
    """
    场景：

    1. 初始 SQL 校验直接通过。
    2. 工作流没有进入 repair 节点。
    3. Pipeline 返回 repair_attempts=0。
    4. API 正确返回 fixed_count=0、repair=None。
    """

    sql = (
        "SELECT id, name FROM users LIMIT 1000"
    )

    pipeline_result = build_api_result(
        success=True,
        sql=sql,
        is_valid=True,
        repair_attempts=0,
        repair_history=[]
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    assert data["success"] is True
    assert data["sql"] == sql
    assert data["is_valid"] is True

    assert data["fixed_count"] == 0
    assert data["repair"] is None

    assert data["validation"]["valid"] is True

    print("\n[PASS] API 未触发修复结果测试通过")


# ============================================================
# 6. 测试：修复后仍然校验失败
# ============================================================

def test_api_repair_failed(client):
    """
    场景：

    1. 初始 SQL 校验失败。
    2. 工作流执行一次修复。
    3. 修复后的 SQL 仍未通过校验。
    4. 工作流终止。
    5. API 仍然返回修复历史和最终失败状态。
    """

    original_sql = (
        "SELECT id, user_name FROM users"
    )

    fixed_sql = (
        "SELECT id, invalid_column FROM users"
    )

    repair_history = [
        {
            "attempt": 1,
            "original_sql": original_sql,
            "fixed_sql": fixed_sql,
            "success": True,
            "error": None
        }
    ]

    pipeline_result = build_api_result(
        success=False,
        sql=fixed_sql,
        is_valid=False,
        repair_attempts=1,
        repair_history=repair_history
    )

    pipeline_result["error"] = (
        "SQL 修复后仍未通过校验"
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    # --------------------------------------------------------
    # 6.1 最终状态应为失败
    # --------------------------------------------------------

    assert data["success"] is False
    assert data["is_valid"] is False

    # --------------------------------------------------------
    # 6.2 修复信息不能丢失
    # --------------------------------------------------------

    assert data["fixed_count"] == 1
    assert data["repair"] is not None

    assert data["repair"]["attempts"] == 1

    assert (
        data["repair"]["original_sql"]
        == original_sql
    )

    assert (
        data["repair"]["fixed_sql"]
        == fixed_sql
    )

    # --------------------------------------------------------
    # 6.3 最终校验详情应体现失败
    # --------------------------------------------------------

    assert data["validation"] is not None
    assert data["validation"]["valid"] is False

    assert (
        "SQL 中存在无效字段"
        in data["validation"]["errors"]
    )

    # --------------------------------------------------------
    # 6.4 错误信息应正确返回
    # --------------------------------------------------------

    assert data["error"] == (
        "SQL 修复后仍未通过校验"
    )

    print("\n[PASS] API 修复失败结果传递测试通过")


# ============================================================
# 7. 测试：多轮修复后成功
# ============================================================

def test_api_multiple_repairs_success(client):
    """
    场景：

    1. SQL 第一次修复后仍然不符合要求。
    2. 工作流进入第二轮修复。
    3. 第二轮修复后重新校验通过。
    4. API 返回完整的两轮修复历史。
    """

    original_sql = (
        "SELECT id, user_name FROM users"
    )

    first_fixed_sql = (
        "SELECT id, username FROM users"
    )

    final_fixed_sql = (
        "SELECT id, name FROM users LIMIT 1000"
    )

    repair_history = [
        {
            "attempt": 1,
            "original_sql": original_sql,
            "fixed_sql": first_fixed_sql,
            "success": True,
            "error": None
        },
        {
            "attempt": 2,
            "original_sql": first_fixed_sql,
            "fixed_sql": final_fixed_sql,
            "success": True,
            "error": None
        }
    ]

    pipeline_result = build_api_result(
        success=True,
        sql=final_fixed_sql,
        is_valid=True,
        repair_attempts=2,
        repair_history=repair_history
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    # --------------------------------------------------------
    # 7.1 修复次数
    # --------------------------------------------------------

    assert data["success"] is True
    assert data["is_valid"] is True

    assert data["fixed_count"] == 2

    # --------------------------------------------------------
    # 7.2 修复摘要
    # --------------------------------------------------------

    repair = data["repair"]

    assert repair is not None

    assert repair["attempts"] == 2

    assert repair["original_sql"] == original_sql
    assert repair["fixed_sql"] == final_fixed_sql

    # --------------------------------------------------------
    # 7.3 完整修复历史
    # --------------------------------------------------------

    history = repair["repair_history"]

    assert len(history) == 2

    assert history[0]["attempt"] == 1
    assert history[0]["original_sql"] == original_sql
    assert history[0]["fixed_sql"] == first_fixed_sql

    assert history[1]["attempt"] == 2
    assert history[1]["original_sql"] == first_fixed_sql
    assert history[1]["fixed_sql"] == final_fixed_sql

    # --------------------------------------------------------
    # 7.4 最终 SQL 和校验状态
    # --------------------------------------------------------

    assert data["sql"] == final_fixed_sql
    assert data["validation"]["valid"] is True

    print("\n[PASS] API 多轮修复结果传递测试通过")


# ============================================================
# 8. 测试入口
# ============================================================

if __name__ == "__main__":

    pytest.main([
        __file__,
        "-v",
        "-s"
    ])
```

测试包含以下四种场景：

| 测试用例                            | 测试场景                        | 预期结果                                                     |
| ----------------------------------- | ------------------------------- | ------------------------------------------------------------ |
| `test_api_repair_success`           | SQL 修复一次后重新校验通过      | `fixed_count=1`，修复摘要和完整历史正确，最终 `is_valid=True` |
| `test_api_without_repair`           | 初始 SQL 校验通过，没有触发修复 | `fixed_count=0`，`repair=None`，接口正常返回                 |
| `test_api_repair_failed`            | SQL 修复后仍然校验失败          | 保留修复历史，最终 `success=False`、`is_valid=False`         |
| `test_api_multiple_repairs_success` | SQL 经多轮修复后校验通过        | 修复次数为 2，完整返回两轮修复记录，最终 SQL 和校验状态正确  |

#### 4.3.3 执行测试

在项目根目录执行：

```bash
cd /data/chatbi
source venv/bin/activate
# 如果没有安装pytest，则需要执行 pip install pytest 命令进行安装
python -m pytest tests/test_api_repair_response.py -v -s
```

只有四个测试用例全部通过，才能说明当前同步 API 的修复结果映射验证通过。

需要注意，本节使用模拟 Runner 验证的是 API 层的数据传递，不代表真实 LLM 修复过程或数据库校验过程已经再次通过测试。真实修复工作流仍以第六章的工作流测试结果为准。

预期看到四个测试用例均通过：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest tests/test_api_repair_response.py -v -s
======================= test session starts =================================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 4 items

tests/test_api_repair_response.py::test_api_repair_success
[PASS] API 修复成功结果传递测试通过
PASSED
tests/test_api_repair_response.py::test_api_without_repair
[PASS] API 未触发修复结果测试通过
PASSED
tests/test_api_repair_response.py::test_api_repair_failed
[PASS] API 修复失败结果传递测试通过
PASSED
tests/test_api_repair_response.py::test_api_multiple_repairs_success
[PASS] API 多轮修复结果传递测试通过
PASSED

================================== 4 passed in 8.73s ========================================
```

### 4.4 本节结论

第六章负责验证修复循环本身；第七章负责验证 API 对修复结果的映射和传递。两层测试目标不同，不应通过改写工作流节点来重复实现同一类故障注入。

## 5. 流式接口接入

第六章已经通过 LangGraph 完成 SQL 生成、校验、自动修复和执行工作流。第七章在此基础上接入 FastAPI，需要让前端能够观察工作流的实际执行进度，而不仅仅是接收 LLM 生成的文本。

因此，本节采用 **LangGraph 异步流式执行（**`astream`**）+ Server-Sent Events（SSE）** 的方式实现节点级进度推送。

本节不重新创建工作流，而是直接使用 `Text2SQLPipeline` 已经编译的 `pipeline.app`。

#### 5.1.1 两种流式接口的职责

项目中保留两种不同用途的流式接口：

| 接口           | 路径                           | 实现方式                 | 主要用途                                  |
| -------------- | ------------------------------ | ------------------------ | ----------------------------------------- |
| 文本流式接口   | `/api/v1/chat/stream`          | `Pipeline.stream_run()`  | 持续返回 LLM 生成的文本                   |
| 节点级流式接口 | `/api/v1/chat/workflow/stream` | `pipeline.app.astream()` | 返回 SQL 生成、校验、修复和执行等节点进度 |

两种接口不能使用相同的 URL，否则会造成路由冲突或改变第五章已有接口的调用语义。

#### 5.1.2 实现目标

| 目标             | 实现方式                                    |
| ---------------- | ------------------------------------------- |
| 逐节点推送       | 调用已编译工作流的 `pipeline.app.astream()` |
| 获取节点名称     | 使用 LangGraph `stream_mode="updates"`      |
| 累计工作流状态   | Runner 对节点更新进行合并                   |
| 返回统一最终结果 | 异步迭代正常结束后生成 `complete` 事件      |
| 标准 SSE         | 使用 FastAPI `StreamingResponse`            |
| 降低代理缓冲影响 | 设置 `X-Accel-Buffering: no`                |
| 统一异常处理     | SSE 路由捕获异常并发送 `error` 事件         |

#### 5.1.3 SSE 事件设计

本节约定以下事件类型：

| 事件         | 触发时机                   | 主要数据                     |
| ------------ | -------------------------- | ---------------------------- |
| `start`      | 开始处理请求               | 用户问题                     |
| `node`       | LangGraph 节点产生更新     | 节点名称、执行阶段、局部更新 |
| `sql`        | 节点产生 SQL 更新          | SQL 内容                     |
| `validation` | 校验节点产生更新           | 校验状态和错误信息           |
| `repair`     | 修复节点产生更新           | 修复次数和修复结果           |
| `result`     | 执行节点产生更新           | SQL 执行结果                 |
| `complete`   | LangGraph 异步迭代正常结束 | 最终工作流结果               |
| `error`      | 工作流执行发生异常         | 错误信息                     |
| `done`       | SSE 数据流结束             | 结束标记                     |

其中，`node` 事件用于提供统一的节点级信息；`sql`、`validation`、`repair` 和 `result` 是便于前端处理的专项事件。它们都来自同一轮工作流执行，不会额外调用 LLM 或数据库。

需要注意：

- `node` 事件中的 `data` 是当前节点产生的局部更新。
- `state` 是 Runner 累计后的公开状态。
- `complete` 事件中的 `result` 是最终结果，不应使用某个节点的局部更新代替。
- `complete` 只在工作流正常结束时产生。
- `done` 表示 SSE 连接的数据流结束，不代表工作流一定成功。

### 5.2 `graph.py` 保持第六章实现

本节不修改 `apps/workflow/graph.py`。

原因如下：

1. LangGraph 编译后的工作流本身支持 `astream()`。
2. 节点级流式执行是工作流的调用方式，不是新增一种业务节点。
3. SQL 生成、校验、修复、执行节点以及条件路由已经在第六章实现并验证。
4. 为支持流式输出而重写节点，会扩大本章修改范围，并引入不必要的业务逻辑变化。

因此，本节继续使用第六章已经实现的：

```python
self.pipeline.app.astream(
    initial_state,
    stream_mode="updates"
)
```

工作流的业务流程仍然是：

```mermaid
flowchart TD
    A["START"] --> B["generate_sql"]
    B --> C{"do_validate"}
    C -->|"False"| Z["END"]
    C -->|"True"| D["validate"]
    D --> E{"校验结果"}
    E -->|"通过且 execute=True"| F["execute"]
    E -->|"通过且 execute=False"| Z
    E -->|"失败且允许修复、未达到上限"| G["repair"]
    E -->|"失败且不允许修复或达到上限"| Z
    G --> H{"修复是否终止或 SQL 为空"}
    H -->|"否"| D
    H -->|"是"| Z
    F --> Z
```

流式接口只是把上述节点执行过程逐步发送给客户端，不改变节点之间的业务关系。

### 5.3 创建节点级 SSE 路由 `api/routes/stream.py`

#### 5.3.1 创建目录

在项目根目录执行：

```bash
cd /data/chatbi

mkdir -p apps/api/routes

touch apps/api/routes/__init__.py
```

#### 5.3.2 完整代码

文件：`/data/chatbi/apps/api/routes/stream.py`

```python
# -*- coding: utf-8 -*-
"""
LangGraph 节点级 SSE 路由。

接口：
POST /api/v1/chat/workflow/stream

职责：
1. 接收 ChatRequest；
2. 调用 ChatBIGraphRunner.astream_with_metadata()；
3. 将节点更新转换为 SSE 事件；
4. 处理流式执行异常；
5. 在数据流结束时发送 done 事件。
"""

import json
import logging

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from ..dependencies import get_graph_runner_instance
from ..models import ChatRequest


logger = logging.getLogger("chatbi.api.stream")

router = APIRouter()


def _sse_event(event_name: str, data) -> str:
    """
    生成标准 SSE 消息。

    default=str 用于兼容日期、Decimal 等
    可能无法直接 JSON 序列化的对象。
    """

    payload = json.dumps(
        data,
        ensure_ascii=False,
        default=str
    )

    return (
        f"event: {event_name}\n"
        f"data: {payload}\n\n"
    )


@router.post("/api/v1/chat/workflow/stream")
async def chat_workflow_stream(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance)
):
    """
    LangGraph 节点级流式接口。

    与第五章 /api/v1/chat/stream 文本流接口相互独立。
    """

    logger.info(
        "收到 LangGraph 流式请求: %s",
        request.question
    )

    async def generate():

        try:
            # 1. 开始事件
            yield _sse_event(
                "start",
                {
                    "message": "开始处理",
                    "question": request.question
                }
            )

            # 2. 执行 LangGraph 异步流
            async for event in runner.astream_with_metadata(
                question=request.question,
                top_k=request.top_k,
                execute=request.execute,
                db_config_name=request.db_config_name,
                db_name=request.db_name,
                auto_repair=request.auto_repair,
                do_validate=request.do_validate,
                temperature=request.temperature,
                max_tokens=request.max_tokens
            ):

                event_type = event.get("type")

                # --------------------------------------------
                # 2.1 节点更新事件
                # --------------------------------------------
                if event_type == "node":

                    node_data = event.get("data") or {}
                    public_state = event.get("state") or {}

                    yield _sse_event(
                        "node",
                        {
                            "node": event.get("node"),
                            "step": event.get("step"),
                            "data": node_data,
                            "state": public_state
                        }
                    )

                    # SQL 生成或修复节点产生 SQL 时发送 SQL 事件。
                    if node_data.get("sql"):
                        yield _sse_event(
                            "sql",
                            {
                                "node": event.get("node"),
                                "sql": node_data.get("sql")
                            }
                        )

                    # 校验节点产生结果时发送校验事件。
                    if "validation" in node_data:
                        validation = (
                            node_data.get("validation") or {}
                        )

                        yield _sse_event(
                            "validation",
                            {
                                "valid": validation.get("valid"),
                                "errors": validation.get("errors", []),
                                "is_valid": node_data.get("is_valid")
                            }
                        )

                    # 修复节点产生修复历史时发送修复事件。
                    # if "repair_history" in node_data:
                    #     history = (
                    #         node_data.get("repair_history") or []
                    #     )

                    #     if history:
                    #         last_repair = history[-1]

                     #        yield _sse_event(
                     #            "repair",
                     #            {
                     #                "attempt": last_repair.get("attempt"),
                     #                "original_sql": last_repair.get(
                     #                    "original_sql"
                     #                ),
                     #                "fixed_sql": last_repair.get(
                     #                     "fixed_sql"
                     #                ),
                     #                "success": last_repair.get("success"),
                     #                "error": last_repair.get("error")
                     #            }
                     #        )
                    # 只有当前节点确实是 repair 时才发送修复事件。
                                        # 只有当前节点确实是 repair 时才发送修复事件。
                    if event.get("node") == "repair":
                        history = node_data.get("repair_history") or []

                        if history:
                            last_repair = history[-1]

                            yield _sse_event(
                                "repair",
                                {
                                    "attempt": last_repair.get("attempt"),
                                    "original_sql": last_repair.get("original_sql"),
                                    "fixed_sql": last_repair.get("fixed_sql"),
                                    "syntax_valid": last_repair.get("syntax_valid"),
                                    "is_valid": last_repair.get("is_valid"),
                                    "error": last_repair.get("error")
                                }
                            )
                    # 执行节点产生 execution 时发送执行结果。
                    if "execution" in node_data:
                        execution = (
                            node_data.get("execution") or {}
                        )

                        yield _sse_event(
                            "result",
                            {
                                "success": execution.get("success"),
                                # "skipped": execution.get("skipped"),
                                "columns": execution.get("columns", []),
                                "row_count": execution.get("row_count"),
                                # "data": execution.get("result", []),
                                "data": execution.get("rows", []),
                                "error": execution.get("error")
                            }
                        )

                # --------------------------------------------
                # 2.2 工作流完成事件
                # --------------------------------------------
                elif event_type == "complete":

                    final_result = event.get("result") or {}

                    yield _sse_event(
                        "complete",
                        {
                            "success": final_result.get("success"),
                            "question": final_result.get("question"),
                            "sql": final_result.get("sql"),
                            "is_valid": final_result.get("is_valid"),
                            "validation_status": final_result.get(
                                "validation_status"
                            ),
                            "repair_attempts": final_result.get(
                                "repair_attempts", 0
                            ),
                            "execution": final_result.get("execution"),
                            "error": final_result.get("error"),
                            "result": final_result
                        }
                    )

            # 3. 异步迭代正常结束后发送 done。
            yield "event: done\ndata: [DONE]\n\n"

        except Exception:

            logger.exception(
                "LangGraph 节点级流式执行失败"
            )

            yield _sse_event(
                "error",
                {
                    "code": "WORKFLOW_ERROR",
                    "message": "工作流执行失败"
                    # "error": str(exc)
                }
            )

            # done 只表示 SSE 数据流结束，不表示业务成功。
            yield "event: done\ndata: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )
```

#### 5.3.3 事件处理说明

路由不直接调用 Agent、RepairAgent 或数据库服务，所有业务执行都通过 GraphRunner 完成。

节点级事件的主要数据来源如下：

| 事件         | 数据来源                                  |
| ------------ | ----------------------------------------- |
| `node`       | Runner 累计前的节点更新及累计后的公开状态 |
| `sql`        | SQL 生成节点或修复节点的状态更新          |
| `validation` | 校验节点的 `validation`                   |
| `repair`     | 修复节点的 `repair_history`               |
| `result`     | 执行节点的 `execution`                    |
| `complete`   | Runner 在异步迭代正常结束后生成的最终结果 |
| `error`      | 路由捕获的执行异常                        |

这里不再通过 `event["is_complete"]` 判断是否结束，也不调用 Runner 的私有 `_build_result()` 方法。

### 5.4 修改 `main.py` 注册流式路由

#### 5.4.1 修改原则

本节只增加节点级 SSE 路由注册，不重写前四节已经完成的 FastAPI 入口。

必须保留以下接口：

| 路径                           | 功能                  | 本节处理 |
| ------------------------------ | --------------------- | -------- |
| `/health`                      | 存活检查              | 保留     |
| `/ready`                       | 就绪检查              | 保留     |
| `/api/v1/chat`                 | 同步接口              | 保留     |
| `/api/v1/chat/stream`          | 第五章文本流式接口    | 保留     |
| `/api/v1/chat/workflow/stream` | 第七章节点级 SSE 接口 | 新增     |

#### 5.4.2 修改代码

在现有 `apps/api/main.py` 的导入部分增加：

```python
from .routes.stream import router as workflow_stream_router
```

在 `app.add_middleware(...)` 之后增加：

```python
# 注册第七章新增的 LangGraph 节点级 SSE 路由。
app.include_router(workflow_stream_router)
```

其余代码沿用前四节已经验证的 `main.py`。修改后的完整代码如下：

```python
# -*- coding: utf-8 -*-
"""
ChatBI FastAPI 应用入口

同步 Chat 接口通过 ChatBIGraphRunner 调用 LangGraph 工作流。
第五章文本流式接口继续保留。
节点级 LangGraph SSE 由 routes/stream.py 提供。
"""

import logging
import time

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from .dependencies import (
    get_graph_runner_instance,
    get_pipeline
)

from .models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    TableInfo,
    ValidationResult
)

from .routes.stream import router as workflow_stream_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)

logger = logging.getLogger("chatbi.api")


app = FastAPI(
    title="ChatBI API",
    description="企业级 ChatBI Text2SQL 服务",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册节点级 LangGraph SSE 路由
app.include_router(workflow_stream_router)

@app.get(
    "/health",
    response_model=HealthResponse
)
def health() -> HealthResponse:
    """
    存活检查。

    只确认 FastAPI 进程可以响应，不初始化 RAG、Embedding 和 LLM。
    """
    return HealthResponse(
        status="UP",
        service="chatbi",
        version="1.0.0"
    )


@app.get("/ready")
def ready(
    runner=Depends(get_graph_runner_instance)
):
    """
    就绪检查。

    能够获取 GraphRunner，说明 Runner 初始化过程已完成。
    但这不等于已经检查 MySQL、LLM 等全部外部依赖的连通性。
    """
    return {
        "status": "READY",
        "workflow": "langgraph"
    }


@app.post(
    "/api/v1/chat",
    response_model=ChatResponse
)
def chat(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance)
) -> ChatResponse:
    """同步 ChatBI 接口。"""

    start_time = time.time()

    logger.info(
        "收到 ChatBI 请求: %s",
        request.question
    )

    try:
        result = runner.run(
            question=request.question,
            top_k=request.top_k,
            execute=request.execute,
            db_config_name=request.db_config_name,
            db_name=request.db_name,
            auto_repair=request.auto_repair,
            do_validate=request.do_validate,
            temperature=request.temperature,
            max_tokens=request.max_tokens
        )

        elapsed = time.time() - start_time

        logger.info(
            "ChatBI 请求完成, elapsed=%.3fs, "
            "success=%s, current_step=%s",
            elapsed,
            result.get("success"),
            result.get("current_step")
        )

        # -------------------------------
        # Validation 映射
        # -------------------------------
        validation_data = result.get("validation")
        validation_response = None

        if isinstance(validation_data, dict):
            validation_response = ValidationResult(
                valid=validation_data.get("valid", False),
                is_select=validation_data.get("is_select", False),
                is_safe=validation_data.get("is_safe", False),
                validation_level=validation_data.get(
                    "validation_level"
                ),
                errors=validation_data.get("errors") or [],
                sql_parsed=validation_data.get("sql_parsed"),
                explain=validation_data.get("explain"),
                execution=validation_data.get("execution")
            )

        # -------------------------------
        # Schema 表信息映射
        # -------------------------------
        tables_data = result.get("tables") or []

        tables_response = [
            TableInfo(
                database=table.get("database", ""),
                table=table.get("table", ""),
                table_comment=table.get("table_comment", ""),
                score=table.get("score"),
                columns=table.get("columns")
            )
            for table in tables_data
        ]

        # -------------------------------
        # 修复历史映射
        # -------------------------------
        repair_history = result.get("repair_history") or []
        repair_response = None

        if repair_history:
            repair_response = {
                "original_sql": repair_history[0].get(
                    "original_sql"
                ),
                "fixed_sql": repair_history[-1].get(
                    "fixed_sql"
                ),
                "attempts": result.get(
                    "repair_attempts",
                    len(repair_history)
                ),
                "is_valid": result.get("is_valid"),
                "repair_history": repair_history
            }

        # -------------------------------
        # ChatResponse
        # -------------------------------
        return ChatResponse(
            success=result.get("success", False),
            question=request.question,

            sql=result.get("sql"),
            sql_display=result.get("sql_display"),
            # 第六章 Pipeline.run() 当前未返回 sql_raw，
            # 因此这里不从不存在的键推断原始 LLM 响应。
            sql_raw=result.get("sql_raw"),

            is_valid=result.get("is_valid"),
            validation=validation_response,

            databases=result.get("databases") or [],
            primary_database=result.get("primary_database"),
            tables=tables_response,

            repair=repair_response,
            fixed_count=result.get("repair_attempts", 0),

            result=result.get("execution"),

            model=result.get("model"),
            usage=result.get("usage"),

            error=result.get("error"),
            elapsed=elapsed
        )

    except Exception as exc:
        logger.exception("ChatBI 请求失败")

        return ChatResponse(
            success=False,
            question=request.question,
            error=str(exc),
            elapsed=time.time() - start_time
        )


@app.post("/api/v1/chat/stream")
async def chat_stream(
    request: ChatRequest,
    pipeline=Depends(get_pipeline)
):
    """
    第五章已有的文本流式接口。

    该接口仍然使用 Pipeline.stream_run()，
    输出 SQL 生成阶段的模型文本，不是节点级 LangGraph SSE。
    """

    def generate():
        try:
            for chunk in pipeline.stream_run(
                question=request.question,
                top_k=(
                    request.top_k
                    if request.top_k is not None
                    else pipeline.top_k
                ),
                temperature=request.temperature,
                max_tokens=request.max_tokens
            ):
                yield f"data: {chunk}\n\n"

            yield "data: [DONE]\n\n"

        except Exception:
            logger.exception("文本流式请求失败")
            yield (
                "event: error\n"
                "data: 文本流式生成失败，请查看服务端日志\n\n"
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "apps.api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False
    )
```



#### 5.4.3 路由检查

修改完成后执行：

```bash
cd /data/chatbi
source venv/bin/activate

python - <<'PY'
from apps.api.main import app

print("FastAPI 注册的 API 路由：")

openapi = app.openapi()

for path, methods in openapi["paths"].items():
    if path.startswith("/api/v1/chat"):
        for method in methods:
            print(path, method.upper())

required_routes = {
    ("/api/v1/chat", "POST"),
    ("/api/v1/chat/stream", "POST"),
    ("/api/v1/chat/workflow/stream", "POST"),
}

actual_routes = set()

for path, methods in openapi["paths"].items():
    for method in methods:
        actual_routes.add((path, method.upper()))

missing = required_routes - actual_routes

assert not missing, (
    "缺少接口路由: {}".format(missing)
)

print()
print("同步接口和两种流式接口注册检查通过")
PY
```

预期至少能看到：

```text
FastAPI 注册的 API 路由：
/api/v1/chat/workflow/stream POST
/api/v1/chat POST
/api/v1/chat/stream POST

同步接口和两种流式接口注册检查通过
```

### 5.5 更新 `apps/api/routes/__init__.py`

创建或更新文件：`/data/chatbi/apps/api/routes/__init__.py`

内容：

```python
# -*- coding: utf-8 -*-
"""
ChatBI API 路由模块
"""
```

本文件只用于标识 Python 包，不在这里创建 FastAPI 应用，也不负责注册路由。

`apps/api/__init__.py` 沿用前四节已经完成的实现，不需要因为增加 SSE 路由而修改。

### 5.6 验证

本节验证分为四部分：

1. Python 语法和模块导入检查；
2. FastAPI 路由注册检查；
3. 原有文本流式接口回归测试；
4. 新增节点级 SSE 接口测试。

#### 5.6.1 语法检查

在项目根目录执行：

```bash
cd /data/chatbi
source venv/bin/activate

python -m py_compile \
    apps/api/main.py \
    apps/api/dependencies.py \
    apps/api/models.py \
    apps/api/routes/__init__.py \
    apps/api/routes/stream.py \
    apps/workflow/graph_runner.py \
    apps/workflow/pipeline.py
```

该命令没有输出且退出码为 0，表示语法检查通过。

#### 5.6.2 启动服务

建议统一从项目根目录启动，使用项目当前的 `apps.*` 导入路径：

```bash
cd /data/chatbi
source venv/bin/activate

uvicorn apps.api.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --reload
```

如果项目已经使用 `.env` 或其他配置管理方式，应继续沿用现有配置方式。

#### 5.6.3 使用 curl 验证节点级 SSE

另开一个终端执行：

```bash
cd /data/chatbi
source venv/bin/activate

curl -N -X POST \
    http://localhost:8000/api/v1/chat/workflow/stream \
    -H "Content-Type: application/json" \
    -d '{
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": false,
        "do_validate": true,
        "auto_repair": true
    }'
```

其中：

- `-N` 表示关闭 curl 输出缓冲，便于观察 SSE 事件。
- `execute=false` 表示只生成和校验 SQL，不执行查询。
- `auto_repair=true` 表示允许工作流在校验失败时尝试自动修复。

一次正常请求可能出现如下事件顺序：

```text
[opsadm@bd-node-06 chatbi]$ curl -N -X POST \
>     http://localhost:8000/api/v1/chat/workflow/stream \
>     -H "Content-Type: application/json" \
>     -d '{
>         "question": "统计每人项目管理的个数",
>         "top_k": 5,
>         "execute": false,
>         "do_validate": true,
>         "auto_repair": true
>     }'
event: start
data: {"message": "开始处理", "question": "统计每人项目管理的个数"}

event: node
data: {"node": "generate_sql", "step": "generate_sql", "data": ...}

event: sql
data: {"node": "generate_sql", "sql": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `proj_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;"}

event: node
data: {"node": "validate", "step": "validate", "data": ...}

event: validation
data: {"valid": true, "errors": [], "is_valid": true}

event: complete
data: {"success": true, "question": "统计每人项目管理的个数", "sql": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `proj_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;", "is_valid": true, "validation_status": "passed", "repair_attempts": 0, "execution": null, "error": null, "result": ...}

event: done
data: [DONE]
```

实际事件数量和顺序取决于工作流条件路由。

例如，初始 SQL 校验通过时，不会出现 `repair` 事件；校验失败并触发修复时，才会出现修复相关事件。

#### 5.6.4 更新 API 验证脚本

第五章实现的文本流式接口 `/api/v1/chat/stream` 在本章中继续保留。本节新增 LangGraph 节点级 SSE 接口 `/api/v1/chat/workflow/stream` 后，需要同时验证同步接口和两种流式接口，确认新旧接口能够共存。

检查当前项目的 `tests/` 目录后，发现尚不存在统一的 HTTP API 验证脚本 `verify_api.py`。因此，本节在 `tests/` 目录下新建该文件，而不是修改第五章中不存在的测试脚本。

验证脚本包含以下测试：

1. `test_health()`：验证健康检查接口 `/health`。
2. `test_ready()`：验证就绪检查接口 `/ready`。
3. `test_chat()`：验证同步 ChatBI 接口 `/api/v1/chat`。
4. `test_stream()`：验证第五章保留的文本流式接口 `/api/v1/chat/stream`。
6. `test_workflow_stream()`：验证本章新增的 LangGraph 节点级 SSE 接口 `/api/v1/chat/workflow/stream`。

其中，`test_chat()` 均不再传递 `max_repair_attempts`。当前 `ChatRequest` 模型没有该字段，最大修复次数由服务端 Pipeline 配置管理，不由单次 API 请求覆盖。

两种流式接口分别验证不同的功能，不能相互替代：

- `/api/v1/chat/stream`：第五章实现的 SQL 生成文本流式接口。
- `/api/v1/chat/workflow/stream`：本章实现的 LangGraph 节点级 SSE 接口。

完整验证脚本`tests/verify_api.py`如下。

```python
# -*- coding: utf-8 -*-
"""
ChatBI API 验证脚本

验证内容：

1. GET  /health
2. GET  /ready
3. POST /api/v1/chat
4. POST /api/v1/chat/stream
5. POST /api/v1/chat/workflow/stream

节点级 SSE 事件验证：
- start
- node
- complete
- done

运行方式：
    python tests/verify_api.py

前提：
    ChatBI FastAPI 服务已经启动。
"""

import json
import sys
import requests


# ============================================================
# API 配置
# ============================================================

BASE_URL = "http://localhost:8000"

HEALTH_URL = BASE_URL + "/health"
READY_URL = BASE_URL + "/ready"
CHAT_URL = BASE_URL + "/api/v1/chat"
TEXT_STREAM_URL = BASE_URL + "/api/v1/chat/stream"
WORKFLOW_STREAM_URL = BASE_URL + "/api/v1/chat/workflow/stream"

REQUEST_TIMEOUT = (10, 180)


# ============================================================
# 通用辅助函数
# ============================================================

def print_title(title):
    """输出测试标题。"""
    print("\n" + "=" * 60)
    print("测试: " + title)
    print("=" * 60)


def print_payload(payload):
    """输出请求参数。"""
    print(
        "请求:",
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False
        )
    )


def print_result(name, success):
    """输出单项测试结果。"""
    status = "通过" if success else "失败"
    print("{}: {}".format(name, status))


# ============================================================
# 1. 健康检查接口
# ============================================================

def test_health():
    """测试 /health 存活检查接口。"""

    print_title("健康检查接口 /health")

    try:
        resp = requests.get(
            HEALTH_URL,
            timeout=10
        )

        print("状态码:", resp.status_code)
        print("响应:", resp.text)

        if resp.status_code != 200:
            print("健康检查 HTTP 请求失败")
            return False

        result = resp.json()

        if result.get("status") != "UP":
            print("健康检查状态不是 UP")
            return False

        print("健康检查接口测试通过")
        return True

    except Exception as exc:
        print("健康检查请求失败:", exc)
        return False


# ============================================================
# 2. 就绪检查接口
# ============================================================

def test_ready():
    """测试 /ready 就绪检查接口。"""

    print_title("就绪检查接口 /ready")

    try:
        resp = requests.get(
            READY_URL,
            timeout=REQUEST_TIMEOUT
        )

        print("状态码:", resp.status_code)
        print("响应:", resp.text)

        if resp.status_code != 200:
            print("就绪检查 HTTP 请求失败")
            return False

        result = resp.json()

        if result.get("status") != "READY":
            print("就绪检查状态不是 READY")
            return False

        if result.get("workflow") != "langgraph":
            print("工作流类型不是 langgraph")
            return False

        print("就绪检查接口测试通过")
        return True

    except Exception as exc:
        print("就绪检查请求失败:", exc)
        return False


# ============================================================
# 3. 同步 ChatBI 接口
# ============================================================

def test_chat():
    """测试同步 ChatBI 接口。"""

    print_title("同步 ChatBI 接口")

    payload = {
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": False,
        "do_validate": True,
        "auto_repair": False
    }

    print_payload(payload)

    try:
        resp = requests.post(
            CHAT_URL,
            json=payload,
            timeout=REQUEST_TIMEOUT
        )

        print("状态码:", resp.status_code)

        if resp.status_code != 200:
            print("同步接口 HTTP 请求失败")
            print(resp.text[:1000])
            return False

        result = resp.json()

        print(
            "响应:",
            json.dumps(
                result,
                indent=2,
                ensure_ascii=False,
                default=str
            )[:3000]
        )

        if result.get("success") is not True:
            print(
                "同步接口业务执行失败:",
                result.get("error")
            )
            return False

        if not result.get("sql"):
            print("响应中没有生成 SQL")
            return False

        print("同步 ChatBI 接口测试通过")
        return True

    except Exception as exc:
        print("同步接口请求失败:", exc)
        return False


# ============================================================
# 4. 第五章文本流式接口
# ============================================================

def test_stream():
    """
    测试第五章已有的文本流式接口。

    接口：
        POST /api/v1/chat/stream

    该接口输出 SQL 生成阶段的模型文本，
    不属于 LangGraph 节点级 SSE 接口。
    """

    print_title("第五章文本流式接口")

    payload = {
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": False,
        "do_validate": True,
        "auto_repair": False
    }

    print_payload(payload)

    text_chunks = []
    received_done = False

    try:
        with requests.post(
            TEXT_STREAM_URL,
            json=payload,
            stream=True,
            timeout=REQUEST_TIMEOUT
        ) as resp:

            print("状态码:", resp.status_code)
            print(
                "Content-Type:",
                resp.headers.get("Content-Type")
            )

            if resp.status_code != 200:
                print("文本流式接口 HTTP 请求失败")
                print(resp.text[:1000])
                return False

            content_type = resp.headers.get(
                "Content-Type", ""
            )

            if "text/event-stream" not in content_type:
                print("响应类型不是 SSE")
                return False

            resp.encoding = "utf-8"

            for line in resp.iter_lines(
                decode_unicode=True
            ):

                if not line:
                    continue

                if not line.startswith("data: "):
                    continue

                data = line[6:]

                if data == "[DONE]":
                    received_done = True
                    print("收到文本流结束标记")
                    continue

                text_chunks.append(data)

                print(
                    "收到文本片段:",
                    data[:200]
                )

        print("文本片段数量:", len(text_chunks))

        if not received_done:
            print("未收到 [DONE] 结束标记")
            return False

        if not text_chunks:
            print("没有收到 SQL 生成文本")
            return False

        print("第五章文本流式接口测试通过")
        return True

    except Exception as exc:
        print("文本流式接口请求失败:", exc)
        return False


# ============================================================
# 5. 第七章 LangGraph 节点级 SSE 接口
# ============================================================

def test_workflow_stream():
    """
    测试 LangGraph 节点级 SSE 接口。

    接口：
        POST /api/v1/chat/workflow/stream

    必须验证：
        start
        node
        complete
        done
    """

    print_title("LangGraph 节点级流式接口")

    payload = {
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": False,
        "do_validate": True,
        "auto_repair": True
    }

    print_payload(payload)

    required_events = {
        "start",
        "node",
        "complete",
        "done"
    }

    events = set()

    event_count = 0
    current_event = None

    complete_data = None
    error_data = None

    try:
        with requests.post(
            WORKFLOW_STREAM_URL,
            json=payload,
            stream=True,
            timeout=REQUEST_TIMEOUT
        ) as resp:

            print("状态码:", resp.status_code)
            print(
                "Content-Type:",
                resp.headers.get("Content-Type")
            )

            if resp.status_code != 200:
                print("节点级流式接口 HTTP 请求失败")
                print(resp.text[:1000])
                return False

            content_type = resp.headers.get(
                "Content-Type", ""
            )

            if "text/event-stream" not in content_type:
                print("响应类型不是 SSE")
                return False

            resp.encoding = "utf-8"

            for line in resp.iter_lines(
                decode_unicode=True
            ):

                if not line:
                    current_event = None
                    continue

                if line.startswith("event: "):
                    current_event = line[7:].strip()
                    events.add(current_event)

                elif line.startswith("data: "):

                    raw_data = line[6:]
                    event_count += 1

                    if current_event == "complete":
                        try:
                            complete_data = json.loads(
                                raw_data
                            )
                        except json.JSONDecodeError:
                            print(
                                "complete 事件 JSON 解析失败"
                            )
                            return False

                    elif current_event == "error":
                        try:
                            error_data = json.loads(
                                raw_data
                            )
                        except json.JSONDecodeError:
                            error_data = raw_data

                    elif current_event == "done":
                        if raw_data != "[DONE]":
                            print(
                                "done 事件结束标记不正确:",
                                raw_data
                            )
                            return False

                    print(
                        "收到事件:",
                        current_event,
                        raw_data[:300]
                    )

            print("事件总数:", event_count)
            print("事件类型:", sorted(events))

            # 检查是否收到 error 事件。
            if error_data is not None:
                print("工作流发生异常:", error_data)
                return False

            # 检查必要事件是否全部收到。
            missing = required_events - events

            if missing:
                print("缺少必要事件:", missing)
                return False

            # 检查 complete 事件。
            if not isinstance(complete_data, dict):
                print("没有收到有效的 complete 事件")
                return False

            if complete_data.get("success") is not True:
                print(
                    "工作流未成功:",
                    complete_data.get("error")
                )
                return False

            if not complete_data.get("sql"):
                print("最终结果没有 SQL")
                return False

            print("LangGraph 节点级 SSE 接口测试通过")
            return True

    except Exception as exc:
        print("节点级 SSE 请求失败:", exc)
        return False


# ============================================================
# 6. 主测试入口
# ============================================================

def main():
    """执行全部 API 验证。"""

    print("\nChatBI API 验证开始")
    print("服务地址:", BASE_URL)

    results = []

    results.append(
        ("健康检查接口", test_health())
    )

    results.append(
        ("就绪检查接口", test_ready())
    )

    results.append(
        ("同步 ChatBI 接口", test_chat())
    )

    # 第五章已有的文本流式接口必须保留。
    results.append(
        ("第五章文本流式接口", test_stream())
    )

    # 第七章新增的节点级 SSE 接口。
    results.append(
        ("LangGraph 节点级 SSE 接口", test_workflow_stream())
    )

    print("\n" + "=" * 60)
    print("API 验证汇总")
    print("=" * 60)

    passed = 0

    for name, success in results:
        print_result(name, success)

        if success:
            passed += 1

    total = len(results)

    print("-" * 60)
    print("测试总数:", total)
    print("通过数量:", passed)
    print("失败数量:", total - passed)

    if passed == total:
        print("全部 API 验证通过")
        return 0

    print("部分 API 验证未通过")
    return 1


if __name__ == "__main__":
    sys.exit(main())

```

#### 5.6.5 执行验证

服务启动后，在另一个终端执行：

```bash
cd /data/chatbi
source venv/bin/activate

python -m py_compile tests/verify_api.py

python tests/verify_api.py
```

运行结果片段

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python tests/verify_api.py

ChatBI API 验证开始
服务地址: http://localhost:8000

============================================================
测试: 健康检查接口 /health
============================================================
状态码: 200
响应: {"status":"UP","service":"chatbi","version":"1.0.0"}
健康检查接口测试通过

============================================================
测试: 就绪检查接口 /ready
============================================================
状态码: 200
响应: {"status":"READY","workflow":"langgraph"}
就绪检查接口测试通过

============================================================
测试: 同步 ChatBI 接口
============================================================
请求: {
  "question": "统计每人项目管理的个数",
  "top_k": 5,
  "execute": false,
  "do_validate": true,
  "auto_repair": false
}
状态码: 200
响应: {
  "success": true,
  "question": "统计每人项目管理的个数",
  "sql": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `project_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;",
  "sql_display": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `project_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;",
  "sql_raw": null,
  "is_valid": true,
  "validation": {
    "valid": true,
    "is_select": true,
    "is_safe": true,
    "validation_level": "explain_passed",
    "errors": [],
    "sql_parsed": "SELECT `pm_id` AS `user_id`, COUNT(*) AS `project_count` FROM `smp`.`dms_hour_project_t` WHERE NOT `pm_id` IS NULL GROUP BY `pm_id`",
    "explain": {
      "valid": true,
      "error": null,
      "explain_result": ...
    },
    "execution": null
  },
  "databases": [
    "smp"
  ],
  "primary_database": "smp",
  "tables": [
    {
      "database": "smp",
      "table": "dms_project_his_t",
      "table_comment": "项目调整记录",
      "score": 0.5669986009597778,
      "columns": ...
同步 ChatBI 接口测试通过

============================================================
测试: 第五章文本流式接口
============================================================
请求: {
  "question": "统计每人项目管理的个数",
  "top_k": 5,
  "execute": false,
  "do_validate": true,
  "auto_repair": false
}
状态码: 200
Content-Type: text/event-stream; charset=utf-8
收到文本片段: ```
...
收到文本流结束标记
文本片段数量: 47
第五章文本流式接口测试通过

============================================================
测试: LangGraph 节点级流式接口
============================================================
请求: {
  "question": "统计每人项目管理的个数",
  "top_k": 5,
  "execute": false,
  "do_validate": true,
  "auto_repair": true
}
状态码: 200
Content-Type: text/event-stream; charset=utf-8
收到事件: start {"message": "开始处理", "question": "统计每人项目管理的个数"}
收到事件: node {"node": "generate_sql", "step": "generate_sql", "data": ...
收到事件: done [DONE]
事件总数: 7
事件类型: ['complete', 'done', 'node', 'sql', 'start', 'validation']
LangGraph 节点级 SSE 接口测试通过

============================================================
API 验证汇总
============================================================
健康检查接口: 通过
就绪检查接口: 通过
同步 ChatBI 接口: 通过
第五章文本流式接口: 通过
LangGraph 节点级 SSE 接口: 通过
------------------------------------------------------------
测试总数: 5
通过数量: 5
失败数量: 0
全部 API 验证通过
```

本节重点检查：

| 验证项目                       | 对应函数                 | 通过条件                      |
| ------------------------------ | ------------------------ | ----------------------------- |
| `/health`                      | `test_health()`          | HTTP 200，状态为 `UP`         |
| `/ready`                       | `test_ready()`           | HTTP 200，状态为 `READY`      |
| `/api/v1/chat`                 | `test_chat()`            | HTTP 200，业务成功且返回 SQL  |
| `/api/v1/chat/stream`          | `test_stream()`          | 收到文本片段和 `[DONE]`       |
| `/api/v1/chat/workflow/stream` | `test_workflow_stream()` | HTTP 200，Content-Type 为 SSE |
| `start`                        | `test_workflow_stream()` | 收到开始事件                  |
| `node`                         | `test_workflow_stream()` | 收到节点更新事件              |
| `complete`                     | `test_workflow_stream()` | 收到有效最终结果，业务成功    |
| `done`                         | `test_workflow_stream()` | 收到 `[DONE]` 结束标记        |

需要特别注意：测试问题如果初始 SQL 就校验通过，不会产生 `repair` 事件；如果 `execute=false`，执行结果节点也不会实际执行。因此，不能把每次请求都必须出现 `repair` 和 `result` 事件作为通过条件。

只有当语法检查、路由检查、原有接口回归测试和节点级 SSE 测试均实际执行成功后，才能记录本节验证完成。

## 6. 完整目录结构

本章完成后，与第六章结合的主要目录结构如下：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ tree -L 4 -I "pycache|venv|*.bak|__pycache__|*.pyc"
.
├── apps
│   ├── agent
│   │   ├── sql_repair_agent.py
│   │   └── text2sql_agent.py
│   ├── api
│   │   ├── dependencies.py
│   │   ├── __init__.py
│   │   ├── main.py
│   │   ├── models.py
│   │   └── routes
│   │       ├── __init__.py
│   │       └── stream.py
│   ├── __init__.py
│   ├── rag
│   │   ├── retrieval_service_2.py
│   │   ├── retrieval_service.py
│   │   └── retrieval_service_withsqlvalidator.py
│   ├── service
│   │   ├── chatbi_service_bypromptandsqlvalidator.py
│   │   ├── chatbi_service_byprompt.py
│   │   ├── chatbi_service.py
│   │   ├── config.py
│   │   ├── db_config.py
│   │   ├── __init__.py
│   │   ├── llm_deepseek.py
│   │   ├── llm_service.py
│   │   ├── mysql_service.py
│   │   ├── prompt_templates.py
│   │   ├── sql_validator.py
│   │   └── test_langgraph.py
│   ├── validator
│   │   └── sql_validator.py
│   └── workflow
│       ├── graph.py
│       ├── graph_runner.py
│       ├── __init__.py
│       ├── pipeline.py
│       └── state.py
├── config
├── from
├── import
├── knowledge
│   ├── metric
│   ├── schema
│   │   └── schema.json
│   └── sql_case
├── logs
├── scripts
│   ├── build_vector.py
│   ├── extract_schema.py
│   ├── test_bge.py
│   └── test_retrieval.py
├── test_env.py
├── tests
│   ├── run_all_tests.py
│   ├── test_api_repair_response.py
│   ├── test_graph_runner_execute.py
│   ├── test_graph_runner.py
│   ├── test_langgraph.py
│   ├── test_llm.py
│   ├── test_mysql_service.py
│   ├── test_pipeline.py
│   ├── test_repair_disabled.py
│   ├── test_repair_limit.py
│   ├── test_repair_scenario.py
│   ├── test_retrieval.py
│   ├── test_sql_repair_agent.py
│   ├── test_sql_repair_workflow.py
│   ├── test_sql_validator.py
│   ├── test_text2sql_agent.py
│   └── verify_api.py
└── vector
    ├── chatbi.index
    └── metadata.pkl
```

实际项目可能包含更多模块和测试文件。上面只列出本章涉及的主要文件，不要求删除项目中其他已有文件。

## 7. 常见问题与处理

### 7.1 GraphRunner 重复初始化

**问题现象：**每次请求 API 时，都重新加载 Embedding 模型、初始化 LLM 或创建新的 Pipeline。

**原因：**API 依赖没有统一使用缓存的 GraphRunner 实例，或者同步接口和节点级 SSE 接口分别创建了独立的 Runner。

**处理方法：**

检查 `apps/api/dependencies.py`，确认：

- `get_graph_runner()` 使用 `@lru_cache(maxsize=1)`；
- `get_graph_runner_instance()` 返回 `get_graph_runner()`；
- `get_pipeline()` 返回 `get_graph_runner().pipeline`。

三个接口应复用同一个 Runner 和 Pipeline 实例。

### 7.2 节点级 SSE 接口没有返回事件

**问题现象：**请求 `/api/v1/chat/workflow/stream` 后，没有收到预期的节点事件。

**检查方法：**

1. 检查 FastAPI 是否已经注册 `workflow_stream_router`。
2. 检查 `/api/v1/chat/workflow/stream` 是否能够正常访问。
3. 检查 GraphRunner 的 `astream_with_metadata()` 是否被调用。
4. 检查 `pipeline.app.astream()` 是否正常执行。
5. 查看服务端异常日志。

不要将第五章的 `/api/v1/chat/stream` 与本章节点级 SSE 接口混淆。

### 7.3 result 事件没有返回查询数据

**问题现象：**SQL 已经执行，但 SSE 的 result 事件没有返回查询数据。

**原因：**执行结果结构与 SSE 路由读取的字段不一致。

**处理方法：**

检查 `Text2SQLPipeline._execute_with_limit()` 的返回结构。当前执行结果使用：

- `rows`：查询数据；
- `columns`：字段信息；
- `row_count`：返回行数；
- `success`：执行状态；
- `error`：执行错误。

SSE 路由应从 `rows` 和 `columns` 中读取数据。

### 7.4 repair 事件重复出现

**问题现象：**一次 SQL 修复过程可能收到重复的 repair 事件。

**原因：**修复节点和后续校验节点都可能返回 `repair_history`。如果只根据是否存在 `repair_history` 判断，就可能重复触发 repair 事件。

**处理方法：**在 `apps/api/routes/stream.py` 中，根据当前 LangGraph 节点名称判断是否发送 repair 事件，只在当前节点为 `repair` 时发送。

### 7.5 execute 参数与 do_validate 参数冲突

**问题现象：**请求设置 `execute=true`，同时设置 `do_validate=false`。

**原因：**SQL 执行必须以校验通过为前提，不能跳过校验直接执行。

**处理方法：**同步接口通过 Pipeline 的参数校验拒绝该请求；节点级 SSE 接口也应在构建初始状态前执行相同检查。

### 7.6 SQL 校验通过但 SQL 执行失败

**问题现象：**SQL 已通过校验，但执行阶段仍然失败。

**原因：**SQL 校验和实际执行属于不同阶段。当前工作流校验阶段主要执行语法解析和数据库 EXPLAIN，不代表真实查询一定能够成功执行。

**处理方法：**

检查：

- SQLValidator 返回的 `validation_level`；
- 数据库连接配置；
- 实际执行阶段的错误信息；
- 数据库权限和 SQL 执行限制。

不能仅根据 `is_valid=true` 判断 SQL 已经执行成功。

## 8. 本章验收标准

本章完成后，应逐项检查以下内容。

### 8.1 FastAPI 应用与路由

| 验收项目         | 验收标准                                    |
| ---------------- | ------------------------------------------- |
| FastAPI 应用启动 | 服务能够正常启动                            |
| 健康检查         | `/health` 返回 HTTP 200                     |
| 就绪检查         | `/ready` 返回 HTTP 200                      |
| 同步 Chat 接口   | `/api/v1/chat` 能够正常访问                 |
| 文本流式接口     | `/api/v1/chat/stream` 保持第五章原有功能    |
| 节点级 SSE 接口  | `/api/v1/chat/workflow/stream` 能够正常访问 |

### 8.2 GraphRunner 与 Pipeline

| 验收项目           | 验收标准                                     |
| ------------------ | -------------------------------------------- |
| GraphRunner 初始化 | 能够正常创建 GraphRunner                     |
| Pipeline 初始化    | GraphRunner 内部存在 Pipeline 实例           |
| 工作流编译         | Pipeline 持有已编译的 `app`                  |
| Runner 单例        | 多次获取依赖时返回同一个 Runner              |
| Pipeline 复用      | `get_pipeline()` 返回 Runner 内部的 Pipeline |

### 8.3 工作流功能

| 验收项目   | 验收标准                                         |
| ---------- | ------------------------------------------------ |
| SQL 生成   | 工作流能够生成 SQL                               |
| SQL 校验   | 能够返回校验结果及校验级别                       |
| 自动修复   | 满足修复条件时能够进入 repair 节点               |
| 修复后校验 | 修复后的 SQL 能够重新进入校验节点                |
| SQL 执行   | 满足执行条件时能够执行 SQL 并返回结果            |
| 参数约束   | `execute=true` 且 `do_validate=false` 时拒绝请求 |

### 8.4 SSE 事件

| 验收项目        | 验收标准                                       |
| --------------- | ---------------------------------------------- |
| start 事件      | 请求开始时能够发送                             |
| node 事件       | 工作流节点执行时能够发送                       |
| sql 事件        | 生成或修复节点产生 SQL 时能够发送              |
| validation 事件 | 校验节点产生结果时能够发送                     |
| repair 事件     | 进入修复节点时能够发送，且不重复               |
| result 事件     | SQL 执行节点产生结果时能够返回 rows 和 columns |
| complete 事件   | 工作流正常结束后能够返回最终结果               |
| error 事件      | 工作流异常时能够返回统一错误信息               |
| done 事件       | SSE 数据流结束时能够返回 `[DONE]`              |

### 8.5 测试验收

执行第 5.6.4 节提供的 API 验证脚本。

所有测试项的执行情况必须以实际运行结果为准。测试失败时，应记录失败原因，不得将未执行的测试标记为通过。

需要注意：

1. 如果 SQL 初始校验通过，不要求必须出现 repair 事件。
2. 如果请求设置 `execute=false`，不要求必须出现 result 事件。
3. `done` 表示 SSE 数据流结束，不代表业务执行成功。
4. 业务成功还需要检查 complete 事件中的 `success`、SQL 和必要的执行结果。

## 9. 与下一章的衔接

第六章已经完成 Text2SQL 核心工作流，解决 SQL 生成、数据库校验、自动修复和执行的问题。

第七章在第六章基础上完成 FastAPI 接入和节点级流式输出，形成以下调用链：

```text
用户自然语言问题
       │
       ▼
     FastAPI
       │
       ▼
  ChatBIGraphRunner
       │
       ▼
 Text2SQLPipeline
       │
       ▼
    LangGraph
       │
       ├── SQL 生成
       ├── SQL 校验
       ├── SQL 修复
       └── SQL 执行
       │
       ▼
  原始 SQL 执行结果
       │
       ▼
   API / SSE 返回
```

本章返回的执行结果仍然是数据库查询得到的原始数据及其执行元信息，例如行数、列信息和数据记录。当前没有对结果进行自然语言总结、趋势分析、异常解释或业务洞察。

因此，下一章可以在不破坏现有 SQL 生成与执行链路的前提下，围绕查询结果继续扩展：

1. 统一查询结果的数据结构；
2. 处理列名、字段类型、空值和数据量限制；
3. 对原始结果进行必要的数据整理；
4. 引入结果分析能力，生成自然语言解释和业务结论；
5. 如有需要，再扩展工作流节点及 SSE 事件类型。

**第七章的边界是：可靠地调用工作流，并把工作流进度和原始查询结果传递给客户端。查询结果的分析与解释留到下一章实现。**







