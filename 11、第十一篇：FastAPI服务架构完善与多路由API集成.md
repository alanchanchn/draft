# 第十一篇 FastAPI 服务架构完善与多路由 API 集成

## 1. 本篇背景与改造范围

随着 ChatBI 项目逐步完成 Text2SQL、RAG 检索、SQL 校验与修复、LangGraph 工作流、查询结果分析和智能图表推荐，项目已经具备较为完整的业务执行能力。

目前，FastAPI 已经承担了对外 HTTP 服务入口的职责，并逐步形成了以下接口：

- 基础 Chat 接口；
- SQL 生成文本流式接口；
- LangGraph 工作流节点级 SSE 接口；
- 图表数据接口；
- 图表页面渲染接口；
- 图表处理 SSE 接口；
- 健康检查与就绪检查接口。

这些接口是在不同建设阶段逐步增加的。随着功能增多，应用入口文件也逐渐承担了过多职责：既负责 FastAPI 应用创建和路由注册，也负责 Chat 业务调用、响应模型转换以及流式响应生成。

### 1.1 本篇建设基础

本篇是在前十篇已经完成的能力上整理 FastAPI 服务层。各篇与本篇的关系如下。

| 前序章节 | 已完成的建设内容                                             | 本篇继承方式                                                 |
| -------- | ------------------------------------------------------------ | ------------------------------------------------------------ |
| 第五篇   | 基础 Chat API、同步调用和 `Pipeline.stream_run()` 文本流式输出 | 保留原有接口路径和文本流协议，将接口实现从应用入口迁移到独立路由模块 |
| 第六篇   | 基于 LangGraph 编排 SQL 生成、校验、修复和执行；建立 `state.py`、`graph.py`、`graph_runner.py`，并通过 GraphRunner 提供统一执行入口 | 继续使用 `ChatBIGraphRunner`，不在 API 层重新创建 Pipeline 或编译工作流 |
| 第七篇   | 将 LangGraph 工作流接入 FastAPI，增加节点级 SSE 路由         | 保留 `apps/api/routes/stream.py`、`astream_with_metadata()` 和既有 SSE 事件格式 |
| 第八篇   | 增加标准化查询结果 `result_dataset` 和结果分析能力           | 保留 Chat 响应中的结果集、分析内容及状态字段                 |
| 第九篇   | 增加图表推荐、图表数据转换、图表页面和图表 SSE               | 保留 `apps/api/routes/chart.py` 及其页面、数据、渲染和流式接口 |
| 第十篇   | 统一路径配置和 `apps.*` 包导入方式                           | 新路由放在 `apps/api/routes/` 下，继续使用 `config.paths` 和完整包导入 |

其中，第六篇是本篇架构的工作流基础：第五篇将传统 Pipeline 暴露为 API，第六篇建立 LangGraph 与 GraphRunner，第七篇再将工作流节点更新转换为 SSE。本篇只调整 FastAPI 的路由组织，不重复实现工作流。

### 1.2 当前 FastAPI 实现情况

当前实现的 API 目录为：

```text
apps/api/
├── main.py
├── models.py
├── dependencies.py
└── routes/
    ├── __init__.py
    ├── stream.py
    └── chart.py
```

当前代码已经实现了多类接口，但路由职责尚未完全拆分：

| 当前文件                    | 当前实现                                                     | 当前状态                          |
| --------------------------- | ------------------------------------------------------------ | --------------------------------- |
| `apps/api/main.py`          | 创建 FastAPI 应用、配置 CORS、注册现有路由、挂载静态资源、健康检查、同步 Chat、第五篇文本流 | 应用装配和业务路由混在同一文件    |
| `apps/api/routes/stream.py` | `POST /api/v1/chat/workflow/stream`                          | 已独立，负责 LangGraph 节点级 SSE |
| `apps/api/routes/chart.py`  | `/chart`、`/chart/data`、`/chart/render`、`/chart/stream`    | 已独立，负责图表页面及接口        |
| `apps/api/dependencies.py`  | 缓存 `ChatBIGraphRunner`，并从 Runner 获取 Pipeline          | 已有统一依赖注入能力              |
| `apps/api/models.py`        | `ChatRequest`、`ChatResponse` 及校验、表、分析和图表子模型   | 已覆盖当前 Chat API 的数据结构    |

本篇的主要改造是新增 `apps/api/routes/api_v1.py`，将 `main.py` 中的同步 Chat 和第五篇文本流接口迁移过去。

### 1.3 当前架构存在的问题

当前 `main.py` 同时承担应用入口和业务接口实现，存在以下问题：

1. **应用装配与业务处理耦合。** `main.py` 既创建 FastAPI 实例、注册路由和挂载静态资源，又处理 Chat 请求、调用 GraphRunner、组装复杂响应。
2. **标准 API 缺少独立路由模块。** 同步 Chat 和第五篇文本流接口仍直接定义在 `main.py`，与第七篇 `stream.py`、第九篇 `chart.py` 的组织方式不一致。
3. **响应映射逻辑集中在入口文件。** `ChatResponse` 的校验、表结构、修复历史、分析结果和图表推荐映射都写在 `main.py`，不利于维护。
4. **后续扩展时入口文件容易继续膨胀。** 新业务路由若继续写入 `main.py`，应用装配职责会进一步模糊。

### 1.4 本篇改造目标与非目标

本篇目标：

- 新增 `apps/api/routes/api_v1.py`，承载同步 Chat 和第五篇文本流接口。
- 将同步 Chat 的完整响应映射逻辑迁移到 `api_v1.py`，不丢失第五至第九篇累积的响应字段。
- 精简 `main.py`，使其只负责 FastAPI 应用装配、全局配置、路由注册、静态资源和健康检查。
- 保留 `dependencies.py` 的 GraphRunner/Pipeline 实例复用机制。
- 保留第七篇节点级 SSE 和第九篇图表路由的 URL、执行入口及事件协议。
- 增加标准业务路由的 Mock 单元测试，并执行已有 API 回归测试。

本篇不做以下工作：

- 不重构 `graph.py`、`graph_runner.py`、`state.py` 或 `pipeline.py`。
- 不改变 `ChatRequest`、`ChatResponse` 的既有字段契约。
- 不重新实现第七篇节点级 SSE 或第九篇图表功能。
- 不新增当前源码中尚未定义的独立 SQL Generate、SQL Validate、SQL Execute、SQL Explain HTTP 接口。
- 不在 API 层直接初始化 Agent、Validator、MySQLService 或 Pipeline。

## 2. FastAPI 服务架构设计

本篇的主要工作是整理 FastAPI 服务层：将应用创建与装配职责集中在 `main.py`，将标准 Chat 接口迁移到独立路由模块，并在保留前序章节已有工作流、流式接口和图表接口的基础上，形成职责清晰的多路由 API 架构。

本节按照“目录结构与变更范围—模块职责—整体架构—运行时调用关系—路由职责边界”的顺序展开。需要先明确几个设计原则：

- `main.py` 负责 FastAPI 应用创建、全局配置和路由注册，不直接处理 Chat 业务。
- 不同类型的 API 按照业务职责拆分到独立路由模块。
- 路由通过统一依赖注入机制获取 GraphRunner 或 Pipeline，不在请求处理函数中重复创建业务实例。
- 工作流执行仍由现有 GraphRunner、Pipeline 和 LangGraph Workflow 承担，本篇不重构底层工作流。
- 第五篇文本流、第七篇工作流节点级 SSE 和第九篇图表 SSE 保留各自的执行入口和数据协议。

### 2.1 目标目录结构

本篇完成后，API 目录调整为：

```text
apps/api/
├── main.py                  # FastAPI 应用装配入口
├── models.py                # 请求与响应数据模型
├── dependencies.py          # GraphRunner / Pipeline 依赖注入
└── routes/
    ├── __init__.py
    ├── api_v1.py             # 本篇新增：同步 Chat、文本流
    ├── stream.py             # 第七篇：工作流节点级 SSE
    └── chart.py              # 第九篇：图表页面及 API
```

本篇业务源码变更仅涉及 `apps/api/routes/api_v1.py`（新增）和 `apps/api/main.py`（修改）。此外新增测试文件 `tests/test_api_v1.py`，具体见 4.1 节文件改造清单。其他模块继续使用前序章节已完成的实现。

各文件的变更范围如下：

| 文件                                 | 本篇操作 | 说明                                                         |
| ------------------------------------ | -------- | ------------------------------------------------------------ |
| `apps/api/main.py`                   | 修改     | 将同步 Chat 和第五篇文本流接口迁出；保留应用创建、全局配置、路由注册、静态资源和健康检查 |
| `apps/api/routes/api_v1.py`          | 新增     | 承载同步 Chat 和第五篇文本流接口                             |
| `apps/api/routes/stream.py`          | 保持不变 | 继续提供第七篇 LangGraph 工作流节点级 SSE                    |
| `apps/api/routes/chart.py`           | 保持不变 | 继续提供第九篇图表页面、数据、渲染和 SSE                     |
| `apps/api/models.py`                 | 保持不变 | 继续维护现有 API 请求、响应及嵌套数据模型                    |
| `apps/api/dependencies.py`           | 保持不变 | 继续统一提供并复用 GraphRunner 和 Pipeline                   |
| `apps/workflow/graph_runner.py`      | 保持不变 | 继续提供统一工作流执行入口                                   |
| `apps/workflow/pipeline.py`          | 保持不变 | 继续负责业务组件初始化和工作流执行管理                       |
| `apps/workflow/graph.py`、`state.py` | 保持不变 | 继续负责 LangGraph 工作流编排和状态定义                      |

本篇不重新实现前序章节的工作流、节点级 SSE 和图表功能，也不改变现有请求字段、响应字段及接口协议。

### 2.2 各模块职责划分

本篇完成后，FastAPI 服务不再由一个入口文件同时承担应用装配和多种业务接口处理，而是按照职责划分为应用装配、API 路由、API 数据模型、依赖注入和工作流执行等部分。

#### 2.2.1 整体分层结构

| 层次                   | 对应文件或模块                                               | 主要职责                                                     |
| ---------------------- | ------------------------------------------------------------ | ------------------------------------------------------------ |
| 应用装配层             | `apps/api/main.py`                                           | 创建 FastAPI 应用、配置中间件、注册路由、挂载静态资源，并提供健康检查和就绪检查接口 |
| API 路由层             | `apps/api/routes/api_v1.py`、`stream.py`、`chart.py`         | 分别处理标准 Chat、工作流节点级 SSE，以及图表页面和相关接口  |
| API 模型层             | `apps/api/models.py`                                         | 定义 API 请求模型、响应模型及相关嵌套数据结构                |
| 依赖注入层             | `apps/api/dependencies.py`                                   | 统一获取和复用 GraphRunner，并提供其内部持有的 Pipeline      |
| 工作流入口层           | `apps/workflow/graph_runner.py`                              | 提供统一的工作流执行入口，封装同步执行和节点级异步流式执行   |
| 工作流编排层           | `apps/workflow/pipeline.py`、`graph.py`、`state.py`          | 初始化业务组件、定义工作流状态、组织节点和条件边，并执行编译后的 LangGraph 工作流 |
| 底层业务组件与基础服务 | RAG、Text2SQL Agent、SQL Validator、SQL Repair Agent、MySQL Service、Result Analysis Agent、Chart Recommendation Agent | 分别承担检索、SQL 生成、校验、修复、数据库执行、结果分析和图表推荐等具体业务工作 |

#### 2.2.2 各模块职责与边界

**1. 应用装配层：组织 FastAPI 服务**

`main.py` 负责创建 FastAPI 应用实例，配置 CORS 等中间件，注册各个 Router，挂载静态资源，并提供 `/health` 和 `/ready` 接口。

它不再直接承担同步 Chat 和文本流式 Chat 的业务处理，也不负责组装完整的 `ChatResponse`。应用启动时完成路由注册后，运行期间的 HTTP 路由匹配由 FastAPI/Starlette 框架负责。

**2. API 路由层：处理具体 HTTP 接口**

不同类型的 API 分别由独立路由模块实现：

- `api_v1.py`：负责同步 Chat 和第五篇文本流式 Chat。
- `stream.py`：负责第七篇 LangGraph 工作流节点级 SSE。
- `chart.py`：负责第九篇图表页面、数据、渲染和 SSE。

各路由模块负责解析自身请求、获取所需依赖、调用相应业务入口并转换响应。路由模块之间不通过相互调用路由函数的方式共享业务逻辑。

**3. API 模型层：维护接口数据契约**

`models.py` 定义当前 API 使用的请求模型、响应模型及嵌套数据结构。

标准 Chat 路由使用其中的 `ChatRequest`、`ChatResponse` 等模型。健康检查接口也可以使用相应的健康检查响应模型。图表路由则根据各自接口返回 JSON、HTML 或 SSE 数据，不能仅因为它属于 API 路由层，就认为所有图表响应都必须经过 `models.py` 中的模型。

**4. 依赖注入层：统一提供业务执行实例**

`dependencies.py` 负责获取和复用 GraphRunner，并通过 Runner 提供其内部持有的 Pipeline。

当前实现中，`get_graph_runner()` 使用 `@lru_cache(maxsize=1)` 缓存 `ChatBIGraphRunner`；`get_pipeline()` 返回 `get_graph_runner().pipeline`，不会另外创建一套 Pipeline。

路由通过 FastAPI 的 `Depends` 声明所需依赖，由 FastAPI 在调用路由处理函数前解析依赖，从而避免在请求处理函数中重复初始化业务对象。

**5. 工作流执行层：完成 Text2SQL 业务处理**

`ChatBIGraphRunner` 是 API 服务层与工作流执行层之间的统一执行入口。

`Text2SQLPipeline` 负责初始化业务组件、创建和编译 LangGraph 工作流，并提供 Pipeline 执行能力。LangGraph Workflow 根据定义的节点和条件边组织实际业务执行过程。底层业务组件完成检索、SQL 生成、校验、修复、数据库执行、结果分析和图表推荐等具体工作。

从业务执行职责来看，需要执行工作流的请求通常经过以下层次：

1. API 路由层接收请求，并负责响应转换；
2. FastAPI 依赖注入机制从 `dependencies.py` 获取所需执行实例；
3. GraphRunner 对外提供工作流执行入口；
4. Pipeline 初始化业务组件并管理 LangGraph Workflow；
5. 工作流节点根据流程定义调用底层业务组件。

这描述的是工作流类请求的执行关系，并不表示所有 API 请求都必须经过完整的 Text2SQL 工作流。例如，健康检查接口不需要调用 GraphRunner。

### 2.3 FastAPI 整体架构

#### 2.3.1 整体架构图

整体架构图用于说明 ChatBI 服务由哪些部分组成，以及项目代码与 FastAPI 框架之间如何协作。这里需要区分两类内容：

- **ChatBI 项目代码**：包括 `main.py`、各个路由模块、数据模型、依赖注入和工作流实现。
- **FastAPI / Starlette 框架能力**：包括 FastAPI 应用实例、Router 注册接口，以及运行期间的 HTTP 路由匹配与分发机制。

其中，`main.py` 创建并配置 FastAPI 应用，通过 `include_router()` 注册项目路由模块中的 Router；客户端请求到达应用后，由框架根据请求路径和 HTTP 方法匹配相应路由，再调用对应处理函数。路由分发机制属于框架能力，不是 ChatBI 项目中单独实现的 Python 文件。

