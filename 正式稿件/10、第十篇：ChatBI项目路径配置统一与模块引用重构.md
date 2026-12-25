# 第十篇 ChatBI 项目路径配置统一与模块引用重构

## 1. 本篇背景与建设目标

### 1.1 本篇改造背景

随着 ChatBI 项目逐步形成由 FastAPI、LangGraph、Text2SQL Agent、RAG 检索、SQL Validator、数据库服务和图表服务组成的应用结构，项目中的文件路径和 Python 模块引用也在不同阶段逐步演进。

在前期实现过程中更多的是以实现功能为主，并未过多考虑到系统设计的合理性以及重用等，如多种路径处理方式并存：

- `apps/api/main.py` 根据 `__file__` 计算项目根目录，并据此挂载 `static`。
- `apps/api/routes/chart.py` 分别计算模板目录和静态资源目录。
- `apps/workflow/pipeline.py` 将 `apps/agent`、`apps/service`、`apps/validator` 注入 `sys.path`，再使用不带包前缀的模块导入。
- `apps/validator/sql_validator.py` 将 `apps/service` 注入 `sys.path`，再导入 `db_config` 和 `mysql_service`。
- `apps/service/chatbi_service*.py` 使用硬编码的 `.env` 路径，并通过修改 `sys.path` 导入 RAG 模块。
- 多个 RAG 实现将 FAISS 索引文件固定为 `/data/chatbi/vector/...`；其中 `retrieval_service_2.py` 还包含特定服务器上的 Hugging Face 缓存绝对路径。
- 测试文件中既有项目根目录计算，也有直接写入 `/data/chatbi` 或将子目录加入 `sys.path` 的做法。
- `tests/run_all_tests.py` 使用绝对路径逐个启动测试脚本。

这样的写法在开发环境中可能可以运行，但它们将模块能否导入与启动目录、服务器目录结构或 `sys.path` 的临时修改绑定在一起，不利于迁移、测试和维护。

本篇承接第九篇已经形成的项目结构和图表功能实现。第九篇解决的是“查询结果如何经过图表推荐、数据转换和 API/前端展示”的业务问题；本篇解决的是“这些模块如何稳定定位文件、如何按 Python 包结构相互引用”的工程问题。本篇不重新实现第九篇的图表推荐 Agent、`result_dataset` 数据契约、`build_chart_data()`、图表路由行为或前端页面，而是在保持这些既有行为的前提下统一路径和模块引用。

### 1.2 重构概要说明

本篇以前面章节中实现的代码为对象，进行系统重构。重构概要如下：

| 检查对象 | 处理方式 |
|---|---|
| `config/paths.py` | 新增统一路径配置模块，并补充 `config/__init__.py` |
| 图表模板 | 常量保持当前路由行为 |
| 项目根目录 | 统一由 `config.paths` 提供 |
| API 依赖模块 | 保留规范包导入，不增加 `sys.path` |
| Workflow Pipeline | 改为 `apps.*` 包导入 |
| Validator | 改为 `apps.service.*` 包导入 |
| RAG 索引路径 | 改为路径常量或构造参数 |
| 模型路径 | 使用环境变量配置本地模型目录 |
| `.env` | 统一文件路径，保留各模块原有加载位置及 `override` 参数 |
| Router | 不新增顶层 `routers/` |
| 图表工具 | 不新增顶层 `utils/` |
| Scripts | 纳入路径常量统一；同时处理 `test_retrieval.py` 的模块导入副作用 |
| Knowledge | 增加 `KNOWLEDGE_DIR`、`SCHEMA_DIR`、`SCHEMA_FILE` |

下表列出本篇确认需要改动或明确保持不变的关键文件。

| 文件 | 当前处理情况 | 重构后处理 |
|---|---|---|
| `config/__init__.py` | 当前不存在 | 新增空包标记文件 |
| `config/paths.py` | 当前不存在 | 新增统一路径常量 |
| `scripts/__init__.py` | 当前不存在 | 若采用 `python -m scripts.*` 运行脚本，则新增空包标记；若继续使用 `python scripts/xxx.py`，必须单独验证脚本能从项目根目录导入 `config.paths`，不能假定当前工作目录必然自动进入模块搜索路径 |
| `.gitignore` | 当前不存在 | 新增，至少忽略 `.env`、`__pycache__/`、`*.pyc`；可按项目构建产物补充其他规则 |
| `.env.example` | 当前不存在 | 新增，只包含配置变量名和明显占位值，不得包含真实 API Key、数据库密码、令牌或生产凭据 |
| `apps/api/main.py` | 自行计算项目根目录和 `static` 路径 | 改用 `STATIC_DIR` |
| `apps/api/routes/chart.py` | 自行计算模板和静态目录 | 改用 `APP_TEMPLATE_DIR`、`STATIC_DIR` |
| `apps/api/dependencies.py` | 已使用 `apps.workflow.*` | 保持不变 |
| `apps/workflow/pipeline.py` | 注入三个子目录并裸导入 Agent/Service/Validator | 改为包导入 |
| `apps/workflow/graph.py` | 已使用包导入/相对导入 | 保持不变 |
| `apps/workflow/graph_runner.py` | 已使用包内相对导入 | 保持不变 |
| `apps/workflow/state.py` | 状态定义，不承担路径注入 | 保持不变 |
| `apps/validator/sql_validator.py` | 注入 `apps/service` 并裸导入数据库模块 | 改为 `apps.service.*` |
| `apps/service/db_config.py` | `.env` 路径硬编码，且 `override=True` | 改为 `ENV_FILE`，保留 `override=True` |
| `apps/service/config.py` | `LLMConfig.from_env()` 接收可选 `env_file` 参数并按调用方传入的路径加载，不硬编码项目 `.env` 路径 | 本篇不改其接口；如调用方传入项目 `.env`，调用方应使用 `ENV_FILE` |
| `apps/service/mysql_service.py` | 相对导入失败后回退裸导入 | 删除回退，保留相对导入 |
| `apps/service/chatbi_service.py` | `.env` 和 RAG 路径硬编码 | 改为 `ENV_FILE`、`apps.rag.*` |
| `apps/service/chatbi_service_byprompt.py` | `.env` 和 RAG 路径硬编码 | 同上 |
| `apps/service/chatbi_service_bypromptandsqlvalidator.py` | 多处 `sys.path` 注入及旧式 RAG 导入 | 改为 `ENV_FILE`、`apps.rag.*` |
| `apps/rag/retrieval_service.py` | FAISS 文件路径硬编码 | 改用向量路径常量 |
| `apps/rag/retrieval_service_2.py` | FAISS 路径和模型缓存路径硬编码 | 改用向量常量和 `EMBEDDING_MODEL_PATH` |
| `apps/rag/retrieval_service_withsqlvalidator.py` | FAISS 文件路径硬编码 | 改用向量路径常量 |
| `scripts/build_vector.py` | Schema、FAISS 索引和元数据路径硬编码 | 改用 `SCHEMA_FILE`、`VECTOR_INDEX_FILE`、`VECTOR_METADATA_FILE` |
| `scripts/extract_schema.py` | Schema 输出目录和文件路径硬编码 | 改用 `SCHEMA_DIR`、`SCHEMA_FILE`，保留目录创建行为 |
| `scripts/test_retrieval.py` | FAISS 路径硬编码，模块导入时即加载模型/索引并执行检索 | 改用向量路径常量，并将执行逻辑移入 `main()` |
| `tests/__init__.py` | 当前不存在 | 新增，支持 `python -m tests.*` |
| `tests/run_all_tests.py` | 固定 7 个测试脚本的绝对路径 | 改为项目根目录定位和模块方式启动 |
| `tests/test_mysql_service.py` | 注入 Service 目录并裸导入 | 改为 `apps.service.*` |
| `tests/test_retrieval.py` | 注入 RAG 目录并裸导入 | 改为 `apps.rag.*` |
| `tests/test_llm.py` | 硬编码项目根目录，包导入已正确 | 删除路径注入 |
| `tests/test_pipeline.py` | 硬编码项目根目录，包导入已正确 | 改为纯 pytest 单元测试，删除真实 LLM 依赖和路径注入。 |
| `tests/test_sql_validator.py` | 硬编码项目根目录，包导入已正确 | 删除路径注入 |
| `tests/test_text2sql_agent.py` | 硬编码项目根目录，包导入已正确 | 删除路径注入 |
| `tests/test_sql_repair_agent.py` | 硬编码项目根目录，包导入已正确 | 删除路径注入 |
| `tests/test_graph_runner.py` | 动态计算根目录后注入 `sys.path` | 改用项目根目录模块启动，删除冗余注入 |
| `tests/test_graph_runner_execute.py` | 动态计算根目录后注入 `sys.path` | 同上；运行前确认测试数据库 |
| `tests/test_langgraph.py` | 动态计算根目录后注入 `sys.path` | 同上 |
| `tests/test_repair_disabled.py` | 动态计算根目录后注入 `sys.path` | 同上 |
| `tests/test_repair_limit.py` | 动态计算根目录后注入 `sys.path` | 同上 |
| `tests/test_repair_scenario.py` | 动态计算根目录后注入 `sys.path` | 同上 |
| `tests/test_sql_repair_workflow.py` | 动态计算根目录后注入 `sys.path` | 同上 |
| `apps/service/test_langgraph.py` | 动态计算路径并注入 `apps` 目录 | 从项目根目录以包模块方式启动，删除冗余注入 |

`tests/test_result_analysis_agent.py`、`tests/test_chart.py`、`tests/test_echarts.py`、`tests/test_result_normalization.py` 等文件没有发现需要为本篇路径重构而修改的导入路径，不需要改动。

### 1.3 改造目标

本篇目标包括：

1. 建立唯一的项目根目录定位方式。
2. 将项目内稳定目录和数据文件路径集中定义。
3. 将跨模块导入统一为以 `apps` 为顶层包的绝对导入，包内局部依赖可继续使用相对导入。
4. 移除业务模块为实现导入而临时修改 `sys.path` 的做法。
5. 将模型、索引、`.env` 等部署相关路径与业务代码分离。
6. 修正测试入口中的硬编码路径，使测试可以从项目根目录通过模块方式运行。
7. 保持现有 API、LangGraph 工作流和业务执行职责不变。

### 1.4 不属于本篇的改造范围

本篇不调整以下业务逻辑：

- Text2SQL 的 Prompt、模型调用和 SQL 生成策略；
- LangGraph 节点划分、状态字段和工作流执行顺序；
- SQL 校验、SQL 修复和数据库执行规则；
- RAG 的向量检索算法、Embedding 维度和 FAISS 检索策略；
- 查询结果分析、图表推荐和图表数据转换规则；
- API 路由路径及请求、响应字段。

路径重构完成后，原有业务测试仍需回归，以确认本次基础设施调整没有破坏业务行为。

## 2. 路径与模块引用设计

### 2.1 项目根目录定位

项目根目录是包含 `apps/`、`static/`、`tests/` 等目录的 `chatbi/` 目录。

统一路径模块放在：

```text
chatbi/
└── config/
    ├── __init__.py
    └── paths.py
```

`paths.py` 通过自身文件位置反向定位项目根目录，不依赖当前工作目录，也不依赖固定的 `/data/chatbi`：

```python
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
```

这里的 `parents[1]` 对应 `config/` 目录的父目录，也就是项目根目录 `chatbi/`。该计算方式成立的前提是 `paths.py` 按上述位置存放；如果将配置文件移动到其他目录，必须同步调整。

### 2.2 统一路径配置原则

路径配置分为三类：

**第一类：项目结构路径。** 例如 `APPS_DIR`、`STATIC_DIR`、`TESTS_DIR` 和 API 模板目录。这些路径由项目目录结构决定。

**第二类：运行数据路径。** 例如 FAISS 索引和元数据文件。这些文件属于运行数据，不应在源码中散落服务器绝对路径。本篇默认将其定位到 `PROJECT_ROOT / "vector"`；当前部署根目录为 `/data/chatbi` 时，对应原源码使用的 `/data/chatbi/vector/`。三个检索类已有 `index_file`、`metadata_file` 构造参数，因此仍可由调用方传入其他位置。本次不额外增加向量目录环境变量，以免扩大本篇改造范围。若部署环境将索引和元数据放在项目目录之外，应由创建检索服务的调用方通过现有构造参数传入实际路径；不得在三个 RAG 类内部另行写入服务器绝对路径。未来若确需通过环境变量配置向量目录，应另行统一配置名称、优先级和相对路径规则，不应由三个实现分别读取环境变量。

**第三类：部署环境路径。** 例如 BGE-M3 模型目录。模型缓存位置因部署环境而异，不应将某一台服务器的用户目录写成所有环境通用的默认路径。应通过 `EMBEDDING_MODEL_PATH` 指定实际本地模型目录。

路径常量只负责计算默认路径，不负责保证文件已经存在。三个检索类已有 `index_file`、`metadata_file` 构造参数，因此路径优先级应明确为：调用方显式传入的参数优先，其次才是 `config.paths` 提供的默认路径。调用方传入绝对路径时直接使用；传入相对路径时，沿用 Python 当前工作目录解析相对路径的行为。若调用方希望相对项目根目录定位，应显式传入 `PROJECT_ROOT / 相对路径`，不要在不同检索类中各自采用不同解释规则。

当前实现是 `scripts/build_vector.py` 等向量索引写入方，检索模块则负责读取索引和元数据。`config/paths.py` 只提供路径常量，不应在导入时自动创建目录。当前的 `scripts/build_vector.py` 尚未在写入前显式创建 `VECTOR_DIR`；本篇目标改造要求由构建脚本在写入索引和 metadata 前执行 `VECTOR_DIR.mkdir(parents=True, exist_ok=True)`。检索服务仍应先将参数标准化为 `Path`，检查索引和元数据文件是否存在，再初始化模型，最后加载 FAISS 索引和元数据。这样可在加载较大的 Embedding 模型之前发现文件路径错误。

### 2.3 包导入与模块依赖原则

项目根目录是 Python 包导入的起点。项目内模块统一使用以下规则：

1. 跨顶层业务模块导入时，使用 `apps.xxx` 绝对导入。
2. 同一个包内部导入时，可以使用相对导入，例如 `from .db_config import DatabaseConfig`。
3. 不再为了导入 `apps/agent`、`apps/service` 或 `apps/validator` 而将这些子目录逐个加入 `sys.path`。
4. 不再使用 `from text2sql_agent import ...`、`from db_config import ...` 等依赖当前搜索路径的裸模块导入。
5. 项目启动和测试均从项目根目录执行，使用包模块路径启动。

推荐示例：

```python
from apps.agent.text2sql_agent import Text2SQLAgent
from apps.service.mysql_service import MySQLService
from apps.validator.sql_validator import SQLValidator
```

包内部示例：

```python
# apps/service/mysql_service.py
from .db_config import DatabaseConfig
```

不推荐示例：

```python
import sys
sys.path.insert(0, "/data/chatbi/apps/service")

from db_config import DatabaseConfig
```

不建议在每个业务模块中重复计算项目根目录并修改 `sys.path`。如果启动时确实需要设置模块搜索路径，应由统一的启动命令或部署配置完成，而不是由业务模块自行完成。

### 2.4 兼容现有模块的策略

本次源码中存在两套不同阶段形成的代码：

- 当前 LangGraph 主链路：`apps/api`、`apps/workflow`、`apps/agent`、`apps/validator`、`apps/service`、`apps/rag`。
- 早期独立服务实现：`apps/service/chatbi_service.py`、`chatbi_service_byprompt.py`、`chatbi_service_bypromptandsqlvalidator.py`，以及多个 RAG 实现。

本次不删除这些早期文件，但统一它们的包导入和路径配置，避免同一项目同时依赖多种导入规则。早期实现是否仍被生产入口调用，应通过实际调用关系和测试确认；不能仅因文件存在就认定它属于当前 API 主链路。

兼容策略不是永久保留裸模块导入，而是先将调用方和被调用方统一改成包导入，再删除原来为裸模块导入服务的 `sys.path` 注入代码。

## 3. 统一路径配置实现

### 3.1 新增配置包

在项目根目录（/data/chatbi）执行：

```bash
mkdir -p config
touch config/__init__.py
```

`config/__init__.py` 可以为空。它的作用是将 `config` 明确声明为 Python 包。为了让 `python -m tests.<模块名>` 的测试启动方式稳定，还需要按 5.4 节新增空文件 `tests/__init__.py`。

当前实现 `apps/agent/`、`apps/rag/` 和 `apps/validator/` 没有 `__init__.py`。由于上级 `apps/` 已是常规包，Python 3.10 支持将这些无 `__init__.py` 的子目录作为 namespace package 的组成部分使用。若项目后续的打包工具、IDE、静态检查工具或部署方式对常规包有明确要求，可以另行补齐空 `__init__.py`，但那是工具兼容性/包管理选择，不是本次路径重构的前置条件。

### 3.2 新增 `config/paths.py` 与 `environment.py`

创建文件 `/data/chatbi/config/paths.py`，内容如下：

```python
# -*- coding: utf-8 -*-
"""ChatBI 项目路径定义。

本模块只负责路径计算，不在导入时创建目录或加载环境变量。
"""

from pathlib import Path

# config/paths.py 的上两级目录为项目根目录
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 项目代码目录
APPS_DIR = PROJECT_ROOT / "apps"
API_DIR = APPS_DIR / "api"
API_ROUTES_DIR = API_DIR / "routes"
# apps/api/routes/chart.py 当前通过 parents[2] / "templates" 定位到此目录
APP_TEMPLATE_DIR = APPS_DIR / "templates"
AGENT_DIR = APPS_DIR / "agent"
RAG_DIR = APPS_DIR / "rag"
SERVICE_DIR = APPS_DIR / "service"
VALIDATOR_DIR = APPS_DIR / "validator"
WORKFLOW_DIR = APPS_DIR / "workflow"

# 脚本、知识库和 Schema 文件
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
KNOWLEDGE_DIR = PROJECT_ROOT / "knowledge"
SCHEMA_DIR = KNOWLEDGE_DIR / "schema"
SCHEMA_FILE = SCHEMA_DIR / "schema.json"

# 前端静态资源和测试目录
STATIC_DIR = PROJECT_ROOT / "static"
TESTS_DIR = PROJECT_ROOT / "tests"

# 当前源码中的环境文件位置
ENV_FILE = SERVICE_DIR / ".env"

# RAG 数据文件默认位置。
# 目录和文件是否存在由部署环境决定。
VECTOR_DIR = PROJECT_ROOT / "vector"
VECTOR_INDEX_FILE = VECTOR_DIR / "chatbi.index"
VECTOR_METADATA_FILE = VECTOR_DIR / "metadata.pkl"


__all__ = [
    "PROJECT_ROOT",
    "APPS_DIR",
    "API_DIR",
    "API_ROUTES_DIR",
    "APP_TEMPLATE_DIR",
    "AGENT_DIR",
    "RAG_DIR",
    "SERVICE_DIR",
    "VALIDATOR_DIR",
    "WORKFLOW_DIR",
    "SCRIPTS_DIR",
    "KNOWLEDGE_DIR",
    "SCHEMA_DIR",
    "SCHEMA_FILE",
    "STATIC_DIR",
    "TESTS_DIR",
    "ENV_FILE",
    "VECTOR_DIR",
    "VECTOR_INDEX_FILE",
    "VECTOR_METADATA_FILE",
]
```

这里没有定义 `ROUTERS_DIR`、`UTILS_DIR` 和 `FONTS_DIR`，因为截至当前功能实现没有对应目录或实际调用方。`SCRIPTS_DIR`、`KNOWLEDGE_DIR`、`SCHEMA_DIR` 和 `SCHEMA_FILE` 则因当前脚本及 Schema 文件确实存在而纳入配置。当前图表路由位于 `apps/api/routes/`，图表工具位于 `apps/service/chart_utils.py`。

创建文件 `/data/chatbi/config/environment.py`，内容如下：

```python
# -*- coding: utf-8 -*-
"""
ChatBI 环境变量加载模块。

统一加载项目环境配置文件。
环境文件路径由 config.paths 统一提供。
"""

from dotenv import load_dotenv

from config.paths import ENV_FILE


def load_environment():
    """
    加载项目环境变量。

    默认读取 apps/service/.env。
    不覆盖当前系统中已经存在的环境变量。
    本函数使用默认覆盖语义（override=False），不覆盖进程已有环境变量。
    apps/service/db_config.py 出于历史原因仍使用 load_dotenv(str(ENV_FILE), override=True)，两者语义不同，不要互相替换。
    """
    load_dotenv(str(ENV_FILE))
```



### 3.3 路径配置与环境变量加载

`paths.py` 不应在导入时自动调用 `load_dotenv()`。路径计算和环境变量加载属于不同职责。

当前 `.env` 文件实际位于 `apps/service/.env`。各模块仍在原有调用位置加载该文件，只将路径参数改为统一常量。对于原本使用默认覆盖规则的模块，替换示例如下：

```python
from dotenv import load_dotenv

from config.paths import ENV_FILE

load_dotenv(str(ENV_FILE))
```

`apps/service/db_config.py` 原本使用 `override=True`，必须保留为：

```python
load_dotenv(str(ENV_FILE), override=True)
```

`load_dotenv()` 默认不会覆盖已经存在的环境变量；`override=True` 则会覆盖。两种行为不能混为一谈。这里显式使用 `str(ENV_FILE)`，避免依赖不同版本 `python-dotenv` 对 `pathlib.Path`/`PathLike` 参数的兼容差异。实际部署环境应以其锁定的依赖版本为准。

本篇新增 `config/environment.py` 提供统一的 `load_environment()`，供测试文件和新增入口使用；但 `db_config.py` 和三个早期 ChatBIService 文件的原有 `load_dotenv()` 调用位置与 `override` 参数保持不动，避免改变已有模块的配置覆盖行为。两类加载方式并存：`load_environment()` 使用默认不覆盖语义，`db_config.py` 继续使用 `override=True`。

`.env` 路径正确与配置加载行为正确是两项不同的验收内容。实施后必须同时核对 `ENV_FILE` 的实际指向、各模块的 `load_dotenv()` 调用位置及 `override` 参数。可以只输出变量名、配置来源和文件是否存在，不输出变量值。

### 3.4 路径配置验证

路径配置模块本身不创建向量目录，也不保证索引、元数据或模型文件存在。验证时应分别检查：

- 计算出的项目根目录是否正确；
- 代码目录和静态目录是否存在；
- `.env` 是否存在（如果部署选择使用该文件）；
- FAISS 索引和元数据文件是否存在；
- 模型目录是否存在且可被当前 Embedding 库加载。

项目根目录验证：

```bash
python - <<'PY'
from config.paths import (
    PROJECT_ROOT,
    APPS_DIR,
    STATIC_DIR,
    TESTS_DIR,
    SCRIPTS_DIR,
    KNOWLEDGE_DIR,
    SCHEMA_DIR,
    SCHEMA_FILE,
    ENV_FILE,
    VECTOR_DIR,
    VECTOR_INDEX_FILE,
    VECTOR_METADATA_FILE,
)

print("PROJECT_ROOT:", PROJECT_ROOT)
print("APPS_DIR:", APPS_DIR, APPS_DIR.is_dir())
print("STATIC_DIR:", STATIC_DIR, STATIC_DIR.is_dir())
print("TESTS_DIR:", TESTS_DIR, TESTS_DIR.is_dir())
print("SCRIPTS_DIR:", SCRIPTS_DIR, SCRIPTS_DIR.is_dir())
print("KNOWLEDGE_DIR:", KNOWLEDGE_DIR, KNOWLEDGE_DIR.is_dir())
print("SCHEMA_DIR:", SCHEMA_DIR, SCHEMA_DIR.is_dir())
print("SCHEMA_FILE:", SCHEMA_FILE, SCHEMA_FILE.is_file())
print("ENV_FILE:", ENV_FILE, ENV_FILE.is_file())
print("VECTOR_INDEX_FILE:", VECTOR_INDEX_FILE, VECTOR_INDEX_FILE.is_file())
print("VECTOR_METADATA_FILE:", VECTOR_METADATA_FILE, VECTOR_METADATA_FILE.is_file())
PY
```

运行结果应为如下示例：

以下输出以当前服务器部署目录 `/data/chatbi` 为例；若项目部署在其他目录，输出中的 `PROJECT_ROOT` 及所有绝对路径会相应变化，但相对结构与布尔结果应一致。

```bash
PROJECT_ROOT: /data/chatbi
APPS_DIR: /data/chatbi/apps True
STATIC_DIR: /data/chatbi/static True
TESTS_DIR: /data/chatbi/tests True
SCRIPTS_DIR: /data/chatbi/scripts True
KNOWLEDGE_DIR: /data/chatbi/knowledge True
SCHEMA_DIR: /data/chatbi/knowledge/schema True
SCHEMA_FILE: /data/chatbi/knowledge/schema/schema.json True
ENV_FILE: /data/chatbi/apps/service/.env True
VECTOR_INDEX_FILE: /data/chatbi/vector/chatbi.index True
VECTOR_METADATA_FILE: /data/chatbi/vector/metadata.pkl True
```

注意：`ENV_FILE`、`VECTOR_INDEX_FILE` 和 `VECTOR_METADATA_FILE` 的 `False` 不一定表示路径计算错误，它也可能表示部署时尚未提供相应文件。

## 4. 核心模块路径与导入重构

本节按照当前实现真实存在的模块说明修改点。

### 4.1 API 模块

#### 4.1.1 `apps/api/main.py`

当前源码在文件中使用：

```python
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = PROJECT_ROOT / "static"
```

这段代码可以正确定位当前目录结构下的静态目录，但项目根目录定位逻辑与其他模块重复。

改为从统一路径模块导入：

```python
from config.paths import STATIC_DIR
```