```mermaid
flowchart TB
    Client["客户端<br/>Browser / React / Vue / Postman / 第三方系统"]

    subgraph ProjectAPI["ChatBI API 项目代码"]
        direction TB
        Main["apps/api/main.py<br/>应用创建、配置与路由注册"]

        subgraph Routes["API 路由实现"]
            direction LR
            Chat["routes/api_v1.py<br/>同步 Chat / 文本流"]
            Stream["routes/stream.py<br/>LangGraph 节点级 SSE"]
            Chart["routes/chart.py<br/>图表页面与接口"]
        end

        Models["apps/api/models.py<br/>请求与响应模型"]
        Health["健康检查接口<br/>/health 与 /ready"]
    end

    subgraph Framework["FastAPI / Starlette 框架能力"]
        direction TB
        App["FastAPI Application<br/>应用实例"]
        Router["Starlette Router<br/>HTTP 路由匹配与分发"]
    end

    Dep["apps/api/dependencies.py<br/>统一依赖注入"]

    subgraph Workflow["工作流业务层"]
        direction TB
        Runner["ChatBIGraphRunner<br/>统一执行入口"]
        Pipeline["Text2SQLPipeline<br/>业务组件初始化与流程管理"]
        Graph["LangGraph Workflow<br/>节点与条件边编排"]
        Runner --> Pipeline
        Pipeline --> Graph
    end

    subgraph Business["底层业务组件与基础服务"]
        direction TB
        Retrieval["RAG 检索"]
        Generate["Text2SQL Agent"]
        Validator["SQL Validator"]
        Repair["SQL Repair Agent"]
        Execute["MySQL Service"]
        Analysis["Result Analysis Agent"]
        Recommend["Chart Recommendation Agent"]
    end

    Main -->|"创建和配置"| App
    Main -.->|"include_router 注册"| Chat
    Main -.->|"include_router 注册"| Stream
    Main -.->|"include_router 注册"| Chart
    Main -->|"定义"| Health

    Client --> App
    App --> Router

    Router --> Chat
    Router --> Stream
    Router --> Chart
    Router --> Health

    Chat -.->|"使用请求与响应模型"| Models

    Chat --> Dep
    Stream --> Dep
    Chart --> Dep

    Dep --> Runner
    Graph --> Business
```

上图示例可能因环境不同而显示有差异，下面补充同样含义表达的图片。

![ChatBI与FastAPI架构流程图](D:\chatBI\chatbi搭建过程文档\实现过程文档\稿件\ChatBI与FastAPI架构流程图.png)



**架构图说明：**

1. **应用创建与装配：** `main.py` 创建 FastAPI 应用，完成中间件配置、静态资源挂载和路由注册，并定义 `/health`、`/ready` 接口。
2. **路由注册：** `main.py` 通过 `include_router()` 将 `api_v1.py`、`stream.py` 和 `chart.py` 中定义的 Router 注册到 FastAPI 应用。虚线表示注册关系，不表示运行期间的业务调用。
3. **HTTP 路由分发：** 客户端请求进入 FastAPI 应用后，由框架的 Router 根据请求路径和 HTTP 方法匹配路由，并调用对应处理函数。该分发机制由 FastAPI/Starlette 提供，不由 `main.py` 实现。
4. **路由与数据模型：** 标准 Chat 接口使用 `models.py` 中定义的请求和响应模型；图表路由根据自身接口返回 JSON、HTML 或 SSE 数据。
5. **依赖注入：** 需要工作流执行能力的路由通过 `dependencies.py` 获取统一的 GraphRunner 实例。第五篇文本流接口还通过 `get_pipeline()` 获取 Runner 内部持有的 Pipeline。
6. **工作流执行：** GraphRunner 对外提供统一的工作流执行入口；Pipeline 负责业务组件初始化和工作流管理；LangGraph Workflow 根据节点和条件边组织业务执行。
7. **底层业务组件：** 工作流节点根据业务流程调用相应组件，完成检索、SQL 生成、校验、修复、数据库执行、结果分析和图表推荐等任务。

需要注意：

- 图中的实线表示主要请求分发或业务执行关系；虚线表示路由注册或模型使用关系。
- `main.py` 与 FastAPI/Starlette 的路由分发机制职责不同：前者负责应用初始化和路由注册，后者负责运行期间的 HTTP 请求匹配与分发。
- `Pipeline` 与 LangGraph Workflow 不是两个需要由 API 路由分别调用的独立业务入口。Pipeline 负责初始化业务组件、创建和管理工作流；GraphRunner 持有 Pipeline 并对外提供执行入口。
- `Graph` 指向业务组件集合，表示工作流节点会根据流程定义调用相应组件，不代表每次请求都会依次执行全部组件。
- `models.py` 主要维护 API 数据契约，不代表所有路由都必须直接使用其中的模型。
- 业务组件之间的具体调用顺序和条件关系，以 LangGraph 工作流的节点及条件边实现为准。

#### 2.3.2 整体架构图与请求执行时序的区别

整体架构图展示系统组成、职责分层和主要依赖关系，不等同于某一次 HTTP 请求的完整执行时序。

例如：

- 应用初始化时，`main.py` 创建应用并注册 Router，不会因此执行 Text2SQL 工作流。
- 客户端请求到达后，FastAPI/Starlette 根据已注册的路由信息进行匹配，不会再次执行 `main.py`。
- 路由声明依赖后，由 FastAPI 在调用处理函数前解析依赖；不同路由使用的业务执行方法并不完全相同。
- 工作流启动后，LangGraph 根据节点和条件边决定实际执行哪些业务组件。

因此，整体架构用于说明“系统由什么组成、模块如何关联”；下一节则按运行阶段说明“请求实际如何经过这些模块”。

### 2.4 核心模块之间的调用关系

本节按照应用初始化、HTTP 请求处理、依赖注入和工作流内部执行四个阶段，说明各模块在运行时如何协作。

#### 2.4.1 应用初始化阶段

应用初始化阶段由 `main.py` 负责。它创建 FastAPI 应用实例，配置中间件、挂载静态资源、注册各个 Router，并定义健康检查和就绪检查接口。

```mermaid
%%{init: {
  "theme": "neutral",
  "themeVariables": {
    "fontSize": "20px"
  },
  "flowchart": {
    "nodeSpacing": 20,
    "rankSpacing": 40,
    "htmlLabels": true,
    "useMaxWidth": false
  }
}}%%
flowchart TD
    A["加载 FastAPI 应用入口"] --> B["导入 apps.api.main"]
    B --> C["创建 FastAPI 应用实例"]
    C --> D["配置 CORS 等中间件"]
    D --> E["挂载静态资源"]
    E --> F["注册 api_v1_router"]
    F --> G["注册 workflow_stream_router"]
    G --> H["注册 chart_router"]
    H --> I["定义 /health 与 /ready"]
    I --> J["应用初始化完成"]
```

这一阶段完成服务初始化和路由装配，不执行具体的 Text2SQL 业务请求。其中：

- `api_v1_router` 对应标准 Chat 和第五篇文本流式 Chat。
- `workflow_stream_router` 对应第七篇工作流节点级 SSE。
- `chart_router` 对应第九篇图表页面及相关 API。
- `/health` 和 `/ready` 由 `main.py` 定义，不需要额外拆分为独立路由文件。

应用初始化完成后，FastAPI/Starlette 使用已经注册的路由信息处理后续客户端请求。

#### 2.4.2 HTTP 请求处理阶段

客户端发送请求后，FastAPI/Starlette 根据请求路径和 HTTP 方法匹配对应路由。`main.py` 不参与每次请求的业务转发。

以同步 Chat 接口为例，其主要处理过程如下：

```mermaid
sequenceDiagram
    participant C as 客户端
    participant F as FastAPI / Starlette
    participant D as dependencies.py
    participant R as api_v1.py
    participant G as ChatBIGraphRunner
    participant P as Text2SQLPipeline
    participant W as LangGraph Workflow

    C->>F: POST /api/v1/chat
    F->>D: 解析 Depends 依赖
    D-->>F: 返回缓存的 GraphRunner
    F->>R: 调用 Chat 处理函数并注入 runner
    R->>G: runner.run(question, options)
    G->>P: 调用 Pipeline 执行方法
    P->>W: 执行已编译工作流
    W-->>P: 返回最终工作流状态
    P-->>G: 返回业务结果
    G-->>R: 返回工作流结果
    R->>R: 映射 ChatResponse 字段
    R-->>C: 返回 JSON 响应
```

同步 Chat 请求的主要步骤如下：

1. 客户端向 `/api/v1/chat` 发送请求。
2. FastAPI/Starlette 根据请求路径和 HTTP 方法匹配 `api_v1.py` 中定义的处理函数。
3. 在调用处理函数前，FastAPI 根据 `Depends` 声明解析依赖，获取 GraphRunner。
4. FastAPI 将解析得到的 GraphRunner 注入路由处理函数。
5. `api_v1.py` 调用 `runner.run()`，将请求参数传递给工作流执行入口。
6. GraphRunner 调用其内部的 Pipeline，Pipeline 执行编译后的 LangGraph 工作流。
7. 工作流返回业务结果，路由根据现有响应契约映射字段并返回 `ChatResponse`。

这里需要特别区分：

- `main.py`：应用初始化阶段创建应用并注册路由。
- FastAPI/Starlette：应用运行期间匹配 HTTP 请求并分发到路由处理函数。
- `api_v1.py` 等路由模块：执行具体接口处理逻辑。

因此，请求处理时序中不应将 `main.py` 画成每次请求都必须经过的业务处理节点。

#### 2.4.3 依赖注入与工作流实例复用

当前项目通过 `apps/api/dependencies.py` 统一管理 GraphRunner 和 Pipeline 的获取。路由通过 FastAPI 的 `Depends` 声明所需依赖，不直接创建 `ChatBIGraphRunner` 或 `Text2SQLPipeline`。

其中：

- `get_graph_runner_instance()` 用于获取 GraphRunner。
- `get_pipeline()` 返回 GraphRunner 内部持有的 Pipeline。
- `get_graph_runner()` 使用 `@lru_cache(maxsize=1)` 缓存 GraphRunner，避免重复初始化工作流实例。

因此，同步 Chat、工作流节点级 SSE 和第五篇文本流虽然可以通过不同的依赖入口获取执行对象，但最终复用同一个 GraphRunner 及其内部 Pipeline。

完整依赖关系、缓存机制和首次创建及后续复用的调用过程，见 **3.3 GraphRunner 与 Pipeline 的复用关系** 和 **3.4 依赖注入调用流程**。

#### 2.4.4 工作流内部执行关系

路由获得工作流执行实例后，具体业务执行由 GraphRunner、Pipeline 和 LangGraph Workflow 协作完成。它们之间的关系如下：

```mermaid
flowchart LR
    Runner["ChatBIGraphRunner"] --> Pipeline["Text2SQLPipeline"]
    Pipeline --> Graph["LangGraph Workflow"]

    Graph --- RAG["RAG 检索"]
    Graph --- Agent["Text2SQL Agent"]
    Graph --- Validator["SQL Validator"]
    Graph --- Repair["SQL Repair Agent"]
    Graph --- MySQL["MySQL Service"]
    Graph --- Analysis["Result Analysis Agent"]
    Graph --- ChartAgent["Chart Recommendation Agent"]
```

这一关系可以概括为：

1. GraphRunner 持有 Text2SQLPipeline，并向 API 路由提供统一的执行入口。
2. Text2SQLPipeline 负责初始化业务组件，并创建、编译 LangGraph 工作流。
3. LangGraph Workflow 根据定义的节点和条件边组织业务执行。
4. 工作流节点在执行过程中调用相应的业务组件，完成具体处理。

图中的无箭头连线表示工作流与底层组件之间的关联，不表示固定的执行顺序。实际执行哪些组件、组件以何种顺序执行，取决于工作流节点和条件边的控制逻辑；并非每次请求都会执行全部组件。

### 2.5 不同路由的职责边界

前面介绍了应用装配、路由分发和工作流执行关系。本节进一步聚焦 API 路由本身：当前项目的接口按照用途分为标准 Chat、工作流节点级 SSE 和图表接口。它们可能复用同一个 GraphRunner 或 Pipeline，但执行入口、推送内容和返回协议并不相同。

#### 2.5.1 路由职责划分

| 路由模块    | 接口类型         | 主要职责                                                     | 返回形式     |
| ----------- | ---------------- | ------------------------------------------------------------ | ------------ |
| `api_v1.py` | 同步 Chat        | 调用 GraphRunner 执行工作流，并映射完整 Chat 响应            | JSON         |
| `api_v1.py` | 文本流式 Chat    | 调用 Pipeline 的 `stream_run()`，逐步推送文本片段            | 文本流 SSE   |
| `stream.py` | 工作流节点级 SSE | 调用 GraphRunner 的 `astream_with_metadata()`，将节点更新转换为 SSE 事件 | 节点级 SSE   |
| `chart.py`  | 图表页面         | 返回图表页面                                                 | HTML         |
| `chart.py`  | 图表数据         | 执行工作流并返回图表相关数据                                 | JSON         |
| `chart.py`  | 图表渲染         | 根据工作流结果生成图表页面                                   | HTML         |
| `chart.py`  | 图表 SSE         | 将图表处理过程和结果转换为流式事件                           | 图表事件 SSE |

各路由模块的职责边界如下：

- `api_v1.py` 面向标准 Chat 请求，提供同步 JSON 响应和第五篇文本片段流。
- `stream.py` 面向工作流执行过程，向客户端推送 LangGraph 节点级事件。
- `chart.py` 面向图表展示，提供页面、数据、渲染和图表处理过程的 SSE 接口。

这些路由模块各自负责 HTTP 接口层的请求和响应处理，不意味着它们拥有彼此独立的工作流实现。

#### 2.5.2 三类流式接口的区别

当前项目存在三类流式接口。虽然它们都采用 Server-Sent Events（SSE），但执行入口、推送内容和事件语义不同，不能将它们合并成同一种流式实现。

| 对比项   | 第五篇文本流               | 第七篇工作流节点 SSE                          | 第九篇图表 SSE                |
| -------- | -------------------------- | --------------------------------------------- | ----------------------------- |
| 请求路径 | `POST /api/v1/chat/stream` | `POST /api/v1/chat/workflow/stream`           | `GET /chart/stream`           |
| 路由文件 | `api_v1.py`                | `stream.py`                                   | `chart.py`                    |
| 执行对象 | `Text2SQLPipeline`         | `ChatBIGraphRunner`                           | 以 `chart.py` 当前实现为准    |
| 执行方法 | `stream_run()`             | `astream_with_metadata()`                     | 以 `chart.py` 当前实现为准    |
| 推送内容 | SQL 生成阶段的文本片段     | 工作流节点、SQL、校验、修复、执行和完成等事件 | 图表处理状态及图表结果        |
| 结束表达 | `data: [DONE]`             | `event: done`                                 | 根据图表 SSE 实现发送结束事件 |

三类接口的具体区别如下。

**1. 第五篇文本流式 Chat**

第五篇文本流式 Chat 通过 `Pipeline.stream_run()` 获取文本片段，并以 SSE 形式逐步推送给客户端。该接口主要用于文本内容的增量输出，结束时发送 `[DONE]`。

**2. 第七篇工作流节点级 SSE**

第七篇工作流节点级 SSE 通过 `ChatBIGraphRunner.astream_with_metadata()` 获取工作流节点更新，再由 `stream.py` 转换为 SSE 事件。

当前实现涉及的事件包括：

- `start`：工作流开始。
- `node`：工作流节点更新。
- `sql`：SQL 信息。
- `validation`：SQL 校验结果。
- `repair`：SQL 修复信息。
- `result`：执行结果。
- `complete`：工作流完成。
- `error`：执行异常。
- `done`：SSE 流结束。

需要区分 `complete` 和 `done`：

- `complete` 表示工作流业务执行完成，其数据中包含业务成功状态等信息。
- `done` 表示 SSE 流结束，本身不代表业务执行成功。