经检查当前 `apps/api/main.py`，`Path` 仅用于原项目根目录和 `static` 路径计算；替换为 `STATIC_DIR` 后，可删除 `from pathlib import Path`。如果后续版本的文件中还有其他 `Path` 用法，则应保留该导入。静态资源挂载逻辑保持不变：

```python
if STATIC_DIR.is_dir():
    app.mount(
        "/static",
        StaticFiles(directory=str(STATIC_DIR)),
        name="static",
    )
```

本次只替换路径来源，不修改 `/static` 挂载前缀和 FastAPI 路由行为。

#### 4.1.2 `apps/api/routes/chart.py`

当前源码：

```python
from pathlib import Path

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates"
STATIC_DIR = Path(__file__).resolve().parents[3] / "static"
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
```

改为：

```python
from config.paths import APP_TEMPLATE_DIR, STATIC_DIR

TEMPLATE_DIR = APP_TEMPLATE_DIR
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
```

当前 `apps/api/routes/chart.py`，`Path` 仅用于原模板目录和静态目录计算；替换为 `APP_TEMPLATE_DIR`、`STATIC_DIR` 后，可删除 `from pathlib import Path`。`TEMPLATE_DIR` 这个局部变量可以保留，以减少对后续模板初始化代码的改动；也可以直接将 `APP_TEMPLATE_DIR` 传给 `Jinja2Templates`，但两种写法只选一种。

`STATIC_DIR` 仍用于 `/chart` 页面返回静态 HTML 的逻辑。模板目录必须指向当前路由实际使用的 `apps/templates/`。

#### 4.1.3 `apps/api/dependencies.py`

当前文件已经使用：

```python
from apps.workflow.graph_runner import ChatBIGraphRunner
```

这是符合本篇统一规则的包导入方式，不需要修改。

### 4.2 Workflow 模块

#### 4.2.1 `apps/workflow/pipeline.py`

这是本次需要优先处理的模块之一。

当前源码通过以下代码修改模块搜索路径：

```python
import os
import sys

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
APPS_DIR = os.path.dirname(CURRENT_DIR)

sys.path.insert(0, os.path.join(APPS_DIR, "agent"))
sys.path.insert(0, os.path.join(APPS_DIR, "service"))
sys.path.insert(0, os.path.join(APPS_DIR, "validator"))

from text2sql_agent import Text2SQLAgent
from sql_repair_agent import SQLRepairAgent
from sql_validator import SQLValidator
from mysql_service import MySQLService
from db_config import DatabaseConfigManager

from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.agent.result_analysis_agent import ResultAnalysisAgent
```

这种写法使 Pipeline 的导入依赖于前面注入的三个子目录。改造时应以当前 `pipeline.py` 实际已有的导入为准，只将裸模块名替换为 `apps.*` 包前缀。已经采用 apps.* 包导入的模块保持不变。

修改后的如下：

```python
from apps.agent.text2sql_agent import Text2SQLAgent
from apps.agent.sql_repair_agent import SQLRepairAgent
from apps.validator.sql_validator import SQLValidator
from apps.service.mysql_service import MySQLService
from apps.service.db_config import DatabaseConfigManager

from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.agent.result_analysis_agent import ResultAnalysisAgent
```

删除 `os`、`sys` 以及 `CURRENT_DIR`、`APPS_DIR` 和三条 `sys.path.insert()`。

在项目根目录执行：

```bash
python -c "from apps.workflow.pipeline import Text2SQLPipeline; print('Pipeline import OK')"
```

预期结果

```bash
Pipeline import OK
```

#### 4.2.2 `apps/workflow/graph.py`、`graph_runner.py` 和 `state.py`

当前源码中的主要跨模块导入已经采用包导入或相对导入，例如：

```python
from apps.service.result_normalizer import normalize_value
from apps.validator.sql_validator import SQLValidator
from .state import ChatBIState
```

以及：

```python
from .pipeline import Text2SQLPipeline
```

这些方式应保留，不需要修改。

### 4.3 RAG 模块

本次源码中存在三个检索实现：

- `apps/rag/retrieval_service.py`
- `apps/rag/retrieval_service_2.py`
- `apps/rag/retrieval_service_withsqlvalidator.py`

三个文件的 FAISS 索引和元数据默认路径均使用 `/data/chatbi/vector/...`。其中 `retrieval_service_2.py` 还将某台服务器的 BGE-M3 缓存快照路径写入源码，并设置 `local_files_only=True`。

#### 4.3.1 `retrieval_service.py`修改

三个检索类只统一索引和元数据文件参数，不统一改变各自的模型参数。当前三个构造函数的模型参数默认值并不相同：

| 文件 | 当前 `model_name` 默认值 |
|---|---|
| `retrieval_service.py` | `"BAAI/bge-m3"` |
| `retrieval_service_2.py` | `None` |
| `retrieval_service_withsqlvalidator.py` | `"BAAI/bge-m3"` |

因此，应在每个文件中保留原有 `model_name` 默认值，只将 `index_file` 和 `metadata_file` 的默认值改为统一常量。修改前还应逐个核对三个构造函数对显式 `None` 的处理契约：如果原实现明确以 `None` 表示“使用默认路径”，应保留 `index_file=None`、`metadata_file=None` 的参数形式，并在函数体内分别使用 `index_file or VECTOR_INDEX_FILE`、`metadata_file or VECTOR_METADATA_FILE` 解析；如果原实现不支持 `None` 作为默认路径，则不要为了统一形式擅自增加该语义。

当前实现，三个构造函数的 `index_file`、`metadata_file` 默认值均为 `/data/chatbi/vector/...` 字符串，并未将 `None` 定义为“使用默认路径”；本次按现有契约替换默认路径，不额外改变显式传入 `None` 的行为。

下面代码是修改后的 `retrieval_service.py` 文件内容：

```python

import pickle
from pathlib import Path

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE


class RetrievalService:
    def __init__(
        self,
        model_name="BAAI/bge-m3",
        index_file=VECTOR_INDEX_FILE,
        metadata_file=VECTOR_METADATA_FILE,
    ):
        print("loading embedding model...")
        self.model = SentenceTransformer(model_name)

        print("loading faiss index...")

        index_path = Path(index_file)
        metadata_path = Path(metadata_file)

        if not index_path.is_file():
            raise FileNotFoundError(
                f"FAISS 索引文件不存在: {index_path}"
            )

        if not metadata_path.is_file():
            raise FileNotFoundError(
                f"向量元数据文件不存在: {metadata_path}"
            )

        self.index = faiss.read_index(str(index_path))

        with metadata_path.open("rb") as f:
            self.metadata = pickle.load(f)

        print(f"loaded index records: {len(self.metadata)}")

    def search(self, question: str, top_k: int = 5):
        query_vector = self.model.encode(
            [question],
            normalize_embeddings=True,
        )
        query_vector = np.array(query_vector, dtype=np.float32)

        scores, ids = self.index.search(query_vector, top_k)

        results = []
        for score, idx in zip(scores[0], ids[0]):
            if idx < 0:
                continue

            item = self.metadata[idx]
            results.append({
                "score": float(score),
                "database": item.get("database"),
                "table": item.get("table"),
                "table_comment": item.get("table_comment", ""),
                "columns": item.get("columns", []),
            })
        return results


if __name__ == "__main__":
    service = RetrievalService()

    question = "最近30天销售额趋势"
    result = service.search(question, top_k=5)

    print("=" * 80)
    print("QUESTION:")
    print(question)
    print("=" * 80)
    print("RESULT:")
    for item in result:
        print(
            f"[{item['score']:.4f}] "
            f"{item['database']}.{item['table']} "
            f"{item['table_comment']}"
        )
```

#### 4.3.2 `retrieval_service_2.py` 修改

这个文件与第一个文件不同。除了 FAISS 索引和 metadata 路径硬编码之外，它还存在一个服务器专用的 BGE-M3 模型缓存路径。

因此，需要同时修改：

- FAISS 索引路径；
- metadata 路径；
- BGE-M3 模型路径配置。

修改后的文件内容如下：

```bash

import os
import pickle
from pathlib import Path

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE


class RetrievalService:
    def __init__(
        self,
        model_name=None,
        index_file=VECTOR_INDEX_FILE,
        metadata_file=VECTOR_METADATA_FILE,
    ):
        # 优先使用构造参数，其次使用环境变量。
        # 两者均未配置时，不再回退到某台服务器的个人缓存路径。
        model_path = model_name or os.getenv("EMBEDDING_MODEL_PATH")

        if not model_path:
            raise ValueError(
                "未配置 Embedding 模型目录，请设置 EMBEDDING_MODEL_PATH"
            )

        # 检查本地模型目录
        if not os.path.isdir(model_path):
            raise FileNotFoundError(
                f"Embedding 模型目录不存在: {model_path}"
            )

        # 仅从本地加载模型，不访问 Hugging Face 下载模型
        self.model = SentenceTransformer(
            model_path,
            local_files_only=True,
        )

        # 加载 FAISS 索引和元数据
        index_path = Path(index_file)
        metadata_path = Path(metadata_file)

        if not index_path.is_file():
            raise FileNotFoundError(
                f"FAISS 索引文件不存在: {index_path}"
            )

        if not metadata_path.is_file():
            raise FileNotFoundError(
                f"向量元数据文件不存在: {metadata_path}"
            )

        self.index = faiss.read_index(str(index_path))

        with metadata_path.open("rb") as f:
            self.metadata = pickle.load(f)

        print(f"检索服务初始化完成，共 {len(self.metadata)} 张表")

    def search(
        self,
        question: str,
        top_k: int = 5,
    ):
        query_vector = self.model.encode(
            [question],
            normalize_embeddings=True,
        )
        query_vector = np.array(query_vector, dtype=np.float32)

        scores, ids = self.index.search(query_vector, top_k)

        results = []
        for score, idx in zip(scores[0], ids[0]):
            if idx < 0:
                continue

            item = self.metadata[idx]
            results.append({
                "score": float(score),
                "database": item.get("database"),
                "table": item.get("table"),
                "table_comment": item.get("table_comment", ""),
                "columns": item.get("columns", []),
            })

        return results

    def build_schema_context(
        self,
        question: str,
        top_k: int = 5,
        include_columns: bool = True,
    ):
        """
        构建 Schema 上下文，同时返回涉及的所有数据库。

        Returns:
            tuple: (schema_context, databases)
            databases 已按字符串排序，避免 list(set) 顺序不稳定。
        """
        tables = self.search(question=question, top_k=top_k)

        context_list = []
        databases = set()

        for table in tables:
            block = []

            db_name = table.get("database", "")
            table_name = table.get("table", "")
            table_comment = table.get("table_comment", "")

            block.append(f"数据库: {db_name}")
            block.append(f"表名: {table_name}")
            block.append(f"说明: {table_comment}")

            if include_columns and table.get("columns"):
                block.append("字段列表:")
                for col in table["columns"]:
                    col_name = col.get("name", "")
                    col_type = col.get("type", "")
                    col_comment = col.get("comment", "")
                    block.append(
                        f"  - {col_name} "
                        f"({col_type}) "
                        f"{col_comment}"
                    )

            context_list.append("\n".join(block))

            if db_name:
                databases.add(db_name)

        return (
            "\n\n" + ("\n" + "=" * 80 + "\n").join(context_list),
            sorted(databases),
        )


if __name__ == "__main__":
    service = RetrievalService()

    question = "统计每人项目管理的个数"
    context, databases = service.build_schema_context(question, top_k=5)
    print("涉及数据库:", databases)
    print(context)
```

修改后，`retrieval_service_2.py` 不再使用源码中的服务器缓存路径。因此，需要在启动 FastAPI 服务之前配置模型目录。以下介绍几种配置方式，任选一种即可。

**方式一：手动导入**

```bash
export EMBEDDING_MODEL_PATH="/home/opsadm/.cache/huggingface/hub/models--BAAI--bge-m3/snapshots/5617a9f61b028005a4858fdac845db406aefb181"
```

只对当前终端会话及其启动的子进程有效。退出终端、重新登录或启动新的 Shell 后，可能需要重新配置。

**方式二：写入用户环境配置**

**适合手动启动项目**，将配置写入 `~/.bashrc`，执行

```bash
cat >> ~/.bashrc <<'EOF'

# ChatBI Embedding Model
export EMBEDDING_MODEL_PATH="/home/opsadm/.cache/huggingface/hub/models--BAAI--bge-m3/snapshots/5617a9f61b028005a4858fdac845db406aefb181"
EOF
```

使之立即生效：

```bash
source ~/.bashrc
```

以后重新登录，Bash 会自动加载这个配置，不需要再手动执行 `export`。本示例使用的是该方法。

**方式三：写入项目 `.env` 文件**

如果希望模型路径跟随 ChatBI 项目配置，而不是依赖某个 Linux 用户的 Shell 环境，可以采用这种方式。

在 `apps/service/` 下创建或修改 `.env`（路径由 `config.paths.ENV_FILE` 定义）。

```bash
cd /data/chatbi/apps/service
vi .env
```

添加：

```bash
EMBEDDING_MODEL_PATH=/home/opsadm/.cache/huggingface/hub/models--BAAI--bge-m3/snapshots/5617a9f61b028005a4858fdac845db406aefb181
```

注意：**创建** `.env` **文件本身不会自动将变量加载到 Python 环境中。**

需要确认项目是否已经使用 `python-dotenv`，并在应用启动入口加载，例如：

```python
from dotenv import load_dotenv
load_dotenv()
```

建议在项目统一配置模块中加载，而不是在三个 RAG 文件中分别加载。本示例部分也使用了该方式。

方式四：**配置到 systemd 服务**

**适合正式部署**。如果 ChatBI 是通过 systemd 启动的，建议将环境变量配置到服务文件中。

例如：

```bash
[Service]
Environment="EMBEDDING_MODEL_PATH=/home/opsadm/.cache/huggingface/hub/models--BAAI--bge-m3/snapshots/5617a9f61b028005a4858fdac845db406aefb181"
```

修改后执行：

```bash
sudo systemctl daemon-reload
sudo systemctl restart chatbi
```

这里的 `chatbi` 需要替换为实际服务名称。

在以上四种配置方式完后，可做如下确认是否完成正确的配置（上述的配置路径根据你的环境而定）。

检查：

```bash
echo "$EMBEDDING_MODEL_PATH"

ls -l "$EMBEDDING_MODEL_PATH"
```

该目录包含以下模型文件：

```bash
drwxrwxr-x 2 opsadm opsadm 25 Aug  3 11:39 1_Pooling
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 10:55 config.json -> ../../blobs/e6eda1c72da8f9dc30fdd9b69c73d35af3b7a7ad
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 10:55 config_sentence_transformers.json -> ../../blobs/1fba91c78a6c8e17227058ab6d4d3acb5d8630a9
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 10:55 modules.json -> ../../blobs/952a9b81c0bfd99800fabf352f69c7ccd46c5e43
lrwxrwxrwx 1 opsadm opsadm 76 Aug  3 11:36 pytorch_model.bin -> ../../blobs/b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 10:55 README.md -> ../../blobs/e5a320176edd6ee1cfb256e68ee5ac0004de9447
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 10:55 sentence_bert_config.json -> ../../blobs/0140ba1eac83a3c9b857d64baba91969d988624b
lrwxrwxrwx 1 opsadm opsadm 76 Aug  3 11:37 sentencepiece.bpe.model -> ../../blobs/cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 11:39 special_tokens_map.json -> ../../blobs/b1879d702821e753ffe4245048eee415d54a9385
lrwxrwxrwx 1 opsadm opsadm 52 Aug  3 11:36 tokenizer_config.json -> ../../blobs/dc69ac559dcba2694012009aaa108c614541789a
lrwxrwxrwx 1 opsadm opsadm 76 Aug  3 11:39 tokenizer.json -> ../../blobs/21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08
```

再检查目录是否存在：

```bash
test -d "$EMBEDDING_MODEL_PATH" \
    && echo "模型目录存在" \
    || echo "模型目录不存在"
```

如果模型实际安装在某个 Hugging Face cache snapshot 目录下，可以将真实 snapshot 目录配置给 `EMBEDDING_MODEL_PATH`，但不应再将它写死在 Python 源码中。

#### 4.3.3 `retrieval_service_withsqlvalidator.py`修改

这个文件的路径修改与第一个文件（`retrieval_service.py`）基本一致。需要特别注意：它与 `retrieval_service_2.py` 的模型加载方式不同。

修改后的完整文件内容如下：

```python

import pickle
from pathlib import Path

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE


class RetrievalService:
    def __init__(
        self,
        model_name="BAAI/bge-m3",
        index_file=VECTOR_INDEX_FILE,
        metadata_file=VECTOR_METADATA_FILE,
    ):
        self.model = SentenceTransformer(model_name)

        index_path = Path(index_file)
        metadata_path = Path(metadata_file)

        if not index_path.is_file():
            raise FileNotFoundError(
                f"FAISS 索引文件不存在: {index_path}"
            )

        if not metadata_path.is_file():
            raise FileNotFoundError(
                f"向量元数据文件不存在: {metadata_path}"
            )

        self.index = faiss.read_index(str(index_path))

        with metadata_path.open("rb") as f:
            self.metadata = pickle.load(f)

        print(f"检索服务初始化完成，共 {len(self.metadata)} 张表")

    def search(self, question: str, top_k: int = 5):
        query_vector = self.model.encode(
            [question],
            normalize_embeddings=True,
        )
        query_vector = np.array(query_vector, dtype=np.float32)

        scores, ids = self.index.search(query_vector, top_k)

        results = []
        for score, idx in zip(scores[0], ids[0]):
            if idx < 0:
                continue

            item = self.metadata[idx]
            results.append({
                "score": float(score),
                "database": item.get("database"),
                "table": item.get("table"),
                "table_comment": item.get("table_comment", ""),
                "columns": item.get("columns", []),
            })
        return results

    def build_schema_context(
        self,
        question: str,
        top_k: int = 5,
        include_columns: bool = True,
    ):
        """
        构建 Schema 上下文，同时返回涉及的所有数据库。

        Returns:
            tuple: (schema_context, databases)
        """
        tables = self.search(question=question, top_k=top_k)

        context_list = []
        databases = set()

        for table in tables:
            block = []
            db_name = table.get("database", "")
            table_name = table.get("table", "")
            table_comment = table.get("table_comment", "")

            block.append(f"数据库: {db_name}")
            block.append(f"表名: {table_name}")
            block.append(f"说明: {table_comment}")

            if include_columns and table.get("columns"):
                block.append("字段列表:")
                for col in table["columns"]:
                    col_name = col.get("name", "")
                    col_type = col.get("type", "")
                    col_comment = col.get("comment", "")
                    block.append(f"  - {col_name} ({col_type}) {col_comment}")

            context_list.append("\n".join(block))

            if db_name:
                databases.add(db_name)

        return (
            "\n\n" + ("\n" + "=" * 80 + "\n").join(context_list),
            list(databases),
        )


if __name__ == "__main__":
    service = RetrievalService()
    question = "统计每人项目管理的个数"
    context, databases = service.build_schema_context(question, top_k=5)
    print("涉及数据库:", databases)
    print(context)
```

### 4.4 Service 模块

#### 4.4.1 `apps/service/db_config.py`

当前源码：

```python
from dotenv import load_dotenv
load_dotenv("/data/chatbi/apps/service/.env", override=True)
```

改为：

```python
from dotenv import load_dotenv

from config.paths import ENV_FILE

load_dotenv(str(ENV_FILE), override=True)
```

这里保留了当前源码的 `override=True` 行为：`.env` 中的同名配置会覆盖进程环境中已经存在的值。

#### 4.4.2 `apps/service/mysql_service.py`

当前文件包含兼容式导入：

```python
try:
    from .db_config import DatabaseConfig
except ImportError:
    from db_config import DatabaseConfig
```

统一包导入后改为：

```python
from .db_config import DatabaseConfig
```

删除 `except ImportError` 分支。这里的回退导入会掩盖包导入问题，并使模块在不同启动方式下引用不同的 `db_config` 模块。

#### 4.4.3 三个早期 ChatBIService 文件

以下文件当前通过硬编码 `.env` 路径和 `sys.path` 导入 RAG，其中前两个文件将 `apps/rag` 加入搜索路径后导入 `retrieval_service_2`；第三个文件则加入项目根目录、`apps` 和 `apps/service`，再使用 `rag.retrieval_service_withsqlvalidator`。

统一改为包导入：

```python
from apps.rag.retrieval_service_2 import RetrievalService
```

删除对应的 `sys.path.insert()`，并将 `.env` 路径替换为 `config.paths.ENV_FILE`。具体修改后的结果如下。

- `apps/service/chatbi_service.py`

将顶部导入内容替换成（完整替换）

```python
"""
ChatBI 服务：整合检索 + LLM 生成 SQL
"""

import os
import re
from typing import Optional, Dict, Any

from dotenv import load_dotenv

from config.paths import ENV_FILE
from apps.rag.retrieval_service_2 import RetrievalService
from .llm_service import LLMServiceFactory

load_dotenv(str(ENV_FILE))
```

- `apps/service/chatbi_service_byprompt.py`

将顶部导入内容替换成（完整替换）

```python
import os
from typing import Optional, Dict, Any

from dotenv import load_dotenv

from config.paths import ENV_FILE
from apps.rag.retrieval_service_2 import RetrievalService
from .llm_service import LLMServiceFactory
from .config import LLMConfig
from .prompt_templates import PromptTemplates

load_dotenv(str(ENV_FILE))
```

- `apps/service/chatbi_service_bypromptandsqlvalidator.py`

将顶部导入内容替换成（完整替换）

```python
"""
ChatBI 服务：基于 Prompt 模板和 SQL Validator 生成 SQL
"""

import os
from typing import Optional, Any, List, Dict

from dotenv import load_dotenv

from config.paths import ENV_FILE
from apps.rag.retrieval_service_withsqlvalidator import RetrievalService
from .llm_service import LLMServiceFactory
from .config import LLMConfig
from .prompt_templates import PromptTemplates

load_dotenv(str(ENV_FILE))
```

#### 4.4.4 `apps/service/llm_deepseek.py`

该文件中已有：

```python
from .llm_service import BaseLLMService, ChatResponse
```

属于正确的包内相对导入，应予保留。文件内部其他延迟导入也应按实际包结构检查，不应为统一导入风格而改变 SSE 或 LLM 调用行为。

#### 4.4.5 其他 Service 文件及同名模块区分

`apps/service/config.py` 中的 `LLMConfig.from_env(env_file)` 接收调用方传入的可选 `.env` 路径，没有硬编码 `/data/chatbi`。

`prompt_templates.py`、`llm_service.py`、`result_normalizer.py`、`chart_utils.py` 等文件应继续由其包路径引用，不需要修改。对于跨模块引用，统一使用明确的包路径，例如：

```python
from apps.service.chart_utils import build_chart_data
from apps.service.result_normalizer import normalize_value
from apps.service.prompt_templates import PromptTemplates
from apps.service.llm_service import LLMServiceFactory
```

需要特别区分两个同名但职责和实现不同的文件：

- `apps/service/sql_validator.py`：由早期 `apps/service/chatbi_service_bypromptandsqlvalidator.py` 通过包内相对导入 `.sql_validator` 使用。
- `apps/validator/sql_validator.py`：由当前 Agent、Workflow 主链路通过 `apps.validator.sql_validator` 使用。

它们不能因为类名相同就互相替换。本篇只统一模块引用，不合并两套验证器，也不改变各自的业务职责。

### 4.5 Agent 模块

当前 Agent 模块已经采用 `apps.*` 绝对导入，例如：

```python
from apps.service.prompt_templates import PromptTemplates
from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
from apps.service.db_config import DatabaseConfigManager
from apps.validator.sql_validator import SQLValidator
from apps.rag.retrieval_service_2 import RetrievalService
```

这些导入方式符合统一规则，应保留。

当前该目录下的文件列表如下：

- `apps/agent/text2sql_agent.py`
- `apps/agent/sql_repair_agent.py`
- `apps/agent/result_analysis_agent.py`
- `apps/agent/chart_recommendation_agent.py`

当前实现的这四个文件不需要修改。

### 4.6 Validator 模块

`apps/validator/sql_validator.py` 当前通过以下方式导入 Service：

```python
import os
import sys

SERVICE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../service")
)
if SERVICE_DIR not in sys.path:
    sys.path.insert(0, SERVICE_DIR)

from db_config import DatabaseConfigManager
from mysql_service import MySQLService
```

改为：

```python
from apps.service.db_config import DatabaseConfigManager
from apps.service.mysql_service import MySQLService
```

删除 `SERVICE_DIR` 计算和对应的 `sys.path` 修改，其他不变。

修改后的导入区应如下：

```python
import re
from typing import Any, Dict, List, Optional

import sqlglot
from sqlglot import expressions as exp
from sqlglot import parse_one
from sqlglot.errors import ParseError

from apps.service.db_config import DatabaseConfigManager
from apps.service.mysql_service import MySQLService
```

该修改使 Validator 依赖明确指向 `apps.service` 包，不再依赖运行时搜索路径中是否存在 `apps/service`。

### 4.7 Router 模块

当前项目的路由文件位于 `apps/api/routes/` 目录下，主要涉及以下两个文件：

- `apps/api/routes/chart.py`：负责图表相关接口。
- `apps/api/routes/stream.py`：负责 LangGraph 工作流流式接口。

这两个文件已经采用项目包路径导入依赖。例如，图表路由通过 `apps.service.chart_utils` 等包路径引用 Service 模块，流式路由通过相对导入引用路由包内部的依赖模块：

```python
from ..dependencies import get_graph_runner_instance
from ..models import ChatRequest
```

上述相对导入属于 Python 包内部的正常模块引用方式，不需要修改。

### 4.8 Scripts 模块

当前文件夹下文件列表：

- `scripts/build_vector.py`
- `scripts/extract_schema.py`
- `scripts/test_retrieval.py`
- `scripts/test_bge.py`，该文件不需要修改

`scripts/build_vector.py`、`scripts/extract_schema.py`、`scripts/test_retrieval.py` 中均存在 `/data/chatbi` 绝对路径（具体变量见各小节），应从 `config.paths` 导入对应路径常量。

**（1）`scripts/build_vector.py`**

删除原脚本顶部的以下三个字符串赋值：

```python
SCHEMA_FILE = "/data/chatbi/knowledge/schema/schema.json"
INDEX_FILE = "/data/chatbi/vector/chatbi.index"
META_FILE = "/data/chatbi/vector/metadata.pkl"
```

在文件顶部统一导入一次：

```python
from config.paths import (
    SCHEMA_FILE,
    VECTOR_DIR,
    VECTOR_INDEX_FILE,
    VECTOR_METADATA_FILE,
)
```

在原有 `main()` 中生成 `index` 和 `metadata` 之后、写入文件之前，加入：

```python
VECTOR_DIR.mkdir(parents=True, exist_ok=True)
faiss.write_index(index, str(VECTOR_INDEX_FILE))
with VECTOR_METADATA_FILE.open("wb") as f:
    pickle.dump(metadata, f)
```

修改后的文件内容如下：

```python

import json
import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import (
    SCHEMA_FILE,
    VECTOR_DIR,
    VECTOR_INDEX_FILE,
    VECTOR_METADATA_FILE,
)

MODEL_NAME = "BAAI/bge-m3"


def build_document(item: dict) -> str:
    lines = [
        f"数据库：{item.get('database', '')}",
        f"表名：{item.get('table', '')}",
        f"说明：{item.get('table_comment', '')}",
    ]
    for col in item.get("columns", []):
        lines.append(
            f"字段：{col.get('name', '')} | "
            f"类型：{col.get('type', '')} | "
            f"说明：{col.get('comment', '')}"
        )
    return "\n".join(lines)


def main():
    print(f"加载 Embedding 模型：{MODEL_NAME}")
    model = SentenceTransformer(MODEL_NAME)

    with open(SCHEMA_FILE, "r", encoding="utf-8") as f:
        schemas = json.load(f)

    documents = []
    metadata = []

    for item in schemas:
        documents.append(build_document(item))
        metadata.append({
            "database": item["database"],
            "table": item["table"],
            "table_comment": item.get("table_comment", ""),
            "columns": item.get("columns", []),
        })

    print(f"开始向量化，共 {len(documents)} 张表")
    vectors = model.encode(
        documents,
        normalize_embeddings=True,
        show_progress_bar=True,
    )
    vectors = np.array(vectors, dtype=np.float32)

    dimension = vectors.shape[1]
    print(f"向量维度：{dimension}")

    # normalize_embeddings=True + IndexFlatIP 等价于余弦相似度
    index = faiss.IndexFlatIP(dimension)
    index.add(vectors)

    # 写入前创建向量目录
    VECTOR_DIR.mkdir(parents=True, exist_ok=True)

    # 保存 FAISS 索引
    faiss.write_index(index, str(VECTOR_INDEX_FILE))

    # 保存 metadata
    with VECTOR_METADATA_FILE.open("wb") as f:
        pickle.dump(metadata, f)

    print("构建完成")
    print("索引文件：", VECTOR_INDEX_FILE)
    print("元数据文件：", VECTOR_METADATA_FILE)


if __name__ == "__main__":
    main()
```

**（2）`scripts/extract_schema.py`**

当前实现中，`OUTPUT_DIR` 固定为 `/data/chatbi/knowledge/schema`，`OUTPUT_FILE` 固定为该目录下的 Schema 文件 `/data/chatbi/knowledge/schema/schema.json`。因此，目录常量对应 `SCHEMA_DIR`，文件常量对应 `SCHEMA_FILE`；不能把 `OUTPUT_FILE` 也描述为目录。改为：

```python
from config.paths import SCHEMA_DIR, SCHEMA_FILE
```

将 `Path(OUTPUT_DIR).mkdir(...)` 改为 `SCHEMA_DIR.mkdir(parents=True, exist_ok=True)`，并将输出文件打开操作改为 `SCHEMA_FILE.open("w", encoding="utf-8")`。数据库环境变量读取、SQL 查询和 Schema JSON 字段结构保持不变。

注意：该文件当前在模块顶层读取必需的数据库环境变量，因此导入它也可能因环境变量缺失而失败；导入测试应将这种配置错误与模块路径错误区分。将 `OUTPUT_DIR`、`OUTPUT_FILE` 改为 `SCHEMA_DIR`、`SCHEMA_FILE` 之前，先全文件检索旧变量名；若原脚本其他位置仍引用，应一并替换或保留局部别名，避免只改一处造成 `NameError`。

修改后的文件内容如下：

```python

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ChatBI Schema Extractor

作用：从 MySQL information_schema 提取元数据，生成 ChatBI Schema Knowledge Base。
输出：由 config.paths.SCHEMA_FILE 指定的 Schema 文件。

安全：连接信息从环境变量读取，不在代码中硬编码密码。
"""

import json
import os

import pymysql

from config.paths import SCHEMA_DIR, SCHEMA_FILE


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少环境变量：{name}")
    return value


MYSQL_CONFIG = {
    "host": _required_env("CHATBI_MYSQL_HOST"),
    "port": int(os.getenv("CHATBI_MYSQL_PORT", "3306")),
    "user": _required_env("CHATBI_MYSQL_USER"),
    "password": _required_env("CHATBI_MYSQL_PASSWORD"),
    "charset": "utf8mb4",
}

# 需要采集的数据库，从环境变量读取，逗号分隔
DATABASES = [
    db.strip()
    for db in os.getenv("CHATBI_MYSQL_DATABASES", "").split(",")
    if db.strip()
]


def get_tables(cursor, db_name):
    sql = """
        SELECT
            TABLE_NAME,
            IFNULL(TABLE_COMMENT, '')
        FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = %s
          AND TABLE_TYPE = 'BASE TABLE'
        ORDER BY TABLE_NAME
    """
    cursor.execute(sql, (db_name,))
    return cursor.fetchall()


def get_columns(cursor, db_name, table_name):
    sql = """
        SELECT
            COLUMN_NAME,
            COLUMN_TYPE,
            IS_NULLABLE,
            COLUMN_KEY,
            IFNULL(COLUMN_COMMENT, '')
        FROM information_schema.COLUMNS
        WHERE TABLE_SCHEMA = %s
          AND TABLE_NAME = %s
        ORDER BY ORDINAL_POSITION
    """
    cursor.execute(sql, (db_name, table_name))
    return cursor.fetchall()


def build_schema():
    if not DATABASES:
        raise RuntimeError("CHATBI_MYSQL_DATABASES 为空，请配置需要采集的库名")

    conn = pymysql.connect(**MYSQL_CONFIG)
    result = []

    try:
        with conn.cursor() as cursor:
            for db_name in DATABASES:
                tables = get_tables(cursor, db_name)
                print(f"[{db_name}] 表数量：{len(tables)}")

                for table in tables:
                    table_name = table[0]
                    table_comment = table[1]

                    columns = get_columns(cursor, db_name, table_name)

                    item = {
                        "database": db_name,
                        "table": table_name,
                        "table_comment": table_comment,
                        "columns": [],
                    }

                    for col in columns:
                        item["columns"].append({
                            "name": col[0],
                            "type": col[1],
                            "nullable": col[2],
                            "key": col[3],
                            "comment": col[4],
                        })

                    result.append(item)
    finally:
        conn.close()

    # 创建 Schema 输出目录
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)

    # 写入 Schema 文件
    with SCHEMA_FILE.open("w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"Export Success: {SCHEMA_FILE}")
    print(f"Total Tables: {len(result)}")


if __name__ == "__main__":
    build_schema()
```



**（3）`scripts/test_retrieval.py`**

当前 `scripts/test_retrieval.py` 中 FAISS 索引路径和 metadata 路径对应的变量名以原脚本源码为准；改造时把硬编码 `/data/chatbi/vector/...` 的那几处分别替换为 `VECTOR_INDEX_FILE`、`VECTOR_METADATA_FILE`，把模块顶层的模型加载、索引读取、检索执行整体移入 `main()`。

当前文件在模块导入时立即加载 `SentenceTransformer`、FAISS 索引和 metadata，并执行检索。这会导致仅导入模块也触发模型文件读取和检索操作。改造时应将模型初始化、索引读取、问题向量化和结果打印整体放入 `main()`，并保留：

```python
from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE

MODEL_NAME = "BAAI/bge-m3"


def main() -> int:
    # 在函数内部加载模型、索引、metadata 并执行原有检索逻辑
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

以上为结构示意，不是对原脚本业务逻辑的替代。修改后的文件内容如下：

```python

import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE

MODEL_NAME = "BAAI/bge-m3"


def main() -> int:
    # 加载 Embedding 模型
    model = SentenceTransformer(MODEL_NAME)

    # 读取 FAISS 索引
    index = faiss.read_index(str(VECTOR_INDEX_FILE))

    # 读取 metadata
    with VECTOR_METADATA_FILE.open("rb") as f:
        metadata = pickle.load(f)

    # 保留原有查询文本
    question = "最近30天销售额趋势"

    # 查询文本向量化
    query_vector = model.encode(
        [question],
        normalize_embeddings=True,
    )
    query_vector = np.array(query_vector, dtype=np.float32)

    # 执行 Top-5 检索
    scores, ids = index.search(query_vector, 5)

    print("\n问题:", question)
    print("\n检索结果:")

    for score, idx in zip(scores[0], ids[0]):
        if idx < 0:
            continue

        table = metadata[idx]
        print(
            f"score={score:.4f} | "
            f"{table['database']}.{table['table']} | "
            f"{table['table_comment']}"
        )

    return 0

# 既可以直接运行，也可以通过模块方式运行
if __name__ == "__main__":
    raise SystemExit(main())
```

实际迁移时应完整保留原查询文本、向量编码参数、Top-K 数量和输出字段。将逻辑放入 `main()` 的目的，是避免模块导入副作用；不是改变检索算法。`scripts/test_retrieval.py` 是独立脚本，不属于 `tests/run_all_tests.py` 当前保留的七个模块，因此不要求输出 `[TEST-START]`/`[TEST-END]` 批量标记；若以后纳入批量编排，应另行定义标记和超时策略。执行时建议从项目根目录使用 `python -m scripts.test_retrieval`，并新增 `scripts/__init__.py`；直接执行 `python scripts/test_retrieval.py` 仅作为兼容验证方式，不作为验收方式。

**（4）新增`scripts/__init__.py`**

`__init__.py`是个空文件，自行创建。

三个脚本推荐统一使用 `python -m scripts.<模块名>` 运行，并新增 `scripts/__init__.py`：

```bash
python -m scripts.build_vector
python -m scripts.extract_schema
python -m scripts.test_retrieval
```

`python scripts/xxx.py` 仅作为兼容验证方式，不作为验收通过方式；若确需支持直接脚本方式，应在脚本入口明确处理模块搜索路径，或在部署命令中设置 `PYTHONPATH`，并单独记录验证结果。脚本执行依赖数据库、模型和向量文件时，应分别满足对应前置条件；不能把脚本导入成功等同于业务执行成功。不要把 `scripts/test_retrieval.py` 与 `tests/test_retrieval.py` 混为一谈：前者是独立检索验证脚本，后者是七个批量测试子模块之一。

## 5. 测试文件修改及验证

本节主要解决 ChatBI 项目中遗留的绝对路径、`sys.path` 动态注入、裸模块导入以及测试脚本启动方式不统一等问题。

本次改造不只是将 `/data/chatbi` 替换成路径配置常量，还需要统一 Python 包导入方式和测试模块的执行方式，避免项目在不同服务器、不同启动目录以及不同执行入口下出现模块导入错误。

本节范围包括：

- 清理测试文件中的固定绝对路径注入；
- 清理动态计算项目根目录后注入 `sys.path` 的代码；
- 将裸模块导入改为完整包路径；
- 修正 pytest 测试函数通过 `return False` 表达失败的问题；
- 统一七个批量测试模块的手工执行入口；
- 重构 `tests/run_all_tests.py`；
- 增加 `tests/__init__.py`；
- 保留不涉及上述问题的测试文件和原有测试行为。

本节不要求修改已经采用正确包路径、且没有相关路径注入问题的业务模块、RAG模块和 API 路由模块。

### 5.1 本节背景、范围与问题分类

修改原则是：**先按问题类型建立总览，再以文件为单位集中完成全部修改。同一个文件只在一个小节中给出修改内容，不在其他小节重复要求修改。**

本节不要求修改已经采用正确包路径、且没有相关路径注入问题的业务模块、RAG模块和 API 路由模块。

七个批量测试文件分为两类执行模式：6 个手工测试模块（`test_mysql_service.py`、`test_sql_validator.py`、`test_retrieval.py`、`test_llm.py`、`test_text2sql_agent.py`、`test_sql_repair_agent.py`）采用 `_run_tests()` + `main()` 手工入口；`test_pipeline.py` 采用 pytest 单元测试模式。两种模式均由 `tests/run_all_tests.py` 统一调度。

| 序号 | 文件路径                         | 对应测试内容        |
| ---- | -------------------------------- | ------------------- |
| 1    | `tests/test_mysql_service.py`    | MySQL 服务测试      |
| 2    | `tests/test_sql_validator.py`    | SQL 校验测试        |
| 3    | `tests/test_retrieval.py`        | RAG 检索测试        |
| 4    | `tests/test_llm.py`              | LLM 调用测试        |
| 5    | `tests/test_text2sql_agent.py`   | Text2SQL Agent 测试 |
| 6    | `tests/test_sql_repair_agent.py` | SQL 修复 Agent 测试 |
| 7    | `tests/test_pipeline.py`         | Pipeline 测试       |

这里的“批量”是指：这七个文件各自包含手工执行入口，同时由 `tests/run_all_tests.py` 统一启动和汇总执行结果。

因此，需要区分：

- **七个测试模块**：上表中的七个文件。
- **批量测试执行器**：`tests/run_all_tests.py`，负责依次启动上述七个模块。

#### 5.1.1 按问题类型盘点

| 问题类别                            | 涉及文件                                                     | 处理方式                                                     |
| :---------------------------------- | :----------------------------------------------------------- | :----------------------------------------------------------- |
| 固定项目路径注入                    | `test_llm.py`、`test_pipeline.py`、`test_sql_validator.py`、`test_text2sql_agent.py`、`test_sql_repair_agent.py` | 删除仅用于导入项目模块的固定路径注入                         |
| 固定子目录注入及裸模块导入          | `test_mysql_service.py`、`test_retrieval.py`                 | 删除路径注入，改用完整包路径                                 |
| 动态计算项目根目录并注入 `sys.path` | `test_graph_runner.py`、`test_graph_runner_execute.py`、`test_langgraph.py`、`test_repair_disabled.py`、`test_repair_limit.py`、`test_repair_scenario.py`、`test_sql_repair_workflow.py` | 删除项目根目录计算和注入，改为从项目根目录以模块方式启动     |
| pytest 布尔返回值问题               | `test_llm.py`、`test_mysql_service.py`、`test_pipeline.py`、`test_retrieval.py`、`test_sql_repair_agent.py`、`test_sql_validator.py`、`test_text2sql_agent.py`、`apps/service/test_langgraph.py` | 以断言或异常表达失败                                         |
| MySQL 资源释放                      | `test_mysql_service.py`                                      | 使用 `finally` 确保关闭连接                                  |
| 手工入口统一                        | **6 个手工测试模块（`test_mysql_service.py`、`test_sql_validator.py`、`test_retrieval.py`、`test_llm.py`、`test_text2sql_agent.py`、`test_sql_repair_agent.py`）** | 统一 `_run_tests()`、`main()`、退出码和标记；`test_pipeline.py` 保持 pytest 单元测试模式，不强制手工入口 |
| 批量脚本固定路径                    | `tests/run_all_tests.py`                                     | 改为 `python -m tests.xxx`，以 `PROJECT_ROOT` 作为工作目录   |

上表是问题索引。同一文件可以出现在多个问题类别中，但实际修改代码只在后面的”逐文件集中修改”中出现一次。

#### 5.1.2 现有测试文件修改情况汇总

`tests/` 目录现有 21 个 Python 文件：

| 序号 | 文件                                  | 修改所在章节     |
| :--: | :------------------------------------ | :--------------- |
|  1   | `tests/run_all_tests.py`              | 5.3.15，完整替换 |
|  2   | `tests/test_api_repair_response.py`   | 不修改           |
|  3   | `tests/test_chart.py`                 | 不修改           |
|  4   | `tests/test_echarts.py`               | 不修改           |
|  5   | `tests/test_graph_runner.py`          | 5.3.8            |
|  6   | `tests/test_graph_runner_execute.py`  | 5.3.9            |
|  7   | `tests/test_langgraph.py`             | 5.3.10           |
|  8   | `tests/test_llm.py`                   | 5.3.1            |
|  9   | `tests/test_mysql_service.py`         | 5.3.2            |
|  10  | `tests/test_pipeline.py`              | 5.3.3            |
|  11  | `tests/test_repair_disabled.py`       | 5.3.11           |
|  12  | `tests/test_repair_limit.py`          | 5.3.12           |
|  13  | `tests/test_repair_scenario.py`       | 5.3.13           |
|  14  | `tests/test_result_analysis_agent.py` | 不修改           |
|  15  | `tests/test_result_normalization.py`  | 不修改           |
|  16  | `tests/test_retrieval.py`             | 5.3.4            |
|  17  | `tests/test_sql_repair_agent.py`      | 5.3.5            |
|  18  | `tests/test_sql_repair_workflow.py`   | 5.3.14           |
|  19  | `tests/test_sql_validator.py`         | 5.3.6            |
|  20  | `tests/test_text2sql_agent.py`        | 5.3.7            |
|  21  | `tests/verify_api.py`                 | 不修改           |

另有目录外文件`apps/service/test_langgraph.py` 在 5.3.16 中集中修改。

修改数量汇总

| 类别                                                   | 数量 |
| :----------------------------------------------------- | :--: |
| `tests/` 下需要修改的原有文件（含 `run_all_tests.py`） |  15  |
| `apps/service/` 下需要修改的文件                       |  1   |
| 新增 `tests/__init__.py`                               |  1   |
| `tests/` 下原有不修改文件                              |  6   |

新增 `tests/__init__.py` 后，`tests/` 目录中的 Python 文件数量将从 21个变为 22 个。

21 个原有文件中 15 个需修改、6 个不修改；新增 `tests/__init__.py` 后共 22 个 Python 文件。

### 5.2 修改原则与实施约束

#### 5.2.1 项目模块导入原则

测试模块从项目根目录启动，项目内部模块使用完整包路径。例如：

``` python
from apps.service.db_config import DatabaseConfigManager
from apps.service.mysql_service import MySQLService
from apps.rag.retrieval_service_2 import RetrievalService
```

不再通过 `sys.path.insert()` 把 `apps/service`、`apps/rag`或项目根目录临时加入模块搜索路径。

#### 5.2.2 路径代码删除边界

删除用于导入项目模块的路径注入代码。以下路径操作不能一概删除：

- 测试数据文件路径；
- 临时文件和临时目录路径；
- 图表静态资源路径；
- 外部模型缓存路径；
- 脚本读写 Schema、FAISS 索引和 metadata 的路径。

每一处路径操作都应根据实际用途判断。

#### 5.2.3 pytest 测试函数返回值原则

pytest 测试函数应通过以下方式报告失败：

``` python
assert condition, "失败原因"
```

或者在发生异常时让异常继续向外抛出：

``` python
except Exception:
    raise
```

不要通过 `return False` 表达测试失败。pytest 不会将测试函数返回的`False` 自动判定为失败。普通辅助函数（例如 `_run_tests()`）可以返回布尔值，因为它不是 pytest收集的测试函数。

#### 5.2.4 手工执行入口原则

七个批量测试文件分为两类执行模式。

第一种：手工测试模块。

适用于：

```
test_mysql_service.py
test_sql_validator.py
test_retrieval.py
test_llm.py
test_text2sql_agent.py
test_sql_repair_agent.py
```

统一使用 `_run_tests()`、`main()` 和标准退出码，并输出：

```
[TEST-START] test_xxx
...
[TEST-END] test_xxx: PASSED
```

第二种：pytest 单元测试模块。

适用于：

```
test_pipeline.py
```

保留 pytest 原生的测试函数、fixture、参数化测试和断言机制，由 pytest 负责收集、执行和判定结果。

两种测试模式均由 `run_all_tests.py` 统一调度，但采用不同的成功判定规则。

测试函数本身不再返回布尔值。手工执行器根据是否发生异常判断成功或失败。

### 5.3 文件内容修改

本节是实际修改的唯一位置。每个文件在这里集中处理其涉及的所有问题，包括路径、导入、测试断言、资源释放和手工执行入口。

#### 5.3.1 `tests/test_llm.py`

修改内容为固定路径注入、API Key检查、测试失败判定及手工入口统一。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python
"""
测试 LLM 服务
"""

import os
from pathlib import Path
from config.environment import load_environment

# 使用完整包路径导入，支持模块内部的相对导入
from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
load_environment()

def test_llm():
    """测试 LLM 服务"""

    print("=" * 60)
    print("测试 4: LLM 服务")
    print("=" * 60)

    api_key = os.getenv("DEEPSEEK_API_KEY")
    assert api_key, "未设置 DEEPSEEK_API_KEY"

    try:
        # 注册服务
        LLMServiceFactory.register("deepseek", DeepSeekService)

        # 获取服务
        service = LLMServiceFactory.get_service(
            "deepseek",
            api_key=api_key
        )
        print("LLM 服务初始化成功")

        # 测试对话
        messages = [
            {"role": "user", "content": "请回复 OK"}
        ]

        response = service.chat(messages, max_tokens=10)

        print(f"响应: {response.content}")
        print(f"模型: {response.model}")
        print(f"Token 使用: {response.usage}")

        assert response.content, "LLM 服务返回内容为空"
        print("LLM 服务测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('LLM 服务', test_llm),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)
        except Exception as exc:
            failed.append((name, exc))
            print(f"\n[FAIL] {name}", flush=True)
            print(f"{type(exc).__name__}: {exc}", flush=True)
            import traceback
            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem
    print(f"[TEST-START] {module_name}", flush=True)

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.2 `tests/test_mysql_service.py`

**修改内容**

删除固定路径注入和 `db_config`、`mysql_service`裸模块导入，改为完整包路径。

测试函数改用断言，并在 `finally` 中释放MySQL 连接。源码中的 `MySQLService.close()` 已通过嵌套 `try/finally`处理游标和连接关闭，因此此处只调整调用位置，不修改服务实现。

**完整修改后代码：**

``` python
"""
测试 MySQL 服务
"""

from pathlib import Path
from apps.service.db_config import DatabaseConfigManager
from apps.service.mysql_service import MySQLService


def test_mysql_connection():
    print("=" * 60)
    print("测试 1: MySQL 数据库连接")
    print("=" * 60)

    mysql = None

    try:
        db_manager = DatabaseConfigManager()
        config = db_manager.get_config()

        assert config is not None, "未找到数据库配置"

        print(
            f"配置: {config.host}:{config.port}/"
            f"{config.default_database}"
        )

        mysql = MySQLService(config, "smp")
        mysql.connect()
        print("数据库连接成功")

        assert mysql.ping() is True, "MySQL ping 失败"
        print("ping 成功")

        tables = mysql.get_tables()
        assert isinstance(tables, list), (
            "get_tables() 应返回列表"
        )

        print(f"获取表列表成功，共 {len(tables)} 张表")
        print(f"前5张表: {tables[:5]}")
        print("MySQL 数据库连接测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        import traceback
        traceback.print_exc()
        raise

    finally:
        if mysql is not None:
            mysql.close()
            print("连接关闭成功")


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('MySQL 数据库连接', test_mysql_connection),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)
        except Exception as exc:
            failed.append((name, exc))
            print(f"\n[FAIL] {name}", flush=True)
            print(f"{type(exc).__name__}: {exc}", flush=True)
            import traceback
            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem
    print(f"[TEST-START] {module_name}", flush=True)

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.3 `tests/test_pipeline.py`

**修改内容**

- 保留现有 pytest 单元测试结构。
- 不增加 `main()` 和 `_run_tests()`。
- 不增加手工测试标记。
- 由 `run_all_tests.py` 使用 `python -m pytest` 执行该文件。
- 保留现有 Mock、fixture、参数化测试和断言。

注意：本次重新设计了该测试用例，原先的测试用例断言依赖LLM的返回结果，因为LLM的返回具有不确定。新的测试用例不再依赖LLM的返回结果进行判断。

这组测试的通过标准是：

- Pipeline 能正确构建初始状态。
- 调用参数传递正确。
- 默认参数和显式参数优先级正确。
- 工作流被正确调用。
- 成功状态计算符合当前实现。
- 失败状态能够正常返回。
- 返回对象字段和类型符合接口约定。

本文件保持 pytest 单元测试模式，不增加 `main()` / `_run_tests()`；由 `tests/run_all_tests.py` 通过 `python -m pytest tests/test_pipeline.py` 调度。

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-

"""
Text2SQLPipeline 单元测试。

测试范围：
1. Pipeline 运行参数校验；
2. 工作流初始状态构建；
3. Pipeline 向 LangGraph 传递参数；
4. LangGraph 工作流调用；
5. Pipeline 根据工作流最终状态计算 success；
6. Pipeline 返回结果结构。

测试原则：
- 不初始化真实 LLM；
- 不连接真实数据库；
- 不执行真实 SQL；
- 不依赖 LLM 生成的 SQL 内容；
- 使用 Mock 模拟 LangGraph 工作流返回状态；
- 只验证 Pipeline 自身确定性的职责。
"""

import pytest

from unittest.mock import Mock