因此，客户端判断业务执行是否成功时，应读取 `complete` 事件中的 `success` 等业务字段，不能仅凭收到 `done` 事件就认为业务成功。

**3. 第九篇图表 SSE**

第九篇图表 SSE 由 `chart.py` 实现，负责将图表处理过程中的状态和结果转换为 SSE 事件并推送给客户端。

该接口的具体执行对象、调用方法和事件负载以 `apps/api/routes/chart.py` 当前实现为准。本篇不修改图表 SSE 的执行逻辑和事件协议，只负责将其 Router 注册到统一 FastAPI 应用，并验证接口能够正常访问。

因此，三类流式接口虽然都采用 SSE，但各自的执行入口和业务语义保持独立，不能将第五篇文本流、第七篇工作流节点级 SSE 和第九篇图表 SSE 混为同一种接口。

#### 2.5.3 不同接口的执行路径

下面的流程图对比同步 Chat、两类 Chat 流式接口和图表 SSE 的主要执行入口及返回形式：



```mermaid
flowchart TD
    Request["客户端 HTTP 请求"]
    Type{"接口类型"}

    Chat["POST /api/v1/chat"]
    Text["POST /api/v1/chat/stream"]
    Workflow["POST /api/v1/chat/workflow/stream"]
    Chart["GET /chart/stream"]

    RunnerRun["ChatBIGraphRunner.run()"]
    PipelineStream["Text2SQLPipeline.stream_run()"]
    RunnerStream["ChatBIGraphRunner.astream_with_metadata()"]
    ChartRouteHandler["chart.py 图表 SSE 处理逻辑"]

    JSON["ChatResponse JSON"]
    TextSSE["文本片段 SSE"]
    NodeSSE["工作流节点级 SSE"]
    ChartSSE["图表事件 SSE"]

    Request --> Type

    Type -->|"同步 Chat"| Chat
    Type -->|"文本流式 Chat"| Text
    Type -->|"工作流节点级流式"| Workflow
    Type -->|"图表流式"| Chart

    Chat --> RunnerRun
    RunnerRun --> JSON

    Text --> PipelineStream
    PipelineStream --> TextSSE

    Workflow --> RunnerStream
    RunnerStream --> NodeSSE

    Chart --> ChartRouteHandler
    ChartRouteHandler --> ChartSSE
```

上图用于比较同步 Chat、第五篇文本流、第七篇工作流节点级 SSE 和第九篇图表 SSE 的接口职责及主要处理路径。

其中，同步 Chat、第五篇文本流和第七篇工作流节点级 SSE 的执行入口已由本篇及前序章节明确；第九篇图表 SSE 的内部执行细节以 `chart.py` 当前实现为准，因此图中只展示其路由处理职责，不指定具体 GraphRunner 方法。

`chart.py` 还包含独立的图表页面、数据和模板渲染接口，这些接口分别返回 HTML 或 JSON，不属于图中展示的图表 SSE 路径。

## 3. API 模型与依赖注入设计

本节主要说明 FastAPI 服务层使用的请求与响应模型，以及 API 路由如何通过依赖注入机制获取和复用工作流执行对象。

本篇的工作重点是调整 API 路由组织方式，不改变现有请求参数、响应字段和工作流执行机制。因此，本节涉及的 `models.py` 和 `dependencies.py` 均沿用前序章节已经实现的内容，不进行额外重构。

### 3.1 请求模型与响应模型

当前 `apps/api/models.py` 已定义本篇 API 所需的请求模型和响应模型。

#### 3.1.1 ChatRequest 请求模型

下表根据当前 `apps/api/models.py` 中的 `ChatRequest` 定义整理，字段类型、默认值和约束以该文件的实际源码为准。

| 字段               | 类型             | 默认值或约束                    | 用途                                         |
| ------------------ | ---------------- | ------------------------------- | -------------------------------------------- |
| `question`         | `str`            | 必填，1～2000 字符              | 用户自然语言问题                             |
| `top_k`            | `Optional[int]`  | 默认 `None`；显式传入时为 1～20 | Schema 检索数量；未传时使用服务端配置        |
| `execute`          | `bool`           | 默认 `False`                    | 是否执行通过校验的 SQL                       |
| `do_validate`      | `bool`           | 默认 `True`                     | 是否执行 SQL 校验                            |
| `auto_repair`      | `Optional[bool]` | 默认 `None`                     | 是否启用 SQL 自动修复；未传时使用服务端配置  |
| `db_config_name`   | `Optional[str]`  | 默认 `None`                     | 数据库连接配置名称                           |
| `db_name`          | `Optional[str]`  | 默认 `None`                     | 指定数据库名称                               |
| `temperature`      | `float`          | 默认 `0.3`，范围 0～1           | LLM 温度参数                                 |
| `max_tokens`       | `int`            | 默认 `2000`，范围 100～8000     | LLM 最大输出 Token 数                        |
| `result_limit`     | `int`            | 默认 `100`，范围 1～1000        | 查询结果最大返回行数                         |
| `analysis_enabled` | `bool`           | 默认 `True`                     | 是否启用结果分析                             |
| `chart_enabled`    | `bool`           | 默认 `True`                     | 是否启用图表推荐，实际执行还受工作流条件约束 |

需要注意，部分字段使用 `Optional` 类型，并不意味着它们在工作流执行过程中始终保持空值。

例如：

- `top_k` 默认值为 `None`，表示客户端没有显式指定 Schema 检索数量，实际使用值由服务端配置决定。
- `auto_repair` 默认值为 `None`，表示客户端没有显式指定是否启用自动修复，实际行为由服务端配置决定。
- 当客户端显式传入这些参数时，则按照请求参数进行处理。

因此，请求模型负责定义客户端可以提交的参数及其约束，具体执行参数的确定仍由后续工作流执行逻辑负责。

#### 3.1.2 ChatResponse 响应模型

`ChatResponse` 用于统一封装同步 Chat 接口的处理结果。响应内容并不是对 LangGraph 工作流状态的直接透传，而是由 API 路由根据 GraphRunner 返回的工作流结果进行字段提取、数据转换和响应对象构建。

当前同步 Chat 接口涉及的主要响应字段及映射原则如下：

| 响应字段               | 映射原则                                                     |
| ---------------------- | ------------------------------------------------------------ |
| `success`              | 从工作流结果字典中读取本次业务执行状态                       |
| `sql`                  | 从工作流结果字典中读取生成的 SQL                             |
| `sql_display`          | 从工作流结果字典中读取用于展示的 SQL                         |
| `sql_raw`              | 从工作流结果字典中读取；当前结果未提供时保留为 `None`        |
| `is_valid`             | 从工作流结果中读取 SQL 校验状态                              |
| `validation`           | 将工作流结果中的校验信息映射为 `ValidationResult`            |
| `databases`            | 从工作流结果中读取涉及的数据库信息                           |
| `primary_database`     | 从工作流结果中读取主要数据库信息                             |
| `tables`               | 将工作流结果中的表信息列表映射为 `TableInfo` 列表            |
| `repair`               | 根据 `repair_history` 构建修复摘要，并保留完整修复历史       |
| `fixed_count`          | 使用工作流结果中的 `repair_attempts`，缺省为 `0`             |
| `result`               | 根据工作流结果中的 `execution` 构建执行结果，并通过 `normalize_value()` 标准化特殊数据类型 |
| `result_dataset`       | 返回标准化查询数据集，供后续结果分析和图表处理使用           |
| `analysis`             | 将工作流结果中的分析信息映射为 `AnalysisResult`              |
| `analysis_status`      | 从工作流结果中读取分析处理状态                               |
| `analysis_error`       | 从工作流结果中读取分析过程中的错误信息                       |
| `chart_recommendation` | 将图表推荐信息及内部 `chart` 配置映射为对应 Pydantic 模型    |
| `chart_status`         | 从工作流结果中读取图表推荐处理状态                           |
| `chart_error`          | 从工作流结果中读取图表推荐过程中的错误信息                   |
| `model`                | 返回本次请求使用的模型信息                                   |
| `usage`                | 返回模型 Token 使用情况                                      |
| `error`                | 返回工作流或请求处理过程中的错误信息                         |
| `elapsed`              | 返回本次 API 请求的处理耗时                                  |

在响应映射过程中，需要特别区分以下几组字段：

**1.** `result` **与** `result_dataset`

两者虽然都与 SQL 查询结果有关，但承担的职责不同：

- `result`：对应 SQL 执行结果，保留执行结果对象及其相关信息。
- `result_dataset`：对应标准化后的查询数据集，为后续结果分析和图表处理提供统一的数据结构。

不能因为两者存在数据关联，就在路由迁移时删除其中一个字段。

**2.** `repair` **与** `fixed_count`

两者分别表示修复摘要和修复次数：

- `repair`：根据 `repair_history` 构建修复摘要，并保留完整修复历史。
- `repair.fixed_sql`：取 `repair_history` 最后一条记录中的 `fixed_sql`，表示最后一次修复尝试生成的 SQL。
- `repair.attempts`：优先使用工作流结果中的 `repair_attempts`；由于当前代码使用 `or` 进行回退，当 `repair_attempts` 为 `None` 或 `0` 时，会使用 `repair_history` 的记录数量。
- `fixed_count`：使用工作流结果中的 `repair_attempts`；当该值为 `None` 或 `0` 时，按 `0` 处理。

需要注意，`repair.attempts` 和 `fixed_count` 对 `repair_attempts=0` 的处理方式不同：前者会回退为修复历史记录数量，后者保留为 `0`。这是当前代码中两处表达式的实际行为。如果工作流结果同时出现 `repair_attempts=0` 和非空 `repair_history`，两个字段可能出现数值不一致的情况。

因此，`repair` 主要用于展示修复过程，`fixed_count` 用于表示修复次数，二者不能代替最终 SQL 和校验状态。

**3.** `analysis` **与** `analysis_status`

两者分别表示分析结果和分析处理状态：

- `analysis`：保存结果分析产生的业务内容。
- `analysis_status`：描述分析处理过程的状态。
- `analysis_error`：记录分析过程中的错误信息。

同样，`chart_recommendation`、`chart_status` 和 `chart_error` 也分别承担图表推荐结果、处理状态和错误信息的表达职责。

需要注意，`analysis.usage` 和 `chart_recommendation.usage` 当前采用不同的处理方式：

- `analysis.usage`：从分析结果中读取后直接传入响应模型，按原值透传。
- `chart_recommendation.usage`：通过 `normalize_value()` 进行标准化，以兼容图表推荐节点可能返回的非 JSON 原生类型。

两者的处理方式以当前路由代码为准。若后续需要统一，应作为独立代码变更处理。

本篇将同步 Chat 接口从 `main.py` 迁移到 `api_v1.py` 时，必须完整保留原有 `ChatResponse` 的字段映射逻辑。

### 3.2 ChatResponse 映射原则

在 API 服务层中，GraphRunner 负责执行工作流并返回业务结果，API 路由负责将工作流结果转换为对外响应。

两者之间的关系如下：

```mermaid
flowchart TD
    A["客户端 ChatRequest"]
    B["api_v1.py"]
    C["ChatBIGraphRunner.run()"]
    D["LangGraph Workflow"]
    E["工作流结果字典"]
    F["API 路由结果映射"]
    G["ChatResponse"]
    H["客户端 JSON 响应"]

    A --> B
    B --> C
    C --> D
    D --> E
    E --> F
    F --> G
    G --> H
```

具体处理过程如下：

1. 客户端提交 `ChatRequest`，FastAPI 根据请求模型完成参数解析和校验。
2. `api_v1.py` 获取 GraphRunner 依赖，并调用 `runner.run()` 执行工作流。
3. GraphRunner 将执行请求交给内部 Pipeline，Pipeline 执行编译后的 LangGraph Workflow。
4. 工作流执行完成后，返回包含 SQL、校验、修复、执行、分析和图表推荐等信息的结果字典。
5. `api_v1.py` 根据现有字段映射规则提取工作流结果，并完成嵌套 Pydantic 模型转换和特殊数据类型标准化。
6. 路由构建 `ChatResponse`，由 FastAPI 将其序列化为 JSON 响应返回客户端。

三个模块职责边界：

| 模块                                        | 主要职责                                    |
| ------------------------------------------- | ------------------------------------------- |
| GraphRunner / Pipeline / LangGraph Workflow | 负责工作流执行并产生业务结果                |
| `api_v1.py`                                 | 负责调用工作流、提取结果字段及构建 API 响应 |
| `models.py`                                 | 负责定义请求和响应的数据结构及字段约束      |

因此，`ChatResponse` 是 API 服务层对内部工作流结果的统一封装。内部工作流状态与对外 API 响应之间通过路由映射逻辑衔接，二者不要求采用完全相同的数据结构。

本篇进行路由迁移时，重点是将原有映射逻辑完整迁移到 `api_v1.py`。

### 3.3 GraphRunner 与 Pipeline 的复用关系

当前 `apps/api/dependencies.py` 通过 `@lru_cache(maxsize=1)` 缓存 `ChatBIGraphRunner` 实例，并通过 GraphRunner 内部持有的 `pipeline` 属性提供 Pipeline。

其中，`get_graph_runner()` 负责获取 GraphRunner；`get_pipeline()` 不会单独创建新的 Pipeline，而是返回`get_graph_runner().pipeline`，因此，API 路由虽然可以通过不同的依赖入口获取 GraphRunner 或 Pipeline，但最终使用的是同一个 GraphRunner 实例及其内部持有的 Pipeline。

依赖关系如下：

```mermaid
%%{init: {
  "theme": "neutral",
  "themeVariables": {
    "fontSize": "18px"
  },
  "flowchart": {
    "nodeSpacing": 50,
    "rankSpacing": 60,
    "htmlLabels": true,
    "useMaxWidth": false
  }
}}%%
flowchart TD
    A["API 路由"]

    B["get_graph_runner_instance()"]
    C["get_graph_runner()"]
    D["@lru_cache(maxsize=1)"]
    E["ChatBIGraphRunner"]
    F["runner.pipeline"]
    G["Text2SQLPipeline"]

    H["get_pipeline()"]

    A --> B
    B --> C
    C --> D
    D --> E
    E --> F
    F --> G

    A --> H
    H --> C
    H --> F
```

图中包含两个依赖入口：

**1. GraphRunner 依赖入口**

`get_graph_runner_instance()` 是供 FastAPI `Depends` 使用的 GraphRunner 依赖入口。它通过 `get_graph_runner()` 获取缓存的 `ChatBIGraphRunner` 实例。

同步 Chat 和工作流节点级 SSE 等需要使用 GraphRunner 执行能力的路由，通过该入口获取工作流执行对象。

**2. Pipeline 依赖入口**

`get_pipeline()` 用于兼容已有的 Pipeline 调用方式。第五篇文本流式 Chat 通过该入口获取 Pipeline，并调用 `stream_run()` 执行文本流式处理。该函数返回的是 `get_graph_runner().pipeline`，而不是重新实例化一个 `Text2SQLPipeline`。

因此，两种依赖入口的最终关系为：

- `get_graph_runner_instance()` 返回 GraphRunner。
- `get_pipeline()` 返回该 GraphRunner 内部持有的 Pipeline。
- GraphRunner 和 Pipeline 不会因为不同路由分别声明依赖而被重复初始化。

通过这一设计，API 路由可以根据自身业务需要获取不同层次的工作流执行对象，同时保持底层业务组件和工作流实例的统一复用。

### 3.4 依赖注入调用流程

FastAPI 使用 `Depends` 声明路由所需的依赖对象。路由函数不负责直接创建 GraphRunner 或 Pipeline，而是由 FastAPI 在调用路由处理函数之前解析依赖。