from apps.workflow.pipeline import Text2SQLPipeline


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def pipeline():
    """
    构造不依赖真实 LLM、数据库和检索服务的 Pipeline 测试对象。

    使用 __new__ 避免执行真实 __init__ 中的 Agent、
    数据库配置管理器和 LangGraph 初始化过程。
    """

    instance = Text2SQLPipeline.__new__(Text2SQLPipeline)

    # Pipeline 初始化配置
    instance.top_k = 5
    instance.auto_repair = True
    instance.max_repair_attempts = 3
    instance.default_db_config = "test_default"

    # 模拟 LangGraph 编译后的应用
    instance.app = Mock()

    return instance


def make_final_state(**overrides):
    """
    构造确定性的 LangGraph 最终状态。

    这里的 SQL、校验结果和执行结果均为测试桩数据，
    不来自真实 LLM 或数据库。
    """

    state = {
        "sql": "SELECT 1",
        "sql_raw": "SELECT 1",

        "is_valid": True,
        "validation": {"success": True},

        "databases": [],
        "primary_database": None,
        "tables": [],

        "execution": None,

        "result_dataset": None,

        "analysis": None,
        "analysis_status": "skipped",
        "analysis_error": None,

        "chart_recommendation": None,
        "chart_status": "skipped",
        "chart_error": None,

        "repair_attempts": 0,
        "repair_history": [],

        "model": None,
        "usage": None,

        "current_step": "complete",
        "error": None,
    }

    state.update(overrides)

    return state


# ============================================================
# 1. 参数传递测试
# ============================================================

def test_pipeline_parameter_passing(pipeline):
    """验证 run() 将调用参数正确写入工作流初始状态。"""

    pipeline.app.invoke.return_value = make_final_state()

    result = pipeline.run(
        question="测试问题",
        top_k=8,
        temperature=0.5,
        max_tokens=1500,
        validate=True,
        execute=False,
        auto_repair=False,
        db_config_name="test_db",
        db_name="test_database",
        result_limit=200,
        analysis_enabled=False,
        chart_enabled=False,
    )

    pipeline.app.invoke.assert_called_once()

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["question"] == "测试问题"
    assert initial_state["pipeline"] is pipeline

    assert initial_state["top_k"] == 8
    assert initial_state["temperature"] == 0.5
    assert initial_state["max_tokens"] == 1500

    assert initial_state["db_config_name"] == "test_db"
    assert initial_state["db_name"] == "test_database"

    assert initial_state["do_validate"] is True
    assert initial_state["execute"] is False

    assert initial_state["repair_enabled"] is False
    assert initial_state["max_repair_attempts"] == 3

    assert initial_state["result_limit"] == 200

    assert initial_state["analysis_enabled"] is False
    assert initial_state["analysis"] is None
    assert initial_state["analysis_status"] == "skipped"

    assert initial_state["chart_enabled"] is False
    assert initial_state["chart_recommendation"] is None
    assert initial_state["chart_status"] == "skipped"

    assert initial_state["repair_attempts"] == 0
    assert initial_state["repair_history"] == []
    assert initial_state["repair_terminated"] is False

    assert initial_state["current_step"] == "start"
    assert initial_state["error"] is None

    assert result["question"] == "测试问题"


# ============================================================
# 2. 默认参数测试
# ============================================================

def test_pipeline_default_parameters(pipeline):
    """验证未指定可选参数时使用 Pipeline 默认配置。"""

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题"
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["top_k"] == 5
    assert initial_state["temperature"] == 0.3
    assert initial_state["max_tokens"] == 2000

    assert initial_state["db_config_name"] == "test_default"
    assert initial_state["db_name"] is None

    assert initial_state["do_validate"] is True
    assert initial_state["execute"] is False

    assert initial_state["repair_enabled"] is True
    assert initial_state["max_repair_attempts"] == 3

    assert initial_state["result_limit"] == 100

    assert initial_state["analysis_enabled"] is True
    assert initial_state["analysis_status"] == "not_run"

    # 默认 execute=False，因此图表推荐初始状态为 skipped
    assert initial_state["chart_enabled"] is True
    assert initial_state["chart_status"] == "skipped"


def test_pipeline_top_k_zero_is_preserved(pipeline):
    """
    当前实现使用：
        top_k if top_k is not None else self.top_k

    因此 top_k=0 应保留为 0，而不是回退到默认值。
    """

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题",
        top_k=0,
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["top_k"] == 0


def test_pipeline_auto_repair_override(pipeline):
    """验证 auto_repair 显式传入 False 时不会回退到默认值 True。"""

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题",
        auto_repair=False,
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["repair_enabled"] is False


def test_pipeline_db_config_fallback(pipeline):
    """验证空数据库配置名称回退到 default_db_config。"""

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题",
        db_config_name="",
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["db_config_name"] == "test_default"


# ============================================================
# 3. 工作流调用测试
# ============================================================

def test_pipeline_workflow_invocation(pipeline):
    """验证 Pipeline 将初始状态传递给 LangGraph，且只调用一次。"""

    final_state = make_final_state()

    pipeline.app.invoke.return_value = final_state

    result = pipeline.run(
        question="测试问题"
    )

    pipeline.app.invoke.assert_called_once()

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert isinstance(initial_state, dict)
    assert initial_state["question"] == "测试问题"

    assert result["question"] == "测试问题"


# ============================================================
# 4. success 状态计算测试
# ============================================================

@pytest.mark.parametrize(
    "validate,execute,is_valid,execution,expected_success,expected_status",
    [
        # 校验通过，不执行 SQL
        (True, False, True, None, True, "passed"),

        # 校验失败
        (True, False, False, None, False, "failed"),

        # 校验通过，执行成功
        (
            True,
            True,
            True,
            {"success": True},
            True,
            "passed",
        ),

        # 校验通过，但执行失败
        (
            True,
            True,
            True,
            {"success": False},
            False,
            "passed",
        ),

        # 不校验，工作流返回 SQL
        (False, False, False, None, True, "skipped"),

        # 不校验，工作流没有返回 SQL
        (False, False, False, None, False, "skipped"),
    ],
)
def test_pipeline_success_state(
    pipeline,
    validate,
    execute,
    is_valid,
    execution,
    expected_success,
    expected_status,
):
    """
    验证 Pipeline 根据最终状态计算 success。

    不验证 SQL 的生成正确性，只验证 Pipeline 的状态计算逻辑。
    """

    sql = "SELECT 1" if expected_success or validate else None

    # 对“不校验且无 SQL”的场景单独构造空 SQL。
    if not validate and not expected_success:
        sql = None

    pipeline.app.invoke.return_value = make_final_state(
        sql=sql,
        is_valid=is_valid,
        execution=execution,
    )

    result = pipeline.run(
        question="测试问题",
        validate=validate,
        execute=execute,
    )

    assert result["success"] is expected_success
    assert result["validation_status"] == expected_status

    if validate:
        assert result["is_valid"] is is_valid
    else:
        assert result["is_valid"] is None


# ============================================================
# 5. 结果结构测试
# ============================================================

def test_pipeline_result_structure(pipeline):
    """验证 Pipeline 返回结果包含约定的对外字段。"""

    pipeline.app.invoke.return_value = make_final_state()

    result = pipeline.run(
        question="测试问题"
    )

    expected_keys = {
        "question",
        "success",
        "sql",
        "sql_display",
        "sql_raw",
        "validation",
        "validation_status",
        "is_valid",
        "databases",
        "primary_database",
        "tables",
        "execution",
        "result_dataset",
        "analysis",
        "analysis_status",
        "analysis_error",
        "chart_recommendation",
        "chart_status",
        "chart_error",
        "repair_attempts",
        "repair_history",
        "model",
        "usage",
        "current_step",
        "error",
    }

    assert expected_keys.issubset(result.keys())

    assert result["question"] == "测试问题"
    assert result["sql"] == "SELECT 1"
    assert result["sql_display"] == "SELECT 1"

    assert result["success"] is True
    assert result["validation_status"] == "passed"

    assert result["analysis_status"] == "skipped"
    assert result["chart_status"] == "skipped"

    assert result["repair_attempts"] == 0
    assert result["repair_history"] == []


def test_pipeline_not_run_status_becomes_skipped(pipeline):
    """
    验证 Pipeline 对外返回结果时，
    将工作流最终状态中的 not_run 转换为 skipped。
    """

    pipeline.app.invoke.return_value = make_final_state(
        analysis_status="not_run",
        chart_status="not_run",
    )

    result = pipeline.run(
        question="测试问题"
    )

    assert result["analysis_status"] == "skipped"
    assert result["chart_status"] == "skipped"


# ============================================================
# 6. 参数校验测试
# ============================================================

def test_pipeline_execute_requires_validation(pipeline):
    """execute=True 时必须同时启用 validate。"""

    with pytest.raises(
        ValueError,
        match="execute=True 时必须同时设置 validate=True",
    ):
        pipeline.run(
            question="测试问题",
            execute=True,
            validate=False,
        )

    pipeline.app.invoke.assert_not_called()


@pytest.mark.parametrize(
    "result_limit",
    [
        0,
        -1,
        1001,
        1.5,
        "100",
        None,
        True,
        False,
    ],
)
def test_pipeline_invalid_result_limit(pipeline, result_limit):
    """验证 result_limit 必须是 1～1000 的非 bool 整数。"""

    with pytest.raises(
        ValueError,
        match="result_limit 必须是 1 到 1000 之间的整数",
    ):
        pipeline.run(
            question="测试问题",
            result_limit=result_limit,
        )

    pipeline.app.invoke.assert_not_called()


@pytest.mark.parametrize(
    "analysis_enabled",
    [
        0,
        1,
        "true",
        None,
        [],
    ],
)
def test_pipeline_invalid_analysis_enabled(pipeline, analysis_enabled):
    """analysis_enabled 必须是 bool。"""

    with pytest.raises(
        TypeError,
        match="analysis_enabled 必须是 bool",
    ):
        pipeline.run(
            question="测试问题",
            analysis_enabled=analysis_enabled,
        )

    pipeline.app.invoke.assert_not_called()


@pytest.mark.parametrize(
    "chart_enabled",
    [
        0,
        1,
        "true",
        None,
        [],
    ],
)
def test_pipeline_invalid_chart_enabled(pipeline, chart_enabled):
    """chart_enabled 必须是 bool。"""

    with pytest.raises(
        TypeError,
        match="chart_enabled 必须是 bool",
    ):
        pipeline.run(
            question="测试问题",
            chart_enabled=chart_enabled,
        )

    pipeline.app.invoke.assert_not_called()
```

#### 5.3.4 `tests/test_retrieval.py`

**修改内容**

删除固定路径注入，将 `RetrievalService`改为完整包路径导入。

测试结果增加类型和字段结构断言，不强制要求检索列表非空，因为实际返回数量取决于当前向量索引内容。

**完整修改后代码：**

``` python
"""
测试检索服务
"""

from pathlib import Path
from apps.rag.retrieval_service_2 import RetrievalService


def test_retrieval():
    """测试检索服务。"""

    print("=" * 60)
    print("测试 3: 检索服务")
    print("=" * 60)

    try:
        service = RetrievalService()

        question = "统计每人项目管理的个数"
        print(f"问题: {question}")

        tables = service.search(question, top_k=3)
        assert isinstance(tables, list), "检索结果应为列表"

        print(f"检索到 {len(tables)} 张表:")
        for i, table in enumerate(tables, 1):
            assert isinstance(table, dict), (
                f"第 {i} 条检索结果应为字典"
            )
            assert table.get("database"), (
                f"第 {i} 条检索结果缺少 database"
            )
            assert table.get("table"), (
                f"第 {i} 条检索结果缺少 table"
            )
            assert "score" in table, (
                f"第 {i} 条检索结果缺少 score"
            )
            print(
                f"  {i}. {table['database']}.{table['table']} "
                f"(score: {table['score']:.4f})"
            )

        context, databases = service.build_schema_context(
            question,
            top_k=3
        )

        assert isinstance(context, str), (
            "Schema 上下文应为字符串"
        )
        assert isinstance(databases, list), (
            "数据库列表应为列表"
        )

        print(f"\n涉及数据库: {databases}")
        print(f"上下文长度: {len(context)} 字符")
        print(f"上下文预览:\n{context[:500]}...")
        print("检索服务测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('检索服务', test_retrieval),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)
        except Exception as exc:
            failed.append((name, exc))
            print(f"\n[FAIL] {name}", flush=True)
            print(f"{type(exc).__name__}: {exc}", flush=True)
            import traceback
            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem
    print(f"[TEST-START] {module_name}", flush=True)

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.5 `tests/test_sql_repair_agent.py`

**修改内容**

固定路径注入、修复结果断言及手工入口统一。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-
"""
测试 SQL 修复 Agent
"""

import json
import os
import re
import traceback
from pathlib import Path
from config.environment import load_environment
from config.paths import SCHEMA_FILE
from apps.agent.sql_repair_agent import SQLRepairAgent


def _load_table_schema_context(table_name: str) -> str:
    """
    从项目 Schema 文件中读取指定表的结构，
    转换为 SQL 修复 Agent 所需的上下文。
    """

    if not SCHEMA_FILE.is_file():
        raise FileNotFoundError(
            f"Schema 文件不存在：{SCHEMA_FILE}"
        )

    with SCHEMA_FILE.open("r", encoding="utf-8") as file:
        schema_data = json.load(file)

    table_schema = next(
        (
            item
            for item in schema_data
            if item.get("table") == table_name
        ),
        None
    )

    if table_schema is None:
        raise ValueError(
            f"Schema 文件中不存在表：{table_name}"
        )

    lines = [
        f"数据库：{table_schema.get('database', '')}",
        f"表名：{table_schema.get('table', '')}",
        f"表注释：{table_schema.get('table_comment', '')}",
        "",
        "字段列表："
    ]

    for column in table_schema.get("columns", []):
        name = column.get("name", "")
        column_type = column.get("type", "")
        comment = column.get("comment", "")

        lines.append(
            f"- {name}: {column_type}，{comment}"
        )

    return "\n".join(lines)


def test_repair():
    """测试 SQL 修复 Agent"""

    print("=" * 60)
    print("测试 6: SQL 修复 Agent")
    print("=" * 60)

    # 加载项目环境变量
    load_environment()

    api_key = os.getenv("DEEPSEEK_API_KEY")
    assert api_key, "未设置 DEEPSEEK_API_KEY"

    try:
        agent = SQLRepairAgent(
            llm_provider="deepseek",
            api_key=api_key
        )

        print("SQL 修复 Agent 初始化成功")

        # 第一个用例需要真实表结构。
        # 后两个用例只测试 SQL 语法修复，不涉及字段真实性验证。
        project_schema_context = _load_table_schema_context(
            "dms_project_t"
        )

        test_cases = [
            {
                "sql": (
                    "SELECT proj_name, COUNT(*) AS cnt "
                    "FROM dms_project_t "
                    "GROUP BY proj_nam"
                ),
                "error": (
                    "Unknown column 'proj_nam' in 'GROUP BY'"
                ),
                "schema_context": project_schema_context,
                "expected_field": "proj_name"
            },
            {
                "sql": "SELECT * FORM users WHERE id = 1",
                "error": (
                    "Syntax error: 'FORM' is not a valid keyword"
                ),
                "schema_context": None,
                "expected_field": None
            },
            {
                "sql": "SELECT name, age FORM customers",
                "error": (
                    "Syntax error: 'FORM' should be 'FROM'"
                ),
                "schema_context": None,
                "expected_field": None
            }
        ]

        for i, case in enumerate(test_cases, 1):
            print(f"\n测试用例 {i}:")
            print(f"  原始 SQL: {case['sql']}")
            print(f"  错误信息: {case['error']}")

            result = agent.repair_sql(
                sql=case["sql"],
                error=case["error"],
                schema_context=case["schema_context"]
            )

            fixed_sql = result.get("fixed_sql", "")

            print("\n  修复后的 SQL:")
            print(f"  {'-' * 50}")
            print(f"  {fixed_sql}")
            print(f"  {'-' * 50}")

            # SQLRepairAgent 的实际返回字段是 syntax_valid
            syntax_valid = result.get("syntax_valid", False)

            print(
                f"  语法验证结果: {'通过' if syntax_valid else '未通过'}"
            )

            # SQLRepairAgent 的实际验证详情字段是 syntax_validation
            validation = result.get("syntax_validation", {})

            if validation.get("errors"):
                print(f"  语法错误: {validation['errors']}")

            # 检查是否生成了修复后的 SQL
            assert fixed_sql and fixed_sql.strip(), (
                f"第 {i} 个测试用例没有生成修复后的 SQL"
            )

            # 检查 SQL 是否通过语法验证
            assert syntax_valid is True, (
                f"第 {i} 个测试用例修复后的 SQL 未通过语法验证"
            )

            # 第一个用例额外检查字段是否修复正确
            expected_field = case["expected_field"]

            if expected_field:
                assert re.search(
                    rf"\b{re.escape(expected_field)}\b",
                    fixed_sql,
                    re.IGNORECASE
                ), (
                    f"第 {i} 个测试用例没有正确使用字段 "
                    f"{expected_field}，实际 SQL：{fixed_sql}"
                )

                assert not re.search(
                    r"\bproj_nam\b",
                    fixed_sql,
                    re.IGNORECASE
                ), (
                    f"第 {i} 个测试用例仍然包含错误字段 proj_nam"
                )

        print("\nSQL 修复 Agent 测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        traceback.print_exc()
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ("SQL 修复 Agent", test_repair),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)

        except Exception as exc:
            failed.append((name, exc))

            print(f"\n[FAIL] {name}", flush=True)
            print(
                f"{type(exc).__name__}: {exc}",
                flush=True
            )

            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(
            f"[FAIL] {name}: {type(exc).__name__}: {exc}"
        )

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem

    print(
        f"[TEST-START] {module_name}",
        flush=True
    )

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.6 `tests/test_sql_validator.py`

**修改内容**

删除固定路径注入。

原有三个测试函数通过 `return True/False`报告结果，改为断言。

SQLValidator 导入位置诊断、`inspect.getfile()`检查和原有 SQL 测试内容保留。

**完整修改后代码：**

```` python
"""
测试 SQL 验证器
"""

import inspect
from pathlib import Path
from apps.validator.sql_validator import SQLValidator

# 输出实际导入位置，避免测试文件与运行时模块不是同一份代码
print(f"[诊断] SQLValidator 模块: {SQLValidator.__module__}")
print(f"[诊断] SQLValidator 文件: {inspect.getfile(SQLValidator)}")
print(f"[诊断] 是否存在 validate_syntax_sqlglot: "
      f"{hasattr(SQLValidator, 'validate_syntax_sqlglot')}")
if not hasattr(SQLValidator, "validate_syntax_sqlglot"):
    print("[诊断] 当前类的方法列表:")
    print([name for name in dir(SQLValidator) if not name.startswith("__")])
    raise ImportError(
        "当前导入的 SQLValidator 不包含 validate_syntax_sqlglot；"
        "请检查上面输出的模块文件路径及服务器文件内容。"
    )


def test_sqlglot_parse():
    """测试 sqlglot 语法解析。"""

    print("=" * 60)
    print("测试 2.1: sqlglot 语法解析")
    print("=" * 60)

    validator = SQLValidator()

    sql_correct = "SELECT * FROM dms_project_t WHERE status = 'active'"
    result = validator.validate_syntax_sqlglot(sql_correct)

    print(f"SQL: {sql_correct}")
    print(f"  有效: {result['valid']}")
    print(f"  解析后: {result.get('sql_parsed', 'N/A')}")

    assert result["valid"] is True, (
        f"正确 SQL 解析失败: {result.get('errors', [])}"
    )
    print("正确 SQL 解析成功")

    sql_error = "SELECT * FORM dms_project_t"
    result = validator.validate_syntax_sqlglot(sql_error)

    print(f"\nSQL: {sql_error}")
    print(f"  有效: {result['valid']}")
    print(f"  错误: {result['errors']}")

    assert result["valid"] is False, "错误 SQL 未被检测"
    print("错误 SQL 被正确检测")


def test_extract_sql():
    """测试 SQL 提取。"""

    print("\n" + "=" * 60)
    print("测试 2.2: SQL 提取")
    print("=" * 60)

    content = """
    这是用户的问题，需要生成 SQL。

    ```sql
    SELECT person, COUNT(*) as cnt
    FROM dms_project_t
    GROUP BY person
    ```
    以上就是生成的 SQL。
"""

    extracted = SQLValidator.extract_sql(content)
    print(f"原始内容长度: {len(content)}")
    print(f"提取的 SQL:\n{extracted}")

    expected = (
        "SELECT person, COUNT(*) as cnt\n"
        "    FROM dms_project_t\n"
        "    GROUP BY person"
    )

    assert extracted.strip() == expected.strip(), (
        f"SQL 提取失败\n期望: {expected}\n实际: {extracted}"
    )
    print("SQL 提取成功")


def test_full_validation():
    """测试完整验证流程。"""

    print("\n" + "=" * 60)
    print("测试 2.3: 完整验证流程 (sqlglot -> EXPLAIN -> 执行)")
    print("=" * 60)

    validator = SQLValidator()

    sql = "SELECT * FROM dms_project_t LIMIT 1"
    print(f"SQL: {sql}")

    result = validator.validate(
        sql=sql,
        db_name="smp",
        execute=True,
        execute_limit=1
    )

    print(f"  有效: {result.get('valid', False)}")
    print(f"  验证级别: {result.get('validation_level', 'N/A')}")
    print(f"  是否真正执行: {result.get('executed', False)}")

    if result.get("explain"):
        print(f"  EXPLAIN: {result['explain'].get('valid', False)}")

    if result.get("execution"):
        print(f"  执行: {result['execution'].get('valid', False)}")
        print(f"  行数: {result['execution'].get('row_count', 0)}")

    assert result.get("valid", False) is True, (
        f"验证失败: {result.get('errors', [])}"
    )
    print("完整验证通过")


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('sqlglot 语法解析', test_sqlglot_parse),
        ('SQL 提取', test_extract_sql),
        ('完整 SQL 验证', test_full_validation),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)
        except Exception as exc:
            failed.append((name, exc))
            print(f"\n[FAIL] {name}", flush=True)
            print(f"{type(exc).__name__}: {exc}", flush=True)
            import traceback
            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem
    print(f"[TEST-START] {module_name}", flush=True)

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
````

#### 5.3.7 `tests/test_text2sql_agent.py`

**修改内容**

固定路径注入、SQL生成结果断言及手工入口统一。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python
"""
测试 Text2SQL Agent
"""

import os
from pathlib import Path
from config.environment import load_environment

load_environment()
# 使用完整包路径导入，支持模块内部的相对导入
from apps.agent.text2sql_agent import Text2SQLAgent


def test_agent():
    """测试 Text2SQL Agent。"""

    print("=" * 60)
    print("测试 5: Text2SQL Agent")
    print("=" * 60)

    api_key = os.getenv("DEEPSEEK_API_KEY")
    assert api_key, "未设置 DEEPSEEK_API_KEY"

    try:
        agent = Text2SQLAgent(
            llm_provider="deepseek",
            api_key=api_key,
            top_k=3
        )
        print("Agent 初始化成功")

        question = "统计每人项目管理的个数"
        print(f"问题: {question}")

        result = agent.generate_sql(question)

        print("\n生成的 SQL:")
        print("-" * 40)
        print(result["sql"])
        print("-" * 40)
        print(f"涉及数据库: {result.get('databases', [])}")
        print(f"主数据库: {result.get('primary_database')}")

        sql = result.get("sql", "").strip()
        assert sql, "Text2SQL Agent 未生成 SQL"
        assert sql.upper().startswith(("SELECT", "WITH")), (
            f"生成的 SQL 不是 SELECT 或 WITH 查询: {sql}"
        )

        print("Text2SQL Agent 测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('Text2SQL Agent', test_agent),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)
        except Exception as exc:
            failed.append((name, exc))
            print(f"\n[FAIL] {name}", flush=True)
            print(f"{type(exc).__name__}: {exc}", flush=True)
            import traceback
            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem
    print(f"[TEST-START] {module_name}", flush=True)

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.8 `tests/test_graph_runner.py`

**修改内容**

动态项目根目录注入清理，保留原有 GraphRunner 测试及main()。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python

# -*- coding: utf-8 -*-
"""
测试 ChatBI LangGraph Runner

测试内容：
1. GraphRunner 初始化
2. Pipeline 调用
3. SQL 生成
4. SQL 校验
5. SQL 自动修复
6. 修复后重新校验
7. execute=False 时不执行 SQL
"""

import json

from apps.workflow.graph_runner import ChatBIGraphRunner


def print_result(result):
    """打印工作流执行结果"""

    print()
    print("=" * 80)
    print("GraphRunner 执行结果")
    print("=" * 80)

    print("\n问题：")
    print(result.get("question"))

    print("\nSQL：")
    print(result.get("sql"))

    print("\n数据库：")
    print(result.get("primary_database"))

    print("\n涉及数据库：")
    print(result.get("databases"))

    print("\n涉及表：")
    print(result.get("tables"))

    print("\n验证结果：")
    print(
        json.dumps(
            result.get("validation"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("\n是否有效：")
    print(result.get("is_valid"))

    print("\n修复次数：")
    print(result.get("repair_attempts"))

    print("\n修复历史：")
    print(
        json.dumps(
            result.get("repair_history"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("\n执行结果：")
    print(result.get("execution"))

    print("\n当前步骤：")
    print(result.get("current_step"))

    print("\n整体成功状态：")
    print(result.get("success"))

    print("\n错误信息：")
    print(result.get("error"))

    print("=" * 80)


def main() -> int:
    """执行 GraphRunner 接口及返回结果结构测试。"""

    print("=" * 80)
    print("开始测试 ChatBI LangGraph Runner")
    print("=" * 80)

    # 初始化 GraphRunner
    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=True,
        max_repair_attempts=3,
    )

    # 测试问题
    question = "统计每人项目管理的个数"

    print("\n测试问题：")
    print(question)

    # 执行工作流，但不执行最终 SQL
    result = runner.run(
        question=question,
        execute=False,
        do_validate=True,
        auto_repair=True,
    )

    print_result(result)

    # 检查返回结果结构
    required_fields = [
        "question",
        "sql",
        "validation",
        "is_valid",
        "repair_attempts",
        "repair_history",
        "execution",
        "current_step",
        "success",
        "error",
    ]

    missing_fields = [
        field
        for field in required_fields
        if field not in result
    ]

    assert not missing_fields, (
        "返回结果缺少字段: {}".format(missing_fields)
    )

    # 检查没有执行 SQL
    assert result.get("execution") is None, (
        "execute=False 时不应执行 SQL"
    )

    # 检查修复次数没有超过配置上限
    assert result.get("repair_attempts", 0) <= 3, (
        "修复次数超过最大限制"
    )

    # 检查最终状态
    if result.get("is_valid") is True:

        assert result.get("success") is True, (
            "SQL 校验通过且不执行 SQL 时，success 应为 True"
        )

        print("\n[PASS] SQL 校验通过，未执行 SQL。")

    else:

        print("\n[INFO] SQL 未通过校验。")

        print(
            "工作流已返回当前验证结果，"
            "请结合 error 和 repair_history 分析修复情况。"
        )

    print("\n[PASS] GraphRunner 接口及返回结果结构验证通过。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.9 `tests/test_graph_runner_execute.py`

**修改内容**

删除项目根目录计算和 `sys.path` 注入，同时删除只用于该计算的 `Path`导入。保留`os`（读取环境变量）、`json`、`argparse`、`logging`、原有命令行参数和
SQL 执行验证逻辑。

该脚本会连接实际数据库，并可能执行生成的SQL。应继续使用测试数据库或只读账号。

**完整修改后代码：**

``` python

# -*- coding: utf-8 -*-
"""
ChatBI GraphRunner SQL 执行测试

测试内容：
1. 通过 GraphRunner 生成 SQL。
2. 对生成的 SQL 进行校验。
3. 校验失败时执行自动修复。
4. 校验通过且 execute=True 时执行 SQL。
5. 检查最终执行结果。

注意：
本测试会连接实际数据库并执行生成的 SQL。
请使用测试数据库或具有只读权限的数据库账号。
"""

import os
import json
import argparse
import logging

from apps.workflow.graph_runner import ChatBIGraphRunner


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

logger = logging.getLogger(__name__)


def print_result(result):
    """格式化输出测试结果。"""

    print("\n" + "=" * 70)
    print("ChatBI GraphRunner 测试结果")
    print("=" * 70)

    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("=" * 70)


def main() -> int:
    """执行 GraphRunner SQL 生成、校验和执行测试。"""

    parser = argparse.ArgumentParser(
        description="ChatBI GraphRunner SQL 执行测试"
    )

    parser.add_argument(
        "--question",
        type=str,
        required=True,
        help="Text2SQL 测试问题"
    )

    parser.add_argument(
        "--db-name",
        type=str,
        default=None,
        help="指定数据库名称，不指定则使用默认数据库"
    )

    parser.add_argument(
        "--db-config-name",
        type=str,
        default=None,
        help="指定数据库连接配置名称"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="执行生成的 SQL；不指定时只生成和校验 SQL"
    )

    parser.add_argument(
        "--max-repair-attempts",
        type=int,
        default=3,
        help="最大 SQL 修复次数"
    )

    args = parser.parse_args()

    # 不使用占位 API Key。
    # 如果没有配置，应该由 LLM 服务初始化阶段明确报错。
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "未检测到 DEEPSEEK_API_KEY，请先配置 DeepSeek API Key。"
        )

    logger.info("初始化 ChatBIGraphRunner...")

    runner = ChatBIGraphRunner(
        top_k=5,
        auto_repair=True,
        max_repair_attempts=args.max_repair_attempts,
        db_config_name=args.db_config_name
    )

    logger.info("开始执行测试...")
    logger.info("测试问题：%s", args.question)
    logger.info("是否执行 SQL：%s", args.execute)
    logger.info("最大修复次数：%s", args.max_repair_attempts)

    result = runner.run(
        question=args.question,
        execute=args.execute,
        do_validate=True,
        db_name=args.db_name,
        db_config_name=args.db_config_name
    )

    print_result(result)

    # --------------------------------------------------
    # 一、检查基础返回结构
    # --------------------------------------------------

    required_fields = [
        "question",
        "success",
        "sql",
        "validation",
        "validation_status",
        "is_valid",
        "execution",
        "repair_attempts",
        "repair_history",
        "current_step",
        "error"
    ]

    missing_fields = [
        field
        for field in required_fields
        if field not in result
    ]

    assert not missing_fields, (
        "返回结果缺少字段：{}".format(missing_fields)
    )

    assert result["question"] == args.question

    assert isinstance(result["sql"], str), (
        "sql 字段应为字符串"
    )

    assert isinstance(result["repair_attempts"], int), (
        "repair_attempts 字段应为整数"
    )

    assert isinstance(result["repair_history"], list), (
        "repair_history 字段应为列表"
    )

    assert result["repair_attempts"] <= args.max_repair_attempts, (
        "实际修复次数超过最大修复次数"
    )

    logger.info("基础返回结构检查通过")

    # --------------------------------------------------
    # 二、检查 SQL 生成结果
    # --------------------------------------------------

    if not result["sql"].strip():
        raise AssertionError("未生成有效 SQL，无法继续执行测试")

    logger.info("SQL 生成检查通过")

    # --------------------------------------------------
    # 三、检查 SQL 校验结果
    # --------------------------------------------------

    assert result["validation_status"] != "skipped", (
        "本测试要求执行 SQL 校验，但校验状态为 skipped"
    )

    if result["is_valid"] is not True:
        logger.error("SQL 校验未通过，不能执行 SQL")
        logger.error("validation_status=%s", result["validation_status"])
        logger.error("validation=%s", result["validation"])

        assert result["execution"] is None, (
            "SQL 校验未通过，但返回了执行结果"
        )

        raise AssertionError(
            "SQL 最终校验未通过，未能完成 SQL 执行测试"
        )

    logger.info("SQL 校验通过")

    # --------------------------------------------------
    # 四、检查 SQL 执行结果
    # --------------------------------------------------

    if args.execute:
        assert result["execution"] is not None, (
            "execute=True，但没有返回 execution"
        )

        assert result["current_step"] == "execute", (
            "execute=True 且 SQL 校验通过，但未进入 execute_sql_node"
        )

        execution = result["execution"]

        assert isinstance(execution, dict), (
            "execution 应为字典类型"
        )

        assert "success" in execution, (
            "execution 缺少 success 字段"
        )

        if execution["success"] is not True:
            logger.error("SQL 执行失败")
            logger.error("execution=%s", execution)

            raise AssertionError(
                "SQL 校验通过，但数据库执行失败"
            )

        logger.info("SQL 执行成功")

    else:
        assert result["execution"] is None, (
            "execute=False，不应返回 SQL 执行结果"
        )

        assert result["current_step"] == "validate", (
            "execute=False 且 SQL 校验通过时，"
            "当前步骤应为 validate"
        )

        logger.info("SQL 未执行，符合 execute=False 的预期")

    # --------------------------------------------------
    # 五、最终测试结果
    # --------------------------------------------------

    print("\n" + "=" * 70)

    if args.execute:
        print("测试通过：SQL 生成、校验及数据库执行流程正常")
    else:
        print("测试通过：SQL 生成及校验流程正常，未执行 SQL")

    print("=" * 70)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.10 `tests/test_langgraph.py`

**修改内容**

删除动态项目根目录注入。保留 `pytest.skip()`：没有 `DEEPSEEK_API_KEY`时跳过集成测试。源码本身已经通过 `assert` 检查 SQL 和`is_valid`，不需要再修改测试返回值。保留原有 `pytest.main()` 手工入口。

本文件保留原有 `pytest.main()` 手工入口，不属于 `tests/run_all_tests.py` 中配置的六个手工测试模块，也不参与批量执行器的 `[TEST-START]` / `[TEST-END]` 标记检查。

本文件通过 pytest 发现和执行测试用例，测试失败由 pytest 的退出码体现；没有设置 `DEEPSEEK_API_KEY` 时，通过 `pytest.skip()` 跳过集成测试。因此，不需要将其改造成普通 `main()` 入口，也不需要增加手工测试标记。

**完整修改后代码：**

``` python
"""
测试 LangGraph Workflow

通过 Text2SQLPipeline 的正式执行入口测试工作流，
验证工作流初始化、SQL 生成、SQL 校验和结果状态。
"""

import os

import pytest


from apps.workflow.pipeline import Text2SQLPipeline


def test_langgraph():
    print("=" * 70)
    print("测试: LangGraph Workflow")
    print("=" * 70)

    api_key = os.getenv("DEEPSEEK_API_KEY")

    if not api_key:
        pytest.skip("未设置 DEEPSEEK_API_KEY，跳过 LangGraph 集成测试")

    print("\n初始化 Pipeline...")

    pipeline = Text2SQLPipeline(
        llm_provider="deepseek",
        api_key=api_key,
        top_k=3,
        auto_repair=True,
        max_repair_attempts=3
    )

    print("Pipeline 初始化成功")
    print("LangGraph 工作流已由 Pipeline 创建并编译")

    question = "统计每人项目管理的个数"

    print(f"\n问题: {question}")
    print("\n" + "-" * 50)
    print("执行 LangGraph 工作流...")
    print("-" * 50)

    # 通过 Pipeline 正式执行入口调用 LangGraph 工作流。
    # Pipeline 内部负责构造 ChatBIState、调用 app.invoke()
    # 以及整理最终执行结果。
    result = pipeline.run(
        question=question,
        top_k=3,
        execute=False,
        auto_repair=True,
        temperature=0.3,
        max_tokens=2000
    )

    print("\n" + "=" * 70)
    print("执行结果")
    print("=" * 70)

    print(f"当前步骤: {result.get('current_step', 'N/A')}")
    print(f"SQL:\n{result.get('sql', 'N/A')}")
    print(f"是否有效: {result.get('is_valid', False)}")
    print(f"主数据库: {result.get('primary_database')}")
    print(f"修复次数: {result.get('repair_attempts', 0)}")

    validation = result.get("validation") or {}

    if validation:
        print(f"验证级别: {validation.get('validation_level', 'N/A')}")
        print(f"验证结果: {validation}")

    repair_history = result.get("repair_history") or []

    if repair_history:
        print("\n修复历史:")

        for item in repair_history:
            print(
                f"  第 {item.get('attempt')} 次修复: "
                f"is_valid={item.get('is_valid')}"
            )

    execution = result.get("execution")

    if execution:
        print("\n执行结果:")
        print(f"  success: {execution.get('success')}")
        print(f"  skipped: {execution.get('skipped')}")
        print(f"  row_count: {execution.get('row_count', 0)}")

    if result.get("error"):
        print(f"\n错误信息: {result['error']}")

    print("\n" + "=" * 70)
    print("LangGraph Workflow 测试完成")
    print("=" * 70)

    # 使用断言判断测试结果，避免 pytest 忽略 False 返回值。
    assert result.get("sql"), (
        f"工作流未生成 SQL，当前错误信息: {result.get('error')}"
    )

    assert result.get("is_valid") is True, (
        "SQL 校验未通过，"
        f"validation={result.get('validation')}, "
        f"error={result.get('error')}"
    )


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])
```

#### 5.3.11 `tests/test_repair_disabled.py`

**修改内容**

动态项目根目录注入清理，保留Mock、断言和手工入口。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-
"""
测试关闭自动 SQL 修复时的工作流行为。

测试目标：
1. 模拟 Text2SQLAgent 生成 SQL。
2. 模拟 SQLValidator 始终校验失败。
3. 关闭自动修复功能。
4. 验证 SQLRepairAgent 不会被调用。
5. 验证 repair_attempts 为 0。
6. 验证 repair_history 为空列表。
7. 验证 SQL 不会执行。
8. 验证工作流正常结束。

本测试不验证真实 LLM 的 SQL 生成或修复能力，
只验证 repair_enabled=False 时的工作流路由逻辑。
"""

import os

from apps.workflow.graph_runner import ChatBIGraphRunner
from apps.validator.sql_validator import SQLValidator


def main():

    # 检查 API Key，Runner 初始化需要 LLM 服务配置。
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "请先设置 DEEPSEEK_API_KEY"
        )

    print("=" * 80)
    print("测试：关闭自动 SQL 修复")
    print("=" * 80)

    # --------------------------------------------------
    # 1. 初始化 Runner，关闭自动修复
    # --------------------------------------------------

    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=False,
        max_repair_attempts=3
    )

    # --------------------------------------------------
    # 2. 保存原始方法
    # --------------------------------------------------

    original_generate_sql = runner.pipeline.agent.generate_sql
    original_validate = SQLValidator.validate
    original_repair_sql = runner.pipeline.repair_agent.repair_sql

    # 记录方法调用次数
    call_count = {
        "generate": 0,
        "validate": 0,
        "repair": 0
    }

    # --------------------------------------------------
    # 3. Mock SQL 生成
    # --------------------------------------------------

    def fake_generate_sql(
        question,
        *args,
        **kwargs
    ):
        """
        返回固定 SQL。

        这里不调用真实 LLM，避免生成结果不确定。
        SQL 本身语法正确，但后续校验会被 Mock 固定为失败。
        """

        call_count["generate"] += 1

        fake_sql = (
            "SELECT COUNT(*) AS test_count "
            "FROM `dms_project_t`"
        )

        return {
            "sql": fake_sql,
            "sql_raw": fake_sql,
            "tables": [
                {
                    "database": "smp",
                    "table": "dms_project_t",
                    "table_comment": "项目表",
                    "columns": [
                        {
                            "name": "proj_id",
                            "type": "int",
                            "comment": "项目ID"
                        }
                    ]
                }
            ],
            "databases": ["smp"],
            "primary_database": "smp",
            "schema_context": (
                "数据库: smp\n"
                "表名: dms_project_t\n"
                "字段: proj_id"
            ),
            "model": "mock-model",
            "usage": None
        }

    # --------------------------------------------------
    # 4. Mock SQL 校验
    # --------------------------------------------------

    def fake_validate(
        self,
        sql,
        db_name=None,
        db_config_name=None,
        execute=False,
        execute_limit=1
    ):
        """
        无论输入什么 SQL，始终返回校验失败。

        通过该故障注入，确保工作流一定进入
        route_after_validation 路由判断。
        """

        call_count["validate"] += 1

        return {
            "valid": False,
            "errors": [
                "测试故障注入：强制 SQL 校验失败"
            ],
            "sql_parsed": sql,
            "is_select": True,
            "is_safe": True,
            "validation_level": "test_failed"
        }

    # --------------------------------------------------
    # 5. Mock SQL 修复
    # --------------------------------------------------

    def fake_repair_sql(
        sql,
        error,
        *args,
        **kwargs
    ):
        """
        如果工作流错误地进入 repair 节点，本方法会记录调用次数。

        正确情况下，本方法不应该被调用。
        """

        call_count["repair"] += 1

        return {
            "original_sql": sql,
            "fixed_sql": sql,
            "full_response": sql,
            "syntax_validation": {
                "valid": True,
                "errors": []
            },
            "syntax_valid": True,
            "model": "mock-model",
            "usage": None
        }

    # --------------------------------------------------
    # 6. 执行测试
    # --------------------------------------------------

    try:

        # 临时替换方法
        runner.pipeline.agent.generate_sql = fake_generate_sql
        SQLValidator.validate = fake_validate
        runner.pipeline.repair_agent.repair_sql = fake_repair_sql

        print()
        print("测试配置：")
        print("auto_repair=False")
        print("max_repair_attempts=3")
        print("execute=False")
        print()

        result = runner.run(
            question="统计每人项目管理的个数",
            execute=False,
            auto_repair=False
        )

    finally:

        # 恢复原始方法，避免影响其他测试
        SQLValidator.validate = original_validate
        runner.pipeline.agent.generate_sql = original_generate_sql
        runner.pipeline.repair_agent.repair_sql = original_repair_sql

    # --------------------------------------------------
    # 7. 输出测试结果
    # --------------------------------------------------

    print()
    print("=" * 80)
    print("关闭自动修复测试结果")
    print("=" * 80)

    print("SQL:", result.get("sql"))
    print("is_valid:", result.get("is_valid"))
    print("repair_enabled:", False)
    print("repair_attempts:", result.get("repair_attempts"))
    print("repair_history:", result.get("repair_history"))
    print("current_step:", result.get("current_step"))
    print("execution:", result.get("execution"))

    print()
    print("方法调用次数：")
    print("generate_sql:", call_count["generate"])
    print("validate:", call_count["validate"])
    print("repair_sql:", call_count["repair"])

    # --------------------------------------------------
    # 8. 断言
    # --------------------------------------------------

    assert call_count["generate"] == 1, (
        "SQL 生成节点应该执行一次"
    )

    assert call_count["validate"] == 1, (
        "SQL 校验节点应该执行一次"
    )

    assert call_count["repair"] == 0, (
        "自动修复已关闭，不应调用 SQLRepairAgent"
    )

    assert result.get("is_valid") is False, (
        "测试注入的 SQL 应始终校验失败"
    )

    assert result.get("repair_attempts") == 0, (
        "自动修复关闭时，修复次数应为 0"
    )

    assert result.get("repair_history") == [], (
        "自动修复关闭时，修复历史应为空列表"
    )

    assert result.get("execution") is None, (
        "SQL 校验失败，不应执行 SQL"
    )

    assert result.get("current_step") == "validate", (
        "自动修复关闭后，工作流应在 validate 阶段结束"
    )

    print()
    print("=" * 80)
    print("测试通过：关闭自动修复后，工作流正常结束")
    print("=" * 80)


if __name__ == "__main__":
    main()
```

#### 5.3.12 `tests/test_repair_limit.py`

**修改内容**

动态项目根目录注入清理，保留修复次数测试。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-
"""
测试 LangGraph 最大 SQL 修复次数限制。

测试目标：
1. 模拟 SQLValidator 始终校验失败。
2. 模拟 SQLRepairAgent 每次返回非空 SQL。
3. 验证工作流最多调用 SQLRepairAgent 三次。
4. 验证达到上限后工作流正常结束。

本测试不验证真实 LLM 的修复能力，只验证 LangGraph 的修复次数控制逻辑。
"""

import os

from apps.workflow.graph_runner import ChatBIGraphRunner
from apps.validator.sql_validator import SQLValidator


def main():

    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "请先设置 DEEPSEEK_API_KEY"
        )

    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=True,
        max_repair_attempts=3
    )

    # 保存原始方法，测试结束后恢复。
    original_validate = SQLValidator.validate
    original_repair_sql = runner.pipeline.repair_agent.repair_sql
    original_generate_sql = runner.pipeline.agent.generate_sql

    repair_call_count = {"count": 0}

    def fake_generate_sql(
        question,
        *args,
        **kwargs
    ):
        """
        返回语法正确的测试 SQL。后续数据库校验由 Mock 固定返回失败。
        """

        result = original_generate_sql(
            question,
            *args,
            **kwargs
        )

        result["sql"] = (
            "SELECT COUNT(*) AS test_count "
            "FROM `dms_project_t`"
        )

        result["sql_raw"] = result["sql"]

        return result

    def fake_validate(
        self,
        sql,
        db_name=None,
        db_config_name=None,
        execute=True,
        execute_limit=1
    ):
        """
        无论输入什么 SQL，始终返回校验失败。
        """

        return {
            "valid": False,
            "errors": [
                "测试故障注入：强制 SQL 校验失败"
            ],
            "sql_parsed": sql,
            "is_select": True,
            "is_safe": True,
            "validation_level": "test_failed"
        }

    def fake_repair_sql(
        sql,
        error,
        *args,
        **kwargs
    ):
        """
        模拟 SQLRepairAgent 单次修复。

        每次均返回非空 SQL，但由于 Validator 被固定为失败，工作流会继续进入下一轮修复。
        """

        repair_call_count["count"] += 1

        fixed_sql = (
            "SELECT COUNT(*) AS test_count "
            "FROM `dms_project_t`"
        )

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": fixed_sql,
            "syntax_validation": {
                "valid": True,
                "errors": []
            },
            "syntax_valid": True,
            "model": "mock-model",
            "usage": None
        }

    try:

        # 临时替换测试方法。
        runner.pipeline.agent.generate_sql = fake_generate_sql
        SQLValidator.validate = fake_validate
        runner.pipeline.repair_agent.repair_sql = fake_repair_sql

        result = runner.run(
            question="统计项目数量",
            execute=False,
            auto_repair=True
        )

    finally:

        # 恢复方法，避免影响其他测试。
        SQLValidator.validate = original_validate
        runner.pipeline.agent.generate_sql = original_generate_sql
        runner.pipeline.repair_agent.repair_sql = original_repair_sql

    print("=" * 80)
    print("最大修复次数测试结果")
    print("=" * 80)

    print("repair_attempts:", result.get("repair_attempts"))
    print("repair_call_count:", repair_call_count["count"])
    print("is_valid:", result.get("is_valid"))
    print("current_step:", result.get("current_step"))
    print("execution:", result.get("execution"))

    assert repair_call_count["count"] == 3, (
        "SQLRepairAgent 调用次数不等于 3"
    )

    assert result.get("repair_attempts") == 3, (
        "工作流修复次数不等于 3"
    )

    assert result.get("is_valid") is False, (
        "测试中 SQL 应始终校验失败"
    )

    assert result.get("execution") is None, (
        "SQL 校验失败，不应执行 SQL"
    )

    print()
    print("测试通过：最大修复次数限制有效")
    print("=" * 80)


if __name__ == "__main__":
    main()
```

#### 5.3.13 `tests/test_repair_scenario.py`

**修改内容**

动态项目根目录注入清理，保留 argparse和故障注入场景。保留原有业务调用、测试数据和测试意图，只调整本节涉及的路径、结果判定及手工执行入口。

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-
"""
SQL 自动修复场景测试

测试目标：
1. 调用真实 Text2SQLAgent 完成检索和 SQL 生成。
2. 在测试代码中人为替换生成的 SQL，制造数据库对象错误。
3. 使用现有 LangGraph 工作流执行 SQL 校验和自动修复。
4. 验证修复后的 SQL 是否能够重新通过校验。
5. 根据 execute 参数决定是否执行最终 SQL。

"""

import os
import json
import argparse
from typing import Any, Dict

from apps.workflow.graph_runner import ChatBIGraphRunner


def inject_invalid_sql(runner: ChatBIGraphRunner) -> None:
    """
    包装 Text2SQLAgent.generate_sql。

    保留原始检索结果和 schema_context，仅将生成的 SQL 替换为引用不存在的表的 SQL。
    """

    original_generate_sql = runner.pipeline.agent.generate_sql

    def generate_sql_with_error(
        question: str,
        *args: Any,
        **kwargs: Any
    ) -> Dict[str, Any]:

        # 先调用真实生成方法，保留检索结果、数据库和表结构信息。
        result = original_generate_sql(
            question,
            *args,
            **kwargs
        )

        if not isinstance(result, dict):
            raise TypeError(
                "Text2SQLAgent.generate_sql 必须返回字典"
            )

        databases = result.get("databases") or []

        if not databases:
            raise RuntimeError(
                "本次检索没有返回数据库，无法执行故障注入测试"
            )

        # 故意引用一个不存在的数据库表。
        # 该表名只用于测试，不会修改真实数据库。
        invalid_sql = """
SELECT
    COUNT(*) AS test_count
FROM `__chatbi_test_missing_table__`
"""

        result["sql"] = invalid_sql
        result["sql_raw"] = invalid_sql

        print()
        print("=" * 80)
        print("测试模式：已注入错误 SQL")
        print("=" * 80)
        print(invalid_sql)
        print("=" * 80)

        print("检索到的数据库：", databases)

        schema_context = result.get("schema_context") or ""

        print(
            "schema_context 长度：",
            len(schema_context)
        )

        if not schema_context:
            print(
                "警告：本次检索没有返回 schema_context，"
                "修复效果可能受到影响"
            )

        return result

    runner.pipeline.agent.generate_sql = generate_sql_with_error


def print_result(result: Dict[str, Any]) -> None:
    """输出最终测试结果。"""

    print()
    print("=" * 80)
    print("SQL 自动修复测试结果")
    print("=" * 80)

    print("问题：")
    print(result.get("question"))

    print()
    print("最终 SQL：")
    print(result.get("sql"))

    print()
    print("数据库：")
    print(result.get("primary_database"))

    print()
    print("SQL 是否有效：")
    print(result.get("is_valid"))

    print()
    print("修复次数：")
    print(result.get("repair_attempts"))

    print()
    print("当前步骤：")
    print(result.get("current_step"))

    print()
    print("验证结果：")
    print(
        json.dumps(
            result.get("validation"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print()
    print("修复历史：")
    print(
        json.dumps(
            result.get("repair_history"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print()
    print("执行结果：")
    print(
        json.dumps(
            result.get("execution"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("=" * 80)


def main() -> None:

    parser = argparse.ArgumentParser(
        description="ChatBI SQL 自动修复测试"
    )

    parser.add_argument(
        "--question",
        default="统计每人项目管理的个数",
        help="用户自然语言问题"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="是否执行最终 SQL"
    )

    parser.add_argument(
        "--max-repair-attempts",
        type=int,
        default=3,
        help="最大 SQL 修复次数"
    )

    args = parser.parse_args()

    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "未设置 DEEPSEEK_API_KEY，请先配置环境变量"
        )

    print("=" * 80)
    print("SQL 自动修复场景测试")
    print("=" * 80)

    print("测试问题：", args.question)
    print("是否执行：", args.execute)
    print("最大修复次数：", args.max_repair_attempts)

    # 初始化 GraphRunner。
    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=True,
        max_repair_attempts=args.max_repair_attempts
    )

    # 在测试层注入错误 SQL。
    inject_invalid_sql(runner)

    # 通过正常 GraphRunner 入口执行。
    result = runner.run(
        question=args.question,
        execute=args.execute,
        auto_repair=True
    )

    print_result(result)

    repair_attempts = result.get("repair_attempts", 0)
    is_valid = result.get("is_valid", False)
    current_step = result.get("current_step")
    execution = result.get("execution")

    print()

    if repair_attempts > 0 and is_valid:
        print("自动修复验证：通过")
        print("修复次数：", repair_attempts)

        if args.execute:
            if execution and execution.get("success"):
                print("最终 SQL 执行：成功")
            else:
                print("最终 SQL 执行：失败或未执行")
        else:
            print("最终 SQL 已通过校验，本次未执行查询")

    elif repair_attempts == 0:
        print("自动修复验证：未触发修复")
        print("请检查测试 SQL 是否进入了预期的错误校验流程")

    else:
        print("自动修复验证：未能修复成功")
        print("最终步骤：", current_step)

    print("=" * 80)


if __name__ == "__main__":
    main()
```

#### 5.3.14 `tests/test_sql_repair_workflow.py`

**修改内容**

删除通过 `os.path` 计算项目根目录并注入 `sys.path` 的代码。原有六个 Mock工作流测试、断言、异常汇总和手工执行入口全部保留。该文件不属于批量脚本中的七个模块，因此不增加七模块专用的开始/结束标记。

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-

"""
SQL Repair 工作流测试

测试范围：
1. 首次校验失败，修复成功，二次校验通过，执行 SQL。
2. LLM 返回空 SQL。
3. 修复后 SQL 语法错误。
4. 修复后数据库校验仍然失败，继续下一轮修复。
5. 达到最大修复次数后终止。
6. 禁止自动修复时不进入 Repair 节点。

全部使用 Mock，不调用真实 LLM，不执行真实数据库 SQL。
"""

from unittest.mock import patch


from apps.workflow.pipeline import Text2SQLPipeline


# ============================================================
# 测试基础设施
# ============================================================

INITIAL_SQL = """
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name
"""

FIXED_SQL = """
SELECT
    pm_id,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id
"""


class MockSQLValidator:
    """
    模拟 SQLValidator。

    根据 SQL 内容返回固定校验结果：
    - pm_name：模拟 Unknown column。
    - missing_col：模拟修复后仍然存在字段错误。
    - SYNTAX_ERROR：模拟 SQL 语法错误。
    - 其他 SQL：校验通过。
    """

    def __init__(self, db_config_name=None):
        self.db_config_name = db_config_name

    def validate(
        self,
        sql,
        db_name=None,
        db_config_name=None,
        execute=False
    ):
        sql_upper = (sql or "").upper()

        if "SYNTAX_ERROR" in sql_upper:
            return {
                "valid": False,
                "errors": ["SQL syntax error"],
            }

        if "PM_NAME" in sql_upper:
            return {
                "valid": False,
                "errors": [
                    "Unknown column 'pm_name' in field list"
                ],
            }

        if "MISSING_COL" in sql_upper:
            return {
                "valid": False,
                "errors": [
                    "Unknown column 'missing_col' in field list"
                ],
            }

        return {
            "valid": True,
            "errors": [],
        }


def create_pipeline():
    """
    创建 Pipeline。

    这里仍然使用项目真实 Pipeline 和 LangGraph，
    只 Mock 外部 Agent、Validator 和 SQL 执行方法。
    """

    return Text2SQLPipeline(
        max_repair_attempts=3,
        auto_repair=True,
    )


def mock_generate_sql(sql=INITIAL_SQL):
    """
    Mock Text2SQLAgent.generate_sql。

    兼容 graph.py 中的位置参数 question，
    以及 top_k、temperature、max_tokens 等关键字参数。
    """

    def generate_sql(question, **kwargs):
        return {
            "question": question,
            "sql": sql,
            "sql_raw": sql,
            "tables": ["dms_hour_project_t"],
            "databases": ["smp"],
            "primary_database": "smp",
            "schema_context": """
表名：dms_hour_project_t
字段：
- pm_id
- status
            """,
            "model": "mock-model",
            "usage": {},
        }

    return generate_sql


def mock_repair_result(
    fixed_sql,
    syntax_valid=True,
    error=None
):
    """
    构造 SQLRepairAgent.repair_sql 的 Mock 返回值。
    """

    def repair_sql(**kwargs):
        return {
            "original_sql": kwargs.get("sql"),
            "fixed_sql": fixed_sql,
            "full_response": "Mock repair response",
            "syntax_validation": {
                "valid": syntax_valid,
                "errors": [] if syntax_valid else [
                    "Mock SQL syntax error"
                ],
            },
            "syntax_valid": syntax_valid,
            "model": "mock-repair-model",
            "usage": {},
            "db_name": kwargs.get("db_name"),
            "db_config_name": kwargs.get("db_config_name"),
            "error": error,
        }

    return repair_sql


def mock_execute():
    """
    Mock Pipeline._execute_with_limit。

    不连接数据库，直接返回模拟执行结果。
    """

    calls = []

    def execute(**kwargs):
        calls.append(kwargs)

        return {
            "success": True,
            "columns": ["pm_id", "project_count"],
            "rows": [
                (1001, 5),
                (1002, 3),
            ],
            "row_count": 2,
            "error": None,
        }

    return execute, calls


def print_result(title, result):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)

    for key in [
        "success",
        "sql",
        "is_valid",
        "validation_status",
        "primary_database",
        "repair_attempts",
        "current_step",
        "error",
    ]:
        print(f"{key}: {result.get(key)}")

    print("\nrepair_history:")

    for item in result.get("repair_history", []):
        print("-" * 50)
        print("attempt:", item.get("attempt"))
        print("original_sql:", item.get("original_sql"))
        print("error:", item.get("error"))
        print("fixed_sql:", item.get("fixed_sql"))
        print("syntax_validation:", item.get("syntax_validation"))
        print("syntax_valid:", item.get("syntax_valid"))
        print("validation:", item.get("validation"))
        print("is_valid:", item.get("is_valid"))

    print("\nexecution:")
    print(result.get("execution"))


# ============================================================
# 测试 1：首次校验失败，修复成功，最终执行成功
# ============================================================

def test_repair_success():

    pipeline = create_pipeline()

    execute_mock, execute_calls = mock_execute()

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    pipeline.repair_agent.repair_sql = mock_repair_result(
        fixed_sql=FIXED_SQL,
        syntax_valid=True,
    )

    pipeline._execute_with_limit = execute_mock

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="统计每人项目管理的个数",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 1：修复成功并执行", result)

    assert result["success"] is True

    assert result["is_valid"] is True

    assert result["repair_attempts"] == 1

    assert len(result["repair_history"]) == 1

    history = result["repair_history"][0]

    assert "pm_name" in history["original_sql"]

    assert "Unknown column" in history["error"]

    assert "pm_id" in history["fixed_sql"]

    assert history["syntax_validation"] is not None

    assert history["validation"]["valid"] is True

    assert history["is_valid"] is True

    assert len(execute_calls) == 1

    assert "pm_id" in execute_calls[0]["sql"]

    print("\n[PASS] 首次校验失败，修复成功，二次校验通过并执行。")


# ============================================================
# 测试 2：LLM 返回空 SQL
# ============================================================

def test_repair_empty_sql():

    pipeline = create_pipeline()

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    pipeline.repair_agent.repair_sql = mock_repair_result(
        fixed_sql="",
        syntax_valid=False,
        error="Mock returned empty SQL",
    )

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试空 SQL 修复",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 2：LLM 返回空 SQL", result)

    assert result["repair_attempts"] == 1

    assert len(result["repair_history"]) == 1

    assert result["repair_history"][0]["fixed_sql"] == ""

    assert result["success"] is False

    assert result["execution"] is None

    print("\n[PASS] 空 SQL 修复失败，工作流没有执行 SQL。")