以 GraphRunner 依赖为例，调用流程如下：

```mermaid
%%{init: {
  "theme": "neutral",
  "themeVariables": {
    "fontSize": "17px"
  },
  "sequence": {
    "actorMargin": 60,
    "messageMargin": 40,
    "noteMargin": 20
  }
}}%%
sequenceDiagram
    participant API as API 路由
    participant DI as dependencies.py
    participant Cache as lru_cache
    participant Runner as ChatBIGraphRunner
    participant Pipeline as Text2SQLPipeline

    API->>DI: Depends(get_graph_runner_instance)
    DI->>Cache: get_graph_runner()

    alt 首次调用
        Cache->>Runner: 创建 ChatBIGraphRunner
        Runner->>Pipeline: 初始化 Text2SQLPipeline
        Pipeline-->>Runner: 返回 Pipeline 实例
        Runner-->>Cache: 返回 Runner 实例
    else 后续调用
        Cache->>Cache: 命中缓存
    end

    Cache-->>DI: 返回 Runner 实例
    DI-->>API: 注入 Runner
```

该流程分为两个阶段：

**1. 首次调用：创建并缓存实例**

当某个路由首次通过 `Depends` 获取 GraphRunner 时：

1. FastAPI 调用 `get_graph_runner_instance()` 解析依赖。
2. 依赖函数调用 `get_graph_runner()`。
3. 由于缓存中尚不存在实例，`@lru_cache(maxsize=1)` 对应的函数执行创建逻辑。
4. 创建 `ChatBIGraphRunner`，并初始化其内部的 `Text2SQLPipeline`。
5. 创建完成后，将 GraphRunner 实例缓存起来。
6. 依赖函数返回 GraphRunner，FastAPI 将其注入路由处理函数。

**2. 后续调用：复用缓存实例**

后续路由再次获取 GraphRunner 时：

1. FastAPI 再次解析路由依赖。
2. 依赖函数再次调用 `get_graph_runner()`。
3. 缓存命中，直接返回之前创建的 GraphRunner。
4. FastAPI 将该实例注入当前路由处理函数。

此时不会重新创建 GraphRunner，也不会重新初始化其内部的 Pipeline。

需要注意，依赖注入和业务对象创建是两个不同的概念：

- **依赖声明**：路由通过 `Depends` 声明需要使用的对象。
- **依赖解析**：FastAPI 在调用路由处理函数之前执行依赖函数。
- **实例复用**：`dependencies.py` 通过 `@lru_cache(maxsize=1)` 缓存 GraphRunner。
- **业务执行**：路由获取 GraphRunner 或 Pipeline 后，再调用相应的工作流执行方法。

因此，路由函数中不应直接执行 `ChatBIGraphRunner()` 或 `Text2SQLPipeline()`。否则会绕过统一的依赖获取和缓存机制，可能导致重复初始化工作流对象及底层业务组件。

本篇不修改 `apps/api/dependencies.py`，继续沿用现有依赖注入和实例复用机制。路由拆分只调整 API 处理逻辑的组织位置，不改变 GraphRunner、Pipeline 的创建方式及工作流执行机制。

通过上述设计，API 请求模型、响应模型、依赖注入和工作流执行之间形成清晰的职责边界，为后续 API 路由实现和应用入口整合提供统一基础。

## 4. FastAPI 路由拆分实施

本节在第二节确定的架构设计和第三节定义的依赖注入关系基础上，将标准业务路由从 FastAPI 应用入口中拆分出来。

本次改造只调整 API 层的模块组织，具体来说：

- 新增 `apps/api/routes/api_v1.py`，承载同步 Chat 和第五篇文本流接口。
- 修改 `apps/api/main.py`，移除其中的标准业务路由实现，改为注册各个独立 Router。
- 保留第七篇工作流节点级 SSE 和第九篇图表接口，不将它们迁移到 `api_v1.py`。
- 不重构 GraphRunner、Pipeline 和 LangGraph 工作流。

### 4.1 文件改造清单

| 文件                        | 操作   | 变更内容                                               |
| --------------------------- | ------ | ------------------------------------------------------ |
| `apps/api/routes/api_v1.py` | 新增   | 放置同步 Chat 和第五篇文本流路由                       |
| `apps/api/main.py`          | 修改   | 删除同步 Chat 和文本流业务实现，导入并注册各个 Router  |
| `tests/test_api_v1.py`      | 新增   | 使用 Mock Runner/Pipeline 测试标准业务路由             |
| `apps/api/models.py`        | 不修改 | 继续使用现有请求、响应及嵌套数据模型                   |
| `apps/api/dependencies.py`  | 不修改 | 继续使用现有 Runner 缓存和 Pipeline 复用机制           |
| `apps/api/routes/stream.py` | 不修改 | 保留第七篇 LangGraph 工作流节点级 SSE                  |
| `apps/api/routes/chart.py`  | 不修改 | 保留第九篇图表页面、数据、渲染和 SSE                   |
| `apps/workflow/`            | 不修改 | 保留现有 Pipeline、GraphRunner 和 LangGraph 工作流实现 |

本节的代码迁移遵循一个原则：**只调整路由代码的归属，不借路由拆分之机修改业务执行逻辑。**

例如，同步 Chat 原来调用 `runner.run()`，迁移后仍然调用该方法；第五篇文本流原来调用 `pipeline.stream_run()`，迁移后仍然使用该方法。

### 4.2 新增标准业务路由 `api_v1.py`

新增文件：`apps/api/routes/api_v1.py`，该模块统一管理标准业务 API，使用 `APIRouter(prefix="/api/v1")` 设置路由前缀。

本模块包含两个接口：

| 接口                       | 执行入口                | 职责                                   |
| -------------------------- | ----------------------- | -------------------------------------- |
| `POST /api/v1/chat`        | `runner.run()`          | 同步执行 ChatBI 工作流并返回结构化响应 |
| `POST /api/v1/chat/stream` | `pipeline.stream_run()` | 输出第五篇已有的 SQL 生成文本流        |

两个接口的依赖对象和执行方式不同：

- 同步 Chat 通过 `get_graph_runner_instance` 获取 GraphRunner。
- 文本流通过 `get_pipeline` 获取 GraphRunner 内部持有的 Pipeline。
- 两者均通过统一依赖注入获取业务对象，不在路由函数中创建 Runner 或 Pipeline。

#### 4.2.1 完整代码

文件`apps/api/routes/api_v1.py`：

```python

# -*- coding: utf-8 -*-

"""ChatBI 标准业务 API v1 路由。

负责：
1. 同步 Chat API；
2. 第五篇已有的 Pipeline 文本流式 API。

不负责创建 Pipeline 或编译 LangGraph。
"""

import logging
import time

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from apps.service.result_normalizer import normalize_value

from ..dependencies import get_graph_runner_instance, get_pipeline
from ..models import (
    AnalysisResult,
    ChartConfig,
    ChartRecommendationResult,
    ChatRequest,
    ChatResponse,
    TableInfo,
    ValidationResult,
)


logger = logging.getLogger("chatbi.api.v1")

router = APIRouter(prefix="/api/v1", tags=["api-v1"])


def encode_sse_data(chunk: str) -> str:
    """将文本片段编码为合法的 SSE data 事件。

    SSE 规定：一个事件中的多行 data 字段需要分别使用 data: 前缀。
    因此，不能直接将包含换行符的文本拼接到单个 data: 后面。

    空字符串不产生 SSE 事件。
    """

    if chunk == "":
        return ""

    normalized = chunk.replace("\r\n", "\n").replace("\r", "\n")

    return "".join(
        f"data: {line}\n"
        for line in normalized.split("\n")
    ) + "\n"


@router.post("/chat", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance),
) -> ChatResponse:
    """同步 ChatBI 接口。"""

    start_time = time.time()
    logger.info("收到 ChatBI 请求: %s", request.question)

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
            max_tokens=request.max_tokens,
            result_limit=request.result_limit,
            analysis_enabled=request.analysis_enabled,
            chart_enabled=request.chart_enabled,
        )

        elapsed = time.time() - start_time

        logger.info(
            "ChatBI 请求完成, elapsed=%.3fs, success=%s, current_step=%s",
            elapsed,
            result.get("success"),
            result.get("current_step"),
        )

        # Validation 映射
        validation_data = result.get("validation")
        validation_response = None

        if isinstance(validation_data, dict):
            validation_response = ValidationResult(
                valid=validation_data.get("valid", False),
                is_select=validation_data.get("is_select", False),
                is_safe=validation_data.get("is_safe", False),
                validation_level=validation_data.get("validation_level"),
                errors=validation_data.get("errors") or [],
                sql_parsed=validation_data.get("sql_parsed"),
                explain=validation_data.get("explain"),
                execution=validation_data.get("execution"),
            )

        # Schema 表信息映射
        tables_data = result.get("tables") or []
        tables_response = [
            TableInfo(
                database=table.get("database", ""),
                table=table.get("table", ""),
                table_comment=table.get("table_comment", ""),
                score=table.get("score"),
                columns=table.get("columns"),
            )
            for table in tables_data
        ]

        # 修复历史映射
        repair_history = result.get("repair_history") or []
        repair_response = None

        if repair_history:
            repair_response = {
                "original_sql": repair_history[0].get("original_sql"),
                "fixed_sql": repair_history[-1].get("fixed_sql"),
                "attempts": (
                    result.get("repair_attempts") or len(repair_history)
                ),
                "is_valid": result.get("is_valid"),
                "repair_history": repair_history,
            }

        # Result Analysis 映射
        analysis_data = result.get("analysis")
        analysis_response = None

        if isinstance(analysis_data, dict):
            analysis_response = AnalysisResult(
                success=analysis_data.get("success", False),
                skipped=analysis_data.get("skipped", False),
                content=analysis_data.get("content"),
                model=analysis_data.get("model"),
                usage=analysis_data.get("usage"),
                error=analysis_data.get("error"),
            )

        # Chart Recommendation 映射
        chart_data = result.get("chart_recommendation")
        chart_response = None

        if isinstance(chart_data, dict):
            config = chart_data.get("chart")
            chart_config = None

            if isinstance(config, dict):
                chart_config = ChartConfig(
                    chart_type=config.get("chart_type", "table"),
                    title=config.get("title") or "查询结果可视化",
                    x=config.get("x"),
                    y=config.get("y"),
                    reason=config.get("reason"),
                )

            chart_response = ChartRecommendationResult(
                success=bool(chart_data.get("success", False)),
                source=chart_data.get("source"),
                chart=chart_config,
                model=chart_data.get("model"),
                usage=normalize_value(chart_data.get("usage")),
                error=chart_data.get("error"),
            )

        return ChatResponse(
            success=result.get("success", False),
            question=request.question,
            sql=result.get("sql"),
            sql_display=result.get("sql_display"),
            # 当前工作流结果未提供 sql_raw 时，保留 None。
            sql_raw=result.get("sql_raw"),
            is_valid=result.get("is_valid"),
            validation=validation_response,
            databases=result.get("databases") or [],
            primary_database=result.get("primary_database"),
            tables=tables_response,
            repair=repair_response,
            fixed_count=result.get("repair_attempts") or 0,
            result=normalize_value(result.get("execution")),
            result_dataset=result.get("result_dataset"),
            analysis=analysis_response,
            analysis_status=result.get("analysis_status"),
            analysis_error=result.get("analysis_error"),
            chart_recommendation=chart_response,
            chart_status=result.get("chart_status"),
            chart_error=result.get("chart_error"),
            model=result.get("model"),
            usage=result.get("usage"),
            error=result.get("error"),
            elapsed=elapsed,
        )

    except Exception as exc:
        logger.exception("ChatBI 请求失败")

        return ChatResponse(
            success=False,
            question=request.question,
            error=str(exc),
            elapsed=time.time() - start_time,
        )


@router.post("/chat/stream")
async def chat_stream(
    request: ChatRequest,
    pipeline=Depends(get_pipeline),
):
    """第五篇已有的文本流式接口。

    该接口仍然使用 Pipeline.stream_run()，输出 SQL 生成阶段的模型文本。
    它不是第七篇的 LangGraph 工作流节点级 SSE。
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
                max_tokens=request.max_tokens,
            ):
                event_data = encode_sse_data(chunk)
                if event_data:
                    yield event_data

            # 只有正常完成时才发送结束标记。
            yield "data: [DONE]\n\n"

        except Exception:
            logger.exception("文本流式请求失败")

            # 异常后发送 error 事件，然后结束连接。
            # 不发送 [DONE]，避免客户端误判为正常完成。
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
            "X-Accel-Buffering": "no",
        },
    )
```

**SSE 文本片段编码说明：**

文本流中的每个 `chunk` 都需要按照 SSE 的 `data:` 字段格式进行编码。由于一个文本片段可能包含换行符，不能直接将整个片段拼接到单个 `data:` 后面。

本实现通过 `encode_sse_data()` 对文本片段进行处理：

1. 将不同形式的换行符统一为 `\n`。
2. 按换行符拆分文本。
3. 为每一行分别添加 `data:` 前缀。
4. 在事件末尾添加空行，标记当前 SSE 事件结束。
5. 空字符串不生成事件。

例如，原始文本片段：

```
第一行
第二行
```

编码后：

```
data: 第一行
data: 第二行
```

这样可以保证包含换行符的文本片段仍然符合 SSE 事件格式，客户端可以按照 SSE 规则读取多行 `data` 字段。

#### 4.2.2 同步 Chat 路由迁移说明

同步 Chat 是本次迁移中需要重点保持一致的部分。原实现位于 `main.py`，迁移后放入 `api_v1.py`。迁移时需要完整保留以下处理过程：

1. 记录请求开始时间。
2. 将 `ChatRequest` 中的业务参数传递给 `runner.run()`。
3. 获取工作流返回的结果字典。
4. 将结果字典中的嵌套数据映射为对应的 Pydantic 模型。
5. 构建完整的 `ChatResponse`。
6. 发生异常时记录日志，并返回失败响应。

其中，响应映射不能只保留 SQL 和执行结果。以下字段都属于原有响应契约的一部分：

- SQL 信息：`sql`、`sql_display`、`sql_raw`。
- 校验信息：`is_valid`、`validation`。
- Schema 信息：`databases`、`primary_database`、`tables`。
- 修复信息：`repair`、`fixed_count`。
- 查询结果：`result`、`result_dataset`。
- 分析信息：`analysis`、`analysis_status`、`analysis_error`。
- 图表信息：`chart_recommendation`、`chart_status`、`chart_error`。
- 其他信息：`model`、`usage`、`error`、`elapsed`。

需要特别区分：

- `result` 来源于工作流结果中的 `execution`，并通过 `normalize_value()` 进行标准化。
- `result_dataset` 从工作流结果中独立读取，不能用 `result` 替代。
- `analysis` 是分析结果对象，`analysis_status` 和 `analysis_error` 是独立状态字段。
- `repair` 是修复摘要及历史信息，`fixed_count` 是修复次数字段。

**异常响应说明：**

当前同步 Chat 路由在捕获业务执行异常后，会记录服务端日志，并返回 HTTP 200 状态码，同时在 `ChatResponse` 中设置 `success=false` 和 `error` 字段，用于表达本次业务处理失败。

异常分支仅显式设置 `success`、`question`、`error`、`elapsed`，其余字段使用 `ChatResponse` 模型中定义的默认值（如 `sql=None`、`validation=None`、`tables=[]` 等），以保持响应结构完整。

这是本篇当前实现保留的响应行为。客户端不能仅凭 HTTP 200 判断业务成功，而应结合响应中的 `success` 和 `error` 字段进行判断。