# ============================================================
# 测试 3：修复后的 SQL 语法错误
# ============================================================

def test_repair_syntax_error():

    pipeline = create_pipeline()

    syntax_error_sql = """
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t
    """

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    pipeline.repair_agent.repair_sql = mock_repair_result(
        fixed_sql=syntax_error_sql,
        syntax_valid=False,
    )

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试修复后语法错误",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 3：修复后 SQL 语法错误", result)

    # 1. 应达到最大修复次数
    assert result["repair_attempts"] == pipeline.max_repair_attempts

    # 2. 修复历史记录数量应与修复次数一致
    assert len(result["repair_history"]) == pipeline.max_repair_attempts

    # 3. 每次修复的语法检查均失败，数据库校验也失败
    for history in result["repair_history"]:

        assert history["syntax_valid"] is False

        assert history["validation"] is not None

        assert history["validation"]["valid"] is False

        assert history["is_valid"] is False

    # 4. 最终执行失败
    assert result["success"] is False

    assert result["is_valid"] is False

    assert result["execution"] is None

    print("\n[PASS] 修复后的 SQL 语法检查失败，经过多轮修复仍未通过，达到最大修复次数后终止，未执行 SQL。")


# ============================================================
# 测试 4：修复后数据库校验仍然失败，继续下一轮修复
# ============================================================

def test_repair_multiple_attempts():

    pipeline = create_pipeline()

    pipeline.max_repair_attempts = 3

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    repair_calls = []

    def repair_sql(**kwargs):
        repair_calls.append(kwargs)

        # 第一次修复仍然错误
        if len(repair_calls) == 1:
            fixed_sql = """
            SELECT missing_col
            FROM dms_hour_project_t
            """
        # 第二次修复成功
        else:
            fixed_sql = FIXED_SQL

        return {
            "original_sql": kwargs.get("sql"),
            "fixed_sql": fixed_sql,
            "full_response": "Mock repair response",
            "syntax_validation": {
                "valid": True,
                "errors": [],
            },
            "syntax_valid": True,
            "model": "mock-repair-model",
            "usage": {},
        }

    pipeline.repair_agent.repair_sql = repair_sql

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试多轮 SQL 修复",
            validate=True,
            execute=False,
            auto_repair=True,
        )

    print_result("测试 4：多轮修复", result)

    assert result["repair_attempts"] == 2

    assert len(result["repair_history"]) == 2

    # 第一次修复后的数据库验证失败
    assert result["repair_history"][0]["validation"]["valid"] is False

    # 第二次修复后的数据库验证通过
    assert result["repair_history"][1]["validation"]["valid"] is True

    assert result["is_valid"] is True

    assert result["success"] is True

    print("\n[PASS] 第一次修复后仍失败，第二次修复后通过。")


# ============================================================
# 测试 5：达到最大修复次数后终止
# ============================================================

def test_max_repair_attempts():

    pipeline = create_pipeline()

    pipeline.max_repair_attempts = 2

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    repair_calls = []

    def repair_sql(**kwargs):
        repair_calls.append(kwargs)

        return {
            "original_sql": kwargs.get("sql"),
            "fixed_sql": """
                SELECT missing_col
                FROM dms_hour_project_t
            """,
            "full_response": "Mock repair response",
            "syntax_validation": {
                "valid": True,
                "errors": [],
            },
            "syntax_valid": True,
            "model": "mock-repair-model",
            "usage": {},
        }

    pipeline.repair_agent.repair_sql = repair_sql

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试最大修复次数",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 5：最大修复次数限制", result)

    assert result["repair_attempts"] == 2

    assert len(repair_calls) == 2

    assert len(result["repair_history"]) == 2

    assert result["is_valid"] is False

    assert result["success"] is False

    assert result["execution"] is None

    print("\n[PASS] 达到最大修复次数后停止，没有继续调用 Repair Agent。")


# ============================================================
# 测试 6：禁止自动修复
# ============================================================

def test_repair_disabled():

    pipeline = create_pipeline()

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    repair_calls = []

    def repair_sql(**kwargs):
        repair_calls.append(kwargs)

        return mock_repair_result(FIXED_SQL)()

    pipeline.repair_agent.repair_sql = repair_sql

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试禁止自动修复",
            validate=True,
            execute=False,
            auto_repair=False,
        )

    print_result("测试 6：禁止自动修复", result)

    assert result["repair_attempts"] == 0

    assert len(result["repair_history"]) == 0

    assert len(repair_calls) == 0

    assert result["is_valid"] is False

    assert result["success"] is False

    print("\n[PASS] 禁止自动修复时没有调用 Repair Agent。")


# ============================================================
# 主程序
# ============================================================