如果后续需要将业务异常改为 HTTP 5xx 响应，应作为独立的接口契约变更处理，并同步调整前端异常处理逻辑及相关测试。本篇不在路由拆分过程中改变这一行为。

#### 4.2.3 第五篇文本流路由迁移说明

第五篇文本流接口继续调用 `pipeline.stream_run(...)`，输出 SQL 生成阶段的模型文本片段，不是 LangGraph 工作流节点更新。

接口仍然使用 SSE 格式。每个文本片段是一个独立的 SSE 事件；流正常结束时，服务端再发送一个独立的 `data: [DONE]` 事件：

```
data: 文本片段

data: [DONE]
```

**1. 文本片段编码**

由于模型返回的一个 `chunk` 可能包含多个文本行，不能直接使用单个 `data:` 前缀拼接整个字符串。

本实现通过 `encode_sse_data()` 对文本片段进行编码，将换行后的每一行分别添加 `data:` 前缀，保证 SSE 事件结构正确。空字符串不产生额外事件。需要注意，当前实现只过滤完全空字符串；对于纯换行或其他纯空白字符组成的 chunk，不会执行额外过滤，而是按照 SSE 编码逻辑逐行添加 `data:` 前缀。客户端应根据实际接收到的事件内容处理空数据。

例如：

```
原始 chunk：
第一行
第二行

编码后的 SSE：
data: 第一行
data: 第二行
```

客户端应按照 SSE 规范读取同一事件中的多个 `data` 字段，并还原对应文本内容。

如果原始 `chunk` 以换行符结尾，当前编码实现会保留末尾的空 `data:` 行。例如，`第一行\n` 会编码为：

```
data: 第一行
data: 
```

客户端按照 SSE 规范拼接同一事件中的多个 `data` 字段后，可以还原原始文本末尾的换行符。

**2. 正常结束与异常结束**

文本流接口采用不同的结束处理方式：

| 执行情况 | 服务端行为                                         | 客户端判断                                                  |
| -------- | -------------------------------------------------- | ----------------------------------------------------------- |
| 正常完成 | 发送 `data: [DONE]`，随后结束连接                  | 收到 `[DONE]` 表示文本流正常结束                            |
| 发生异常 | 发送 `event: error`，随后结束连接，不发送 `[DONE]` | 收到 `error` 事件表示本次流式处理失败，连接关闭表示传输结束 |

因此，异常后连接关闭不能被解释为正常完成。客户端应先检查是否收到 `error` 事件，再判断连接结束状态，不能将连接关闭本身视为业务成功。

**3. 其他迁移约束**

- 继续使用 `get_pipeline()` 获取 Pipeline。
- `top_k` 显式传入时使用请求值；未传入时使用 `pipeline.top_k`。
- 继续传递 `temperature` 和 `max_tokens`。
- 正常结束时保留 `[DONE]` 标记。
- 异常时发送 `error` 事件，不发送 `[DONE]`。

因此，三个流式接口仍然保持各自的执行边界：

| 接口             | 执行入口                         | 输出内容                   |
| ---------------- | -------------------------------- | -------------------------- |
| 第五篇文本流     | `pipeline.stream_run()`          | SQL 生成阶段的模型文本     |
| 第七篇工作流 SSE | `runner.astream_with_metadata()` | LangGraph 工作流节点级事件 |
| 第九篇图表 SSE   | 以 `chart.py` 当前实现为准       | 图表处理过程及最终图表数据 |

### 4.3 修改应用入口 `main.py`

完成标准业务路由迁移后，`main.py` 不再直接实现同步 Chat 和文本流接口。它只负责 FastAPI 应用的创建和装配，包括：

1. 配置日志。
2. 创建 FastAPI 应用实例。
3. 配置 CORS 中间件。
4. 注册标准业务、工作流 SSE 和图表 Router。
5. 挂载静态资源。
6. 提供健康检查和就绪检查接口。
7. 保留 Uvicorn 启动入口。

#### 4.3.1 需要迁移或删除的内容

| 原有内容                             | 调整方式                        | 调整原因                         |
| ------------------------------------ | ------------------------------- | -------------------------------- |
| 同步 Chat 路由函数                   | 删除，迁移至 `api_v1.py`        | 将标准业务接口从应用入口中分离   |
| ChatResponse 结果映射                | 随同步 Chat 函数一起迁移        | 保持原有响应结构和转换逻辑       |
| 第五篇文本流路由函数                 | 删除，迁移至 `api_v1.py`        | 将文本流接口纳入标准业务路由模块 |
| `time` 等仅供 Chat 使用的导入        | 删除或按剩余用途保留            | 清理不再使用的依赖               |
| `StreamingResponse`                  | 如果 `main.py` 不再使用，则删除 | 避免保留无用导入                 |
| `normalize_value` 和 Chat 子模型导入 | 如果 `main.py` 不再使用，则删除 | 响应映射已经迁移                 |
| CORS 中间件                          | 保留                            | 属于应用级配置                   |
| 静态资源挂载                         | 保留                            | 属于应用级资源配置               |
| `/health`、`/ready`                  | 保留                            | 属于应用运行状态检查             |
| Uvicorn 启动入口                     | 保留                            | 维持现有启动方式                 |

#### 4.3.2 修改后的 `main.py`

文件`apps/api/main.py`：

```python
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
```

**说明：** 上述 `main.py` 展示的是路由拆分后的应用入口组织方式。实际替换项目文件时，CORS 默认来源、静态目录变量、健康检查响应字段以及启动参数，应与项目当前 `main.py` 保持一致。

**日志配置说明：**

日志基础配置由 `main.py` 统一完成，通过 `logging.basicConfig()` 设置日志级别和输出格式。`api_v1.py` 等路由模块只通过 `logging.getLogger()` 获取各自的模块级 logger，不重复配置全局日志。这样可以避免不同路由模块分别设置日志基础配置，保持应用内日志配置的一致性。

#### 4.3.3 Router 注册关系

`main.py` 通过 `include_router()` 注册各路由模块：

```python
app.include_router(api_v1_router)
app.include_router(workflow_stream_router)
app.include_router(chart_router)
```

这里需要区分两个阶段：

- **应用初始化阶段：** `main.py` 导入路由模块，并通过 `include_router()` 将 Router 注册到 FastAPI 应用。
- **HTTP 请求处理阶段：** 请求进入应用后，由 FastAPI/Starlette 根据请求路径和 HTTP 方法匹配相应的路由处理函数。

`main.py` 不会在每次 HTTP 请求到达时再调用其他路由函数，也不负责在不同路由之间进行业务转发。

### 4.4 保持现有路由与业务模块不变

本次路由拆分只涉及 `api_v1.py` 和 `main.py`。其他模块继续使用已有实现，不在本节进行额外重构。

#### 4.4.1 `apps/api/dependencies.py`

本篇不修改。该模块继续承担 GraphRunner 和 Pipeline 的统一依赖提供职责。按照当前设计：

- `get_graph_runner()` 使用 `@lru_cache(maxsize=1)` 缓存 `ChatBIGraphRunner`。
- `get_graph_runner_instance()` 作为 FastAPI `Depends` 使用的 Runner 依赖入口。
- `get_pipeline()` 返回 Runner 内部持有的 Pipeline，不单独创建第二个 Pipeline。

路由函数只声明依赖：

```
runner=Depends(get_graph_runner_instance)
```

或者：

```
pipeline=Depends(get_pipeline)
```

不得在路由函数内部直接创建 `ChatBIGraphRunner()` 或 `Text2SQLPipeline()`，以免绕过统一依赖管理和实例缓存机制。

#### 4.4.2 `apps/api/models.py`

本篇不修改。继续使用现有模型：

- `ChatRequest`
- `ChatResponse`
- `ValidationResult`
- `TableInfo`
- `AnalysisResult`
- `ChartConfig`
- `ChartRecommendationResult`
- `HealthResponse`

本次拆分不增加请求字段、不删除响应字段，也不改变已有字段类型和约束。

API 层仍然负责将工作流结果映射为约定的响应模型。

#### 4.4.3 `stream.py` 和 `chart.py`

以下两个模块继续保持独立：

```
apps/api/routes/stream.py
apps/api/routes/chart.py
```

**（1）**`stream.py`**：第七篇工作流节点级 SSE**

`stream.py` 继续负责：

```
POST /api/v1/chat/workflow/stream
```

它使用 GraphRunner 的异步流式执行能力，将工作流执行过程转换为 SSE 事件。

该接口与第五篇文本流接口的区别在于：

- 第五篇文本流输出模型生成的文本片段。
- 第七篇工作流 SSE 输出 LangGraph 工作流执行过程中的节点级事件。

因此，不应将 `stream.py` 中的接口迁移到 `api_v1.py`，也不应把两种流式接口合并为同一套事件协议。

**（2）**`chart.py`**：第九篇图表接口**

`chart.py` 继续负责图表相关接口，包括：

- 图表页面。
- 图表 JSON 数据。
- 服务端模板渲染。
- 图表 SSE。

该模块使用自己的 Router 前缀 `/chart`，不属于 `/api/v1` 路由组。本篇不修改图表接口的请求参数、响应数据结构、模板渲染逻辑和 SSE 事件协议。

**（3）关于 SSE 结束事件**

需要区分“数据流结束”和“业务执行成功”：

- `done` 或 `[DONE]` 等结束标记，表示当前数据流已经结束。
- `error` 事件用于表达流式处理过程中发生的异常。
- 业务是否成功，应根据对应接口的业务结果字段及事件协议判断，不能仅凭结束标记推断。

不同 SSE 接口的事件名称和数据结构可能不同，因此不能在本篇将它们统一解释为同一种协议。

### 4.5 改造后的接口清单

路由拆分完成后，接口按所属模块和业务职责组织如下。

| 方法 | 路径                           | 所属模块    | 执行入口或处理方式               | 说明                     |
| ---- | ------------------------------ | ----------- | -------------------------------- | ------------------------ |
| GET  | `/health`                      | `main.py`   | 健康检查函数                     | 存活检查                 |
| GET  | `/ready`                       | `main.py`   | `get_graph_runner_instance()`    | GraphRunner 依赖就绪检查 |
| POST | `/api/v1/chat`                 | `api_v1.py` | `runner.run()`                   | 同步 Chat                |
| POST | `/api/v1/chat/stream`          | `api_v1.py` | `pipeline.stream_run()`          | 第五篇文本流             |
| POST | `/api/v1/chat/workflow/stream` | `stream.py` | `runner.astream_with_metadata()` | 第七篇工作流节点级 SSE   |
| GET  | `/chart`                       | `chart.py`  | 返回静态页面                     | 图表页面                 |
| GET  | `/chart/data`                  | `chart.py`  | 以 `chart.py` 当前实现为准       | 图表 JSON 数据           |
| GET  | `/chart/render`                | `chart.py`  | 以 `chart.py` 当前实现为准       | 服务端模板渲染           |
| GET  | `/chart/stream`                | `chart.py`  | 以 `chart.py` 当前实现为准       | 图表 SSE                 |

需要注意，`/api/v1` 和 `/chart` 是两组不同的路由前缀：

- `/api/v1` 由 `api_v1.py` 和 `stream.py` 等模块提供。
- `/chart` 由 `chart.py` 提供。
- `/health` 和 `/ready` 由应用入口 `main.py` 直接提供。

这意味着本次改造并没有把所有接口统一迁移到 `/api/v1`，而是按照现有接口契约保留不同模块的路由前缀。

### 4.6 本节改造结果

完成本节改造后，FastAPI API 层形成以下职责划分：

| 模块               | 改造后的职责                                                 |
| ------------------ | ------------------------------------------------------------ |
| `main.py`          | 创建 FastAPI 应用、配置中间件、注册 Router、挂载静态资源、提供健康检查 |
| `routes/api_v1.py` | 同步 Chat 和第五篇文本流                                     |
| `routes/stream.py` | 第七篇 LangGraph 工作流节点级 SSE                            |
| `routes/chart.py`  | 第九篇图表页面、JSON、模板渲染和 SSE                         |
| `dependencies.py`  | 统一提供 GraphRunner 和 Pipeline                             |
| `models.py`        | 定义 API 请求、响应及嵌套数据模型                            |

本次改造的验收重点是确认路由拆分前后的接口行为保持一致：

1. 同步 Chat 仍然调用 `runner.run()`，响应仍然符合现有 `ChatResponse` 模型。
2. 第五篇文本流仍然调用 `pipeline.stream_run()`，文本片段、结束标记和错误事件保持原有格式。
3. 第七篇工作流 SSE 仍然由 `stream.py` 独立提供。
4. 第九篇图表接口仍然由 `chart.py` 独立提供。
5. 所有需要工作流执行能力的路由仍然通过统一依赖注入获取 Runner 或 Pipeline。
6. `main.py` 不再包含同步 Chat 和第五篇文本流的业务实现。
7. 现有工作流、业务组件和数据模型不因本次路由拆分而发生变化。

至此，FastAPI 应用入口与标准业务路由完成分离，为后续测试和接口验证提供了清晰的模块边界。

## 5. 测试与验证

本节验证第四节完成的 FastAPI 路由拆分，重点检查新增的标准业务路由是否保持原有接口行为，以及应用入口是否正确注册各路由模块。

本篇测试以 Mock 对象为主，不调用真实 LLM、RAG、Embedding 或数据库。测试范围分为三部分：

1. **标准业务 API 测试：** 验证同步 Chat 和第五篇文本流接口。
2. **已有接口回归测试：** 验证 SQL 修复响应映射和图表相关业务逻辑没有受到本次改造影响。
3. **项目已有测试：** 执行 `run_all_tests.py`，检查原有核心业务模块。

### 5.1 测试范围与策略

#### 5.1.1 新增路由测试范围

本篇新增的 `tests/test_api_v1.py` 当前包含 11 个测试函数，分别验证路由注册、同步 Chat、第五篇文本流和边界情况。

| 测试函数                                           | 验证内容                                                     | 测试方式                                |
| -------------------------------------------------- | ------------------------------------------------------------ | --------------------------------------- |
| `test_api_routes_registered`                       | 检查主要 API 路由是否纳入 OpenAPI Schema                     | 检查 `app.openapi()`                    |
| `test_chat_api_response_and_runner_arguments`      | 验证同步 Chat 请求参数传递和 `ChatResponse` 字段映射         | Mock Runner，检查调用参数和响应 JSON    |
| `test_chat_api_repair_attempts_none`               | 验证 `repair_attempts=None` 时，`fixed_count` 回退为 `0`，`repair.attempts` 回退为修复历史长度 | Mock Runner，构造包含修复历史的结果     |
| `test_chat_api_repair_attempts_zero_with_history`  | 验证 `repair_attempts=0` 且存在修复历史时，`fixed_count` 保留为 `0`，`repair.attempts` 回退为修复历史长度 | Mock Runner，构造包含两条修复历史的结果 |
| `test_chat_api_runner_exception`                   | 验证 Runner 异常时返回失败响应                               | Mock Runner 主动抛出异常                |
| `test_text_stream_api_with_explicit_top_k`         | 验证显式传入 `top_k` 时使用请求值                            | Mock Pipeline，检查调用参数和 SSE 响应  |
| `test_text_stream_api_uses_pipeline_default_top_k` | 验证未传入 `top_k` 时使用 `pipeline.top_k`                   | Mock Pipeline，检查调用参数             |
| `test_text_stream_api_multiline_chunk`             | 验证文本片段包含 `\n`、`\r\n` 和 `\r` 时均能正确编码为 SSE 事件 | Mock Pipeline 返回不同换行形式的文本    |
| `test_text_stream_api_empty_chunk`                 | 验证空字符串 chunk 不产生额外 SSE 事件                       | Mock Pipeline 返回空字符串和普通文本    |
| `test_text_stream_api_trailing_newline_chunk`      | 验证文本片段以换行符结尾时保留末尾空 `data:` 行              | Mock Pipeline 返回尾随换行文本          |
| `test_text_stream_api_exception`                   | 验证 Pipeline 异常时输出 `error` 事件，且不发送 `[DONE]`     | Mock Pipeline 主动抛出异常              |