if __name__ == "__main__":

    tests = [
        test_repair_success,
        test_repair_empty_sql,
        test_repair_syntax_error,
        test_repair_multiple_attempts,
        test_max_repair_attempts,
        test_repair_disabled,
    ]

    failed = []

    for test in tests:
        try:
            test()
        except Exception as exc:
            failed.append((test.__name__, exc))

            print("\n[FAIL]", test.__name__)
            print(type(exc).__name__, exc)

    print("\n" + "=" * 70)
    print("测试汇总")
    print("=" * 70)

    print("总测试数:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    if failed:
        raise SystemExit(1)

    print("\n所有 SQL Repair 工作流测试通过。")
```

#### 5.3.15 `tests/run_all_tests.py`

**修改内容**

原脚本通过 `/data/chatbi/tests/...`启动测试文件，依赖固定服务器路径。本次改为从 `config.paths` 读取`PROJECT_ROOT`，并通过 `python -m tests.<module>` 启动。

**前置条件**

当前实现的没有 `config/paths.py` 和`config/__init__.py`。因此，必须先完成本篇前面路径配置章节，确保`config.paths.PROJECT_ROOT` 已定义且可导入。此处不重复创建路径配置模块。

由于当前测试目录下存在两种不同的测试执行方式，批量测试执行器不能统一使用 `python -m tests.xxx` 执行所有测试模块。

其中：

- **手工测试模块（manual）**：通过模块自身的 `main()` 或 `_run_tests()` 入口执行，父执行器需要检查子进程退出码以及约定的测试开始、结束标记。
- **pytest 测试模块（pytest）**：通过 `python -m pytest` 执行，由 pytest 负责发现和运行测试用例，父执行器根据 pytest 退出码判断执行结果。

因此，`run_all_tests.py` 需要先读取七个测试模块的执行模式，再分别调用对应的执行命令。所有模块执行结束后，统一汇总结果，并根据整体测试结果返回退出码。

**完整测试执行流程如下：**

```mermaid
flowchart TD
    A["python -m tests.run_all_tests"] --> B["加载项目环境变量"]
    B --> C{"DEEPSEEK_API_KEY 是否存在？"}
    C -- 否 --> E["返回退出码 1"]
    C -- 是 --> F["读取七个测试模块配置"]
    F --> G["判断当前模块执行模式"]
    G --> H{"执行模式"}
    H -- manual --> I["python -m tests.xxx"]
    H -- pytest --> J["python -m pytest"]
    I --> K["检查退出码及测试标记"]
    J --> L["检查 pytest 退出码"]
    K --> M["记录当前模块测试结果"]
    L --> M
    M --> N{"是否还有未执行模块？"}
    N -- 是 --> G
    N -- 否 --> O["汇总全部测试结果"]
    O --> P{"是否全部通过？"}
    P -- 是 --> Q["返回退出码 0"]
    P -- 否 --> R["返回退出码 1"]
```

**完整修改后代码：**

``` python
# -*- coding: utf-8 -*-
"""
ChatBI 测试套件统一执行入口。

执行方式：
    python -m tests.run_all_tests

职责：
    1. 加载项目环境变量。
    2. 检查必要的 DEEPSEEK_API_KEY。
    3. 依次执行七个测试模块。
    4. 支持手工测试模块和 pytest 测试模块。
    5. 检查测试结果并汇总。
    6. 单个模块失败后继续执行后续模块。

执行模式：
    manual：通过 python -m tests.<module_name> 执行。
    pytest：通过 python -m pytest 执行。
"""

import os
import sys
import subprocess

from config.paths import (
    PROJECT_ROOT,
    TESTS_DIR,
    ENV_FILE,
)
from config.environment import load_environment


# ============================================================
# 测试模块配置
# ============================================================

TESTS = [
    {
        "name": "MySQL 服务",
        "module": "test_mysql_service",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "SQL 验证器",
        "module": "test_sql_validator",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "检索服务",
        "module": "test_retrieval",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "LLM 服务",
        "module": "test_llm",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "Text2SQL Agent",
        "module": "test_text2sql_agent",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "SQL 修复 Agent",
        "module": "test_sql_repair_agent",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "完整 Pipeline",
        "module": "test_pipeline",
        "mode": "pytest",
        "timeout": 600,
    },
]


# ============================================================
# 辅助函数
# ============================================================

def _as_text(value) -> str:
    """兼容 bytes 和 str。"""

    if value is None:
        return ""

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    return value


def has_pass_markers(
    returncode: int,
    stdout: str,
    module_name: str,
) -> bool:
    """
    检查手工测试模块是否真正执行并成功结束。

    必须同时满足：
        1. 子进程退出码为 0；
        2. 存在当前模块的开始标记；
        3. 存在当前模块的 PASSED 标记。
    """

    started = (
        f"[TEST-START] {module_name}" in stdout
    )

    passed = (
        f"[TEST-END] {module_name}: PASSED" in stdout
    )

    return returncode == 0 and started and passed


def build_command(
    module_name: str,
    mode: str,
) -> list:
    """根据测试模块类型构建启动命令。"""

    if mode == "manual":
        return [
            sys.executable,
            "-m",
            f"tests.{module_name}",
        ]

    if mode == "pytest":
        test_file = TESTS_DIR / f"{module_name}.py"

        return [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            str(test_file),
        ]

    raise ValueError(
        f"不支持的测试执行模式：{mode}"
    )


def run_test(
    name: str,
    module_name: str,
    mode: str,
    timeout: int,
) -> bool:
    """运行单个测试模块。"""

    print("\n" + "=" * 70)
    print(f"运行测试: {name}")
    print(f"模块名称: tests.{module_name}")
    print(f"执行模式: {mode}")
    print(f"超时时间: {timeout} 秒")
    print("=" * 70, flush=True)

    try:
        command = build_command(
            module_name=module_name,
            mode=mode,
        )

        result = subprocess.run(
            command,
            cwd=str(PROJECT_ROOT),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )

    except subprocess.TimeoutExpired as exc:
        stdout = _as_text(exc.stdout)
        stderr = _as_text(exc.stderr)

        if stdout:
            print(stdout, end="")

        if stderr:
            print(stderr, file=sys.stderr, end="")

        print(
            f"\n[FAIL] {name} 执行超时，"
            f"超时时间：{timeout} 秒"
        )

        return False

    except Exception as exc:
        print(
            f"\n[FAIL] {name} 启动异常："
            f"{type(exc).__name__}: {exc}"
        )

        return False

    stdout = result.stdout or ""
    stderr = result.stderr or ""

    if stdout:
        print(stdout, end="")

    if stderr:
        print(stderr, file=sys.stderr, end="")

    # --------------------------------------------------------
    # 根据执行模式判断测试结果
    # --------------------------------------------------------

    if mode == "manual":
        success = has_pass_markers(
            returncode=result.returncode,
            stdout=stdout,
            module_name=module_name,
        )

    elif mode == "pytest":
        # pytest 返回码为 0，表示测试收集和执行成功。
        # 如果没有收集到测试，pytest 会返回非零退出码。
        success = result.returncode == 0

    else:
        success = False

    if success:
        print(f"\n[PASS] {name}")
        return True

    print(f"\n[FAIL] {name}")
    print("退出码:", result.returncode)

    if mode == "manual":
        if f"[TEST-START] {module_name}" not in stdout:
            print("未发现当前模块的测试开始标记")

        if f"[TEST-END] {module_name}: PASSED" not in stdout:
            print("未发现当前模块的测试成功结束标记")

    elif mode == "pytest":
        if result.returncode != 0:
            print(
                "pytest 执行失败，请检查上面的测试失败信息。"
            )

    return False


# ============================================================
# 主执行入口
# ============================================================

def main() -> int:
    """执行全部测试模块并汇总结果。"""

    print("=" * 70)
    print("ChatBI 测试套件")
    print("=" * 70)
    print("项目根目录:", PROJECT_ROOT)
    print("环境配置文件:", ENV_FILE)

    # --------------------------------------------------------
    # 1. 加载项目环境变量
    # --------------------------------------------------------

    try:
        load_environment()

    except Exception as exc:
        print(
            "\n[FAIL] 加载环境变量失败："
            f"{type(exc).__name__}: {exc}"
        )
        return 1

    # --------------------------------------------------------
    # 2. 检查 API Key
    # --------------------------------------------------------

    api_key = os.getenv("DEEPSEEK_API_KEY")

    if not api_key or not api_key.strip():
        print("\n[FAIL] 未读取到 DEEPSEEK_API_KEY。")
        print("请检查环境配置文件:", ENV_FILE)
        return 1

    print("\n[OK] DEEPSEEK_API_KEY 已成功加载。")

    # --------------------------------------------------------
    # 3. 执行测试模块
    # --------------------------------------------------------

    results = []

    for test in TESTS:
        name = test["name"]
        module_name = test["module"]
        mode = test["mode"]
        timeout = test["timeout"]

        passed = run_test(
            name=name,
            module_name=module_name,
            mode=mode,
            timeout=timeout,
        )

        results.append((name, passed))

        if not passed:
            print(
                f"\n测试 '{name}' 失败，"
                "继续执行下一个测试模块。"
            )

    # --------------------------------------------------------
    # 4. 汇总测试结果
    # --------------------------------------------------------

    print("\n" + "=" * 70)
    print("测试结果汇总")
    print("=" * 70)

    for name, passed in results:
        status = "通过" if passed else "失败"
        print(f"  {name}: {status}")

    total = len(results)

    passed_count = sum(
        1 for _, passed in results if passed
    )

    failed_count = total - passed_count

    print("-" * 70)
    print("测试总数:", total)
    print("通过数量:", passed_count)
    print("失败数量:", failed_count)

    if failed_count == 0:
        print("\n所有测试通过！")
        return 0

    print("\n部分测试失败，请检查失败项。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
```

#### 5.3.16 `apps/service/test_langgraph.py`

**修改内容**

删除项目根目录计算和 `sys.path` 注入。原函数通过 `return bool(...)`报告测试结果，pytest不会将其作为失败判据，因此改为断言。手工入口改为直接调用测试函数，断言失败会以异常退出，成功时正常返回。

**完整修改后代码：**

``` python
"""
测试 LangGraph Workflow
"""

import os

from apps.workflow.pipeline import Text2SQLPipeline


def test_langgraph():
    print("=" * 70)
    print("测试: LangGraph Workflow")
    print("=" * 70)

    # 检查 DeepSeek API Key
    api_key = os.getenv("DEEPSEEK_API_KEY")

    assert api_key, "未设置 DEEPSEEK_API_KEY"

    print("\n初始化 Pipeline...")

    pipeline = Text2SQLPipeline(
        llm_provider="deepseek",
        api_key=api_key,
        top_k=3,
        auto_repair=True,
        max_repair_attempts=3
    )

    print("Pipeline 初始化成功")

    # 获取 Pipeline 已经编译的 LangGraph 工作流
    # 工作流创建和编译统一由 Text2SQLPipeline 负责
    print("\n获取 LangGraph 工作流...")

    app = pipeline.app

    print("LangGraph 工作流获取成功")

    question = "统计每人项目管理的个数"

    print(f"\n问题: {question}")

    # 准备工作流初始状态
    initial_state = {
        "question": question,
        "top_k": 3,

        "db_config_name": pipeline.default_db_config,
        "db_name": None,

        "repair_enabled": True,
        "max_repair_attempts": 3,
        "repair_attempts": 0,
        "repair_history": [],
        "repair_terminated": False,

        "execute": False,

        "temperature": 0.3,
        "max_tokens": 2000,

        "pipeline": pipeline
    }

    print("\n" + "-" * 50)
    print("执行 LangGraph 工作流...")
    print("-" * 50)

    try:
        result = app.invoke(initial_state)
    except Exception as e:
        print(f"\nLangGraph 执行异常: {e}")
        raise

    print("\n" + "=" * 70)
    print("执行结果")
    print("=" * 70)

    print(f"当前步骤: {result.get('current_step', 'N/A')}")
    print(f"SQL:\n{result.get('sql', 'N/A')}")
    print(f"是否有效: {result.get('is_valid', False)}")

    print(f"主数据库: {result.get('primary_database')}")
    print(f"修复次数: {result.get('repair_attempts', 0)}")

    validation = result.get("validation") or {}

    if validation:
        print(
            f"验证级别: "
            f"{validation.get('validation_level', 'N/A')}"
        )

        if validation.get("errors"):
            print(f"验证错误: {validation['errors']}")

    repair_history = result.get("repair_history") or []

    if repair_history:
        print("\n修复历史:")

        for item in repair_history:
            print(
                f"  第 {item.get('attempt')} 次修复: "
                f"is_valid={item.get('is_valid')}"
            )

    tables = result.get("tables") or []

    if tables:
        print(
            f"\n检索到的表: "
            f"{[t.get('table') for t in tables]}"
        )

    execution = result.get("execution")

    if execution:
        print("\n执行结果:")
        print(f"  success: {execution.get('success')}")
        print(f"  skipped: {execution.get('skipped')}")
        print(f"  row_count: {execution.get('row_count', 0)}")

    if result.get("error"):
        print(f"\n错误信息: {result['error']}")

    print("\n" + "=" * 70)
    print("LangGraph Workflow 测试完成")
    print("=" * 70)

    # pytest 通过断言判断测试是否成功
    assert result.get("is_valid", False), (
        f"LangGraph 工作流执行后 SQL 无效，"
        f"错误信息: {result.get('error')}"
    )


if __name__ == "__main__":
    test_langgraph()
```

### 5.4 新增测试包初始化文件`tests/__init__.py`

新增一个空文件：

``` text
chatbi/tests/__init__.py
```

文件内容为空，不需要定义变量、函数或导入语句。新增后，可以从项目根目录稳定使用以下模块启动方式：

``` bash
python -m tests.test_llm
python -m tests.test_pipeline
python -m tests.test_sql_validator
python -m tests.run_all_tests
```

### 5.5 不需要修改的测试文件

以下六个文件不存在本节要处理的固定路径注入、动态项目根目录注入或裸模块导入问题，因此保留原代码：

| 文件                                  | 处理结论                                    |
| :------------------------------------ | :------------------------------------------ |
| `tests/test_api_repair_response.py`   | 不修改，保留现有 pytest 测试和手工入口      |
| `tests/test_chart.py`                 | 不修改，保留现有 pytest 测试                |
| `tests/test_echarts.py`               | 不修改，保留现有 pytest 测试                |
| `tests/test_result_analysis_agent.py` | 不修改，保留现有 pytest 测试                |
| `tests/test_result_normalization.py`  | 不修改，保留现有 pytest 测试                |
| `tests/verify_api.py`                 | 不修改，保留独立 API 验证脚本和原有手工入口 |

`verify_api.py` 的文件名不符合 pytest 默认的 `test_*.py`收集模式。其内部存在以 `test_` 开头的辅助函数，不意味着它自动成为 pytest测试模块。

### 5.6 修改后的执行方式

#### 5.6.1 从项目根目录启动

所有命令均应在项目根目录执行，即包含 `apps/`、`tests/`、`scripts/` 和`config/` 的目录。不要通过切换到 `tests/` 子目录后直接执行模块的方式启动。

#### 5.6.2 七个批量测试模块

``` bash
# 六个手工测试模块
python -m tests.test_mysql_service
python -m tests.test_sql_validator
python -m tests.test_retrieval
python -m tests.test_llm
python -m tests.test_text2sql_agent
python -m tests.test_sql_repair_agent
# Pipeline pytest 测试
python -m pytest tests/test_pipeline.py -v
```

七个模块的手工入口均输出：

``` text
[TEST-START] test_xxx
...
[TEST-END] test_xxx: PASSED
```

失败时输出：

``` text
[TEST-START] test_xxx
...
[TEST-END] test_xxx: FAILED
```

#### 5.6.3 其他手工测试模块

``` bash
python -m tests.test_graph_runner
python -m tests.test_graph_runner_execute --question "统计每人项目管理的个数"
python -m tests.test_langgraph
python -m tests.test_repair_disabled
python -m tests.test_repair_limit
python -m tests.test_repair_scenario
python -m tests.test_sql_repair_workflow
python -m apps.service.test_langgraph
```

`test_graph_runner_execute.py` 原有 `--question`参数为必填参数，是否增加 `--execute` 应根据实际测试目的决定。指定`--execute` 时，脚本会执行 SQL，必须确认数据库环境安全。

#### 5.6.4 批量测试

``` bash
python -m tests.run_all_tests
```

该脚本依次执行七个模块。某个模块失败或超时后，会继续执行后续模块，最后汇总结果。

### 5.7 全局检查与验收

#### 5.7.1 检查固定绝对路径

从项目根目录执行：

``` bash
grep -RInE '/data/chatbi' tests apps/service --include="*.py"
```

预期：本节处理的测试文件中不再出现 `/data/chatbi` 固定路径。

#### 5.7.2 检查 `sys.path` 注入

``` bash
grep -RInE 'sys\.path\.(insert|append)' tests apps/service --include="*.py"
```

预期：本节处理的测试文件中不再存在用于项目导入的路径注入。

#### 5.7.3 检查裸模块导入

``` bash
grep -RInE 'from (db_config|mysql_service|retrieval_service_2) import|import (db_config|mysql_service|retrieval_service_2)' tests --include="*.py"
```

预期：不再出现这三个模块的裸导入。

#### 5.7.4 语法检查

``` bash
python -m py_compile \
    tests/run_all_tests.py \
    tests/test_graph_runner.py \
    tests/test_graph_runner_execute.py \
    tests/test_langgraph.py \
    tests/test_llm.py \
    tests/test_mysql_service.py \
    tests/test_pipeline.py \
    tests/test_repair_disabled.py \
    tests/test_repair_limit.py \
    tests/test_repair_scenario.py \
    tests/test_retrieval.py \
    tests/test_sql_repair_agent.py \
    tests/test_sql_repair_workflow.py \
    tests/test_sql_validator.py \
    tests/test_text2sql_agent.py \
    apps/service/test_langgraph.py
```

无报错且退出码为 0，表示语法编译检查通过，不代表业务测试通过。

#### 5.7.5 pytest 收集检查

``` bash
pytest --collect-only -q tests
```

随后根据测试依赖情况执行测试。依赖 API Key、数据库、模型或向量索引的测试，应先确认对应环境已经准备好。

目录外的测试单独执行：

``` bash
pytest -q apps/service/test_langgraph.py
```

#### 5.7.6 模块导入检查

``` bash
python -c "import tests.test_mysql_service; print('MySQL 测试模块导入成功')"
python -c "import tests.test_retrieval; print('Retrieval 测试模块导入成功')"
python -c "import tests.test_sql_validator; print('SQL Validator 测试模块导入成功')"
python -c "import tests.test_pipeline; print('Pipeline 测试模块导入成功')"
python -c "import apps.service.test_langgraph; print('LangGraph 测试模块导入成功')"
```

导入检查只证明模块能够导入，不代表模型、数据库或检索业务已经成功执行。

#### 5.7.7 最终验收标准

| 验收项          | 通过标准                                                     |
| :-------------- | :----------------------------------------------------------- |
| 固定路径        | 本节涉及的测试文件不再依赖 `/data/chatbi`                    |
| 动态路径注入    | 本节涉及的测试文件不再通过 `sys.path` 注入项目目录           |
| 模块导入        | MySQL 和 Retrieval 使用完整包路径                            |
| 测试包          | 新增空的 `tests/__init__.py`                                 |
| pytest 失败判定 | 测试函数使用断言或异常，不依赖 `return False`                |
| MySQL 资源释放  | 测试结束时通过 `finally` 调用 `close()`                      |
| 手工入口        | 6 个手工测试模块输出统一开始/结束标记并返回标准退出码；`test_pipeline.py` 根据 pytest 退出码判定 |
| 批量测试        | `run_all_tests.py` 使用 `python -m` 启动模块                 |
| 失败处理        | 单个模块失败后继续执行其他模块                               |
| 退出码          | 全部通过返回 0，存在失败返回 1                               |



## 6. 测试与验证

路径重构的验证分为静态检查、路径配置测试、模块导入测试、脚本入口测试和业务回归测试。文档中的代码片段语法正确，只能说明示例代码可被 Python 解析，不代表它与项目全部依赖、运行环境或真实数据兼容。

测试方案分为语法检查、路径配置、硬编码检索、模块导入、单元测试、服务启动、API 检查、浏览器检查、完整工作流和批量测试。

### 6.1 测试环境准备

进入项目根目录并激活项目虚拟环境：

```bash
cd /data/chatbi
source venv/bin/activate
```

后续所有命令均应使用该虚拟环境中的 Python。

### 6.2 路径配置测试

执行：

```bash
python - <<'PY'
from config.paths import (
    PROJECT_ROOT,
    APPS_DIR,
    STATIC_DIR,
    APP_TEMPLATE_DIR,
    TESTS_DIR,
    SCRIPTS_DIR,
    KNOWLEDGE_DIR,
    SCHEMA_DIR,
    SCHEMA_FILE,
    ENV_FILE,
    VECTOR_DIR,
    VECTOR_INDEX_FILE,
    VECTOR_METADATA_FILE,
)

assert PROJECT_ROOT.is_dir()
assert APPS_DIR.is_dir()
assert STATIC_DIR.is_dir()
assert APP_TEMPLATE_DIR.is_dir()
assert (APP_TEMPLATE_DIR / "chart_template.html").is_file()
assert TESTS_DIR.is_dir()
assert SCRIPTS_DIR.is_dir()
assert KNOWLEDGE_DIR.is_dir()
assert SCHEMA_DIR.is_dir()
assert SCHEMA_FILE.is_file()

print("PROJECT_ROOT =", PROJECT_ROOT)
print("APPS_DIR exists =", APPS_DIR.is_dir())
print("STATIC_DIR exists =", STATIC_DIR.is_dir())
print("APP_TEMPLATE_DIR exists =", APP_TEMPLATE_DIR.is_dir())
print("TESTS_DIR exists =", TESTS_DIR.is_dir())
print("SCRIPTS_DIR exists =", SCRIPTS_DIR.is_dir())
print("scripts package marker exists =", (SCRIPTS_DIR / "__init__.py").is_file())
print("KNOWLEDGE_DIR exists =", KNOWLEDGE_DIR.is_dir())
print("SCHEMA_DIR exists =", SCHEMA_DIR.is_dir())
print("SCHEMA_FILE exists =", SCHEMA_FILE.is_file())
print("ENV_FILE exists =", ENV_FILE.is_file())
print("VECTOR_DIR exists =", VECTOR_DIR.is_dir())
print("VECTOR_INDEX_FILE exists =", VECTOR_INDEX_FILE.is_file())
print("VECTOR_METADATA_FILE exists =", VECTOR_METADATA_FILE.is_file())
print("路径计算检查完成")
PY
```

预期结果示例：

```text
PROJECT_ROOT = /data/chatbi
APPS_DIR exists = True
STATIC_DIR exists = True
APP_TEMPLATE_DIR exists = True
TESTS_DIR exists = True
SCRIPTS_DIR exists = True
scripts package marker exists = True
KNOWLEDGE_DIR exists = True
SCHEMA_DIR exists = True
SCHEMA_FILE exists = True
ENV_FILE exists = True
VECTOR_DIR exists = True
VECTOR_INDEX_FILE exists = True
VECTOR_METADATA_FILE exists = True
路径计算检查完成
```

`.env` 需要单独验证路径与加载行为。先检查文件路径，不输出文件内容：

```bash
python - <<'PY'
from config.paths import ENV_FILE

print("ENV_FILE:", ENV_FILE)
print("ENV_FILE exists:", ENV_FILE.is_file())
PY
```

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python - <<'PY'
> from config.paths import ENV_FILE
>
> print("ENV_FILE:", ENV_FILE)
> print("ENV_FILE exists:", ENV_FILE.is_file())
> PY
ENV_FILE: /data/chatbi/apps/service/.env
ENV_FILE exists: True
```

再检查源码中四处加载调用及覆盖参数：

```bash
grep -n -E 'load_dotenv|ENV_FILE' \
  apps/service/db_config.py \
  apps/service/chatbi_service.py \
  apps/service/chatbi_service_byprompt.py \
  apps/service/chatbi_service_bypromptandsqlvalidator.py
```

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ grep -n -E 'load_dotenv|ENV_FILE' \
>   apps/service/db_config.py \
>   apps/service/chatbi_service.py \
>   apps/service/chatbi_service_byprompt.py \
>   apps/service/chatbi_service_bypromptandsqlvalidator.py
apps/service/db_config.py:5:from dotenv import load_dotenv
apps/service/db_config.py:6:from config.paths import ENV_FILE
apps/service/db_config.py:8:load_dotenv(str(ENV_FILE), override=True)
apps/service/chatbi_service.py:10:from dotenv import load_dotenv
apps/service/chatbi_service.py:12:from config.paths import ENV_FILE
apps/service/chatbi_service.py:16:load_dotenv(str(ENV_FILE))
apps/service/chatbi_service_byprompt.py:5:from dotenv import load_dotenv
apps/service/chatbi_service_byprompt.py:9:from config.paths import ENV_FILE
apps/service/chatbi_service_byprompt.py:15:load_dotenv(str(ENV_FILE))
apps/service/chatbi_service_bypromptandsqlvalidator.py:9:from dotenv import load_dotenv
apps/service/chatbi_service_bypromptandsqlvalidator.py:11:from config.paths import ENV_FILE
apps/service/chatbi_service_bypromptandsqlvalidator.py:17:load_dotenv(str(ENV_FILE))
```

### 6.3 核心模块导入测试

在项目根目录执行：

```bash
python - <<'PY'
modules = [
    "apps.api.main",
    "apps.api.dependencies",
    "apps.api.routes.chart",
    "apps.api.routes.stream",
    "apps.workflow.state",
    "apps.workflow.graph",
    "apps.workflow.pipeline",
    "apps.workflow.graph_runner",
    "apps.agent.text2sql_agent",
    "apps.agent.sql_repair_agent",
    "apps.agent.result_analysis_agent",
    "apps.agent.chart_recommendation_agent",
    "apps.validator.sql_validator",
    "apps.service.db_config",
    "apps.service.mysql_service",
    "apps.service.chart_utils",
    "apps.service.chatbi_service",
    "apps.service.chatbi_service_byprompt",
    "apps.service.chatbi_service_bypromptandsqlvalidator",
    "apps.rag.retrieval_service",
    "apps.rag.retrieval_service_2",
    "apps.rag.retrieval_service_withsqlvalidator",
]

import importlib

failed = []

for module_name in modules:
    try:
        importlib.import_module(module_name)
        print("[OK]", module_name)
    except Exception as exc:
        failed.append((module_name, repr(exc)))
        print("[FAILED]", module_name, repr(exc))

if failed:
    raise SystemExit(1)

print("核心模块导入检查通过")
PY
```

说明：这段代码的目标是验证 Python 包路径和模块顶层代码能否在目标虚拟环境中完成导入，不是验证数据库、LLM 或向量服务可用。应在已安装项目 Python 依赖、但不要求真实数据库连接、LLM API 请求或模型推理的环境中执行；模块导入所需的第三方 Python 包仍必须安装。

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python - <<'PY'
> modules = [
>     "apps.api.main",
>     "apps.api.dependencies",
>     "apps.api.routes.chart",
>     "apps.api.routes.stream",
>     "apps.workflow.state",
>     "apps.workflow.graph",
>     "apps.workflow.pipeline",
>     "apps.workflow.graph_runner",
>     "apps.agent.text2sql_agent",
>     "apps.agent.sql_repair_agent",
>     "apps.agent.result_analysis_agent",
>     "apps.agent.chart_recommendation_agent",
    "apps.rag.retrieval_service_withsqlvalidator",
]
>     "apps.validator.sql_validator",
>     "apps.service.db_config",
>     "apps.service.mysql_service",
>     "apps.service.chart_utils",
>     "apps.service.chatbi_service",
>     "apps.service.chatbi_service_byprompt",
>     "apps.service.chatbi_service_bypromptandsqlvalidator",
>     "apps.rag.retrieval_service",
>     "apps.rag.retrieval_service_2",
>     "apps.rag.retrieval_service_withsqlvalidator",
> ]
>
> import importlib
>
> failed = []
>
> for module_name in modules:
>     try:
>         importlib.import_module(module_name)
>         print("[OK]", module_name)
>     except Exception as exc:
>         failed.append((module_name, repr(exc)))
>         print("[FAILED]", module_name, repr(exc))
>
> if failed:
>     raise SystemExit(1)
>
> print("核心模块导入检查通过")
> PY
[OK] apps.api.main
[OK] apps.api.dependencies
[OK] apps.api.routes.chart
[OK] apps.api.routes.stream
[OK] apps.workflow.state
[OK] apps.workflow.graph
[OK] apps.workflow.pipeline
[OK] apps.workflow.graph_runner
[OK] apps.agent.text2sql_agent
[OK] apps.agent.sql_repair_agent
[OK] apps.agent.result_analysis_agent
[OK] apps.agent.chart_recommendation_agent
[OK] apps.validator.sql_validator
[OK] apps.service.db_config
[OK] apps.service.mysql_service
[OK] apps.service.chart_utils
[OK] apps.service.chatbi_service
[OK] apps.service.chatbi_service_byprompt
[OK] apps.service.chatbi_service_bypromptandsqlvalidator
[OK] apps.rag.retrieval_service
[OK] apps.rag.retrieval_service_2
[OK] apps.rag.retrieval_service_withsqlvalidator
核心模块导入检查通过
```

必须区分以下三种验证层次：

| 检查层次 | 能够证明 | 不能证明 |
|---|---|---|
| Python 模块导入 | 包路径可解析，模块顶层代码及其即时依赖能够执行 | FAISS 索引、元数据、模型文件可用；数据库可连接；工作流可执行 |
| 组件初始化 | 被测组件能够完成其构造过程及构造时加载的依赖 | 整个 LangGraph 工作流和 API 业务链路均正常 |
| 业务集成测试 | 指定测试条件下，所覆盖的业务调用链能够执行并满足断言 | 所有部署环境、所有数据和所有接口均正常 |

因此，导入测试通过只能作为路径重构的基础检查，不应在验收报告中写成“核心业务功能全部正常”。

### 6.4 脚本运行测试

先只检查 `tests/` 目录中的 pytest 用例能否被收集：

```bash
python -m pytest tests/ --collect-only -q
```

该命令只检查用例收集情况，不会执行手工脚本的 `main()`，但 pytest 为了收集测试仍会导入匹配的测试模块，因此模块顶层代码仍可能执行。若按本篇方案新增 `tests/__init__.py`，`tests` 将成为常规 Python 包；pytest 默认 `--import-mode=prepend` 可能以包模块形式导入测试文件，需在目标环境确认模块名、项目根目录和导入路径符合预期。

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest tests/ --collect-only -q
tests/test_api_repair_response.py::test_api_repair_success
tests/test_api_repair_response.py::test_api_without_repair
tests/test_api_repair_response.py::test_api_repair_failed
tests/test_api_repair_response.py::test_api_multiple_repairs_success
tests/test_chart.py::test_recommend_valid_json
tests/test_chart.py::test_reject_invalid_column
tests/test_chart.py::test_quick_fallback
tests/test_chart.py::test_build_bar_data
tests/test_chart.py::test_invalid_numbers_fallback_table
tests/test_chart.py::test_pie_negative_fallback_table
tests/test_chart.py::test_pie_duplicate_categories_are_aggregated
tests/test_chart.py::test_invalid_rows_are_counted
tests/test_chart.py::test_pie_negative_values_are_checked_before_aggregation
tests/test_chart.py::test_pie_aggregate_overflow_fallback_table
tests/test_chart.py::test_pie_all_zero_values_fallback_table
tests/test_chart.py::test_max_preview_rows_controls_prompt_sample
tests/test_echarts.py::test_chart_routes_and_static_resources
tests/test_langgraph.py::test_langgraph
tests/test_llm.py::test_llm
tests/test_mysql_service.py::test_mysql_connection
tests/test_pipeline.py::test_pipeline_parameter_passing
tests/test_pipeline.py::test_pipeline_default_parameters
tests/test_pipeline.py::test_pipeline_top_k_zero_is_preserved
tests/test_pipeline.py::test_pipeline_auto_repair_override
tests/test_pipeline.py::test_pipeline_db_config_fallback
tests/test_pipeline.py::test_pipeline_workflow_invocation
tests/test_pipeline.py::test_pipeline_success_state[True-False-True-None-True-passed]
tests/test_pipeline.py::test_pipeline_success_state[True-False-False-None-False-failed]
tests/test_pipeline.py::test_pipeline_success_state[True-True-True-execution2-True-passed]
tests/test_pipeline.py::test_pipeline_success_state[True-True-True-execution3-False-passed]
tests/test_pipeline.py::test_pipeline_success_state[False-False-False-None-True-skipped]
tests/test_pipeline.py::test_pipeline_success_state[False-False-False-None-False-skipped]
tests/test_pipeline.py::test_pipeline_result_structure
tests/test_pipeline.py::test_pipeline_not_run_status_becomes_skipped
tests/test_pipeline.py::test_pipeline_execute_requires_validation
tests/test_pipeline.py::test_pipeline_invalid_result_limit[0]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[-1]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[1001]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[1.5]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[100]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[None]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[True]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[False]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[0]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[1]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[true]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[None]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[analysis_enabled4]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[0]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[1]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[true]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[None]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[chart_enabled4]
tests/test_result_analysis_agent.py::test_result_analysis_agent
tests/test_result_analysis_agent.py::test_result_analysis_input_row_limit
tests/test_result_analysis_agent.py::test_result_analysis_rejects_oversized_column_metadata
tests/test_result_analysis_agent.py::test_result_analysis_value_truncation_is_marked
tests/test_result_analysis_agent.py::test_result_analysis_rejects_invalid_limits
tests/test_result_normalization.py::test_normalize_value_common_types
tests/test_result_normalization.py::test_normalize_nested_values_and_json_serialization
tests/test_result_normalization.py::test_normalize_result_node
tests/test_result_normalization.py::test_normalize_empty_result
tests/test_result_normalization.py::test_normalize_failed_execution
tests/test_retrieval.py::test_retrieval
tests/test_sql_repair_agent.py::test_repair
tests/test_sql_repair_workflow.py::test_repair_success
tests/test_sql_repair_workflow.py::test_repair_empty_sql
tests/test_sql_repair_workflow.py::test_repair_syntax_error
tests/test_sql_repair_workflow.py::test_repair_multiple_attempts
tests/test_sql_repair_workflow.py::test_max_repair_attempts
tests/test_sql_repair_workflow.py::test_repair_disabled
tests/test_sql_validator.py::test_sqlglot_parse
tests/test_sql_validator.py::test_extract_sql
tests/test_sql_validator.py::test_full_validation
tests/test_text2sql_agent.py::test_agent

75 tests collected in 8.65s
```

原有 `tests/run_all_tests.py` 经 5.3 节修改后，保留 6 个手工测试模块和 1 个 pytest 测试模块。先逐个执行以下 7 个单项模块，确认每个模块 stdout 均包含 `[TEST-START] <模块名>` 和 `[TEST-END] <模块名>: PASSED`，且退出码为 0：

```bash
python -m tests.test_mysql_service
python -m tests.test_sql_validator
python -m tests.test_retrieval
python -m tests.test_llm
python -m tests.test_text2sql_agent
python -m tests.test_sql_repair_agent
python -m tests.test_pipeline
```

七项均通过后，再单独执行批量入口：

```bash
python -m tests.run_all_tests
```

批量入口必须基于 `config.paths.PROJECT_ROOT` 设置子进程工作目录；6 个手工测试模块使用 `python -m tests.<模块名>` 启动并检查 stdout 开始/成功结束标记与退出码；`test_pipeline.py` 使用 `python -m pytest tests/test_pipeline.py` 启动，根据 pytest 退出码判定。

对于不在该 7 项列表中的手工脚本，应单独运行。例如：

```bash
python -m tests.test_graph_runner
python -m tests.test_repair_disabled
python -m tests.test_repair_limit
python -m tests.test_repair_scenario
```

以下两个文件同时包含 pytest 用例和手工 `__main__` 入口；如果需要执行其手工入口，应单独运行模块命令：

```bash
python -m tests.test_langgraph
python -m tests.test_sql_repair_workflow
```

`tests/test_langgraph.py` 的 `__main__` 当前通过 `pytest.main()` 执行本文件；`tests/test_sql_repair_workflow.py` 的 `__main__` 当前自行遍历测试函数并汇总失败。两种入口的执行方式不同，应分别检查其退出码和实际日志。

`tests/test_graph_runner_execute.py` 会连接真实数据库并执行 SQL，必须先确认使用的是测试数据库及合适的数据库账号，再单独运行：

```bash
python -m tests.test_graph_runner_execute
```

`apps/service/test_langgraph.py` 是位于 `apps.service` 包内的独立测试脚本，可在确认其外部依赖已配置后运行：

```bash
python -m apps.service.test_langgraph
```

`tests/verify_api.py` 是独立的手工 API 验证脚本，文件名不属于 pytest 默认发现规则，应通过以下命令运行其 `main()`：

```bash
python -m tests.verify_api
```

### 6.5 原有功能回归测试

pytest 测试函数与手工运行脚本应分别执行。对同时具有 pytest 函数和 `__main__` 入口的文件，应明确本次要验证哪一种入口；pytest 不会自动调用模块的 `main()`。此外，凡是 pytest 可收集的 `test_` 函数，失败必须通过断言、异常或 `pytest.skip()` 表达，不能依赖返回 `False`。

先运行不需要通过手工 `main()` 才能执行的 pytest 用例：

```bash
python -m pytest \
  tests/test_result_normalization.py \
  tests/test_chart.py \
  tests/test_api_repair_response.py \
  tests/test_echarts.py \
  tests/test_result_analysis_agent.py \
  tests/test_langgraph.py \
  tests/test_sql_repair_workflow.py \
  -v
```

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest \
>   tests/test_result_normalization.py \
>   tests/test_chart.py \
>   tests/test_api_repair_response.py \
>   tests/test_echarts.py \
>   tests/test_result_analysis_agent.py \
>   tests/test_langgraph.py \
>   tests/test_sql_repair_workflow.py \
>   -v
=============================== test session starts ========================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 34 items

tests/test_result_normalization.py::test_normalize_value_common_types PASSED     [  2%]
tests/test_result_normalization.py::test_normalize_nested_values_and_json_serialization PASSED    [  5%]
tests/test_result_normalization.py::test_normalize_result_node PASSED     [  8%]
tests/test_result_normalization.py::test_normalize_empty_result PASSED     [ 11%]
tests/test_result_normalization.py::test_normalize_failed_execution PASSED   [ 14%]
tests/test_chart.py::test_recommend_valid_json PASSED    [ 17%]
tests/test_chart.py::test_reject_invalid_column PASSED      [ 20%]
tests/test_chart.py::test_quick_fallback PASSED     [ 23%]
tests/test_chart.py::test_build_bar_data PASSED    [ 26%]
tests/test_chart.py::test_invalid_numbers_fallback_table PASSED    [ 29%]
tests/test_chart.py::test_pie_negative_fallback_table PASSED     [ 32%]
tests/test_chart.py::test_pie_duplicate_categories_are_aggregated PASSED    [ 35%]
tests/test_chart.py::test_invalid_rows_are_counted PASSED   [ 38%]
tests/test_chart.py::test_pie_negative_values_are_checked_before_aggregation PASSED    [ 41%]
tests/test_chart.py::test_pie_aggregate_overflow_fallback_table PASSED    [ 44%]
tests/test_chart.py::test_pie_all_zero_values_fallback_table PASSED     [ 47%]
tests/test_chart.py::test_max_preview_rows_controls_prompt_sample PASSED   [ 50%]
tests/test_api_repair_response.py::test_api_repair_success PASSED    [ 52%]
tests/test_api_repair_response.py::test_api_without_repair PASSED    [ 55%]
tests/test_api_repair_response.py::test_api_repair_failed PASSED     [ 58%]
tests/test_api_repair_response.py::test_api_multiple_repairs_success PASSED      [ 61%]
tests/test_echarts.py::test_chart_routes_and_static_resources PASSED     [ 64%]
tests/test_result_analysis_agent.py::test_result_analysis_agent PASSED     [ 67%]
tests/test_result_analysis_agent.py::test_result_analysis_input_row_limit PASSED    [ 70%]
tests/test_result_analysis_agent.py::test_result_analysis_rejects_oversized_column_metadata PASSED     [ 73%]
tests/test_result_analysis_agent.py::test_result_analysis_value_truncation_is_marked PASSED     [ 76%]
tests/test_result_analysis_agent.py::test_result_analysis_rejects_invalid_limits PASSED     [ 79%]
tests/test_langgraph.py::test_langgraph PASSED           [ 82%]
tests/test_sql_repair_workflow.py::test_repair_success PASSED      [ 85%]
tests/test_sql_repair_workflow.py::test_repair_empty_sql PASSED       [ 88%]
tests/test_sql_repair_workflow.py::test_repair_syntax_error PASSED     [ 91%]
tests/test_sql_repair_workflow.py::test_repair_multiple_attempts PASSED   [ 94%]
tests/test_sql_repair_workflow.py::test_max_repair_attempts PASSED     [ 97%]
tests/test_sql_repair_workflow.py::test_repair_disabled PASSED      [100%]

====================== 34 passed, 4 warnings in 40.51s ================
```

如需单独验证 `apps/service/test_langgraph.py`，由于该文件在 5.3.16 中已改为断言式，缺少 API Key 时将以 `AssertionError` 失败；如需在无 API Key 环境下运行，可在该文件中补充 `pytest.skip()` 或 `pytest.importorskip`,再显式执行：

```bash
python -m pytest apps/service/test_langgraph.py -v
```

注意：`tests/test_langgraph.py` 及部分集成测试可能需要 `DEEPSEEK_API_KEY`、本地模型、向量索引或数据库。是否跳过以及是否通过，以测试代码和实际执行结果为准。

上面的回归命令不包含 `test_mysql_service.py`、`test_retrieval.py`、`test_llm.py`、`test_pipeline.py`、`test_sql_validator.py`、`test_text2sql_agent.py` 和 `test_sql_repair_agent.py`。这些文件虽然也包含 pytest 可收集的测试函数，但 `run_all_tests.py` 通过模块 `__main__` 入口执行的是手工测试流程；手工入口中的异常转换和退出码不能替代 pytest 对测试函数断言的验证。如需验证这些函数在 pytest 收集模式下的失败行为，应在依赖和外部服务准备好后单独执行：

```bash
python -m pytest \
  tests/test_mysql_service.py \
  tests/test_retrieval.py \
  tests/test_llm.py \
  tests/test_pipeline.py \
  tests/test_sql_validator.py \
  tests/test_text2sql_agent.py \
  tests/test_sql_repair_agent.py \
  -v
```

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest \
>   tests/test_mysql_service.py \
>   tests/test_retrieval.py \
>   tests/test_llm.py \
>   tests/test_pipeline.py \
>   tests/test_sql_validator.py \
>   tests/test_text2sql_agent.py \
>   tests/test_sql_repair_agent.py \
>   -v
====================== test session starts =======================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 41 items

tests/test_mysql_service.py::test_mysql_connection PASSED    [  2%]
tests/test_retrieval.py::test_retrieval PASSED    [  4%]
tests/test_llm.py::test_llm PASSED     [  7%]
tests/test_pipeline.py::test_pipeline_parameter_passing PASSED       [  9%]
tests/test_pipeline.py::test_pipeline_default_parameters PASSED  [ 12%]
tests/test_pipeline.py::test_pipeline_top_k_zero_is_preserved PASSED   [ 14%]
tests/test_pipeline.py::test_pipeline_auto_repair_override PASSED   [ 17%]
tests/test_pipeline.py::test_pipeline_db_config_fallback PASSED    [ 19%]
tests/test_pipeline.py::test_pipeline_workflow_invocation PASSED       [ 21%]
tests/test_pipeline.py::test_pipeline_success_state[True-False-True-None-True-passed] PASSED   [ 24%]
tests/test_pipeline.py::test_pipeline_success_state[True-False-False-None-False-failed] PASSED     [ 26%]
tests/test_pipeline.py::test_pipeline_success_state[True-True-True-execution2-True-passed] PASSED     [ 29%]
tests/test_pipeline.py::test_pipeline_success_state[True-True-True-execution3-False-passed] PASSED  [ 31%]
tests/test_pipeline.py::test_pipeline_success_state[False-False-False-None-True-skipped] PASSED   [ 34%]
tests/test_pipeline.py::test_pipeline_success_state[False-False-False-None-False-skipped] PASSED    [ 36%]
tests/test_pipeline.py::test_pipeline_result_structure PASSED       [ 39%]
tests/test_pipeline.py::test_pipeline_not_run_status_becomes_skipped PASSED   [ 41%]
tests/test_pipeline.py::test_pipeline_execute_requires_validation PASSED     [ 43%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[0] PASSED    [ 46%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[-1] PASSED    [ 48%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[1001] PASSED   [ 51%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[1.5] PASSED   [ 53%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[100] PASSED    [ 56%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[None] PASSED   [ 58%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[True] PASSED     [ 60%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[False] PASSED    [ 63%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[0] PASSED [ 65%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[1] PASSED     [ 68%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[true] PASSED   [ 70%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[None] PASSED [ 73%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[analysis_enabled4] PASSED  [ 75%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[0] PASSED    [ 78%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[1] PASSED  [ 80%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[true] PASSED   [ 82%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[None] PASSED      [ 85%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[chart_enabled4] PASSED   [ 87%]
tests/test_sql_validator.py::test_sqlglot_parse PASSED  [ 90%]
tests/test_sql_validator.py::test_extract_sql PASSED   [ 92%]
tests/test_sql_validator.py::test_full_validation PASSED   [ 95%]
tests/test_text2sql_agent.py::test_agent PASSED    [ 97%]
tests/test_sql_repair_agent.py::test_repair PASSED   [100%]

====================== 41 passed, 4 warnings in 22.32s ================
```



该命令与 `python -m tests.run_all_tests` 是两种不同验证：前者由 pytest 调用可收集测试函数；后者启动七个模块并执行其手工入口。两者都需要分别记录，不能以其中一种结果代替另一种。

项目中还有一些以 `test_` 命名、但没有 pytest 测试函数的手工脚本，例如 `tests/test_graph_runner.py` 和 `tests/test_graph_runner_execute.py`。它们不会因为执行 `pytest tests/` 就自动运行其 `main()`，必须按 6.4 节的方式单独执行。

如果希望执行完整 pytest 收集范围，可运行：

```bash
python -m pytest tests/ -v
```

预期结果示例：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python -m pytest tests/ -v
========================= test session starts =====================
platform linux -- Python 3.10.13, pytest-9.2.0, pluggy-1.7.0 -- /data/chatbi/venv/bin/python
cachedir: .pytest_cache
rootdir: /data/chatbi
plugins: anyio-4.14.2, langsmith-0.10.12
collected 75 items

tests/test_api_repair_response.py::test_api_repair_success PASSED      [  1%]
tests/test_api_repair_response.py::test_api_without_repair PASSED    [  2%]
tests/test_api_repair_response.py::test_api_repair_failed PASSED       [  4%]
tests/test_api_repair_response.py::test_api_multiple_repairs_success PASSED       [  5%]
tests/test_chart.py::test_recommend_valid_json PASSED    [  6%]
tests/test_chart.py::test_reject_invalid_column PASSED   [  8%]
tests/test_chart.py::test_quick_fallback PASSED    [  9%]
tests/test_chart.py::test_build_bar_data PASSED     [ 10%]
tests/test_chart.py::test_invalid_numbers_fallback_table PASSED     [ 12%]
tests/test_chart.py::test_pie_negative_fallback_table PASSED    [ 13%]
tests/test_chart.py::test_pie_duplicate_categories_are_aggregated PASSED    [ 14%]
tests/test_chart.py::test_invalid_rows_are_counted PASSED     [ 16%]
tests/test_chart.py::test_pie_negative_values_are_checked_before_aggregation PASSED    [ 17%]
tests/test_chart.py::test_pie_aggregate_overflow_fallback_table PASSED     [ 18%]
tests/test_chart.py::test_pie_all_zero_values_fallback_table PASSED      [ 20%]
tests/test_chart.py::test_max_preview_rows_controls_prompt_sample PASSED     [ 21%]
tests/test_echarts.py::test_chart_routes_and_static_resources PASSED     [ 22%]
tests/test_langgraph.py::test_langgraph PASSED   [ 24%]
tests/test_llm.py::test_llm PASSED   [ 25%]
tests/test_mysql_service.py::test_mysql_connection PASSED     [ 26%]
tests/test_pipeline.py::test_pipeline_parameter_passing PASSED    [ 28%]
tests/test_pipeline.py::test_pipeline_default_parameters PASSED     [ 29%]
tests/test_pipeline.py::test_pipeline_top_k_zero_is_preserved PASSED    [ 30%]
tests/test_pipeline.py::test_pipeline_auto_repair_override PASSED   [ 32%]
tests/test_pipeline.py::test_pipeline_db_config_fallback PASSED  [ 33%]
tests/test_pipeline.py::test_pipeline_workflow_invocation PASSED      [ 34%]
tests/test_pipeline.py::test_pipeline_success_state[True-False-True-None-True-passed] PASSED     [ 36%]
tests/test_pipeline.py::test_pipeline_success_state[True-False-False-None-False-failed] PASSED    [ 37%]
tests/test_pipeline.py::test_pipeline_success_state[True-True-True-execution2-True-passed] PASSED     [ 38%]
tests/test_pipeline.py::test_pipeline_success_state[True-True-True-execution3-False-passed] PASSED   [ 40%]
tests/test_pipeline.py::test_pipeline_success_state[False-False-False-None-True-skipped] PASSED     [ 41%]
tests/test_pipeline.py::test_pipeline_success_state[False-False-False-None-False-skipped] PASSED   [ 42%]
tests/test_pipeline.py::test_pipeline_result_structure PASSED    [ 44%]
tests/test_pipeline.py::test_pipeline_not_run_status_becomes_skipped PASSED    [ 45%]
tests/test_pipeline.py::test_pipeline_execute_requires_validation PASSED    [ 46%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[0] PASSED     [ 48%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[-1] PASSED  [ 49%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[1001] PASSED  [ 50%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[1.5] PASSED    [ 52%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[100] PASSED     [ 53%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[None] PASSED   [ 54%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[True] PASSED   [ 56%]
tests/test_pipeline.py::test_pipeline_invalid_result_limit[False] PASSED   [ 57%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[0] PASSED   [ 58%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[1] PASSED    [ 60%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[true] PASSED   [ 61%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[None] PASSED    [ 62%]
tests/test_pipeline.py::test_pipeline_invalid_analysis_enabled[analysis_enabled4] PASSED       [ 64%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[0] PASSED     [ 65%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[1] PASSED  [ 66%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[true] PASSED  [ 68%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[None] PASSED     [ 69%]
tests/test_pipeline.py::test_pipeline_invalid_chart_enabled[chart_enabled4] PASSED    [ 70%]
tests/test_result_analysis_agent.py::test_result_analysis_agent PASSED     [ 72%]
tests/test_result_analysis_agent.py::test_result_analysis_input_row_limit PASSED   [ 73%]
tests/test_result_analysis_agent.py::test_result_analysis_rejects_oversized_column_metadata PASSED  [ 74%]
tests/test_result_analysis_agent.py::test_result_analysis_value_truncation_is_marked PASSED      [ 76%]
tests/test_result_analysis_agent.py::test_result_analysis_rejects_invalid_limits PASSED     [ 77%]
tests/test_result_normalization.py::test_normalize_value_common_types PASSED   [ 78%]
tests/test_result_normalization.py::test_normalize_nested_values_and_json_serialization PASSED    [ 80%]
tests/test_result_normalization.py::test_normalize_result_node PASSED      [ 81%]
tests/test_result_normalization.py::test_normalize_empty_result PASSED   [ 82%]
tests/test_result_normalization.py::test_normalize_failed_execution PASSED    [ 84%]
tests/test_retrieval.py::test_retrieval PASSED   [ 85%]
tests/test_sql_repair_agent.py::test_repair PASSED   [ 86%]
tests/test_sql_repair_workflow.py::test_repair_success PASSED   [ 88%]
tests/test_sql_repair_workflow.py::test_repair_empty_sql PASSED   [ 89%]
tests/test_sql_repair_workflow.py::test_repair_syntax_error PASSED   [ 90%]
tests/test_sql_repair_workflow.py::test_repair_multiple_attempts PASSED   [ 92%]
tests/test_sql_repair_workflow.py::test_max_repair_attempts PASSED   [ 93%]
tests/test_sql_repair_workflow.py::test_repair_disabled PASSED   [ 94%]
tests/test_sql_validator.py::test_sqlglot_parse PASSED  [ 96%]
tests/test_sql_validator.py::test_extract_sql PASSED    [ 97%]
tests/test_sql_validator.py::test_full_validation PASSED[ 98%]
tests/test_text2sql_agent.py::test_agent PASSED   [100%]

================= 75 passed, 5 warnings in 50.30s ===============
```

但该命令只执行 pytest 收集到的测试函数/测试类，不等价于原 `run_all_tests.py` 的 7 个手工测试，也不等价于所有手工集成脚本。数据库、LLM、RAG 相关测试的外部依赖应在执行前确认。

### 6.6 API 启动验证

从项目根目录执行：

```bash
python -m uvicorn apps.api.main:app --host 0.0.0.0 --port 8000
```

该启动方式以 `apps.api.main` 为模块入口，要求当前工作目录为项目根目录，且依赖已安装在当前 Python 环境中。

启动后另开终端检查：

```bash
curl -i http://127.0.0.1:8000/health
curl -i http://127.0.0.1:8000/ready
```

`/health` 用于检查进程是否能够响应；`/ready` 会获取 GraphRunner，可能触发 Pipeline、模型或其他业务组件初始化。两者检查范围不同。

静态资源检查：

```bash
curl -I http://127.0.0.1:8000/static/chart.html
curl -I http://127.0.0.1:8000/static/js/chart-common.js
```

图表模板目录检查：

```bash
test -f apps/templates/chart_template.html \
  && echo "当前图表路由使用的模板文件存在" \
  || echo "当前图表路由使用的模板文件不存在"
```

以上命令用于验证路径及服务响应。`/chart/render`、`/chart/data` 和 `/chart/stream` 是否能完成实际查询，还取决于模型、索引、数据库和 LLM 等依赖，不能仅凭 API 启动成功作出判断。

图表验证：

浏览器中输入：http://192.168.1.1:8000/static/chart.html

输入提问：统计每个部门不同角色人员数量，使用smp数据库，显示前10行，按照人员数量倒序，使用柱状图

点击生成图表，如下图：

![image-20261209090203226](D:\chatBI\chatbi搭建过程文档\实现过程文档\稿件\image-20261209090203226.png)

### 6.7 核心调用链集成验证

路径和模块导入重构的最终目标，是让现有业务模块在统一包结构下仍能按原有职责协作。本节只验证真实调用关系，不改变工作流节点、状态字段、组件职责或执行顺序。

当前架构中需要重点核对的模块依赖关系如下。

其中，`Text2SQLPipeline` 与 `ResultAnalysisAgent`、`ChartRecommendationAgent` 之间的依赖关系，需要结合 4.2.1 节中的 `apps/workflow/pipeline.py` 进行理解。这两个 Agent 原本就在 `pipeline.py` 中导入，本次路径重构保留其原有的 `apps.agent.*` 包导入方式，不改变这两个模块的既有导入关系。

因此，依赖图中保留 `Text2SQLPipeline` 指向 `ResultAnalysisAgent` 和 `ChartRecommendationAgent` 的两条依赖连线，用于表示当前架构中 Pipeline 与这两个 Agent 的模块依赖关系。

需要注意，模块导入关系与运行时执行情况并不相同。依赖图表示主要模块依赖，不表示每次请求都会无条件执行所有模块；具体节点是否执行、何时执行以及执行顺序，仍由现有工作流和状态路由决定，不能仅凭导入语句判断某个 Agent 已经在实际请求中执行。

```mermaid
flowchart TD
    A[FastAPI 应用] --> B[GraphRunner]
    B --> C[Text2SQLPipeline]
    C --> D[Text2SQLAgent]
    C --> E[SQLRepairAgent]
    C --> F[SQLValidator]
    C --> G[MySQLService]
    D --> H[RAG RetrievalService]
    C --> I[ResultAnalysisAgent]
    C --> J[ChartRecommendationAgent]
    F --> G
```

建议按以下顺序验证：

1. **验证 API 应用导入。** 从项目根目录导入 `apps.api.main:app`，确认 API 路由注册正常。
2. **验证 GraphRunner 与 Pipeline 的关系。** 在测试配置和依赖可用的前提下，初始化 `ChatBIGraphRunner`，确认它仍复用 `Text2SQLPipeline`，没有另行创建或编译第二套 Graph。
3. **验证 Pipeline 初始化。** 初始化 `Text2SQLPipeline`，确认 `create_workflow()` 和 `compile()` 的职责仍在原有位置，路径重构没有改变工作流构建方式。同时检查 Pipeline 所依赖的 Agent、Validator 和 Service 是否能够通过统一包路径正常导入。
4. **验证外部依赖加载。** 分别验证 RAG 模型、索引和元数据加载；验证数据库连接；验证 Agent 所需 LLM 配置。每项单独记录，避免把外部服务故障误判为导入故障。
5. **验证完整查询链路。** 在隔离的测试数据库和测试索引上执行一条完整查询链路，检查 SQL 生成、校验/修复、执行、结果分析和图表推荐中实际被触发的节点。没有被该测试触发的节点不能据此标记为已验证。

本节验证的是集成行为。不得为了让测试通过而改变第五章既有 `/api/v1/chat/stream` 的职责、第七章 LangGraph 工作流流式接口的职责、第九篇 `result_dataset` 数据契约或 Pipeline/GraphRunner 的职责边界。

## 7. 本篇总结与验收标准

### 7.1 本篇改造总结

本篇针对 ChatBI 项目中路径定位和模块导入方式不统一的问题，建立统一路径配置模块，并明确项目包导入规则。

改造后的路径管理职责如下：

- `config/paths.py`：负责项目根目录、代码目录、静态资源、模板、测试和默认数据文件路径的定义。
- API、Workflow、RAG、Service、Agent、Validator：通过统一路径常量获取文件位置，通过规范包导入引用其他模块。
- 环境变量和部署配置：负责提供模型目录、API Key、数据库连接等随环境变化的参数。
- 测试入口：从项目根目录运行，使用 `apps.*` 包导入，不再依赖每个测试文件注入不同子目录。
- 运行数据目录：仅在实际需要创建时显式创建，不在导入路径模块时产生文件系统副作用；索引和元数据允许调用方通过现有构造参数覆盖默认路径。
- 模型部署配置：本次仅移除 `retrieval_service_2.py` 的服务器专属缓存路径，不把三个 RAG 实现描述为已经统一离线加载。
- 配置文件安全：实际 `.env` 由部署环境提供，源码发布包使用不含真实凭据的 `.env.example`。

### 7.2 最终验收标准

完成本篇后，应满足以下条件：

1. 项目根目录只由 `config/paths.py` 统一定位。
2. 当前源码中真实存在的项目目录均有明确的路径定义；不存在的目录不提前伪造。
3. `apps/workflow/pipeline.py` 不再通过注入 `agent`、`service`、`validator` 子目录完成导入。
4. `apps/validator/sql_validator.py` 不再通过注入 `apps/service` 完成导入。
5. Service、RAG 和 `scripts/` 下的脚本均不再依赖 `/data/chatbi` 等固定部署路径定位文件。
6. `retrieval_service_2.py` 不再依赖特定服务器的缓存绝对路径，其本地模型目录由构造参数或 `EMBEDDING_MODEL_PATH` 提供；另外两个 RAG 实现保留原有模型加载方式。
7. API、Workflow、Agent、Validator、Service、RAG 之间的跨模块引用采用 `apps.*` 包导入；`scripts/` 中的脚本引用 `config.paths` 和 `apps.*` 时，也遵循项目根目录启动及包导入规则，不通过临时 `sys.path` 注入掩盖路径问题。
8. 测试文件不再依赖固定项目路径或裸模块导入。
9. API 模板、静态资源路径与实际目录结构一致。
10. `.env` 路径统一，`db_config.py` 的 `override=True` 和三个早期 Service 的默认覆盖行为均保持不变。
11. 所有 pytest 可收集的测试函数失败时均通过断言、异常或明确的 `pytest.skip()` 显式报告；不以返回 `False` 作为 pytest 失败机制，修正范围包括 5.3 节列出的 `tests/test_mysql_service.py`、`tests/test_retrieval.py`、`tests/test_llm.py`、`tests/test_pipeline.py`、`tests/test_sql_validator.py`、`tests/test_text2sql_agent.py`、`tests/test_sql_repair_agent.py`，以及 `apps/service/test_langgraph.py` 中 pytest 可收集的测试函数。
12. 路径检查、模块导入检查、组件初始化和业务集成测试分别记录实际结果，不混淆其证明范围。
14. `metadata.pkl` 只从可信构建流程加载；不能把路径存在性检查当作 pickle 文件可信性验证。
16. 路径检查、模块导入检查和原有功能回归测试均有实际执行记录。

## 8. 与下一篇的衔接

本篇完成后，ChatBI 项目的工程路径和 Python 模块引用方式已经形成统一规范。项目通过统一路径配置管理项目根目录、应用目录、静态资源、模板、向量索引和配置文件路径，并逐步将跨模块引用统一为规范的 `apps.*` 包导入。

同时，本篇对现有 FastAPI 应用入口、图表路由、依赖模块和静态资源路径进行了路径层面的整理，并对应用启动、健康检查、就绪检查和已有图表接口进行了验证。

需要明确的是，本篇虽然涉及 FastAPI 应用入口和现有路由，但其核心目标仍然是路径配置与模块引用重构，并未对整个 API 服务进行完整的分层设计，也没有将所有业务接口统一拆分到独立的版本化路由模块中。

### 8.1 当前 FastAPI 服务的已有基础

经过前面各篇建设以及本篇整理，当前 ChatBI 已经具备以下服务能力：

1. **Chat API：** 第五篇已经实现基础聊天接口，第七篇进一步将 LangGraph 工作流接入 FastAPI，并支持流式响应。
2. **查询结果处理：** 第八篇在原有查询流程基础上增加查询结果获取、标准化数据集和自然语言分析能力。
3. **图表 API：** 第九篇实现图表推荐、图表数据转换和图表展示，第十篇继续整理图表路由及静态资源路径。
4. **服务运行入口：** 当前通过 `apps/api/main.py` 创建 FastAPI 应用，负责应用初始化、路由注册和静态资源挂载。
5. **依赖与业务组件：** 当前已经存在 `apps/api/dependencies.py`，并通过 GraphRunner 复用现有 Pipeline 和 LangGraph 工作流。
6. **基础状态检查：** 当前已经提供 `/health` 和 `/ready` 接口，用于检查服务响应和业务组件初始化状态。

因此，下一篇不需要重新实现 Chat、LangGraph、查询结果分析和图表业务，而应在这些已有能力上进一步整理 API 服务层。

### 8.2 当前服务架构仍需完善的方面

随着 Chat、SQL 处理和图表能力逐步增加，API 接口也需要从单一应用入口逐步发展为职责清晰的多路由结构。

当前需要进一步完善的主要方面包括：

1. **路由职责集中：** 将 Chat、SQL 等标准业务接口统一组织到版本化 API 路由模块中，避免应用入口持续承担具体业务接口实现。
2. **图表路由独立：** 将图表页面、图表数据和图表流式接口继续保留在独立的 Chart 路由模块中，避免与标准业务 API 混合。
3. **依赖注入统一：** 通过统一的 `dependencies.py` 获取 GraphRunner、Pipeline、SQLValidator 和数据库服务等组件，避免不同路由重复创建业务实例。
4. **业务能力复用：** 不同 API 路由应调用已有 Agent、Validator、Service 和 GraphRunner，不重复实现 SQL 生成、校验、执行、结果分析和图表推荐逻辑。
5. **接口契约统一：** 对请求参数、响应模型、异常处理和 SSE 事件协议进行统一管理，保证已有接口的兼容性。
6. **接口扩展与测试：** 为不同业务接口提供独立的测试，验证路由注册、依赖注入、请求响应和原有接口回归情况。

若某个专题内容较长，可以拆分为多篇分别介绍，避免将路径管理、运行配置和生产部署等不同职责混在同一篇中。