其中，`test_api_routes_registered` 是 11 个测试函数中的一个，专门用于检查以下 9 个 API 接口是否纳入 OpenAPI Schema：

- `POST /api/v1/chat`
- `POST /api/v1/chat/stream`
- `POST /api/v1/chat/workflow/stream`
- `GET /chart`
- `GET /chart/data`
- `GET /chart/render`
- `GET /chart/stream`
- `GET /health`
- `GET /ready`

需要注意，路由注册测试使用 `app.openapi()` 检查纳入 OpenAPI Schema 的接口。如果某个路由设置了 `include_in_schema=False`，该路由不会出现在这项测试的检查结果中。

上述 11 个测试函数通过不同的检查点共同验证标准业务路由的行为，测试函数数量与具体检查点数量并不是同一个概念。



#### 5.1.2 回归测试范围

除新增 API 测试外，还需要执行以下已有测试：

| 测试文件                            | 验证内容                                       | 与本篇的关系                                 |
| ----------------------------------- | ---------------------------------------------- | -------------------------------------------- |
| `tests/test_api_repair_response.py` | 修复成功、未修复、修复失败和多轮修复等响应场景 | 验证 ChatResponse 修复信息映射没有被迁移破坏 |
| `tests/test_chart.py`               | 图表推荐和图表数据构建等业务逻辑               | 检查图表业务组件没有受到路由拆分影响         |

`test_chart.py` 验证的是图表推荐和图表数据构建等业务逻辑，不代表 `/chart` 下的页面、JSON、模板渲染和 SSE HTTP 接口均已完成集成测试。相关接口还需要结合第六节的真实服务验证。

#### 5.1.3 Mock 测试原则

本篇使用 FastAPI 提供的依赖覆盖机制：

```
app.dependency_overrides[原依赖函数] = Mock依赖提供函数
```

分别覆盖：

- `get_graph_runner_instance`：为同步 Chat 提供 Mock Runner。
- `get_pipeline`：为第五篇文本流提供 Mock Pipeline。

这样，路由本身仍通过 FastAPI 的依赖注入机制获取对象，但实际执行的是测试中的 Mock 实例。测试不需要创建真实的 `ChatBIGraphRunner`、`Text2SQLPipeline`，也不需要连接外部服务。

### 5.2 新增 `tests/test_api_v1.py`

新增文件：`tests/test_api_v1.py`。

本测试文件使用 Mock 对象模拟业务执行入口，并通过 FastAPI 的依赖覆盖机制验证标准业务路由。主要包含以下测试对象：

- `FakeRunner`：模拟同步 Chat 所需的 GraphRunner。
- `RepairNoneFakeRunner`：模拟修复次数为 `None`、但存在修复历史的情况。
- `RepairZeroFakeRunner`：模拟修复次数为 `0`、但存在修复历史的情况。
- `ErrorFakeRunner`：模拟同步 Chat 执行异常。
- `FakePipeline`：模拟第五篇文本流所需的 Pipeline，支持正常文本、空文本、多行文本和异常场景。
- `client`：提供 TestClient，并在测试结束后恢复依赖覆盖配置。

当前测试文件共包含 11 个测试函数：

1. 路由注册测试。
2. 同步 Chat 参数传递和响应映射测试。
3. `repair_attempts=None` 时的修复次数处理测试。
4. `repair_attempts=0` 且存在修复历史时的修复次数处理测试。
5. 同步 Chat 异常处理测试。
6. 文本流显式 `top_k` 测试。
7. 文本流默认 `top_k` 测试。
8. 文本流多行 chunk 及不同换行形式测试。
9. 文本流空 chunk 测试。
10. 文本流尾随换行 chunk 测试。
11. 文本流异常处理测试。

文件`tests/test_api_v1.py`：

```python

# -*- coding: utf-8 -*-

"""标准业务 API v1 路由测试。

使用 Mock GraphRunner 和 Mock Pipeline，
不连接真实 LLM、RAG、Embedding 或数据库。
"""

import pytest
from fastapi.testclient import TestClient

from apps.api.dependencies import (
    get_graph_runner_instance,
    get_pipeline,
)
from apps.api.main import app


class FakeRunner:
    """模拟 ChatBIGraphRunner。"""

    def __init__(self):
        self.call_kwargs = None

    def run(self, **kwargs):
        self.call_kwargs = kwargs

        return {
            "success": True,
            "sql": "SELECT 1 AS value",
            "sql_display": "SELECT 1 AS value",
            "sql_raw": None,
            "is_valid": True,
            "validation": {
                "valid": True,
                "is_select": True,
                "is_safe": True,
                "validation_level": "syntax_only",
                "errors": [],
                "sql_parsed": "SELECT 1 AS value",
                "explain": None,
                "execution": None,
            },
            "databases": ["demo_db"],
            "primary_database": "demo_db",
            "tables": [
                {
                    "database": "demo_db",
                    "table": "demo",
                    "table_comment": "测试表",
                    "score": 0.95,
                    "columns": [],
                }
            ],
            "repair_attempts": 0,
            "repair_history": [],
            "execution": {
                "success": True,
                "columns": ["value"],
                "rows": [[1]],
                "row_count": 1,
                "error": None,
            },
            "result_dataset": {
                "columns": ["value"],
                "rows": [[1]],
                "row_count": 1,
                "limit": 100,
            },
            "analysis": {
                "success": True,
                "skipped": False,
                "content": "查询成功，结果为 1。",
                "model": "fake-model",
                "usage": {},
                "error": None,
            },
            "analysis_status": "success",
            "analysis_error": None,
            "chart_recommendation": {
                "success": True,
                "source": "rule",
                "chart": {
                    "chart_type": "table",
                    "title": "查询结果",
                    "x": None,
                    "y": None,
                    "reason": "单值结果",
                },
                "model": None,
                "usage": {},
                "error": None,
            },
            "chart_status": "success",
            "chart_error": None,
            "model": "fake-model",
            "usage": {},
            "error": None,
            "current_step": "end",
        }


class RepairNoneFakeRunner(FakeRunner):
    """模拟修复次数为 None，但存在修复历史的情况。"""

    def run(self, **kwargs):
        result = super().run(**kwargs)

        result["repair_attempts"] = None
        result["repair_history"] = [
            {
                "original_sql": "SELECT * FROM demo",
                "fixed_sql": "SELECT id FROM demo",
                "attempt": 1,
            },
            {
                "original_sql": "SELECT * FROM demo",
                "fixed_sql": "SELECT id, name FROM demo",
                "attempt": 2,
            },
        ]

        return result


class RepairZeroFakeRunner(FakeRunner):
    """模拟修复次数为 0，但存在修复历史的情况。"""

    def run(self, **kwargs):
        result = super().run(**kwargs)

        result["repair_attempts"] = 0
        result["repair_history"] = [
            {
                "original_sql": "SELECT * FROM demo",
                "fixed_sql": "SELECT id FROM demo",
                "attempt": 1,
            },
            {
                "original_sql": "SELECT * FROM demo",
                "fixed_sql": "SELECT id, name FROM demo",
                "attempt": 2,
            },
        ]

        return result


class ErrorFakeRunner:
    """模拟执行过程中发生异常的 GraphRunner。"""

    def run(self, **kwargs):
        raise RuntimeError("模拟 Runner 执行异常")


class FakePipeline:
    """模拟第五篇文本流式接口所需的最小 Pipeline。"""

    top_k = 5

    def __init__(self, raise_error=False, chunks=None):
        self.call_kwargs = None
        self.raise_error = raise_error
        self.chunks = (
            ["SELECT ", "1 AS value"]
            if chunks is None
            else chunks
        )

    def stream_run(self, **kwargs):
        self.call_kwargs = kwargs

        if self.raise_error:
            raise RuntimeError("模拟 Pipeline 流式执行异常")

        for chunk in self.chunks:
            yield chunk


@pytest.fixture
def client():
    """创建测试客户端，并在测试结束后恢复依赖覆盖配置。"""

    original_overrides = app.dependency_overrides.copy()

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)


def test_api_routes_registered():
    """验证本篇及前序章节的主要接口均已注册。

    使用 OpenAPI 文档检查最终对外暴露的接口，
    避免依赖 FastAPI 内部 app.routes 的具体对象结构。

    本测试只检查纳入 OpenAPI Schema 的接口。
    """

    openapi = app.openapi()

    registered = {
        (path, method.upper())
        for path, path_item in openapi.get("paths", {}).items()
        for method in path_item
        if method.lower() in {
            "get",
            "post",
            "put",
            "patch",
            "delete",
            "options",
            "head",
            "trace",
        }
    }

    expected_routes = {
        ("/api/v1/chat", "POST"),
        ("/api/v1/chat/stream", "POST"),
        ("/api/v1/chat/workflow/stream", "POST"),
        ("/chart", "GET"),
        ("/chart/data", "GET"),
        ("/chart/render", "GET"),
        ("/chart/stream", "GET"),
        ("/health", "GET"),
        ("/ready", "GET"),
    }

    missing_routes = expected_routes - registered

    assert not missing_routes, (
        "以下接口未出现在 FastAPI OpenAPI 文档中："
        f"{sorted(missing_routes)}"
    )


def test_chat_api_response_and_runner_arguments(client):
    """验证同步 Chat 的请求参数传递和响应字段映射。"""

    runner = FakeRunner()
    app.dependency_overrides[get_graph_runner_instance] = lambda: runner

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询测试值",
            "top_k": 3,
            "execute": True,
            "do_validate": True,
            "auto_repair": True,
            "db_config_name": "test_config",
            "db_name": "demo_db",
            "temperature": 0.7,
            "max_tokens": 1500,
            "result_limit": 20,
            "analysis_enabled": False,
            "chart_enabled": False,
        },
    )

    assert response.status_code == 200

    data = response.json()

    # 基本响应字段
    assert data["success"] is True
    assert data["question"] == "查询测试值"
    assert data["sql"] == "SELECT 1 AS value"
    assert data["sql_display"] == "SELECT 1 AS value"
    assert data["sql_raw"] is None
    assert data["is_valid"] is True

    # Validation 映射
    assert data["validation"]["valid"] is True
    assert data["validation"]["is_select"] is True
    assert data["validation"]["is_safe"] is True
    assert data["validation"]["validation_level"] == "syntax_only"

    # Schema 映射
    assert data["databases"] == ["demo_db"]
    assert data["primary_database"] == "demo_db"
    assert data["tables"][0]["table"] == "demo"
    assert data["tables"][0]["database"] == "demo_db"

    # 修复信息
    assert data["repair"] is None
    assert data["fixed_count"] == 0

    # 查询结果
    assert data["result"]["success"] is True
    assert data["result"]["rows"] == [[1]]
    assert data["result_dataset"]["row_count"] == 1

    # 分析结果
    assert data["analysis"]["success"] is True
    assert data["analysis"]["content"] == "查询成功，结果为 1。"
    assert data["analysis_status"] == "success"
    assert data["analysis_error"] is None

    # 图表推荐
    assert data["chart_recommendation"]["success"] is True
    assert data["chart_recommendation"]["chart"]["chart_type"] == "table"
    assert data["chart_status"] == "success"
    assert data["chart_error"] is None

    # 其他字段
    assert data["model"] == "fake-model"
    assert data["usage"] == {}
    assert data["error"] is None
    assert data["elapsed"] >= 0

    # 验证请求参数完整传递给 Runner
    assert runner.call_kwargs == {
        "question": "查询测试值",
        "top_k": 3,
        "execute": True,
        "db_config_name": "test_config",
        "db_name": "demo_db",
        "auto_repair": True,
        "do_validate": True,
        "temperature": 0.7,
        "max_tokens": 1500,
        "result_limit": 20,
        "analysis_enabled": False,
        "chart_enabled": False,
    }


def test_chat_api_repair_attempts_none(client):
    """验证修复次数为 None 时，响应中的次数和摘要次数正确处理。"""

    runner = RepairNoneFakeRunner()
    app.dependency_overrides[get_graph_runner_instance] = lambda: runner

    response = client.post(
        "/api/v1/chat",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["fixed_count"] == 0
    assert data["repair"] is not None
    assert data["repair"]["attempts"] == 2

    # fixed_sql 表示最后一次修复尝试的 SQL。
    assert data["repair"]["fixed_sql"] == "SELECT id, name FROM demo"


def test_chat_api_repair_attempts_zero_with_history(client):
    """验证修复次数为 0、但存在修复历史时的响应处理。"""

    runner = RepairZeroFakeRunner()
    app.dependency_overrides[get_graph_runner_instance] = lambda: runner

    response = client.post(
        "/api/v1/chat",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["fixed_count"] == 0
    assert data["repair"] is not None
    assert data["repair"]["attempts"] == 2
    assert data["repair"]["fixed_sql"] == "SELECT id, name FROM demo"


def test_chat_api_runner_exception(client):
    """验证 Runner 异常时同步 Chat 返回失败响应。"""

    runner = ErrorFakeRunner()
    app.dependency_overrides[get_graph_runner_instance] = lambda: runner

    response = client.post(
        "/api/v1/chat",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200

    data = response.json()

    assert data["success"] is False
    assert data["question"] == "查询测试值"
    assert data["error"] == "模拟 Runner 执行异常"
    assert data["elapsed"] >= 0


def test_text_stream_api_with_explicit_top_k(client):
    """验证显式传入 top_k 时文本流使用请求参数。"""

    pipeline = FakePipeline()
    app.dependency_overrides[get_pipeline] = lambda: pipeline

    response = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "查询测试值",
            "top_k": 4,
        },
    )

    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get(
        "content-type",
        "",
    )

    assert "data: SELECT " in response.text
    assert "data: 1 AS value" in response.text
    assert "data: [DONE]" in response.text

    assert pipeline.call_kwargs["question"] == "查询测试值"
    assert pipeline.call_kwargs["top_k"] == 4


def test_text_stream_api_uses_pipeline_default_top_k(client):
    """验证请求未传 top_k 时使用 Pipeline 的默认值。"""

    pipeline = FakePipeline()
    app.dependency_overrides[get_pipeline] = lambda: pipeline

    response = client.post(
        "/api/v1/chat/stream",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200
    assert "data: [DONE]" in response.text

    assert pipeline.call_kwargs["question"] == "查询测试值"
    assert pipeline.call_kwargs["top_k"] == pipeline.top_k


def test_text_stream_api_multiline_chunk(client):
    """验证不同换行形式的文本片段均能正确编码为 SSE 事件。"""

    pipeline = FakePipeline(
        chunks=[
            "第一行\n第二行",
            "第三行\r\n第四行",
            "第五行\r第六行",
        ],
    )
    app.dependency_overrides[get_pipeline] = lambda: pipeline

    response = client.post(
        "/api/v1/chat/stream",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200

    expected_events = [
        (
            "data: 第一行\n"
            "data: 第二行\n"
            "\n"
        ),
        (
            "data: 第三行\n"
            "data: 第四行\n"
            "\n"
        ),
        (
            "data: 第五行\n"
            "data: 第六行\n"
            "\n"
        ),
    ]

    for expected_event in expected_events:
        assert expected_event in response.text

    assert "data: [DONE]\n\n" in response.text


def test_text_stream_api_empty_chunk(client):
    """验证空字符串 chunk 不产生额外 SSE 事件。"""

    pipeline = FakePipeline(
        chunks=["", "SELECT 1"],
    )
    app.dependency_overrides[get_pipeline] = lambda: pipeline

    response = client.post(
        "/api/v1/chat/stream",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200

    # 空字符串不能产生一个独立的空 data 事件。
    assert "data: \n\n" not in response.text

    assert "data: SELECT 1\n\n" in response.text
    assert "data: [DONE]\n\n" in response.text


def test_text_stream_api_trailing_newline_chunk(client):
    """验证文本片段以换行符结尾时保留末尾空 data 行。"""

    pipeline = FakePipeline(
        chunks=["第一行\n"],
    )
    app.dependency_overrides[get_pipeline] = lambda: pipeline

    response = client.post(
        "/api/v1/chat/stream",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200

    expected_event = (
        "data: 第一行\n"
        "data: \n"
        "\n"
    )

    assert expected_event in response.text
    assert "data: [DONE]\n\n" in response.text


def test_text_stream_api_exception(client):
    """验证 Pipeline 流式执行异常时输出 error 事件。"""

    pipeline = FakePipeline(raise_error=True)
    app.dependency_overrides[get_pipeline] = lambda: pipeline

    response = client.post(
        "/api/v1/chat/stream",
        json={"question": "查询测试值"},
    )

    assert response.status_code == 200
    assert "text/event-stream" in response.headers.get(
        "content-type",
        "",
    )

    assert "event: error" in response.text
    assert "文本流式生成失败，请查看服务端日志" in response.text
    assert "[DONE]" not in response.text

    assert pipeline.call_kwargs["question"] == "查询测试值"
```



### 5.3 执行测试

在项目根目录并激活项目虚拟环境后执行。

#### 5.3.1 检查代码语法

```bash
python -m compileall -q apps/api tests/test_api_v1.py
```

该命令检查 API 模块和新增测试文件的 Python 语法，不会执行业务逻辑。

#### 5.3.2 执行新增 API 测试

```bash
python -m pytest tests/test_api_v1.py -v
```

该命令单独执行本篇新增的标准业务 API 测试。

当前测试文件包含 11 个测试函数，预期收集数量为 11 项，具体包括：

1. 路由注册及 OpenAPI Schema 检查。
2. 同步 Chat 请求参数传递和响应字段映射。
3. `repair_attempts=None` 时的修复次数处理。
4. `repair_attempts=0` 且存在修复历史时的修复次数处理。
5. 同步 Chat 执行异常处理。
6. 文本流显式 `top_k` 参数传递。
7. 文本流默认 `top_k` 参数处理。
8. 多行文本 chunk 及不同换行形式的 SSE 编码。
9. 空文本 chunk 的 SSE 处理。
10. 尾随换行 chunk 的 SSE 处理。
11. 文本流异常事件及异常结束行为。

其中，修复次数相关测试用于验证 `repair_attempts` 为 `None` 和 `0` 时的响应映射差异；多行文本测试用于验证不同换行形式的归一化处理；空文本和尾随换行测试用于验证 SSE 编码边界；异常测试用于确认发生异常后发送 `error` 事件并关闭数据流，不发送 `[DONE]`。

预期结果为 11 个测试函数全部通过。实际测试结果以项目环境中执行的 pytest 输出为准。

运行结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest tests/test_api_v1.py -v
============================= test session starts ================================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 11 items

tests/test_api_v1.py::test_api_routes_registered PASSED  [  9%]
tests/test_api_v1.py::test_chat_api_response_and_runner_arguments PASSED   [ 18%]
tests/test_api_v1.py::test_chat_api_repair_attempts_none PASSED  [ 27%]
tests/test_api_v1.py::test_chat_api_repair_attempts_zero_with_history PASSED   [ 36%]
tests/test_api_v1.py::test_chat_api_runner_exception PASSED   [ 45%]
tests/test_api_v1.py::test_text_stream_api_with_explicit_top_k PASSED  [ 54%]
tests/test_api_v1.py::test_text_stream_api_uses_pipeline_default_top_k PASSED  [ 63%]
tests/test_api_v1.py::test_text_stream_api_multiline_chunk PASSED  [ 72%]
tests/test_api_v1.py::test_text_stream_api_empty_chunk PASSED    [ 81%]
tests/test_api_v1.py::test_text_stream_api_trailing_newline_chunk PASSED    [ 90%]
tests/test_api_v1.py::test_text_stream_api_exception PASSED   [100%]

================ 11 passed in 9.00s ============
```



#### 5.3.3 执行已有响应映射回归测试

```bash
python -m pytest tests/test_api_repair_response.py -v
```

重点检查修复历史、修复次数和不同修复结果场景，确认本次迁移没有破坏原有响应映射。

运行结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest tests/test_api_repair_response.py -v
===================== test session starts ============================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 4 items

tests/test_api_repair_response.py::test_api_repair_success PASSED            [ 25%]
tests/test_api_repair_response.py::test_api_without_repair PASSED            [ 50%]
tests/test_api_repair_response.py::test_api_repair_failed PASSED             [ 75%]
tests/test_api_repair_response.py::test_api_multiple_repairs_success PASSED  [100%]

========================= 4 passed in 8.75s ========
```



#### 5.3.4 执行图表业务测试

```bash
python -m pytest tests/test_chart.py -v
```

该测试主要检查图表推荐及数据构建等业务逻辑，不代表 `/chart` 下所有 HTTP 接口均已通过测试。

运行结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest tests/test_chart.py -v
====================== test session starts ===========================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 12 items

tests/test_chart.py::test_recommend_valid_json PASSED  [  8%]
tests/test_chart.py::test_reject_invalid_column PASSED [ 16%]
tests/test_chart.py::test_quick_fallback PASSED       [ 25%]
tests/test_chart.py::test_build_bar_data PASSED        [ 33%]
tests/test_chart.py::test_invalid_numbers_fallback_table PASSED [ 41%]
tests/test_chart.py::test_pie_negative_fallback_table PASSED    [ 50%]
tests/test_chart.py::test_pie_duplicate_categories_are_aggregated PASSED    [ 58%]
tests/test_chart.py::test_invalid_rows_are_counted PASSED       [ 66%]
tests/test_chart.py::test_pie_negative_values_are_checked_before_aggregation PASSED   [ 75%]
tests/test_chart.py::test_pie_aggregate_overflow_fallback_table PASSED      [ 83%]
tests/test_chart.py::test_pie_all_zero_values_fallback_table PASSED       [ 91%]
tests/test_chart.py::test_max_preview_rows_controls_prompt_sample PASSED [100%]
======================= 12 passed, 3 warnings in 8.36s ====================
```

#### 5.3.5 执行项目已有批量测试

在项目根目录执行：

```
python tests/run_all_tests.py
```

当前 `tests/run_all_tests.py` 的测试列表包含以下七项：

1. MySQL 服务。
2. SQL 验证器。
3. 检索服务。
4. LLM 服务。
5. Text2SQL Agent。
6. SQL 修复 Agent。
7. 完整 Pipeline。

该批量测试脚本不包含本篇新增的 `test_api_v1.py`，也不包含单独执行的 `test_api_repair_response.py` 和 `test_chart.py`。

因此，需要分别执行本篇新增 API 测试、响应映射回归测试和图表业务测试，不能仅凭批量测试脚本的汇总结果判断本篇 API 路由拆分已经通过测试。

此外，可以使用 pytest 执行整个测试目录：

```
python -m pytest tests -v
```

该命令会收集 `tests` 目录下符合 pytest 规则的测试文件。由于部分测试可能依赖 MySQL、LLM、Embedding 或其他外部服务，执行结果会受到当前环境配置和外部服务可用性的影响。

如果测试因为缺少外部服务、连接失败或环境变量未配置而无法执行，应将其记录为环境依赖问题，不应直接归类为测试断言失败，也不能将未执行的测试记为通过。

## 6. 服务启动与接口验证

本节通过启动 FastAPI 服务，依次验证应用存活状态、工作流就绪状态、同步 Chat、不同类型的流式接口以及图表接口。

本节主要验证以下内容：

- FastAPI 应用能够正常启动，各 Router 已正确注册。
- `/health` 和 `/ready` 能够返回预期结果。
- 同步 Chat 接口能够接收请求并返回 `ChatResponse`。
- 第五篇文本流和第七篇工作流节点级 SSE 接口能够正常建立连接并输出数据。
- 第九篇图表页面及相关接口能够通过统一的 FastAPI 应用访问。

### 6.1 启动服务

#### 6.1.1 配置跨域访问

如果前端页面与 FastAPI 服务部署在不同来源（Origin），需要根据前端实际访问地址配置 CORS。本项目通过环境变量 `CORS_ORIGINS` 配置允许访问的来源。多个来源使用英文逗号分隔。例如，前端开发服务运行在本地 3000 端口：

```bash
export CORS_ORIGINS="http://localhost:3000,http://127.0.0.1:3000"
```

配置时需要注意：

1. 来源必须与浏览器实际访问的前端地址一致，包括协议、主机名和端口。
2. 多个来源使用英文逗号分隔，逗号前后允许存在空格。
3. 生产环境应配置明确的前端来源，不应使用 `*` 作为允许来源。尤其在 `allow_credentials=True` 时，应明确指定允许访问的来源。
4. 环境变量需要在启动 FastAPI 进程之前设置。

如果前后端通过同一来源访问，则不需要为了跨域访问额外配置。

#### 6.1.2 启动 FastAPI

进入项目根目录，激活虚拟环境并启动服务：

```
cd /data/chatbi
source venv/bin/activate

uvicorn apps.api.main:app --host 0.0.0.0 --port 8000
```

其中：

| 参数                | 说明                                           |
| ------------------- | ---------------------------------------------- |
| `apps.api.main:app` | 从 `apps.api.main` 模块导入 FastAPI 实例 `app` |
| `--host 0.0.0.0`    | 监听所有网络接口                               |
| `--port 8000`       | 使用 8000 端口提供 HTTP 服务                   |

服务启动后，可以通过 FastAPI 自动生成的接口文档查看已注册的接口：

```
http://127.0.0.1:8000/docs
```

图片示例如下：

![image-20261210132534533](D:\chatBI\chatbi搭建过程文档\实现过程文档\稿件\swaggerui.png)

也可以访问 OpenAPI Schema：

```
http://127.0.0.1:8000/openapi.json
```

接口文档主要展示已注册且纳入 OpenAPI Schema 的接口。对于未纳入 Schema 的接口或特殊响应类型，应结合实际路由定义和请求验证结果进行确认。

### 6.2 健康检查与就绪检查

FastAPI 提供两个不同用途的检查接口：`/health` 用于确认服务进程能够响应请求，`/ready` 用于确认 GraphRunner 依赖能够完成获取。

#### 6.2.1 存活检查

```bash
curl http://127.0.0.1:8000/health
# 预期返回
{
  "status": "UP",
  "service": "chatbi",
  "version": "1.0.0"
}
```

该接口用于确认 FastAPI 服务能够正常响应 HTTP 请求。

`/health` 不会通过依赖注入初始化 GraphRunner，也不会逐项检查 RAG、Embedding、LLM 和 MySQL 等外部服务。

因此，`/health` 返回 `UP` 只能说明 API 服务当前可以响应请求，不能据此判断完整 Text2SQL 业务链路已经具备执行条件。

#### 6.2.2 就绪检查

执行：

```bash
curl http://127.0.0.1:8000/ready
# 预期返回
{
  "status": "READY",
  "workflow": "langgraph"
}
```

`/ready` 通过 FastAPI 依赖注入获取 `ChatBIGraphRunner`。该接口返回 `READY`，说明 GraphRunner 的依赖获取过程能够完成。如果当前尚未创建缓存实例，首次调用可能触发 Runner 及其 Pipeline 的初始化；后续调用则复用缓存实例。

两个检查接口的区别如下：

| 检查接口  | 检查目的           | 是否获取 GraphRunner | 能够说明什么                             |
| --------- | ------------------ | -------------------- | ---------------------------------------- |
| `/health` | 服务存活检查       | 否                   | FastAPI 进程能够响应请求                 |
| `/ready`  | 工作流依赖就绪检查 | 是                   | GraphRunner 依赖获取及必要初始化能够完成 |

### 6.3 同步 Chat 接口

同步 Chat 接口用于验证标准业务路由是否能够接收请求、调用 GraphRunner，并将工作流返回结果映射为 `ChatResponse`。

```bash
curl -X POST "http://127.0.0.1:8000/api/v1/chat" \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "do_validate": true,
    "auto_repair": true
  }'
```

**本示例的验证范围：**

当前请求设置了 `execute:false`，因此主要验证请求接收、工作流调用和 `ChatResponse` 响应映射，不验证 SQL 实际执行结果、结果分析和图表推荐。

如果需要验证 SQL 执行、结果集生成、结果分析及图表推荐等能力，应将 `execute` 设置为 `true`，并确保 MySQL、LLM 等相关外部服务和数据库已经具备执行条件。

该请求主要验证：

1. `/api/v1/chat` 路由能够正常匹配。
2. 请求 JSON 能够通过 `ChatRequest` 模型校验。
3. 路由能够通过依赖注入获取 GraphRunner。
4. 路由能够调用 `runner.run()` 执行工作流。
5. 工作流返回结果能够映射为 `ChatResponse`。

接口返回 JSON 响应，数据结构由 `ChatResponse` 定义。

根据请求参数和工作流实际执行分支，响应可能包含以下内容：

| 字段                                                  | 说明                             |
| ----------------------------------------------------- | -------------------------------- |
| `success`                                             | 工作流业务执行结果               |
| `sql`、`sql_display`、`sql_raw`                       | SQL 及其展示、原始内容           |
| `validation`、`is_valid`                              | SQL 校验结果及有效性信息         |
| `repair`、`fixed_count`                               | 修复摘要和修复次数               |
| `result`、`result_dataset`                            | SQL 执行结果及标准化结果集       |
| `analysis`、`analysis_status`、`analysis_error`       | 查询结果分析内容及其状态         |
| `chart_recommendation`、`chart_status`、`chart_error` | 图表推荐内容及其状态             |
| `model`、`usage`、`elapsed`                           | 模型信息、Token 使用量和请求耗时 |
| `error`                                               | 错误信息                         |

以上字段是否有值，取决于请求参数、工作流执行结果和对应节点是否实际执行。不能仅凭响应中某个可选字段为空，就判断整个接口异常。

因此，该请求不以实际 SQL 执行为验证目标。若要验证查询结果、标准化结果集和后续分析、图表推荐等能力，需要根据实际测试环境调整请求参数，并确保相关外部服务和数据库已经具备执行条件。

**同步 Chat 异常响应说明：**

当前同步 Chat 路由捕获业务执行异常后，返回 HTTP 200 状态码，并通过 `success=false` 和 `error` 字段表达业务失败。

因此，客户端不能仅根据 HTTP 200 判断业务成功，应检查响应 JSON 中的 `success` 和 `error` 字段。

如果后续需要将异常响应改为 HTTP 5xx，应作为独立的接口契约变更处理，并同步修改前端处理逻辑及相关测试。本篇保持当前实现，不改变异常响应状态码。

### 6.4 第五篇文本流接口

第五篇文本流接口用于输出 SQL 生成阶段的模型文本片段。

接口路径为：

```
POST /api/v1/chat/stream
```

执行：

```
curl -N -X POST "http://127.0.0.1:8000/api/v1/chat/stream" \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5
  }'
```

其中，`-N` 用于关闭 curl 的输出缓冲，便于观察服务端逐段发送的流式内容。

该接口由 `apps/api/routes/api_v1.py` 提供，继续使用第五篇已有的 `Pipeline.stream_run()`，输出 SQL 生成阶段的模型文本片段。

**1. 文本片段格式**

服务端使用 SSE 的 `data:` 字段发送文本片段。

当一个 `chunk` 包含换行符时，`encode_sse_data()` 会将其拆分为多行，并为每一行添加 `data:` 前缀。

例如：

```
原始文本：
第一行
第二行

SSE 输出：
data: 第一行
data: 第二行
```

空字符串 chunk 不会生成额外的 SSE 事件。

客户端应按照 SSE 规范读取事件中的多个 `data` 字段，正确还原文本内容。

**2. 正常结束与异常结束**

正常完成时，服务端发送：

```
data: [DONE]
```

发生异常时，服务端发送：

```
event: error
data: 文本流式生成失败，请查看服务端日志
```

随后结束连接，不再发送 `[DONE]`。

两种情况的客户端判断方式不同：

| 执行情况 | 服务端行为                        | 客户端判断                            |
| -------- | --------------------------------- | ------------------------------------- |
| 正常完成 | 发送 `[DONE]`，随后关闭数据流     | 收到 `[DONE]` 表示文本流正常结束      |
| 发生异常 | 发送 `error` 事件，随后关闭数据流 | 收到 `error` 事件表示本次流式处理失败 |

因此，连接关闭本身只表示传输结束，不能单独作为业务成功的判断依据。

**3. 验证重点**

验证时重点检查：

1. 请求能够建立 SSE 响应。
2. 服务端能够持续输出文本片段，而不是等待全部生成结束后一次性返回。
3. 包含换行符的文本片段能够正确编码。
4. 完全空字符串 chunk 不产生额外事件；纯空白 chunk 不做额外过滤，其输出以 `encode_sse_data()` 的当前实现为准。
5. 正常结束时能够收到 `[DONE]` 标记。
6. 异常时能够收到 `error` 事件，且不发送 `[DONE]`。

需要注意，`[DONE]` 只表示第五篇文本流结束，不代表 SQL 已经通过校验、执行成功，也不代表后续结果分析和图表推荐已经完成。该接口不是完整的工作流节点事件流。

### 6.5 第七篇工作流节点级 SSE

第七篇工作流节点级 SSE 接口用于将 LangGraph 工作流执行过程中的节点更新和业务结果转换为 SSE 事件。

接口路径为：

```
POST /api/v1/chat/workflow/stream
```

执行：

```bash
curl -N -X POST "http://127.0.0.1:8000/api/v1/chat/workflow/stream" \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "do_validate": true,
    "auto_repair": true
  }'
```

该接口由 `apps/api/routes/stream.py` 提供，通过依赖注入获取 `ChatBIGraphRunner`，再调用：

```
runner.astream_with_metadata()
```

将工作流执行过程中的节点更新转换为 SSE 事件。当前接口保留以下事件定义：

| 事件名称     | 用途                   |
| ------------ | ---------------------- |
| `start`      | 表示工作流流式处理开始 |
| `node`       | 发送工作流节点执行信息 |
| `sql`        | 发送 SQL 相关信息      |
| `validation` | 发送 SQL 校验信息      |
| `repair`     | 发送 SQL 修复信息      |
| `result`     | 发送执行结果信息       |
| `complete`   | 发送工作流完成信息     |
| `error`      | 发送异常信息           |
| `done`       | 表示 SSE 数据流结束    |

正常完成时，服务端发送 `complete`，随后发送 `done`。

发生异常时，服务端发送 `error`，随后发送 `done`。

验证时需要区分两个概念：

- **工作流业务完成：** 结合 `complete` 事件及其负载判断工作流最终结果。
- **SSE 数据流结束：** 通过 `done` 事件判断当前连接的数据流结束。

因此，收到 `done` 并不等于工作流业务成功。如果此前出现 `error`，或者 `complete` 事件中的业务结果表明执行失败，仍应按实际业务结果判断。

本篇只验证该接口能够正常注册、调用和输出事件，不修改第七篇已经定义的事件名称、事件负载及执行逻辑。

### 6.6 第九篇图表接口

第九篇已经实现图表页面、图表 JSON 数据、服务端模板渲染和图表 SSE。本篇只验证这些接口能够继续通过 FastAPI 应用访问，不迁移或重写图表接口实现。

图表接口由：

```
apps/api/routes/chart.py
```

提供，路由前缀为 `/chart`，不属于 `/api/v1` 路由。

#### 6.6.1 图表页面

浏览器访问：

```
http://127.0.0.1:8000/chart
```

该接口用于访问图表页面，验证静态页面资源能够正常返回。

运行结果示例：![](D:\chatBI\chatbi搭建过程文档\实现过程文档\稿件\11-result.png)



#### 6.6.2 图表 JSON 数据

执行：

```bash
curl -G "http://127.0.0.1:8000/chart/data" \
  --data-urlencode "question=统计每人项目管理的个数"
```

该接口根据问题调用工作流，并返回图表展示所需的 JSON 数据。

验证时重点检查接口是否能够返回 JSON，以及响应中的查询结果、图表数据和相关状态字段是否符合实际工作流结果。

#### 6.6.3 服务端模板渲染

浏览器访问：

```
http://127.0.0.1:8000/chart/render?question=统计每人项目管理的个数
```

该接口用于验证服务端模板渲染流程，检查图表模板能否根据工作流结果生成 HTML 页面。

示例图片：

![](D:\chatBI\chatbi搭建过程文档\实现过程文档\稿件\11-result-2.png)

#### 6.6.4 图表 SSE

执行：

```bash
curl -N -G "http://127.0.0.1:8000/chart/stream" \
  --data-urlencode "question=统计每人项目管理的个数"
```

该接口用于验证图表处理过程中的流式事件输出。验证时应结合实际事件内容判断图表处理状态和最终结果，不应仅凭收到流结束事件就认定图表生成成功。

#### 6.6.5 图表接口验证边界

本篇对图表接口的验证范围如下：

| 接口                | 验证内容                            | 本篇是否修改实现 |
| ------------------- | ----------------------------------- | ---------------- |
| `GET /chart`        | 图表页面能够正常访问                | 否               |
| `GET /chart/data`   | 图表 JSON 数据接口能够正常响应      | 否               |
| `GET /chart/render` | 服务端模板渲染能够正常工作          | 否               |
| `GET /chart/stream` | 图表 SSE 能够正常建立连接并输出事件 | 否               |

上述接口继续使用第九篇已有的路由实现和业务逻辑。本篇只负责将图表 Router 注册到统一 FastAPI 应用，并验证其与新增标准业务路由之间的兼容性。

### 6.7 本节验证结果判定

服务启动和接口验证需要分别判断 HTTP 状态、业务执行状态和 SSE 数据流状态。这三者属于不同层次，不能相互替代。

- **HTTP 状态：** 用于判断请求是否成功到达接口，以及接口是否正常返回 HTTP 响应。
- **业务状态：** 通过响应 JSON 中的 `success`、`error` 等字段，或相应 SSE 事件负载中的业务结果判断。
- **SSE 状态：** 通过正常结束标记、错误事件和连接状态判断数据流是否正常结束。

例如：

- 同步 Chat 返回 HTTP 200，不代表工作流业务一定成功，还需要检查 `success` 和 `error`。
- 第五篇文本流收到 `[DONE]`，只表示文本流正常结束，不代表 SQL 执行成功。
- 第五篇文本流发生异常后收到 `error` 并关闭连接，应判断为流式处理失败。
- 第七篇工作流 SSE 收到 `done`，只表示数据流结束；业务结果仍需结合 `complete` 或 `error` 事件判断。
- 第九篇图表 SSE 是否成功，应根据 `chart.py` 实际定义的事件和业务结果判断。

完成上述操作后，可以按照以下标准判断本篇的服务启动和接口验证是否达到预期。

| 验证项目         | 验收标准                                                     |
| ---------------- | ------------------------------------------------------------ |
| 服务启动         | Uvicorn 能够正常启动，未出现模块导入或应用初始化异常         |
| 接口文档         | `/docs` 能够正常访问，已注册接口符合预期                     |
| 存活检查         | `/health` 返回 `UP`                                          |
| 就绪检查         | `/ready` 返回 `READY`，GraphRunner 依赖能够正常获取          |
| 同步 Chat        | `/api/v1/chat` 能够返回符合 `ChatResponse` 契约的 JSON       |
| 第五篇文本流     | `/api/v1/chat/stream` 能够输出 SQL 生成阶段的文本片段，并正常结束 |
| 第七篇工作流 SSE | `/api/v1/chat/workflow/stream` 能够输出既有工作流事件        |
| 第九篇图表页面   | `/chart` 能够正常访问                                        |
| 第九篇图表数据   | `/chart/data` 能够返回图表 JSON 数据                         |
| 第九篇模板渲染   | `/chart/render` 能够返回服务端渲染页面                       |
| 第九篇图表 SSE   | `/chart/stream` 能够正常输出图表处理事件                     |

如果接口调用失败，需要根据失败位置区分问题类型：

1. **服务启动失败：** 检查 Python 包导入、环境变量、配置文件和模块初始化过程。
2. **健康检查失败：** 检查 Uvicorn 服务进程、监听地址和端口。
3. **就绪检查失败：** 检查 GraphRunner、Pipeline 及其初始化依赖。
4. **业务接口失败：** 检查请求参数、依赖注入、工作流执行结果和外部服务状态。
5. **流式接口异常：** 检查 SSE 响应类型、事件格式、代理缓冲配置以及服务端异常日志。
6. **图表接口异常：** 检查图表路由注册、静态资源、模板文件和图表业务执行结果。

需要强调：接口能够返回 HTTP 响应，不等于业务执行成功；流式接口能够正常结束，也不等于工作流或图表生成成功。最终应结合 HTTP 状态码、响应内容、SSE 事件和服务端日志进行判断。

通过以上验证，可以确认本篇完成的 FastAPI 路由拆分没有破坏已有接口，标准 Chat、第五篇文本流、第七篇工作流节点级 SSE 和第九篇图表接口能够在统一应用中继续提供服务。

## 7. 本篇总结与验收标准

### 7.1 改造结果

本篇将原本集中在 `main.py` 中的标准 Chat 业务路由拆分到 `apps/api/routes/api_v1.py`，使 FastAPI 服务层形成清晰的模块边界：

- `main.py`：应用创建、全局配置、路由注册、静态资源和健康检查。
- `api_v1.py`：同步 Chat 和第五篇文本流式接口。
- `stream.py`：第七篇 LangGraph 节点级 SSE。
- `chart.py`：第九篇图表页面、数据、渲染和 SSE。
- `dependencies.py`：统一提供并复用 GraphRunner/Pipeline。
- `models.py`：维护当前 API 请求和响应契约。

### 7.2 文件变更汇总

| 文件                                                         | 本篇操作 | 说明                             |
| ------------------------------------------------------------ | -------- | -------------------------------- |
| `apps/api/routes/api_v1.py`                                  | 新增     | 同步 Chat 和第五篇文本流接口     |
| `apps/api/main.py`                                           | 修改     | 从业务路由实现调整为应用装配入口 |
| `tests/test_api_v1.py`                                       | 新增     | 标准业务路由 Mock 测试           |
| `apps/api/models.py`                                         | 保持不变 | 现有模型满足本篇需求             |
| `apps/api/dependencies.py`                                   | 保持不变 | 现有依赖注入机制满足本篇需求     |
| `apps/api/routes/stream.py`                                  | 保持不变 | 保留第七篇节点级 SSE             |
| `apps/api/routes/chart.py`                                   | 保持不变 | 保留第九篇图表接口               |
| `apps/workflow/graph_runner.py`、`pipeline.py`、`graph.py`、`state.py` | 保持不变 | 不改动工作流实现                 |

### 7.3 验收标准

本篇从路由组织、接口行为、依赖注入、数据模型和测试验证等方面进行验收。

| 验收项         | 验收要求                                                     |
| -------------- | ------------------------------------------------------------ |
| 路由拆分       | 新增 `apps/api/routes/api_v1.py`，不创建顶层 `routers/` 目录 |
| 应用入口       | `main.py` 不再定义同步 Chat 和第五篇文本流业务函数，只负责应用装配 |
| 同步 Chat      | `POST /api/v1/chat` 路径、请求模型和响应字段保持现有契约     |
| 同步 Chat 异常 | 当前实现返回 HTTP 200，通过 `success` 和 `error` 字段表达业务失败 |
| 文本流         | `POST /api/v1/chat/stream` 仍调用 `Pipeline.stream_run()`    |
| 文本流编码     | 多行 chunk 按 SSE 规范编码，空 chunk 不产生额外事件          |
| 文本流结束     | 正常完成发送 `[DONE]`；异常发送 `error` 事件后关闭连接，不发送 `[DONE]` |
| 工作流 SSE     | `POST /api/v1/chat/workflow/stream` 继续使用 `astream_with_metadata()`，事件协议不变 |
| 图表接口       | `/chart`、`/chart/data`、`/chart/render`、`/chart/stream` 继续注册并可用 |
| 依赖注入       | 路由通过 `Depends` 获取 Runner/Pipeline，不自行创建业务实例  |
| 模型契约       | 不无故修改 `ChatRequest`、`ChatResponse` 和嵌套模型          |
| 路径规范       | 使用 `config.paths` 和 `apps.*` 导入，不引入 `sys.path` 注入或项目绝对路径硬编码 |

**测试验收命令及要求：**

| 测试项目         | 执行命令                                                | 验收要求                 |
| ---------------- | ------------------------------------------------------- | ------------------------ |
| 代码语法检查     | `python -m compileall -q apps/api tests/test_api_v1.py` | 无语法错误               |
| 新增 API 测试    | `python -m pytest tests/test_api_v1.py -v`              | 11 个测试函数全部通过    |
| 响应映射回归测试 | `python -m pytest tests/test_api_repair_response.py -v` | 4 个测试全部通过         |
| 图表业务测试     | `python -m pytest tests/test_chart.py -v`               | 12 个测试全部通过        |
| 项目原有批量测试 | `python tests/run_all_tests.py`                         | 按实际运行结果记录       |
| 测试目录完整验证 | `python -m pytest tests -v`                             | 按实际收集和执行结果记录 |

需要明确以下测试边界：

1. `test_api_v1.py` 当前包含 11 个测试函数，主要验证本篇新增的同步 Chat 和第五篇文本流接口。
2. `test_api_repair_response.py` 主要验证 ChatResponse 中的 SQL 修复信息映射。
3. `test_chart.py` 主要验证图表推荐和图表数据构建等业务逻辑，不等同于 `/chart` 页面、JSON、模板渲染和 SSE 接口的完整 HTTP 集成测试。
4. `run_all_tests.py` 只执行项目原有的七类核心业务测试，不包含上述三个独立测试文件。
5. `python -m pytest tests -v` 可能受到 MySQL、LLM、Embedding 等外部服务及环境配置影响。环境依赖导致的测试无法执行，应与测试断言失败分别记录。

完成上述验收后，可以确认本篇完成了 FastAPI 应用入口与标准业务路由的分离，现有 Chat、文本流、工作流节点级 SSE 和图表接口继续保持各自职责。

## 8. 与下一篇的衔接

本篇完成的是 FastAPI 服务层整理：应用入口负责统一装配，路由按接口职责拆分，依赖注入统一提供并复用 GraphRunner/Pipeline，现有同步 Chat、文本流、工作流节点级 SSE 和图表接口保持原有入口与协议。

在此基础上，下一篇可以沿用本篇形成的 API 路由和工作流调用入口，继续扩展连续对话所需的能力。

因此，两篇的分工是：**本篇解决 FastAPI 服务层如何组织和承载现有接口；下一篇再解决连续对话如何关联请求并传递上下文。** 下一篇不需要重新设计本篇已经完成的应用装配和路由拆分。

