# 第6篇：**基于 LangGraph 的 Text2SQL 工作流构建与验证**

**本章目标**：将现有传统 Pipeline 升级为 LangGraph 工作流，把 SQL 生成、验证、修复、执行编排为节点和条件边，并通过 Graph Runner 对 FastAPI 暴露统一调用入口。

**适用范围**：已完成第五章 API 化的环境；Pipeline 可运行；需要将顺序流程升级为可编排工作流的多机环境。

**前置条件**：已完成第五章；`langgraph` 已安装或具备安装条件；Pipeline、Validator、Repair Agent、MySQL Service 可用；API Key 通过环境变量配置。

**本章产出**：`state.py`、`graph.py`、`graph_runner.py`、重构后的 Pipeline 与 API 依赖注入、LangGraph 测试与修复场景验证。`nodes/` 为后续节点拆分预留目录，本章教学版本不拆分。

**说明**：

本章教学版本将工作流落地为“生成 SQL → 验证 → 通过则执行，失败则修复后回到验证”的循环；企业级可继续扩展查询分析、结果分析、权限过滤和人工确认节点。

本章先给出版本一工作流，暴露已知问题，然后给出修复链路最终版本，版本一仅用于理解演进过程。

## 1. 当前版本与升级目标

当前 V1 为传统 Pipeline 版，FastAPI 调用 `Text2SQLPipeline`，Pipeline 内部顺序调用 Text2SQLAgent、SQLValidator、SQLRepairAgent 和 MySQLService。该版本已具备 Text2SQL MVP 能力，但流程控制分散在代码中，修复循环和路由不直观。

### 1.1 当前 V1 结构

进行到本章前，系统已完成如下链路：

```text
自然语言
   ↓
FastAPI
   ↓
Text2SQLPipeline
   ↓
Retrieval
   ↓
DeepSeek
   ↓
SQL Validator
   ↓
SQL Repair
   ↓
MySQL
   ↓
API JSON
```

结构如下：

```text
FastAPI
   │
   ▼
Text2SQLPipeline
   │
   ├── Text2SQLAgent
   │
   ├── SQLValidator
   │
   ├── SQLRepairAgent
   │
   └── MySQLService
```

### 1.2 升级目标

升级目标是将 Pipeline LangGraph 化：**用状态对象描述全流程数据，用节点封装生成、验证、修复、执行，用条件边实现“验证通过执行、失败修复再验证”的路由**。升级后 FastAPI 不直接操作节点和状态图，而是通过 Graph Runner 调用编译后的工作流。

```text
V1 Pipeline 
    ↓
LangGraph 化
    ↓
ChatBI V2
```



## 2. LangGraph 工作流设计

### 2.1 工作流节点与路由

教学版本核心节点为：

- `generate_sql` 生成 SQL；
- `validate` 验证 SQL；
- `repair` 修复 SQL；
- `execute` 执行 SQL。

入口为 `generate_sql`，之后进入 `validate`。

- 验证通过路由到 `execute`；

- 验证失败且允许修复且未超过最大次数时路由到 `repair`；

- 修复后回到 `validate`；

- 达到最大次数或禁用修复时结束。

执行完成后结束。

完整流程图如下：

```text
┌──────────────┐
│ User Question│
└──────┬───────┘
       ↓
┌──────────────────┐
│ 1. Query Analyze │
└────────┬─────────┘
         ↓
┌──────────────────┐
│ 2. Schema Search │
└────────┬─────────┘
         ↓
┌──────────────────┐
│ 3. Generate SQL  │
└────────┬─────────┘
         ↓
┌──────────────────┐
│ 4. Validate SQL  │
└────────┬─────────┘
         ↓
    是否通过？
   /          \
 YES           NO
  │             │
  │             ↓
  │      ┌───────────────┐
  │      │ 5. Repair SQL │
  │      └───────┬───────┘
  │              │
  │              ↓
  │       Validate Again
  │              │
  │              └───┐
  ↓                  │
┌─────────────┐      │
│6. Execute SQL│◄────┘
└──────┬──────┘
       ↓
┌──────────────┐
│7. Analyze    │
│   Result     │
└──────┬───────┘
       ↓
      END
```

本章先实现最小闭环：生成、验证、修复、执行；查询分析和结果分析可在企业级扩展。图中 `1. Query Analyze` 和 `7. Analyze Result` 为企业级扩展节点，本章不实现，在后续的章节实现；本章流程图实际从 `3. Generate SQL` 开始，到 `6. Execute SQL` 结束。

### 2.2 状态数据契约

状态对象应包含：

- 用户请求（question、top_k）；
- 数据库配置（db_config_name、db_name）；
- 检索结果（schema_context、tables、databases、primary_database）；
- SQL 生成结果（sql、sql_raw）；
- 验证结果（validation、is_valid）；
- 修复控制（repair_enabled、max_repair_attempts、repair_attempts、repair_history）；
- 执行控制（execute、execution）；
- LLM 信息（model、usage）；
- 工作流信息（current_step、error、pipeline 引用）。

状态是节点之间的数据契约，节点只读取所需字段并返回增量更新。

数据流向图：

```text
┌─────────────────────────────────────────────────────────────────┐
│                         ChatBIState                             │
├─────────────────────────────────────────────────────────────────┤
│  INPUT:    question, top_k                                      │
│           ↓                                                     │
│  NODE 1:   generate_sql → sql, sql_raw, tables                  │
│           ↓                                                     │
│  NODE 2:   validate → validation, is_valid                      │
│           ↓                                                     │
│  ROUTER:   根据 is_valid 决定走向                                │
│           ↓                                                     │
│  NODE 3: repair → sql（更新为修复后的 SQL）, repair_attempts      │
│           ↓                                                     │
│  NODE 4:   execute → execution                                  │
│           ↓                                                     │
│  OUTPUT:   sql, is_valid, execution, error                      │
└─────────────────────────────────────────────────────────────────┘
```



### 2.3 目录结构

`workflow/` 下包含 `pipeline.py`、`state.py`、`graph.py`、`graph_runner.py`，节点可放在 `nodes/` 目录中。`state.py` 定义状态，`graph.py` 定义节点、边和路由，`graph_runner.py` 封装初始化和执行，`pipeline.py` 保留业务对象并创建工作流。API 层只依赖 Graph Runner。

```bash
/data/chatbi/apps/workflow/
├── __init__.py
├── pipeline.py          # 业务对象 + 工作流编译
├── graph.py             # 节点、边、路由
├── state.py             # 状态定义
├── graph_runner.py      # 统一执行入口
└── nodes/               # 可选：节点拆分目录，为后续扩展预留，本章不拆分
    ├── __init__.py
    ├── retrieval_node.py
    ├── generation_node.py
    ├── validation_node.py
    ├── repair_node.py
    ├── execution_node.py
    └── analysis_node.py
```

`state.py`：定义工作流中所有节点的输入和输出数据结构，相当于整个工作流的"数据契约"。

`graph.py`：定义 LangGraph 工作流的节点、边和路由逻辑，编排整个 Text2SQL 流程。

`graph.py` 与 `state.py` 的关系如下：

```text
┌─────────────────────────────────────────────────────────────────┐
│                         graph.py                                │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │  workflow = StateGraph(ChatBIState)  ← 引用 state.py     │   │
│  │                                                          │   │
│  │  workflow.add_node("generate_sql", generate_sql_node)    │   │
│  │  workflow.add_node("validate", validate_sql_node)        │   │
│  │  workflow.add_node("repair", repair_sql_node)            │   │
│  │  workflow.add_node("execute", execute_sql_node)          │   │
│  │                                                          │   │
│  │  workflow.add_conditional_edges(...)                     │   │
│  └─────────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────┘
                              │
                              │ 使用
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│                         state.py                                │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │  class ChatBIState(TypedDict):                          │    │
│  │      question: str                                      │    │
│  │      sql: str                                           │    │
│  │      is_valid: bool                                     │    │
│  │      validation: Dict                                   │    │
│  │      ...                                                │    │
│  └─────────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────┘
```



## 3. LangGraph Workflow 实现（版本一）

### 3.1 状态文件`state.py`

状态文件定义 `ChatBIState`，采用 TypedDict 或等价结构，允许节点返回部分字段。状态中必须保留 Pipeline 引用，便于节点调用 Agent、Validator、Repair Agent 和 DB Manager。状态字段应覆盖生成、验证、修复、执行和错误信息，避免节点之间通过全局变量传递数据。

创建 `/data/chatbi/apps/workflow/state.py`：

```python
cat > /data/chatbi/apps/workflow/state.py << 'EOF'

"""
LangGraph Workflow 状态定义
"""

from typing import Any, Dict, List, Optional, TypedDict


class ChatBIState(TypedDict, total=False):
    """ChatBI 工作流状态"""

    # ========== 用户请求 ==========
    question: str
    top_k: int

    # ========== 数据库配置 ==========
    db_config_name: Optional[str]
    db_name: Optional[str]

    # ========== Retrieval ==========
    schema_context: str
    tables: List[Dict[str, Any]]
    databases: List[str]
    primary_database: Optional[str]

    # ========== SQL 生成 ==========
    sql: Optional[str]
    sql_raw: Optional[str]

    # ========== Validation ==========
    validation: Optional[Dict[str, Any]]
    is_valid: bool
    do_validate: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]
    repair_terminated: bool

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]
    temperature: float
    max_tokens: int

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]
    pipeline: Any  # Text2SQLPipeline 实例

EOF
```



### 3.2 工作流文件`graph.py`

工作流文件创建 `StateGraph`，注册 `generate_sql`、`validate`、`repair`、`execute` 节点，设置入口，添加普通边和条件边。条件路由根据 `is_valid`、`repair_attempts`、`max_repair_attempts`、`repair_enabled` 决定去执行、修复还是结束。修复节点执行后回到验证节点，形成有限次循环。工作流编译后可输出 Mermaid 图，用于确认代码逻辑与设计一致。

版本一存在验证与执行混用、执行节点调用方式不正确、修复节点未传 `schema_context` 等已知问题，4.2、4.5、4.7 会修正；读者可直接跳至 4.7 落地最终版本。

版本一的工作流文件如下：

```python
cat > /data/chatbi/apps/workflow/graph.py << 'EOF'

"""
LangGraph Workflow 定义

流程：
START -> generate_sql -> validate
                         |
              +----------+----------+
              |                     |
            通过                  未通过
              |                     |
           execute                repair
              |                     |
             END                 validate
                                    |
                              达到最大修复次数
                                    |
                                   END
"""

from typing import Any, Dict, Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState
from apps.validator.sql_validator import SQLValidator


def generate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 1: 生成 SQL
    """

    print("  [generate_sql] 生成 SQL...")

    pipeline = state["pipeline"]

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        temperature=state.get("temperature", 0.3),
        max_tokens=state.get("max_tokens", 2000)
    )

    databases = result.get("databases") or []

    # 显式指定数据库优先，否则复用 Pipeline 的数据库选择逻辑
    primary_database = pipeline._pick_primary_db(
        databases=databases,
        explicit_db=state.get("db_name")
    )

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": databases,
        "primary_database": primary_database,
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql",
        "error": None
    }


def validate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2: 验证 SQL

    只进行：
    1. sqlglot 语法解析
    2. 数据库 EXPLAIN 验证

    不在此节点真正执行 SQL。
    """

    print("  [validate] 验证 SQL...")

    pipeline = state["pipeline"]

    db_config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    db_name = (
        state.get("primary_database")
        or state.get("db_name")
    )

    validator = SQLValidator(db_config_name)

    validation = validator.validate(
        sql=state.get("sql") or "",
        db_name=db_name,
        db_config_name=db_config_name,
        execute=False
    )

    is_valid = bool(validation.get("valid", False))

    print(
        f"  [validate] valid={is_valid}, "
        f"level={validation.get('validation_level', 'N/A')}"
    )

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate",
        "error": (
            "; ".join(validation.get("errors", []))
            if not is_valid
            else None
        )
    }


def route_after_validation(
    state: ChatBIState
) -> Literal["execute", "repair", "__end__"]:
    """
    Router: 根据验证结果决定下一步
    """

    is_valid = state.get("is_valid", False)
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)
    repair_enabled = state.get("repair_enabled", True)

    print(
        f"  [route] is_valid={is_valid}, "
        f"repair_attempts={repair_attempts}/{max_repair_attempts}"
    )

    # 验证通过
    if is_valid:
        print("  [route] -> execute")
        return "execute"

    # 修复节点已经提前终止，例如 LLM 未返回 SQL
    if state.get("repair_terminated", False):
        print("  [route] -> END (修复提前终止)")
        return END

    # 修复已禁用
    if not repair_enabled:
        print("  [route] -> END (修复已禁用)")
        return END

    # 达到最大修复次数
    if repair_attempts >= max_repair_attempts:
        print("  [route] -> END (达到最大修复次数)")
        return END

    print(
        f"  [route] -> repair "
        f"(attempt {repair_attempts + 1})"
    )

    return "repair"


def repair_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3: 修复 SQL

    每次只进行一次修复。
    多次修复由 LangGraph 的 repair -> validate 循环控制。
    """

    attempt = state.get("repair_attempts", 0) + 1

    print(f"  [repair] 修复 SQL (尝试 {attempt})...")

    pipeline = state["pipeline"]

    validation = state.get("validation") or {}
    errors = validation.get("errors") or []

    error = errors[0] if errors else "SQL 验证失败"

    repair_result = pipeline.repair_agent.repair_sql(
        sql=state.get("sql") or "",
        error=error,
        temperature=0.2
    )

    fixed_sql = repair_result.get("fixed_sql") or ""

    # repair_sql 的 is_valid 只代表语法验证通过，
    # 不能直接作为完整验证结果。
    repair_history = list(state.get("repair_history") or [])
    repair_history.append({
        "attempt": attempt,
        **repair_result
    })

    repair_terminated = not bool(fixed_sql)

    if repair_terminated:
        print("  [repair] LLM 未返回有效 SQL，停止修复")

    return {
        "sql": fixed_sql,
        "repair_attempts": attempt,
        "repair_history": repair_history,
        "repair_terminated": repair_terminated,
        "current_step": "repair"
    }


def execute_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4: 执行 SQL

    复用 Pipeline 的 _execute_with_limit()：
    - 外层强制 LIMIT
    - 统一管理数据库连接
    - 统一处理执行异常
    """

    if not state.get("execute", False):
        print("  [execute] 跳过执行 (execute=False)")

        return {
            "execution": {
                "skipped": True,
                "message": "执行已禁用"
            },
            "current_step": "execute_skipped"
        }

    print("  [execute] 执行 SQL...")

    pipeline = state["pipeline"]

    primary_db = (
        state.get("primary_database")
        or state.get("db_name")
    )

    if not primary_db:
        return {
            "execution": {
                "success": False,
                "error": "未能确定 SQL 执行所需的数据库"
            },
            "current_step": "execute_failed"
        }

    config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    # 复用 Pipeline 已有的安全执行入口
    exec_result = pipeline._execute_with_limit(
        sql=state.get("sql") or "",
        primary_db=primary_db,
        config_name=config_name,
        limit=100
    )

    success = bool(exec_result.get("success", False))

    execution = {
        "success": success,
        "row_count": exec_result.get("row_count", 0),
        "result": exec_result.get("result", []),
        "sql_used": exec_result.get("sql_used")
    }

    if not success:
        execution["error"] = exec_result.get("error")

    return {
        "execution": execution,
        "current_step": "execute" if success else "execute_failed",
        "error": exec_result.get("error") if not success else None
    }


def create_workflow():
    """
    创建并编译 LangGraph 工作流

    流程：
    START -> generate_sql -> validate
    validate:
        - 通过：execute -> END
        - 未通过：repair -> validate
        - 禁止修复或达到最大次数：END
    """

    workflow = StateGraph(ChatBIState)

    # 添加节点
    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("execute", execute_sql_node)

    # 设置入口
    workflow.set_entry_point("generate_sql")

    # 生成 SQL 后进入验证
    workflow.add_edge("generate_sql", "validate")

    # 根据验证结果路由
    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "execute": "execute",
            "repair": "repair",
            END: END
        }
    )

    # 修复后重新验证
    workflow.add_edge("repair", "validate")

    # 执行后结束
    workflow.add_edge("execute", END)

    # 返回可执行的编译后工作流
    return workflow.compile()
EOF
```

**4.2 会改为传入 `schema_context`，4.5 的 `repair_sql` 签名在 4.7.2 才补齐；按 3.2→4.2→4.5 顺序操作会在 4.2+4.5 组合时报 `TypeError`。**

### 3.3 模块初始化`__init__.py`

`workflow/__init__.py` 导出 `Text2SQLPipeline`、`ChatBIState`、`create_workflow`。模块导入不应立即编译或执行工作流，避免导入副作用。`ChatBIGraphRunner` 在 4.6 创建后再补充导出。

```python
cat > /data/chatbi/apps/workflow/__init__.py << 'EOF'
"""
Workflow 模块
"""

from .pipeline import Text2SQLPipeline
from .state import ChatBIState
from .graph import create_workflow

__all__ = [
    "Text2SQLPipeline",
    "ChatBIState",
    "create_workflow",
]
EOF
```

本节 `__init__.py` 需在 4.3.2 重构 `pipeline.py` 后生效；若先执行 3.3，请确认 `pipeline.py` 已包含 `create_workflow` 相关导入。

### 3.4 安装与验证

安装 LangGraph 后，通过测试脚本或命令行编译工作流，检查节点列表是否包含开始节点、生成、验证、修复、执行和结束节点。可视化验证应确认条件边从 validate 指向 execute、repair 和 END，repair 回到 validate，execute 指向 END。

安装 LangGraph：

```bash
cd /data/chatbi
source venv/bin/activate

pip install langgraph

# 查看是否安装命令
pip show langgraph
```

- 通过测试脚本验证工作流。

创建 `/data/chatbi/tests/test_langgraph.py`：

```bash
cat > /data/chatbi/tests/test_langgraph.py << 'EOF'

"""
测试 LangGraph Workflow
"""

import os
import sys

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..")
)

if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from apps.workflow.pipeline import Text2SQLPipeline
from apps.workflow.graph import create_workflow


def test_langgraph():
    print("=" * 70)
    print("测试: LangGraph Workflow")
    print("=" * 70)

    api_key = os.getenv("DEEPSEEK_API_KEY")

    if not api_key:
        print("未设置 DEEPSEEK_API_KEY")
        return False

    print("\n初始化 Pipeline...")

    pipeline = Text2SQLPipeline(
        llm_provider="deepseek",
        api_key=api_key,
        top_k=3,
        auto_repair=True,
        max_repair_attempts=3
    )

    print("Pipeline 初始化成功")

    print("\n创建 LangGraph 工作流...")

    app = create_workflow()

    print("LangGraph 工作流创建成功")

    question = "统计每人项目管理的个数"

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

    print(f"\n问题: {question}")
    print("\n" + "-" * 50)
    print("执行 LangGraph 工作流...")
    print("-" * 50)

    result = app.invoke(initial_state)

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

    return bool(result.get("is_valid", False))


if __name__ == "__main__":
    success = test_langgraph()
    sys.exit(0 if success else 1)

EOF
```

执行：

```bash
# 验证命令
cd /data/chatbi
source venv/bin/activate
export DEEPSEEK_API_KEY="xxx"

python /data/chatbi/tests/test_langgraph.py
```

正常输出应包含：Pipeline 初始化成功、检索表数量、生成 SQL、验证结果和当前步骤。此阶段若 `current_step` 为空或验证结果异常，属于预期，因为后续 4.2、4.3 会继续重构。

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_langgraph.py
======================================================================
测试: LangGraph Workflow
======================================================================

初始化 Pipeline...
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 7976.83it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
Pipeline 初始化成功

创建 LangGraph 工作流...
LangGraph 工作流创建成功

问题: 统计每人项目管理的个数

--------------------------------------------------
执行 LangGraph 工作流...
--------------------------------------------------
  [generate_sql] 生成 SQL...
检索到的数据库: ['smp']
  [validate] 验证 SQL...
  [validate] valid=True, level=explain_passed
  [route] is_valid=True, repair_attempts=0/3
  [route] -> execute
  [execute] 跳过执行 (execute=False)

======================================================================
执行结果
======================================================================
当前步骤: execute_skipped
SQL:
SELECT
  `pm_id` AS `user_id`,
  COUNT(*) AS `project_count`
FROM `smp`.`dms_hour_project_t`
WHERE `status` = 1
  AND `pm_id` IS NOT NULL
GROUP BY `pm_id`
ORDER BY `project_count` DESC;
是否有效: True
主数据库: smp
修复次数: 0
验证级别: explain_passed
验证结果: {'valid': True, 'errors': [], 'sql_parsed': 'SELECT `pm_id` AS `user_id`, COUNT(*) AS `project_count` FROM `smp`.`dms_hour_project_t` WHERE `status` = 1 AND NOT `pm_id` IS NULL GROUP BY `pm_id` ORDER BY `project_count` DESC', 'is_select': True, 'is_safe': True, 'executed': False, 'explain': {'valid': True, 'error': None, 'explain_result': ((1, 'SIMPLE', 'dms_hour_project_t', None, 'ALL', None, None, None, None, 107, 9.0, 'Using where; Using temporary; Using filesort'),)}, 'validation_level': 'explain_passed'}

执行结果:
  success: None
  skipped: True
  row_count: 0

======================================================================
LangGraph Workflow 测试完成
======================================================================
```

**当前 LangGraph 工作流测试成功，核心流程已经正常运行。**

从日志看，整个流程符合预期：

| 检查项          | 结果     | 说明                                     |
| --------------- | -------- | ---------------------------------------- |
| Pipeline 初始化 | 通过     | 检索服务、LLM、SQL 修复 Agent 初始化成功 |
| LangGraph 创建  | 通过     | 工作流成功编译                           |
| SQL 生成        | 通过     | 成功生成 SQL，识别主数据库 `smp`         |
| SQL 验证        | 通过     | `valid=True`                             |
| EXPLAIN 验证    | 通过     | `validation_level=explain_passed`        |
| 条件路由        | 通过     | 正确路由到 `execute`                     |
| 执行节点        | 符合预期 | `execute=False`，因此跳过实际查询        |
| 修复机制        | 符合预期 | SQL 有效，无需修复                       |

- 通过 API 测试

```bash
# 启动服务
cd /data/chatbi/apps
source venv/bin/activate
export DEEPSEEK_API_KEY="xxx"

python -m api.main &
```

执行

```bash
# 测试
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "validate": true,
    "auto_repair": true
  }'
```

示例输出（节选）

```text
# 运行结果
  [opsadm@bd-node-04 ~]$ curl -X POST http://localhost:8000/api/v1/chat \
>   -H "Content-Type: application/json" \
>   -d '{
>     "question": "统计每人项目管理的个数",
>     "top_k": 5,
>     "execute": false,
>     "validate": true,
>     "auto_repair": true
>   }'

{
	"success": true,
	"question": "统计每人项目管理的个数",
	"sql": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `project_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `status` = 1\nGROUP BY `pm_id`\nORDER BY `project_count` DESC;",
	"sql_display": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `project_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `status` = 1\nGROUP BY `pm_id`\nORDER BY `project_count` DESC;",
	"sql_raw": null,
	"is_valid": false,
	"validation": {
		"valid": true,
		"is_select": true,
		"is_safe": true,
		"validation_level": "explain_passed",
		"errors": [],
		"sql_parsed": "SELECT `pm_id` AS `user_id`, COUNT(*) AS `project_count` FROM `smp`.`dms_hour_project_t` WHERE `status` = 1 GROUP BY `pm_id` ORDER BY `project_count` DESC",
		"explain": {
			"valid": true,
			"error": null,
			"explain_result": [
				[1, "SIMPLE", "dms_hour_project_t", null, "ALL", null, null, null, null, 107, 10.0, "Using where; Using temporary; Using filesort"]
			]
		},
		"execution": null
	},
	"databases": [],
	"primary_database": "smp",
	"tables": [],
	"repair": null,
	"fixed_count": 0,
	"result": null,
	"model": "deepseek-flash",
	"usage": {
		"prompt_tokens": 1570,
		"completion_tokens": 58,
		"total_tokens": 1628,
		"prompt_tokens_details": {
			"cached_tokens": 1408
		},
		"prompt_cache_hit_tokens": 1408,
		"prompt_cache_miss_tokens": 162
	},
	"error": null,
	"elapsed": 1.4533448219299316
}
```

**1. 先看接口返回结果**

| 字段                          | 返回值           | 判断                     |
| ----------------------------- | ---------------- | ------------------------ |
| `success`                     | `true`           | 接口调用成功             |
| `sql`                         | 有 SQL           | SQL 生成成功             |
| `validation.valid`            | `true`           | SQL 验证通过             |
| `validation.validation_level` | `explain_passed` | EXPLAIN 通过             |
| `is_valid`                    | `false`          | 与 validation.valid 矛盾 |
| `execute`                     | `false`          | 未执行最终查询           |
| `repair`                      | `null`           | 没有发生修复             |

最需要关注的是：

```json
{
  "is_valid": false,
  "validation": {
    "valid": true,
    "validation_level": "explain_passed"
  }
}
```

版本一 `models.py` 仍使用 `validate` 字段；6.3.4 会将字段改为 `do_validate`，届时请求体应改为 `"do_validate": true`

- 工作流可视化验证

可视化验证是确认代码逻辑和设计图一致。

```bash
# 生成工作流图
cd /data/chatbi

python -c "
import sys
sys.path.insert(0, '/data/chatbi/apps')

from workflow.graph import create_workflow

app = create_workflow()

print('=' * 60)
print('工作流 Mermaid 图')
print('=' * 60)
print(app.get_graph().draw_mermaid())
"
```

执行命令和运行结果

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python -c "
> import sys
> sys.path.insert(0, '/data/chatbi/apps')
>
> from workflow.graph import create_workflow
>
> app = create_workflow()
>
> print('=' * 60)
> print('工作流 Mermaid 图')
> print('=' * 60)
> print(app.get_graph().draw_mermaid())
> "
============================================================
工作流 Mermaid 图
============================================================
---
config:
  flowchart:
    curve: linear
---
graph TD;
        __start__([<p>__start__</p>]):::first
        generate_sql(generate_sql)
        validate(validate)
        repair(repair)
        execute(execute)
        __end__([<p>__end__</p>]):::last
        __start__ --> generate_sql;
        generate_sql --> validate;
        repair --> validate;
        validate -.-> __end__;
        validate -.-> execute;
        validate -.-> repair;
        execute --> __end__;
        classDef default fill:#f2f0ff,line-height:1.2
        classDef first fill-opacity:0
        classDef last fill:#bfb6fc
```

根据你导出的 Mermaid 图，实际结构是：

工作流 Mermaid 图

```mermaid
flowchart TD
    START([START]) --> A[generate_sql<br/>生成 SQL]
    A --> B[validate<br/>SQL 语法及 EXPLAIN 验证]

    B -. 验证通过 .-> C[execute<br/>执行 SQL]
    C --> END([END])

    B -. 验证失败 .-> D[repair<br/>修复 SQL]
    D --> B

    B -. 修复禁用或达到最大次数 .-> END
```

**对照实际 Mermaid 图检查**

| 检查项         | Mermaid 表现                 | 结果 |
| -------------- | ---------------------------- | ---- |
| 入口节点       | `__start__ --> generate_sql` | 正常 |
| SQL 生成       | `generate_sql --> validate`  | 正常 |
| 验证通过路由   | `validate -.-> execute`      | 正常 |
| 验证失败路由   | `validate -.-> repair`       | 正常 |
| 修复后重新验证 | `repair --> validate`        | 正常 |
| 终止路由       | `validate -.-> __end__`      | 正常 |
| 执行后结束     | `execute --> __end__`        | 正常 |

虚线表示条件路由，实线表示固定边。这与你的 `add_conditional_edges()` 和 `add_edge()` 定义一致。

## 4. Graph Runner / Service 封装

### 4.1 封装目标与调用关系

Graph Runner 的目标是让 FastAPI 不直接操作状态图、Pipeline 和工作流节点。调用关系为：FastAPI → ChatBIGraphRunner → Text2SQLPipeline → LangGraph 工作流。

其中，Text2SQLPipeline 负责初始化 Text2SQLAgent、SQLRepairAgent 和数据库配置管理组件，调用 `create_workflow()` 创建工作流，并通过 `compile()` 编译工作流，将编译后的实例保存在 `self.app` 中。

ChatBIGraphRunner 负责持有 Text2SQLPipeline，并为上层提供统一的工作流调用入口。同步执行时，GraphRunner 将请求参数传递给 `Text2SQLPipeline.run()`；后续增加节点级流式接口时，则复用 `Text2SQLPipeline.app` 执行异步流式调用。

GraphRunner 不重复创建或编译工作流，也不独立维护另一份 LangGraph 实例。

当前阶段所处位置：

```text
schema.json
   ↓
FAISS + metadata.pkl
   ↓
RetrievalService
   ↓
Text2SQLAgent
   ↓
SQLValidator
   ↓
SQLRepairAgent
   ↓
MySQLService
   ↓
Pipeline
   ↓
state.py + graph.py       ← 已经完成
   ↓
【下一步：Graph Runner / Service 封装】
   ↓
FastAPI
   ↓
ChatBI API
```



### 4.2 工作流重构

第 3 节已经实现了 LangGraph 的基本工作流，但第一版实现还存在一些问题：

1. SQL 验证和 SQL 执行的职责没有完全分离。
2. 工作流没有正确使用 `do_validate` 参数，调用方传入是否验证的配置后，验证节点仍可能执行验证逻辑。
3. SQL 修复节点没有完整传递 `schema_context`，导致修复 Agent 缺少数据库表结构信息，无法准确修复字段名、表名等问题。
4. SQL 生成节点没有完整使用调用方传入的 `temperature` 和 `max_tokens` 参数。
5. 工作流创建和编译的职责不够清晰，容易导致 Pipeline 和 GraphRunner 分别创建、编译工作流。

本节对 `graph.py` 进行重构，明确各节点的职责和执行顺序。

#### 4.2.1 工作流节点职责

重构后的工作流仍然保留四个核心节点：

| 节点           | 职责                                 | 是否执行用户 SQL |
| -------------- | ------------------------------------ | ---------------- |
| `generate_sql` | 根据用户问题生成 SQL                 | 否               |
| `validate`     | 检查 SQL 的语法、结构及其他验证规则  | 否               |
| `repair`       | 根据验证错误和数据库结构信息修复 SQL | 否               |
| `execute`      | 根据调用方的执行要求执行 SQL         | 是               |

需要特别区分两个概念：

- **SQL 验证**：检查 SQL 是否符合语法和业务规则。验证器内部可以使用 `EXPLAIN` 等方式进行只读检查，但不能将其等同于最终执行 SQL。
- **SQL 执行**：真正向数据库提交用户请求的 SQL，并返回执行结果。该操作只能由 `execute_sql_node` 完成。

因此，`validate_sql_node` 不应该通过 `validate(..., execute=True)` 触发实际 SQL 执行。验证器的具体参数应根据 `SQLValidator.validate()` 的实际接口确定，验证节点只调用验证功能，不承担最终执行职责。

#### 4.2.2 工作流执行逻辑

工作流的基本流程如下：

1. 首先执行 `generate_sql`，生成待验证 SQL。
2. 根据 `do_validate` 判断是否需要验证：
   - `do_validate=True`：进入 `validate` 节点。
   - `do_validate=False`：跳过验证和自动修复流程。
3. 如果验证通过，进入执行判断。
4. 如果验证失败且仍有修复次数，则进入 `repair` 节点。
5. 修复完成后重新进入 `validate` 节点。
6. 如果超过最大修复次数仍然验证失败，则结束工作流，不执行 SQL。
7. 如果验证通过，再根据 `execute` 判断是否执行：
   - `execute=True`：进入 `execute` 节点。
   - `execute=False`：直接返回生成的 SQL 和验证结果。

这里增加一项安全约束：**当** `do_validate=False` **时，不允许执行 SQL。** 这样可以避免调用方关闭验证后，工作流仍然执行未经验证的 SQL。如果将来确实需要支持跳过验证但执行 SQL，应当作为单独的受控执行策略设计，而不是让 `do_validate` 和 `execute` 两个参数产生隐含冲突。

#### 4.2.3 重构后的 graph.py

工作流的执行逻辑如下：

1. 首先生成 SQL。
2. 根据 `do_validate` 判断是否执行 SQL 校验。关闭校验时直接结束，不进入自动修复和执行环节。
3. 校验通过后，根据 `execute` 判断是否执行 SQL。
4. 校验失败后，检查是否允许修复、是否达到最大修复次数，以及修复是否已经终止。
5. 修复成功后重新进入校验节点；修复失败则结束工作流。

SQLRepairAgent 返回非空 SQL 仅表示本轮修复产生了候选 SQL，不代表 SQL 已经修复成功。候选 SQL 必须重新经过 SQLValidator 的数据库校验，才能确定最终是否有效。



```mermaid
flowchart TD
    A([START]) --> B[generate_sql_node<br/>生成 SQL 和 schema_context]

    B --> C{do_validate?}
    C -->|否| Z([END])
    C -->|是| D[validate_sql_node<br/>SQL 校验]

    D --> E{is_valid?}

    E -->|是| F{execute?}
    F -->|否| Z
    F -->|是| G[execute_sql_node<br/>Pipeline._execute_with_limit]
    G --> Z

    E -->|否| H{repair_terminated?}
    H -->|是| Z
    H -->|否| I{repair_enabled?}

    I -->|否| Z
    I -->|是| J{达到最大修复次数?}

    J -->|是| Z
    J -->|否| K[repair_sql_node<br/>传递 schema_context]

    K --> L{修复成功?}
    L -->|否| Z
    L -->|是| D
```

    flowchart TD
        START([START]) --> A[generate_sql_node]
    
        A --> R1{route_after_generate}
        R1 -->|do_validate = True| B[validate_sql_node]
        R1 -->|do_validate = False| END([END])
    
        B --> R2{route_after_validation}
    
        R2 -->|is_valid = True 且 execute = True| D[execute_sql_node]
        R2 -->|is_valid = True 且 execute = False| END
    
        R2 -->|is_valid = False 且允许修复| C[repair_sql_node]
        R2 -->|repair_terminated = True| END
        R2 -->|repair_enabled = False| END
        R2 -->|repair_attempts >= max_repair_attempts| END
    
        C --> R3{route_after_repair}
        R3 -->|修复成功| B
        R3 -->|修复失败| END
    
        D --> END

**节点与路由函数对应关系**

| 类型     | 名称                     | 职责                                              |
| -------- | ------------------------ | ------------------------------------------------- |
| 业务节点 | `generate_sql_node`      | 调用 Text2SQL Agent 生成 SQL                      |
| 路由函数 | `route_after_generate`   | 根据 `do_validate` 决定是否进入校验               |
| 业务节点 | `validate_sql_node`      | 校验 SQL，生成校验结果                            |
| 路由函数 | `route_after_validation` | 根据校验结果、执行开关和修复条件决定下一步        |
| 业务节点 | `repair_sql_node`        | 调用 SQLRepairAgent 修复 SQL                      |
| 路由函数 | `route_after_repair`     | 判断修复是否成功，决定重新校验或结束              |
| 业务节点 | `execute_sql_node`       | 调用 Pipeline 的 `_execute_with_limit()` 执行 SQL |

重构后的 `/data/chatbi/apps/workflow/graph.py`：

```python
cat > /data/chatbi/apps/workflow/graph.py << 'EOF'
# -*- coding: utf-8 -*-

"""
ChatBI LangGraph 工作流定义

工作流节点：
1. generate_sql：生成 SQL
2. validate：校验 SQL
3. repair：修复 SQL
4. execute：执行 SQL

注意：
- Pipeline 对象通过 ChatBIState 中的 pipeline 字段传入。
- 本文件只负责创建工作流，不负责编译工作流。
- 工作流由上层统一调用 compile()。
"""

from typing import Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState
from apps.validator.sql_validator import SQLValidator


# ============================================================
# 1. SQL 生成节点
# ============================================================

def generate_sql_node(state: ChatBIState) -> dict:
    """
    根据用户问题生成 SQL。

    保留 V1 中 Text2SQLAgent.generate_sql() 的调用参数，
    并将生成结果中的 schema_context 等信息写入工作流状态。
    """

    pipeline = state["pipeline"]

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        temperature=state.get("temperature", 0.3),
        max_tokens=state.get("max_tokens", 2000)
    )

    databases = result.get("databases") or []

    primary_database = pipeline._pick_primary_db(
        databases=databases,
        explicit_db=state.get("db_name")
    )

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": databases,
        "primary_database": primary_database,
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),

        "current_step": "generate_sql",
        "error": None,

        # 初始化修复状态
        "repair_attempts": 0,
        "repair_history": [],
        "repair_terminated": False
    }


# ============================================================
# 2. SQL 校验节点
# ============================================================

def validate_sql_node(state: ChatBIState) -> dict:
    """
    校验生成或修复后的 SQL。

    execute=False 表示这里只进行 SQL 校验，
    不在校验节点中执行用户 SQL。
    """

    pipeline = state["pipeline"]

    db_config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    db_name = (
        state.get("primary_database")
        or state.get("db_name")
    )

    validator = SQLValidator(db_config_name)

    validation = validator.validate(
        sql=state.get("sql") or "",
        db_name=db_name,
        db_config_name=db_config_name,
        execute=False
    )

    is_valid = bool(validation.get("valid", False))

    errors = validation.get("errors") or []

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate",
        "error": "; ".join(errors) if not is_valid else None
    }


# ============================================================
# 3. SQL 修复节点
# ============================================================

def repair_sql_node(state: ChatBIState) -> dict:
    """
    根据 SQL 校验错误修复 SQL。

    每次修复后：
    1. 更新 repair_attempts；
    2. 记录 repair_history；
    3. 修复成功后重新进入 validate 节点；
    4. 修复失败时设置 repair_terminated，结束工作流。

    注意：
    SQLRepairAgent.repair_sql() 需要支持 schema_context 参数。
    """

    pipeline = state["pipeline"]

    attempt = state.get("repair_attempts", 0) + 1

    validation = state.get("validation") or {}
    errors = validation.get("errors") or []

    error = errors[0] if errors else "SQL 校验失败"

    # 获取原始 SQL 和生成 SQL 时使用的 Schema 上下文
    sql = state.get("sql") or ""
    schema_context = state.get("schema_context") or ""

    # 调用 SQL 修复 Agent
    # 第 4.5 节需要同步增加 schema_context 参数支持
    repair_result = pipeline.repair_agent.repair_sql(
        sql=sql,
        error=error,
        schema_context=schema_context
    )

    fixed_sql = repair_result.get("fixed_sql") or ""

    # 记录每次修复结果
    repair_history = list(state.get("repair_history") or [])

    repair_history.append({
        "attempt": attempt,
        "original_sql": sql,
        **repair_result
    })

    # 修复结果为空时，标记修复终止
    repair_terminated = not bool(fixed_sql.strip())

    return {
        "sql": fixed_sql if fixed_sql.strip() else sql,
        "repair_attempts": attempt,
        "repair_history": repair_history,
        "repair_terminated": repair_terminated,

        "current_step": "repair",
        "error": (
            None
            if not repair_terminated
            else "SQL 修复失败，未生成有效 SQL"
        )
    }


# ============================================================
# 4. SQL 执行节点
# ============================================================

def execute_sql_node(state: ChatBIState) -> dict:
    """
    执行通过校验的 SQL。

    统一调用 Pipeline._execute_with_limit()，
    避免在工作流节点中直接创建 MySQLService，
    从而绕过 Pipeline 原有的执行限制和数据库管理逻辑。
    """

    # 执行开关关闭时，跳过 SQL 执行
    if not state.get("execute", False):
        return {
            "execution": {
                "skipped": True,
                "message": "执行已禁用"
            },
            "current_step": "execute_skipped"
        }

    pipeline = state["pipeline"]

    primary_db = (
        state.get("primary_database")
        or state.get("db_name")
    )

    if not primary_db:
        return {
            "execution": {
                "success": False,
                "error": "未能确定 SQL 执行所需的数据库"
            },
            "current_step": "execute_failed",
            "error": "未能确定 SQL 执行所需的数据库"
        }

    config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    exec_result = pipeline._execute_with_limit(
        sql=state.get("sql") or "",
        primary_db=primary_db,
        config_name=config_name,
        limit=100
    )

    success = bool(exec_result.get("success", False))

    execution = {
        "success": success,
        "row_count": exec_result.get("row_count", 0),
        "result": exec_result.get("result", []),
        "sql_used": exec_result.get("sql_used")
    }

    if not success:
        execution["error"] = exec_result.get("error")

    return {
        "execution": execution,
        "current_step": "execute" if success else "execute_failed",
        "error": exec_result.get("error") if not success else None
    }


# ============================================================
# 5. 工作流路由
# ============================================================

def route_after_generate(
    state: ChatBIState
) -> Literal["validate", "__end__"]:
    """
    SQL 生成后的路由。

    do_validate=False 时跳过校验，
    不继续执行自动修复和 SQL 执行。
    """

    if not state.get("do_validate", True):
        return END

    return "validate"


def route_after_validation(
    state: ChatBIState
) -> Literal["execute", "repair", "__end__"]:
    """
    SQL 校验后的路由。

    校验通过：
        根据 execute 决定是否执行 SQL。

    校验失败：
        检查修复开关、修复终止状态和最大修复次数。
    """

    # 校验通过
    if state.get("is_valid", False):
        if state.get("execute", False):
            return "execute"

        return END

    # 修复已经终止
    if state.get("repair_terminated", False):
        return END

    # 自动修复开关关闭
    if not state.get("repair_enabled", True):
        return END

    # 达到最大修复次数
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)

    if repair_attempts >= max_repair_attempts:
        return END

    return "repair"


def route_after_repair(
    state: ChatBIState
) -> Literal["validate", "__end__"]:
    """
    SQL 修复后的路由。

    修复成功后重新校验；
    修复失败后结束工作流。
    """

    if state.get("repair_terminated", False):
        return END

    if not (state.get("sql") or "").strip():
        return END

    return "validate"


# ============================================================
# 6. 创建工作流
# ============================================================

def create_workflow():
    """
    创建 ChatBI LangGraph 工作流。

    本函数只负责构建 StateGraph，不调用 compile()。
    上层统一负责工作流编译和执行。
    """

    workflow = StateGraph(ChatBIState)

    # 注册节点
    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("execute", execute_sql_node)

    # 设置入口
    workflow.set_entry_point("generate_sql")

    # SQL 生成后的路由
    workflow.add_conditional_edges(
        "generate_sql",
        route_after_generate,
        {
            "validate": "validate",
            END: END
        }
    )

    # SQL 校验后的路由
    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "execute": "execute",
            "repair": "repair",
            END: END
        }
    )

    # SQL 修复后的路由
    workflow.add_conditional_edges(
        "repair",
        route_after_repair,
        {
            "validate": "validate",
            END: END
        }
    )

    # SQL 执行后结束
    workflow.add_edge("execute", END)

    # 返回未编译的 StateGraph
    return workflow
EOF
```

#### 4.2.4 工作流状态(`state.py`)字段要求

工作流依赖 `ChatBIState` 在各节点之间传递数据。至少需要包含以下字段：

```bash
from typing import Any, Dict, List, Optional, TypedDict


class ChatBIState(TypedDict, total=False):
    # 用户请求
    question: str

    # 数据库信息
    db_name: str
    db_config_name: str
    schema_context: Optional[str]

    # SQL 生成参数
    temperature: float
    max_tokens: int

    # 工作流控制参数
    do_validate: bool
    execute: bool
    max_repair_attempts: int
    repair_attempts: int

    # SQL 及验证结果
    sql: str
    validation: Dict[str, Any]
    is_valid: bool
    error: Optional[str]

    # 执行结果
    execution: Any

    # 当前节点
    current_step: str

    # 其他扩展字段
    messages: List[Any]
```

这里需要注意：

- `do_validate`：控制是否执行 SQL 验证。
- `execute`：控制验证通过后是否执行 SQL。
- `repair_attempts`：记录已经执行的 SQL 修复次数。
- `max_repair_attempts`：允许的最大修复次数。
- `schema_context`：数据库结构上下文，必须从初始状态一直传递到 SQL 修复节点。
- `is_valid`：统一表示当前 SQL 是否通过验证，不能只更新 `validation.valid` 而不更新顶层 `is_valid`。

`total=False` 表示这些字段不是全部必填，但实际运行时仍应由 GraphRunner 构建完整的初始状态，避免节点读取必要字段时出现 KeyError。

修改后的文件(`/data/chatbi/apps/workflow/state.py`)内容

```python

"""
LangGraph Workflow 状态定义
"""

from typing import Any, Dict, List, Optional, TypedDict


class ChatBIState(TypedDict, total=False):
    """ChatBI 工作流状态"""

    # ========== 用户请求 ==========
    question: str
    top_k: int

    # ========== 数据库配置 ==========
    db_config_name: Optional[str]
    db_name: Optional[str]

    # ========== Retrieval ==========
    schema_context: str
    tables: List[Dict[str, Any]]
    databases: List[str]
    primary_database: Optional[str]

    # ========== SQL 生成 ==========
    sql: Optional[str]
    sql_raw: Optional[str]

    # ========== Validation ==========
    validation: Optional[Dict[str, Any]]

    # None：未校验
    # True：校验通过
    # False：校验失败
    is_valid: Optional[bool]

    do_validate: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]
    repair_terminated: bool

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]
    temperature: float
    max_tokens: int

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]

    # Text2SQLPipeline 实例
    pipeline: Any
```



#### 4.2.5 工作流执行路径

重构后的工作流有以下几种执行路径（当前的环节还不能进行下面场景的验证）：

**场景一：只生成 SQL，不验证、不执行**

```
generate_sql
    |
    v
   END
```

**场景二：生成 SQL，验证通过，但不执行**

```
generate_sql
    |
    v
 validate
    |
    v
   END
```

**场景三：生成 SQL，验证通过，执行 SQL**

```
generate_sql
    |
    v
 validate
    |
    v
 execute
    |
    v
   END
```

**场景四：生成 SQL，验证失败，修复后验证通过**

```
generate_sql
    |
    v
 validate
    |
    | 验证失败
    v
  repair
    |
    | 修复完成
    v
 validate
    |
    | 验证通过
    v
 execute（如果 execute=True）
    |
    v
   END
```

**场景五：多次修复仍然验证失败**

```
generate_sql
    |
    v
 validate
    |
    v
  repair
    |
    v
 validate
    |
    v
  repair
    |
    v
 validate
    |
    | 达到最大修复次数
    v
   END
```

此时应返回最后一次 SQL、验证结果和错误信息，不能继续执行 SQL。

**本节完成后，工作流只负责组织节点、控制流程和传递状态；Pipeline 负责提供 Agent、Validator、Repair Agent 等基础能力；GraphRunner 负责创建、编译和调用工作流。**

### 4.3 Service 与 Pipeline 重构

#### 4.3.1 重构 `service/__init__.py`

`SQLValidator` 已迁移到 `validator` 目录，`service/__init__.py` 不应再从 service 导入它，否则会造成导入错误。

```python
cat > /data/chatbi/apps/service/__init__.py << 'EOF'

"""
LLM 服务模块

统一导出 LLM 服务基类、工厂类、具体模型服务、
配置类及 Prompt 模板。
"""

import warnings

from .llm_service import (
    BaseLLMService,
    LLMServiceFactory,
    ChatResponse,
    Message,
)

# 导入当前项目实际提供的服务类，确保模块导入时完成服务注册
from .llm_deepseek import DeepSeekService

from .config import LLMConfig
from .prompt_templates import PromptTemplates


# 检查 DeepSeek 服务是否已注册
_available = LLMServiceFactory.list_services()

if "deepseek" not in _available:
    warnings.warn(
        "DeepSeek service is not registered. "
        f"Available services: {_available}",
        RuntimeWarning
    )


__all__ = [
    "BaseLLMService",
    "LLMServiceFactory",
    "ChatResponse",
    "Message",
    "DeepSeekService",
    "LLMConfig",
    "PromptTemplates",
]
EOF
```

#### 4.3.2 重构 `pipeline.py`

在本章第3节中，Pipeline 主要负责调用 Text2SQL Agent 完成 SQL 生成、校验、修复和执行。

第四节引入 LangGraph 后，Pipeline 的职责调整为：

1. 初始化 Text2SQL Agent。
2. 初始化 SQLRepairAgent。
3. 初始化数据库配置管理组件。
4. 调用 `create_workflow()` 创建工作流。
5. 调用 `compile()` 编译工作流。
6. 通过 `app.invoke()` 执行工作流。
7. 将工作流状态转换为统一的 Pipeline 返回结果。

同时保留 `run_original()`，用于与原有顺序执行流程进行对比测试。

**需要特别注意：** 本节确定由 Pipeline 负责工作流编译，因此后续 GraphRunner 不应再次调用 `create_workflow()` 和 `compile()`，而应复用 Pipeline 的 `app`。

```python
cat > /data/chatbi/apps/workflow/pipeline.py << 'EOF'

# -*- coding: utf-8 -*-
"""
Text2SQL Pipeline

支持两种执行方式：
1. run：使用 LangGraph 编排工作流
2. run_original：使用原始顺序流程，用于对比测试
"""

import os
import sys
import re

from typing import Optional, Dict, Any, List

# 添加项目模块路径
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

from .state import ChatBIState
from .graph import create_workflow


class Text2SQLPipeline:
    """
    Text2SQL Pipeline

    负责初始化业务组件、创建和编译 LangGraph 工作流，
    并提供统一的工作流执行入口。
    """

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
        """初始化 Pipeline"""

        self.auto_repair = auto_repair
        self.max_repair_attempts = max_repair_attempts
        self.top_k = top_k
        self.db_config_name = db_config_name

        # 初始化 Text2SQL Agent
        self.agent = Text2SQLAgent(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            top_k=top_k,
            db_config_name=db_config_name,
            **kwargs
        )

        # 初始化 SQLRepairAgent
        # 修复次数由 Pipeline 和 LangGraph 管理，
        # 不传递给 SQLRepairAgent。
        self.repair_agent = SQLRepairAgent(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            db_config_name=db_config_name,
            **kwargs
        )

        # 初始化数据库配置管理器
        self.db_manager = DatabaseConfigManager()

        self.default_db_config = (
            db_config_name
            or self.db_manager.get_default_name()
        )

        # 保留原有组件类引用，供 Pipeline 内部方法使用
        self.mysql_service = MySQLService
        self.validator = SQLValidator

        # 创建并编译 LangGraph 工作流
        # create_workflow() 返回 StateGraph，compile() 在此统一执行
        self.workflow = create_workflow()
        self.app = self.workflow.compile()

    # ========================================================
    # 公共辅助方法
    # ========================================================

    def _pick_primary_db(
        self,
        databases: Optional[List[str]] = None,
        explicit_db: Optional[str] = None
    ) -> Optional[str]:
        """
        确定 SQL 使用的主数据库。

        优先级：
        1. 用户明确指定的数据库。
        2. Schema 检索返回的第一个数据库。
        3. 无法确定时返回 None。
        """

        if explicit_db:
            return explicit_db

        if databases:
            return databases[0]

        return None

    @staticmethod
    def _has_top_level_limit(sql: str) -> bool:
        """
        判断 SQL 是否已经存在顶层 LIMIT。

        忽略：
        - 字符串中的 LIMIT
        - 注释中的 LIMIT
        - 子查询内部的 LIMIT

        仅检查 SQL 顶层的 LIMIT 关键字。
        """

        if not sql:
            return False

        depth = 0
        i = 0
        length = len(sql)

        while i < length:
            char = sql[i]

            # 跳过单引号、双引号和反引号内容
            if char in ("'", '"', "`"):
                quote = char
                i += 1

                while i < length:
                    if sql[i] == "\\":
                        i += 2
                        continue

                    if sql[i] == quote:
                        # SQL 中连续两个引号表示转义
                        if (
                            i + 1 < length
                            and sql[i + 1] == quote
                        ):
                            i += 2
                            continue

                        i += 1
                        break

                    i += 1

                continue

            # 跳过多行注释
            if sql.startswith("/*", i):
                end = sql.find("*/", i + 2)

                if end == -1:
                    return False

                i = end + 2
                continue

            # 跳过 -- 单行注释
            if (
                sql.startswith("--", i)
                and (
                    i + 2 >= length
                    or sql[i + 2].isspace()
                )
            ):
                end = sql.find("\n", i + 2)

                if end == -1:
                    return False

                i = end + 1
                continue

            # 跳过 # 单行注释
            if char == "#":
                end = sql.find("\n", i + 1)

                if end == -1:
                    return False

                i = end + 1
                continue

            # 跟踪括号层级
            if char == "(":
                depth += 1
                i += 1
                continue

            if char == ")":
                depth = max(0, depth - 1)
                i += 1
                continue

            # 顶层关键字识别
            if depth == 0 and (
                char.isalpha() or char == "_"
            ):
                start = i

                while i < length and (
                    sql[i].isalnum()
                    or sql[i] in ("_", "$")
                ):
                    i += 1

                keyword = sql[start:i].upper()

                if keyword == "LIMIT":
                    return True

                continue

            i += 1

        return False

    def _execute_with_limit(
        self,
        sql: str,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        limit: int = 100
    ) -> Dict[str, Any]:
        """
        执行 SQL，并限制返回结果行数。

        处理流程：
        1. 检查 SQL 和 limit 参数。
        2. 获取数据库配置。
        3. 创建 MySQLService。
        4. 如果 SQL 没有顶层 LIMIT，则追加 LIMIT。
        5. 执行查询。
        6. 获取字段名称和查询结果。
        7. 对返回结果再次进行行数限制。
        8. 关闭数据库连接。

        注意：
        - 本方法面向 Text2SQL 查询场景。
        - MySQLService.fetch_all() 返回查询结果元组列表。
        - 已存在顶层 LIMIT 时，不覆盖用户 SQL 中的原有限制。
        """

        mysql = None

        result = {
            "success": False,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "error": None,
        }

        try:
            # ------------------------------------------------
            # 1. 检查参数
            # ------------------------------------------------

            if not isinstance(sql, str) or not sql.strip():
                raise ValueError("SQL 不能为空")

            if not isinstance(limit, int) or limit <= 0:
                raise ValueError("SQL 查询结果限制必须是正整数")

            # ------------------------------------------------
            # 2. 获取数据库配置
            # ------------------------------------------------

            actual_config_name = (
                db_config_name
                or self.default_db_config
            )

            config = self.db_manager.get_config(
                actual_config_name
            )

            if config is None:
                raise ValueError(
                    "数据库配置不存在："
                    f"{actual_config_name}"
                )

            # ------------------------------------------------
            # 3. 创建数据库服务
            # ------------------------------------------------

            mysql = MySQLService(
                config=config,
                database=db_name
            )

            # ------------------------------------------------
            # 4. 处理 SQL LIMIT
            # ------------------------------------------------

            executable_sql = sql.strip().rstrip(";").strip()

            if not self._has_top_level_limit(executable_sql):
                executable_sql = (
                    f"{executable_sql} LIMIT {limit}"
                )

            # ------------------------------------------------
            # 5. 执行查询
            # ------------------------------------------------

            rows = mysql.fetch_all(executable_sql)

            # ------------------------------------------------
            # 6. 获取字段名称
            # ------------------------------------------------

            if mysql.cursor and mysql.cursor.description:
                columns = [
                    item[0]
                    for item in mysql.cursor.description
                ]
            else:
                columns = []

            # ------------------------------------------------
            # 7. 限制返回行数
            # ------------------------------------------------

            rows = list(rows or [])[:limit]

            result.update({
                "success": True,
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "error": None,
            })

        except Exception as exc:
            result.update({
                "success": False,
                "columns": [],
                "rows": [],
                "row_count": 0,
                "error": str(exc),
            })

        finally:
            # ------------------------------------------------
            # 8. 无论执行成功还是失败，都关闭连接
            # ------------------------------------------------

            if mysql is not None:
                try:
                    mysql.close()
                except Exception as close_exc:
                    result["success"] = False

                    close_error = (
                        f"数据库连接关闭失败: {close_exc}"
                    )

                    if result.get("error"):
                        result["error"] += (
                            f"; {close_error}"
                        )
                    else:
                        result["error"] = close_error

        return result

    # ========================================================
    # LangGraph 工作流执行
    # ========================================================

    def run(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        validate: bool = True,
        execute: bool = False,
        auto_repair: Optional[bool] = None,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        使用 LangGraph 执行 Text2SQL 工作流。

        参数：
            question: 用户自然语言问题
            top_k: Schema 检索数量
            temperature: LLM 温度参数
            max_tokens: LLM 最大生成 Token 数
            validate: 是否执行 SQL 校验
            execute: 是否执行 SQL
            auto_repair: 是否启用自动修复
            db_config_name: 数据库配置名称
            db_name: 指定数据库名称

        返回：
            统一的 Pipeline 执行结果
        """

        # 执行 SQL 必须先通过数据库校验
        if execute and not validate:
            raise ValueError(
                "execute=True 时必须同时设置 validate=True"
            )

        # 解析运行参数
        actual_top_k = (
            top_k if top_k is not None else self.top_k
        )

        repair_enabled = (
            auto_repair
            if auto_repair is not None
            else self.auto_repair
        )

        actual_db_config = (
            db_config_name
            or self.default_db_config
        )

        # 构建 LangGraph 初始状态
        initial_state: ChatBIState = {
            "question": question,
            "pipeline": self,

            "top_k": actual_top_k,
            "temperature": temperature,
            "max_tokens": max_tokens,

            "db_config_name": actual_db_config,
            "db_name": db_name,

            "do_validate": validate,
            "execute": execute,

            "repair_enabled": repair_enabled,
            "max_repair_attempts": self.max_repair_attempts,
            "repair_attempts": 0,
            "repair_history": [],
            "repair_terminated": False,

            "current_step": "start",
            "error": None,
        }

        # 执行 LangGraph 工作流
        final_state = self.app.invoke(initial_state)

        # 获取工作流结果
        sql = final_state.get("sql")
        is_valid = final_state.get("is_valid", False)
        execution = final_state.get("execution")

        # 区分未校验、校验失败和校验通过
        if not validate:
            validation_status = "skipped"
            success = bool(sql)

        elif not is_valid:
            validation_status = "failed"
            success = False

        else:
            validation_status = "passed"

            # 未要求执行 SQL 时，校验通过即视为流程成功
            if not execute:
                success = True

            # 要求执行 SQL 时，以执行结果为准
            else:
                success = bool(
                    execution
                    and execution.get("success", False)
                )

        return {
            "question": question,
            "success": success,

            "sql": sql,
            "sql_display": sql,
            "sql_raw": final_state.get("sql_raw"),

            "validation": final_state.get("validation"),
            "validation_status": validation_status,
            "is_valid": is_valid if validate else None,

            "databases": final_state.get("databases", []),
            "primary_database": final_state.get("primary_database"),
            "tables": final_state.get("tables", []),

            "execution": execution,

            # 修复统计
            "repair_attempts": final_state.get(
                "repair_attempts", 0
            ),

            # 修复历史
            "repair_history": final_state.get(
                "repair_history", []
            ),

            "model": final_state.get("model"),
            "usage": final_state.get("usage"),

            "current_step": final_state.get("current_step"),
            "error": final_state.get("error"),
        }

    # ========================================================
    # 原始顺序流程
    # ========================================================

    def run_original(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        validate: bool = True,
        execute: bool = False,
        auto_repair: Optional[bool] = None,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        使用原始顺序流程执行 Text2SQL。

        保留此方法用于与 LangGraph 版本进行对比测试。

        注意：
        1. 校验阶段只校验，不执行 SQL。
        2. SQL 修复成功后必须重新校验。
        3. SQL 执行统一调用 Pipeline._execute_with_limit()。
        """

        if execute and not validate:
            raise ValueError(
                "execute=True 时必须同时设置 validate=True"
            )

        result = {
            "question": question,
            "steps": [],
            "success": False,
            "sql": None,
            "validation": None,
            "execution": None,
            "repair_attempts": 0,
            "repair_history": [],
        }

        # 解析参数
        actual_top_k = (
            top_k if top_k is not None else self.top_k
        )

        config_name = (
            db_config_name
            or self.default_db_config
        )

        repair_enabled = (
            auto_repair
            if auto_repair is not None
            else self.auto_repair
        )

        # ====================================================
        # Step 1：生成 SQL
        # ====================================================

        print("Step 1: 生成 SQL...")

        agent_result = self.agent.generate_sql(
            question=question,
            top_k=actual_top_k,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        sql = agent_result.get("sql") or ""

        databases = agent_result.get("databases") or []

        schema_context = (
            agent_result.get("schema_context") or ""
        )

        primary_db = self._pick_primary_db(
            databases=databases,
            explicit_db=db_name
        )

        result["sql"] = sql
        result["databases"] = databases
        result["primary_database"] = primary_db

        result["steps"].append({
            "name": "generate_sql",
            "sql": sql,
            "databases": databases,
        })

        if not sql.strip():
            result["error"] = "SQL 生成失败，未返回有效 SQL"
            return result

        # ====================================================
        # Step 2：SQL 校验
        # ====================================================

        if validate:
            validator = SQLValidator(config_name)

            print(
                f"Step 2: 验证 SQL (数据库: {primary_db})..."
            )

            validation = validator.validate(
                sql=sql,
                db_name=primary_db,
                db_config_name=config_name,
                execute=False
            )

            result["validation"] = validation

            result["steps"].append({
                "name": "validate",
                "valid": validation.get("valid", False),
                "errors": validation.get("errors", []),
            })

            # =================================================
            # Step 3：SQL 修复
            # =================================================

            repair_attempts = 0

            while (
                not validation.get("valid", False)
                and repair_enabled
                and repair_attempts < self.max_repair_attempts
            ):
                errors = validation.get("errors") or []

                if isinstance(errors, str):
                    error = errors
                elif isinstance(errors, (list, tuple)):
                    error = (
                        "; ".join(str(item) for item in errors)
                        if errors
                        else "SQL 校验失败"
                    )
                else:
                    error = str(errors)

                print(
                    f"Step 3: 修复 SQL "
                    f"(第 {repair_attempts + 1} 次)..."
                )

                # 调用 SQLRepairAgent 当前真实接口
                repair_result = self.repair_agent.repair_sql(
                    sql=sql,
                    error=error,
                    schema_context=schema_context,
                    db_name=primary_db,
                    db_config_name=config_name,
                    temperature=0.2
                )

                if not isinstance(repair_result, dict):
                    raise TypeError(
                        "SQLRepairAgent.repair_sql() 必须返回 dict"
                    )

                repair_attempts += 1

                fixed_sql = repair_result.get("fixed_sql")

                if not isinstance(fixed_sql, str):
                    fixed_sql = ""

                history_item = {
                    "attempt": repair_attempts,
                    "original_sql": sql,
                    "error": error,
                    "fixed_sql": fixed_sql,
                    "syntax_validation": repair_result.get(
                        "syntax_validation"
                    ),
                    "syntax_valid": repair_result.get(
                        "syntax_valid", False
                    ),
                    "validation": None,
                    "is_valid": None,
                    "model": repair_result.get("model"),
                    "usage": repair_result.get("usage"),
                    "full_response": repair_result.get(
                        "full_response"
                    ),
                }

                result["repair_history"].append(history_item)
                result["repair_attempts"] = repair_attempts

                # 修复没有生成有效 SQL，终止修复
                if not fixed_sql.strip():
                    break

                sql = fixed_sql
                result["sql"] = sql

                # 修复后重新执行数据库校验
                validation = validator.validate(
                    sql=sql,
                    db_name=primary_db,
                    db_config_name=config_name,
                    execute=False
                )

                history_item["validation"] = validation
                history_item["is_valid"] = bool(
                    validation.get("valid", False)
                )

                result["validation"] = validation

                result["steps"].append({
                    "name": "validate_after_repair",
                    "attempt": repair_attempts,
                    "valid": validation.get("valid", False),
                    "errors": validation.get("errors", []),
                })

            result["sql"] = sql

            result["success"] = bool(
                validation.get("valid", False)
            )

            result["is_valid"] = result["success"]
            result["validation_status"] = (
                "passed" if result["success"] else "failed"
            )

        else:
            # 跳过校验不代表 SQL 已经通过校验
            result["success"] = True
            result["is_valid"] = None
            result["validation_status"] = "skipped"

        # ====================================================
        # Step 4：执行 SQL
        # ====================================================

        if execute and validate and result["success"]:

            if not primary_db:
                result["execution"] = {
                    "success": False,
                    "error": "未能确定 SQL 执行所需的数据库",
                    "columns": [],
                    "rows": [],
                    "row_count": 0,
                }

                result["success"] = False

            else:
                print("Step 4: 执行 SQL...")

                exec_result = self._execute_with_limit(
                    sql=sql,
                    db_name=primary_db,
                    db_config_name=config_name,
                    limit=100
                )

                result["execution"] = exec_result

                if not exec_result.get("success", False):
                    result["success"] = False

        result["steps"].append({
            "name": "complete",
            "success": result["success"],
        })

        result["sql"] = sql

        return result

    # ========================================================
    # 流式生成
    # ========================================================

    def stream_run(self, question: str, **kwargs):
        """
        流式执行 SQL 生成阶段。

        当前只对 Text2SQL Agent 的生成阶段进行流式输出，
        不代表整个 LangGraph 工作流均已实现流式执行。
        """

        for chunk in self.agent.stream_generate_sql(
            question,
            **kwargs
        ):
            yield chunk
EOF
```

#### **4.3.3 工作流执行参数与状态说明**

Pipeline 向 LangGraph 传递的初始状态需要与第 4.2 节的 `ChatBIState` 和 `graph.py` 保持一致。

| 状态字段              | 来源                                 | 用途                              |
| --------------------- | ------------------------------------ | --------------------------------- |
| `question`            | `run()` 参数                         | 用户自然语言问题                  |
| `pipeline`            | Pipeline 实例自身                    | 供工作流节点调用 Agent 和执行方法 |
| `top_k`               | `run()` 参数或 Pipeline 默认值       | Schema 检索数量                   |
| `temperature`         | `run()` 参数                         | LLM 温度参数                      |
| `max_tokens`          | `run()` 参数                         | LLM 最大生成 Token 数             |
| `db_config_name`      | `run()` 参数或默认配置               | 数据库连接配置                    |
| `db_name`             | `run()` 参数                         | 用户指定的数据库                  |
| `do_validate`         | `validate` 参数                      | 是否进入 SQL 校验节点             |
| `execute`             | `run()` 参数                         | 校验通过后是否执行 SQL            |
| `repair_enabled`      | `auto_repair` 参数或 Pipeline 默认值 | 是否启用自动修复                  |
| `max_repair_attempts` | Pipeline 初始化参数                  | 最大修复次数                      |
| `repair_attempts`     | 初始化为 `0`                         | 当前修复次数                      |
| `repair_history`      | 初始化为空列表                       | 保存修复历史                      |
| `repair_terminated`   | 初始化为 `False`                     | 标记修复是否终止                  |

这里有三个重要约束：

**约束一：执行 SQL 必须先经过校验。**

第 4.2 节的工作流设计规定，`do_validate=False` 时直接结束，不进入执行节点。因此 Pipeline 不应接受 `validate=False` 且 `execute=True` 的组合，否则调用者会以为请求已经执行，实际上工作流会提前结束。

**约束二：校验阶段不能执行 SQL。**

**约束三：区分 SQL 语法校验和数据库校验。**

SQLValidator 在未提供 `db_name` 时，只执行 SQL 语法解析，并将 `validation_level` 设置为 `syntax_only`。此时即使 `valid=True`，也只能说明 SQL 通过了语法解析，不能说明 SQL 已经通过数据库 EXPLAIN 校验。

当提供有效的 `db_name` 时，SQLValidator 才会继续执行数据库 EXPLAIN 校验。当前 LangGraph 的 `validate_sql_node` 使用 `execute=False` 调用 SQLValidator，因此校验阶段不会实际执行用户 SQL。

因此，`is_valid=True` 应结合 `validation_level` 判断，不能将语法校验通过直接解释为数据库校验通过或 SQL 已经执行成功。

#### 4.3.4 验证工作流编译

验证工作流可编译：

```python
cd /data/chatbi
source venv/bin/activate

python -c "
import sys
sys.path.insert(0, '/data/chatbi/apps')

from workflow.graph import create_workflow

workflow = create_workflow()
app = workflow.compile()

print('工作流编译成功')
print('节点列表:', list(app.nodes.keys()))
"

# 运行结果如下
(venv) [opsadm@bd-node-04 service]$ python -c "
> import sys
> sys.path.insert(0, '/data/chatbi/apps')
>
> from workflow.graph import create_workflow
>
> workflow = create_workflow()
> app = workflow.compile()
> print(' 工作流编译成功')
> print('节点列表:', list(app.nodes.keys()))
> "
 工作流编译成功
节点列表: ['__start__', 'generate_sql', 'validate', 'repair', 'execute']
```

预期输出节点列表包含 `__start__`、`generate_sql`、`validate`、`repair`、`execute`。

**本节最终确定的架构关系：**



```mermaid
flowchart TD
    A[Text2SQLPipeline 初始化] --> B[初始化 Text2SQLAgent]
    A --> C[初始化 SQLRepairAgent]
    A --> D[初始化数据库配置管理器]
    B --> E[create_workflow]
    C --> E
    D --> E

    E --> F[StateGraph]
    F --> G[compile]
    G --> H[Pipeline.app]

    H --> I[Pipeline.run]
    H --> J[GraphRunner 复用]

    I --> K[app.invoke]
    J --> K
```

### 4.4 Agent 与 Prompt 重构

Text2SQLAgent 是 Text2SQL 流程中的 SQL 生成 Agent，负责检索相关数据库表结构、构建 Prompt、调用 LLM 以及从模型响应中提取 SQL。

本节主要解决以下问题：

1. 统一 Agent 的模块导入方式，避免因 `sys.path` 配置不一致导致模块导入错误。
2. 明确 Text2SQLAgent 的职责，避免将 SQL 生成与 SQL 校验、SQL 执行混合在一起。
3. 强化 Text2SQL Prompt 的表结构约束，要求模型只能使用检索结果中实际存在的表和字段。
4. 优化 SQL 修复 Prompt，使修复模型能够获得原始检索到的 `schema_context`，减少因猜测字段导致的重复修复失败。
5. 保留原有 `generate_sql()`、`stream_generate_sql()` 和 `get_prompt_info()` 接口，减少对 Pipeline 的影响。

重构后的职责关系如下：

| 模块             | 主要职责                                        |
| ---------------- | ----------------------------------------------- |
| Text2SQLAgent    | 检索表结构、构建生成 Prompt、调用 LLM、提取 SQL |
| PromptTemplates  | 统一管理 SQL 生成、SQL 修复和 SQL 解释 Prompt   |
| SQLValidator     | 校验 SQL 的语法、表名、字段名等                 |
| SQLRepairAgent   | 根据原始 SQL、校验错误和表结构上下文修复 SQL    |
| LangGraph 工作流 | 控制 SQL 生成、校验、修复和执行的流程           |

其中，SQL 校验和 SQL 修复由工作流节点协调。Text2SQLAgent 不负责自动执行校验或修复。

#### 4.4.1 重构 `text2sql_agent.py`

1. 修改说明

原实现存在以下问题：

**（1）模块导入方式不统一**

原代码通过 `sys.path.insert()` 添加 service、rag 和 validator 目录，然后使用顶层模块名称导入：

```python
from llm_service import LLMServiceFactory
from llm_deepseek import DeepSeekService
from prompt_templates import PromptTemplates
```

但项目其他模块已经使用 `apps.service`、`apps.validator` 等包路径导入。

混合使用两种导入方式容易造成模块重复加载、包初始化行为不一致等问题。

修改后统一使用项目包路径导入，不再手动修改 `sys.path`。

**（2）SQLValidator 应使用实例**

原实现将 SQLValidator 作为类导入，但后续如果需要通过 Agent 暴露 validator，应创建实例，而不是直接保存类。

修改为：

```python
self.validator = SQLValidator(self.default_db_config)
```

需要说明的是：当前 LangGraph 的 `validate_sql_node` 仍然负责实际 SQL 校验。这里保留 Agent 的 validator 实例是为了兼容已有调用方式，不代表 Agent 在生成 SQL 时自动执行校验。

**（3）保留 schema_context**

`generate_sql()` 返回结果必须保留以下字段：

- `schema_context`
- `tables`
- `databases`
- `primary_database`

其中 `schema_context` 不仅用于生成 SQL，还需要在后续 SQL 修复时传递给 Repair Agent。

2. 修改后的完整代码

文件路径：`/data/chatbi/apps/agent/text2sql_agent.py`

```python
cat > /data/chatbi/apps/agent/text2sql_agent.py << 'EOF'
# -*- coding: utf-8 -*-
"""
Text2SQL Agent：检索 + Prompt 构建 + LLM 生成 SQL

职责：
1. 检索与用户问题相关的数据库表结构
2. 构建 Text2SQL Prompt
3. 调用 LLM 生成 SQL
4. 从 LLM 响应中提取 SQL
5. 返回 SQL、表结构上下文及模型调用信息

SQL 校验、SQL 修复和 SQL 执行由工作流负责。
"""

import os
from typing import Optional, Dict, Any, List, Tuple

from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
from apps.service.prompt_templates import PromptTemplates
from apps.service.db_config import DatabaseConfigManager

from apps.rag.retrieval_service_2 import RetrievalService
from apps.validator.sql_validator import SQLValidator


class Text2SQLAgent:
    """
    Text2SQL Agent

    负责检索数据库表结构、构建 Prompt、
    调用 LLM 生成 SQL 并提取 SQL。
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        db_config_name: Optional[str] = None,
        **kwargs
    ):
        """
        初始化 Text2SQL Agent

        Args:
            llm_provider: LLM 服务提供商
            llm_model: 模型名称
            api_key: API Key
            top_k: 默认检索数量
            db_config_name: 数据库配置名称
            **kwargs: 传递给 LLM 服务工厂的其他参数
        """

        # 1. 初始化检索服务
        print("初始化检索服务...")
        self.retrieval = RetrievalService()

        # 2. 初始化数据库配置管理器
        self.db_manager = DatabaseConfigManager()

        self.default_db_config = (
            db_config_name
            or self.db_manager.get_default_name()
        )

        # 3. 获取 API Key
        print(f"初始化 LLM 服务: {llm_provider}")

        if api_key is None:
            if llm_provider == "deepseek":
                api_key = os.getenv("DEEPSEEK_API_KEY")

        if not api_key:
            raise ValueError(
                f"{llm_provider} API_KEY is required"
            )

        # 4. 初始化 LLM 服务
        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        # 5. 保存默认检索数量
        self.top_k = top_k

        # 6. 创建 SQLValidator 实例
        # 当前工作流仍由 validate_sql_node 负责实际校验。
        self.validator = SQLValidator(self.default_db_config)

    def _retrieve_tables(
        self,
        question: str,
        top_k: Optional[int] = None
    ) -> Tuple[str, List[Dict[str, Any]], List[str]]:
        """
        检索与问题相关的表结构。

        Returns:
            tuple:
                schema_context: 表结构上下文
                tables: 检索到的表信息
                databases: 涉及的数据库名称
        """

        effective_top_k = (
            top_k if top_k is not None else self.top_k
        )

        # 构建表结构上下文
        schema_context, databases = (
            self.retrieval.build_schema_context(
                question=question,
                top_k=effective_top_k
            )
        )

        # 检索相关表
        tables = self.retrieval.search(
            question=question,
            top_k=effective_top_k
        )

        databases = databases or []
        tables = tables or []

        print(f"检索到的数据库: {databases}")
        print(f"检索到的表数量: {len(tables)}")

        return schema_context or "", tables, databases

    def _build_prompt(
        self,
        question: str,
        schema_context: str
    ) -> Tuple[str, str, List[Dict[str, str]]]:
        """
        构建 Text2SQL Prompt。

        Returns:
            tuple:
                system_prompt
                user_prompt
                messages
        """

        system_prompt = PromptTemplates.TEXT2SQL_SYSTEM

        user_prompt = PromptTemplates.text2sql_user(
            question=question,
            schema_context=schema_context
        )

        messages = PromptTemplates.text2sql_messages(
            question=question,
            schema_context=schema_context,
            system_prompt=system_prompt
        )

        return system_prompt, user_prompt, messages

    def _call_llm(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ) -> Dict[str, Any]:
        """
        调用 LLM 生成 SQL。
        """

        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )

        return {
            "content": response.content,
            "model": response.model,
            "usage": response.usage
        }

    def _extract_sql(self, content: str) -> str:
        """
        从 LLM 响应中提取 SQL。

        统一使用 SQLValidator 中已有的 SQL 提取方法，
        避免在 Agent 中重复实现 SQL 提取逻辑。
        """

        return SQLValidator.extract_sql(content or "")

    def generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ) -> Dict[str, Any]:
        """
        生成 SQL。

        Returns:
            Dict:
                question: 用户问题
                sql: 提取后的 SQL
                sql_raw: LLM 原始响应
                schema_context: 检索到的表结构上下文
                tables: 检索到的表信息
                databases: 涉及的数据库
                primary_database: 默认主数据库
                model: 模型名称
                usage: Token 使用情况
                prompts: Prompt 信息
        """

        if not question or not question.strip():
            raise ValueError("question 不能为空")

        # 1. 检索相关表结构
        schema_context, tables, databases = (
            self._retrieve_tables(
                question=question,
                top_k=top_k
            )
        )

        # 2. 构建 Prompt
        system_prompt, user_prompt, messages = (
            self._build_prompt(
                question=question,
                schema_context=schema_context
            )
        )

        # 3. 调用 LLM
        llm_response = self._call_llm(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )

        # 4. 提取 SQL
        sql_raw = llm_response.get("content") or ""
        sql = self._extract_sql(sql_raw)

        # 5. 返回完整生成结果
        return {
            "question": question,
            "sql": sql,
            "sql_raw": sql_raw,
            "schema_context": schema_context,
            "tables": tables,
            "databases": databases,
            "primary_database": (
                databases[0] if databases else None
            ),
            "model": llm_response.get("model"),
            "usage": llm_response.get("usage"),
            "prompts": {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "messages": messages
            }
        }

    def stream_generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ):
        """
        流式生成 SQL。

        注意：
        该方法仅对 LLM SQL 生成阶段进行流式输出，
        不代表整个 LangGraph 工作流均采用流式执行。
        """

        if not question or not question.strip():
            raise ValueError("question 不能为空")

        # 1. 检索表结构
        schema_context, _, _ = self._retrieve_tables(
            question=question,
            top_k=top_k
        )

        # 2. 构建 Prompt
        _, _, messages = self._build_prompt(
            question=question,
            schema_context=schema_context
        )

        # 3. 流式调用 LLM
        for chunk in self.llm.stream_chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        ):
            yield chunk

    def get_prompt_info(
        self,
        question: str,
        top_k: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        获取 Prompt 信息。

        不调用 LLM，主要用于调试和 Prompt 预览。
        """

        if not question or not question.strip():
            raise ValueError("question 不能为空")

        # 1. 检索表结构
        schema_context, tables, databases = (
            self._retrieve_tables(
                question=question,
                top_k=top_k
            )
        )

        # 2. 构建 Prompt
        system_prompt, user_prompt, messages = (
            self._build_prompt(
                question=question,
                schema_context=schema_context
            )
        )

        return {
            "question": question,
            "schema_context": schema_context,
            "tables": tables,
            "databases": databases,
            "primary_database": (
                databases[0] if databases else None
            ),
            "prompts": {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "messages": messages
            }
        }
EOF
```

3. 修改后的接口说明

保留原有三个对外方法：

| 方法                    | 功能                        | 是否调用 LLM |
| ----------------------- | --------------------------- | ------------ |
| `generate_sql()`        | 检索、构建 Prompt、生成 SQL | 是           |
| `stream_generate_sql()` | 流式生成 SQL                | 是           |
| `get_prompt_info()`     | 获取检索结果及 Prompt       | 否           |

其中，`generate_sql()` 返回的 `schema_context` 是后续修复流程的重要输入。

当前第 4.2 节的 `generate_sql_node()` 可以继续使用原来的调用方式：

```python
result = pipeline.agent.generate_sql(
    question=state["question"],
    top_k=state.get("top_k", 5),
    temperature=state.get("temperature", 0.3),
    max_tokens=state.get("max_tokens", 2000)
)
```

不需要改变 Agent 的调用参数。

需要注意：以上代码使用 `apps.rag.retrieval_service_2` 作为 RetrievalService 的包路径。如果项目中该文件实际位于其他目录，应按照实际文件位置调整这一条 import，不要通过增加多个 `sys.path` 路径来掩盖目录结构问题。

#### 4.4.2 重构 `prompt_templates.py`

1. 修改说明

Prompt 是 Text2SQL 生成和 SQL 修复的重要约束条件。

原 Prompt 已经提出只使用表结构中的字段，但约束还不够明确，且 SQL 修复 Prompt 没有携带完整的表结构上下文。

主要修改如下：

**（1）移除具体数据库名称硬编码**

原 Prompt 中存在：

```text
bfpms_prod: 项目管理数据库
smp: 企业管理系统数据库
```

这种写法会导致模型将特定数据库名称和业务含义当作固定规则。

修改后不再在系统 Prompt 中指定数据库名称，而是以实际检索到的 `schema_context` 为准。

**（2）强化表和字段约束**

明确要求：

- 只能使用检索结果中出现的数据库、表和字段。
- 不允许自行推测或创造字段名。
- 不允许因为字段含义相似，就直接替换成不存在的字段。
- 表关联必须使用实际存在的关联字段。
- 如果检索结果不足以支持查询，不应虚构表结构。

**（3）SQL 修复 Prompt 必须携带 schema_context**

SQL 修复不能只依赖 SQL 和错误信息。

例如：

```text
错误 SQL：
SELECT pm_id FROM project

错误信息：
Unknown column 'pm_id' in 'field list'
```

如果没有表结构上下文，模型只能猜测 `pm_id` 对应哪个字段。

修改后，修复消息同时携带：

1. 原始 SQL。
2. SQL 校验错误。
3. 原始检索到的数据库表结构。

这样修复模型可以根据真实字段定义进行修改。

**（4）保持方法兼容性**

`fix_sql_messages()` 新增可选参数 `schema_context`，原有调用方式仍然有效：

```python
PromptTemplates.fix_sql_messages(
    sql=sql,
    error=error
)
```

后续 SQLRepairAgent 应传入 `schema_context`：

```python
PromptTemplates.fix_sql_messages(
    sql=sql,
    error=error,
    schema_context=schema_context
)
```

2. 修改后的完整代码

文件路径：`/data/chatbi/apps/service/prompt_templates.py`

```python
# -*- coding: utf-8 -*-
"""
Prompt 模板管理

统一管理：
1. Text2SQL SQL 生成 Prompt
2. SQL 修复 Prompt
3. SQL 解释 Prompt
"""

from typing import Optional, List, Dict


class PromptTemplates:
    """Prompt 模板集合"""

    # =====================================================
    # 1. Text2SQL 系统提示词
    # =====================================================

    TEXT2SQL_SYSTEM = """你是一个专业的 Text2SQL 助手。

你的任务是根据用户的问题和提供的数据库表结构，
生成符合 MySQL 语法的 SQL 查询语句。

## 一、核心规则

1. 只生成 SQL 语句，不要输出额外解释。
2. 必须以提供的数据库表结构作为 SQL 生成依据。
3. 只能使用表结构中实际存在的数据库、表名和字段名。
4. 严禁猜测、虚构或自行创造表名和字段名。
5. 不允许仅根据字段含义相似就擅自替换字段。
6. 表关联必须使用表结构中真实存在的关联字段。
7. 不得引用未提供表结构的表或字段。
8. 如果用户问题无法通过当前提供的表结构实现，
   不要虚构表名或字段名。

## 二、SQL 语法要求

1. SQL 必须符合 MySQL 语法。
2. 表名和字段名应根据实际情况使用反引号包裹。
3. 字符串条件应使用正确的引号。
4. 聚合查询应正确使用 GROUP BY。
5. 使用 JOIN 时必须提供合理且真实存在的关联条件。
6. 使用子查询时必须保证字段引用有效。
7. 不得使用数据库表结构中不存在的字段。

## 三、输出格式

1. SQL 必须使用 ```sql 代码块包裹。
2. 不要输出 SQL 之外的说明。
3. 不要输出虚构的表结构。
4. 不要擅自修改用户原始查询意图。

## 四、重要约束

提供的数据库表结构是生成 SQL 的唯一结构依据。

即使你熟悉某种业务系统，也不能根据经验补充
当前表结构中没有提供的表名和字段名。"""

    # =====================================================
    # 2. Text2SQL 用户提示词
    # =====================================================

    TEXT2SQL_USER = """用户问题：

{question}

可用的数据库表结构：

{schema_context}

请根据以上表结构生成能够回答用户问题的 MySQL SQL 查询语句。

要求：

1. 只能使用上述表结构中实际存在的数据库、表和字段。
2. 不允许猜测或虚构字段名。
3. 不允许引用未提供的表。
4. 表关联必须使用真实存在的字段。
5. 只输出 SQL 代码，并使用 ```sql 代码块包裹。
6. 不要添加额外解释。"""

    # =====================================================
    # 3. SQL 修复系统提示词
    # =====================================================

    SQL_FIX_SYSTEM = """你是一个专业的 SQL 修复专家。

你的任务是根据原始 SQL、SQL 校验错误信息和数据库表结构，
修复 SQL 中存在的问题，使 SQL 符合 MySQL 语法，
并且只引用实际存在的数据库表和字段。

## 一、修复原则

1. 保持原 SQL 的查询意图不变。
2. 优先修复导致校验失败的具体问题。
3. 只允许使用提供的数据库表结构中存在的表和字段。
4. 严禁猜测、虚构或创造字段名。
5. 不允许将不存在的字段替换为未经表结构确认的字段。
6. 不要随意删除原 SQL 中与查询意图有关的条件。
7. 不要无故改变原 SQL 的查询范围和关联关系。
8. 修复后的 SQL 必须符合 MySQL 语法。

## 二、常见错误处理

1. Unknown column：
   根据表结构查找真实存在的字段，
   修正错误的字段引用。

2. Table doesn't exist：
   根据提供的表结构查找真实存在的表名，
   修正错误的表引用。

3. SQL syntax error：
   检查 SQL 语法、括号、关键字和表达式。

4. Unknown database：
   检查 SQL 中使用的数据库名称是否存在于
   提供的数据库上下文中。

5. JOIN 错误：
   检查关联表及关联字段是否真实存在，
   修正不正确的关联条件。

## 三、修复要求

1. 必须同时参考原始 SQL、错误信息和表结构。
2. 不要忽略 SQL 校验错误。
3. 如果错误信息与表结构不一致，以实际提供的表结构为准。
4. 如果现有表结构不足以修复 SQL，不得虚构字段。
5. 尽可能只修改存在问题的 SQL 部分。
6. 不要改变原 SQL 的业务查询意图。

## 四、输出格式

只输出修复后的 SQL，并使用 ```sql 代码块包裹。

不要输出修改说明、原因分析或其他解释。"""

    # =====================================================
    # 4. SQL 解释系统提示词
    # =====================================================

    SQL_EXPLAIN_SYSTEM = """你是一个 SQL 解释专家。

请使用通俗易懂的中文解释 SQL 语句的含义。

要求：

1. 说明 SQL 查询的目的。
2. 解释主要查询字段和过滤条件。
3. 解释聚合函数和 GROUP BY 的作用。
4. 如果存在 JOIN，说明表之间的关联关系。
5. 如果存在子查询，说明子查询的作用。
6. 不要擅自推断 SQL 中没有体现的业务含义。"""

    # =====================================================
    # 5. Text2SQL Prompt 构建方法
    # =====================================================

    @classmethod
    def text2sql_user(
        cls,
        question: str,
        schema_context: str
    ) -> str:
        """构建 Text2SQL 用户提示词"""

        return cls.TEXT2SQL_USER.format(
            question=question,
            schema_context=schema_context or "未检索到可用的表结构"
        )

    @classmethod
    def text2sql_messages(
        cls,
        question: str,
        schema_context: str,
        system_prompt: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """构建 Text2SQL 完整消息列表"""

        system = system_prompt or cls.TEXT2SQL_SYSTEM

        user = cls.text2sql_user(
            question=question,
            schema_context=schema_context
        )

        return [
            {
                "role": "system",
                "content": system
            },
            {
                "role": "user",
                "content": user
            }
        ]

    # =====================================================
    # 6. SQL 修复 Prompt 构建方法
    # =====================================================

    @classmethod
    def fix_sql_messages(
        cls,
        sql: str,
        error: Optional[str] = None,
        schema_context: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """
        构建 SQL 修复消息。

        Args:
            sql: 原始 SQL
            error: SQL 校验错误信息
            schema_context: 原始检索到的数据库表结构

        Returns:
            SQL 修复消息列表
        """

        content = f"""原始 SQL：

```sql
{sql}
```"""

        if error:
            content += f"""

SQL 校验错误信息：

{error}
"""

        if schema_context:
            content += f"""

数据库表结构上下文：

{schema_context}
"""

        content += """

请根据原始 SQL、校验错误和数据库表结构修复 SQL。

必须遵守以下要求：

1. 保持原始查询意图。
2. 只使用表结构中实际存在的表和字段。
3. 不得猜测或虚构字段名。
4. 优先修复校验错误指出的问题。
5. 只输出修复后的 SQL 代码。
6. 使用 ```sql 代码块包裹 SQL。
7. 不要添加额外解释。
"""

        return [
            {
                "role": "system",
                "content": cls.SQL_FIX_SYSTEM
            },
            {
                "role": "user",
                "content": content
            }
        ]

    # =====================================================
    # 7. SQL 解释 Prompt 构建方法
    # =====================================================

    @classmethod
    def explain_sql_messages(
        cls,
        sql: str
    ) -> List[Dict[str, str]]:
        """构建 SQL 解释消息"""

        return [
            {
                "role": "system",
                "content": cls.SQL_EXPLAIN_SYSTEM
            },
            {
                "role": "user",
                "content": (
                    f"请解释以下 SQL：\n"
                    f"```sql\n{sql}\n```"
                )
            }
        ]
```

#### 4.4.3 Agent 与工作流的接口关系

完成本节修改后，各模块之间的调用关系如下：

```mermaid
flowchart TD
    A[用户问题] --> B[Text2SQLAgent]
    B --> C[RetrievalService]
    C --> D[schema_context]
    D --> E[PromptTemplates]
    E --> F[LLM]
    F --> G[提取 SQL]
    G --> H[返回 SQL 和 schema_context]
    H --> I[LangGraph validate 节点]
    I --> J{SQL 是否有效}
    J -->|是| K[根据 execute 决定是否执行]
    J -->|否| L[SQLRepairAgent]
    D --> L
    L --> M[修复 SQL]
    M --> I
```

说明：

1. Text2SQLAgent 检索到的 `schema_context` 随 SQL 生成结果返回。
2. LangGraph 的 `generate_sql_node()` 将 `schema_context` 写入工作流状态。
3. `validate_sql_node()` 负责校验 SQL。
4. SQL 校验失败后，`repair_sql_node()` 从工作流状态中获取原始 `schema_context`。
5. SQLRepairAgent 将 SQL、错误信息和 `schema_context` 一并传入修复 Prompt。
6. 修复完成后重新进入 `validate_sql_node()`，而不是直接执行 SQL。

**注意：** 上图表达的是模块之间的职责和数据关系。具体修复次数限制、修复失败终止和执行路由仍以第 4.2 节的工作流实现为准。

#### 4.4.4 与后续章节的接口约定

本节完成后，需要保持以下接口约定。

1. Text2SQLAgent 与 Pipeline

Pipeline 继续通过以下接口生成 SQL：

```python
result = self.agent.generate_sql(
    question=question,
    top_k=top_k,
    temperature=temperature,
    max_tokens=max_tokens
)
```

Agent 返回的结果必须包含：

```python
{
    "question": question,
    "sql": sql,
    "sql_raw": sql_raw,
    "schema_context": schema_context,
    "tables": tables,
    "databases": databases,
    "primary_database": primary_database,
    "model": model,
    "usage": usage,
    "prompts": prompts
}
```

其中 `schema_context` 是后续修复流程的重要数据，不能在 Pipeline 或 Graph 节点中丢弃。

2. Text2SQLAgent 与 LangGraph

第 4.2 节的 `generate_sql_node()` 应继续将 Agent 返回的 `schema_context` 写入工作流状态：

```python
return {
    "sql": result.get("sql"),
    "sql_raw": result.get("sql_raw"),
    "tables": result.get("tables", []),
    "databases": databases,
    "primary_database": primary_database,
    "schema_context": result.get("schema_context", ""),
    "model": result.get("model"),
    "usage": result.get("usage"),
    "current_step": "generate_sql",
    "error": None
}
```

3. SQLRepairAgent 与 PromptTemplates

本节已经为 `PromptTemplates.fix_sql_messages()` 增加了 `schema_context` 参数。

因此，第 4.5 节必须同步调整 `SQLRepairAgent.repair_sql()`，使其能够接收并传递该参数。

预期接口：

```python
repair_result = pipeline.repair_agent.repair_sql(
    sql=state.get("sql") or "",
    error=error,
    schema_context=state.get("schema_context", "")
)
```

SQLRepairAgent 内部应调用：

```python
messages = PromptTemplates.fix_sql_messages(
    sql=sql,
    error=error,
    schema_context=schema_context
)
```

如果第 4.5 节仍然使用不支持 `schema_context` 的旧接口，则第 4.2 节的修复节点与 Repair Agent 将无法正常衔接。

4. 数据库名称的确定

Agent 返回的 `primary_database` 目前取检索结果中的第一个数据库：

```python
"primary_database": databases[0] if databases else None
```

这只是 Agent 提供的候选值，不应将其视为最终数据库选择结果。

最终数据库选择仍由第 4.2 节工作流中的数据库选择逻辑负责：

```python
primary_database = pipeline._pick_primary_db(
    databases=databases,
    explicit_db=state.get("db_name")
)
```

这样可以保留显式指定数据库的优先级，避免仅凭检索结果顺序确定执行数据库。

### 4.5 SQL Repair 重构

SQL Repair Agent 负责根据 SQL 验证错误和检索到的数据库表结构，对生成的 SQL 进行修复。经过前面 4.2 节的工作流重构，SQL 修复已经纳入 LangGraph 的执行流程，因此本节需要进一步明确 SQL Repair Agent 与工作流之间的职责边界。

本节重构遵循以下原则：

1. SQL Repair Agent 只负责单次 SQL 修复，不负责多轮重试。
2. 修复 Prompt 必须包含原始 SQL、验证错误信息和 `schema_context`，使 LLM 能够依据实际表结构修复 SQL。
3. SQL Repair Agent 可以对修复结果进行 SQL 语法验证，但不负责数据库最终验证。
4. 修复后的 SQL 必须重新进入工作流的 `validate_sql_node`，由该节点完成最终验证。
5. 修复次数、修复循环和终止条件由 LangGraph 工作流统一控制。
6. 修复历史由工作流状态统一维护，记录每次修复前的 SQL、错误信息、修复后的 SQL、语法验证结果和重新验证结果。

通过上述调整，Text2SQL Agent、SQL Repair Agent 和 LangGraph 工作流形成明确的职责分工，避免 Agent 内部重试与工作流重试产生重复控制。

#### 4.5.1 SQL Repair Agent 重构目标

原 SQLRepairAgent 存在以下问题：

| 序号 | 原有问题                                                     | 修改方案                                                |
| ---- | ------------------------------------------------------------ | ------------------------------------------------------- |
| 1    | `_build_repair_prompt()` 接收 `schema_context`，但没有传给 `fix_sql_messages()` | 将 `schema_context` 传入 Prompt 模板                    |
| 2    | `repair_sql()` 不接收 `schema_context`                       | 增加 `schema_context` 参数，与 4.2 节工作流调用保持一致 |
| 3    | `repair_with_retry()` 在 Agent 内部循环修复                  | 删除内部重试，由 LangGraph 控制修复次数                 |
| 4    | Agent 根据语法验证结果决定是否结束重试                       | 语法验证只作为辅助信息，最终结果以工作流验证节点为准    |
| 5    | 修复历史只记录 Agent 内部的语法验证结果                      | 由工作流记录修复前后 SQL 和重新验证结果                 |
| 6    | 修复结果为空时缺少明确的终止处理                             | 返回明确的修复失败状态，阻止工作流继续校验旧 SQL        |
| 7    | 返回字段 `is_valid` 容易与工作流的 `is_valid` 混淆           | 改为 `syntax_valid`，明确表示语法验证结果               |

1. SQL Repair Agent 的职责

重构后的 SQLRepairAgent 负责：

- 接收需要修复的 SQL。
- 接收 SQL 验证节点返回的错误信息。
- 接收 Text2SQL Agent 检索到的 `schema_context`。
- 构建 SQL 修复 Prompt。
- 调用 LLM 生成修复后的 SQL。
- 提取 SQL 并进行语法验证。
- 返回修复结果和语法验证信息。

SQLRepairAgent 不再负责：

- 多轮修复和重试控制。
- 数据库连接。
- SQL 执行。
- SQL 最终数据库验证。
- 判断工作流是否继续修复。

2. 工作流负责修复循环

4.2 节已经通过 LangGraph 实现了 SQL 验证、修复和重新验证的循环。

修复流程如下：

```mermaid
flowchart TD
    A[validate_sql_node] --> B{验证是否通过}
    B -->|通过| C[execute_sql_node 或 END]
    B -->|未通过且允许修复| D[repair_sql_node]
    D --> E[SQLRepairAgent 单次修复]
    E --> F{修复结果是否有效}
    F -->|修复成功| A
    F -->|修复失败| G[END]
    B -->|不允许修复或达到最大次数| G
    C --> G
```

每次执行 `repair_sql_node` 时，SQLRepairAgent 只调用一次 LLM。修复完成后，工作流重新执行 `validate_sql_node`，根据验证结果决定是否继续修复。

这样可以确保实际修复次数由 LangGraph 的 `repair_attempts` 和 `max_repair_attempts` 统一控制。

#### 4.5.2 修改 SQL 修复 Prompt

4.4 节已经在 `PromptTemplates` 中实现了 SQL 修复 Prompt，包括 `SQL_FIX_SYSTEM` 和 `fix_sql_messages()` 方法。

其中，`fix_sql_messages()` 已经支持接收 `schema_context` 参数，并将数据库表结构加入 User Prompt。因此，本节不需要重新设计 SQL 修复 Prompt，只需要在现有实现基础上完善缺少表结构时的处理规则，并进一步明确 SQL 修复约束。

SQL 修复 Prompt 需要包含以下信息：

1. 原始 SQL：需要修复的 SQL 语句。
2. SQL 校验错误信息：由工作流 `validate_sql_node` 返回的错误信息。
3. 数据库表结构上下文：由 4.4 节 Text2SQL Agent 检索得到的 `schema_context`。

其中，数据库表结构是修复 SQL 的重要依据。LLM 必须优先根据实际表结构修复字段、表名和关联关系，不能根据经验猜测数据库对象。

1. 修改 SQL_FIX_SYSTEM

在 `apps/service/prompt_templates.py` 中，将原有的 `SQL_FIX_SYSTEM` 替换为：

```python
SQL_FIX_SYSTEM = """你是一个专业的 SQL 修复专家。

你的任务是根据原始 SQL、SQL 校验错误信息和数据库表结构，
修复 SQL 中存在的问题，使 SQL 符合 MySQL 语法，
并且只引用实际存在的数据库表和字段。

## 一、修复原则

1. 保持原 SQL 的查询意图不变。
2. 优先修复导致校验失败的具体问题。
3. 只允许使用提供的数据库表结构中存在的表和字段。
4. 严禁猜测、虚构或创造字段名。
5. 不允许将不存在的字段替换为未经表结构确认的字段。
6. 不要随意删除原 SQL 中与查询意图有关的条件。
7. 不要无故改变原 SQL 的查询范围和关联关系。
8. 修复后的 SQL 必须符合 MySQL 语法。
9. 必须同时参考原始 SQL、校验错误和数据库表结构。
10. 如果缺少必要的表结构信息，不得根据经验猜测表名、字段名或关联关系。

## 二、常见错误处理

1. Unknown column：
   根据表结构查找真实存在的字段，
   修正错误的字段引用。

2. Table doesn't exist：
   根据提供的表结构查找真实存在的表名，
   修正错误的表引用。

3. SQL syntax error：
   检查 SQL 语法、括号、关键字和表达式。

4. Unknown database：
   检查 SQL 中使用的数据库名称是否存在于
   提供的数据库上下文中。

5. JOIN 错误：
   检查关联表及关联字段是否真实存在，
   修正不正确的关联条件。

6. GROUP BY 错误：
   检查 SELECT 中的非聚合字段是否符合
   MySQL 的 GROUP BY 规则。

## 三、修复要求

1. 不要忽略 SQL 校验错误。
2. 如果错误信息与表结构不一致，以实际提供的表结构为准。
3. 如果现有表结构不足以修复 SQL，不得虚构字段或表名。
4. 尽可能只修改存在问题的 SQL 部分。
5. 不要改变原 SQL 的业务查询意图。
6. 不得为了消除错误而随意删除查询条件、关联条件或统计字段。
7. 不得将语法修复结果直接视为数据库验证通过。

## 四、输出格式

1. 只输出修复后的 SQL。
2. 使用 ```sql 代码块包裹 SQL。
3. 不要输出修改说明、原因分析或其他解释。
4. 如果无法依据现有表结构可靠地修复 SQL，不得编造 SQL。
"""
```

2. 修改 fix_sql_messages()

原有 `fix_sql_messages()` 已经支持 `schema_context`，因此保留方法签名，只完善缺少表结构时的提示。

将原方法替换为：

```python
	@classmethod
    def fix_sql_messages(
        cls,
        sql: str,
        error: Optional[str] = None,
        schema_context: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """
        构建 SQL 修复消息。

        Args:
            sql: 原始 SQL
            error: SQL 校验错误信息
            schema_context: 原始检索到的数据库表结构

        Returns:
            SQL 修复消息列表
        """

        # 1. 原始 SQL
        content = f"""原始 SQL：

```sql
{sql}
```"""

        # 2. SQL 校验错误
        if error and error.strip():
            content += f"""

SQL 校验错误信息：

{error}
"""
        else:
            content += """

注意：当前没有提供明确的 SQL 校验错误信息，
请检查原始 SQL 中是否存在可以确定的问题。
"""

        # 3. 数据库表结构
        if schema_context and schema_context.strip():
            content += f"""

数据库表结构上下文：

{schema_context}

请严格根据以上表结构修复 SQL。
"""
        else:
            content += """

数据库表结构上下文：

当前没有提供可用的数据库表结构。

重要约束：
1. 不得猜测或虚构数据库名称、表名和字段名。
2. 不得根据字段含义相似就擅自替换字段。
3. 如果修复依赖缺失的表结构信息，不得编造修复结果。
"""

        # 4. SQL 修复要求
        content += """

请根据原始 SQL、SQL 校验错误信息和数据库表结构修复 SQL。

必须遵守以下要求：

1. 保持原始查询意图。
2. 只使用表结构中实际存在的表和字段。
3. 不得猜测或虚构字段名、表名和关联关系。
4. 优先修复校验错误指出的问题。
5. 尽可能只修改存在问题的 SQL 部分。
6. 只输出修复后的 SQL 代码。
7. 使用 ```sql 代码块包裹 SQL。
8. 不要添加额外解释。
"""

        return [
            {
                "role": "system",
                "content": cls.SQL_FIX_SYSTEM
            },
            {
                "role": "user",
                "content": content
            }
        ]
```

3. 与 SQLRepairAgent 的接口关系

修改后，`SQLRepairAgent._build_repair_prompt()` 应当调用该方法：

```python
def _build_repair_prompt(
    self,
    sql: str,
    error: str,
    schema_context: Optional[str] = None
) -> List[Dict[str, str]]:
    """构建包含数据库表结构的 SQL 修复 Prompt"""

    return PromptTemplates.fix_sql_messages(
        sql=sql,
        error=error,
        schema_context=schema_context
    )
```

`repair_sql()` 则负责将工作流传入的 `schema_context` 继续传递：

```python
messages = self._build_repair_prompt(
    sql=sql,
    error=error,
    schema_context=schema_context
)
```

这样，4.4 节 Text2SQL Agent 检索到的数据库表结构就可以传递到 4.5 节 SQL Repair Agent 的修复 Prompt 中。

完整的数据传递关系为：

```text
Text2SQLAgent.generate_sql()
        |
        | schema_context
        v
generate_sql_node
        |
        v
ChatBIState.schema_context
        |
        v
repair_sql_node
        |
        | schema_context
        v
SQLRepairAgent.repair_sql()
        |
        v
_build_repair_prompt()
        |
        v
PromptTemplates.fix_sql_messages()
        |
        v
LLM SQL 修复
```

修改后的完整内容如下

```python

# -*- coding: utf-8 -*-
"""
Prompt 模板管理

统一管理：
1. Text2SQL SQL 生成 Prompt
2. SQL 修复 Prompt
3. SQL 解释 Prompt
"""

from typing import Optional, List, Dict


class PromptTemplates:
    """Prompt 模板集合"""

    # =====================================================
    # 1. Text2SQL 系统提示词
    # =====================================================

    TEXT2SQL_SYSTEM = """你是一个专业的 Text2SQL 助手。

你的任务是根据用户的问题和提供的数据库表结构，
生成符合 MySQL 语法的 SQL 查询语句。

## 一、核心规则

1. 只生成 SQL 语句，不要输出额外解释。
2. 必须以提供的数据库表结构作为 SQL 生成依据。
3. 只能使用表结构中实际存在的数据库、表名和字段名。
4. 严禁猜测、虚构或自行创造表名和字段名。
5. 不允许仅根据字段含义相似就擅自替换字段。
6. 表关联必须使用表结构中真实存在的关联字段。
7. 不得引用未提供表结构的表或字段。
8. 如果用户问题无法通过当前提供的表结构实现，
   不要虚构表名或字段名。

## 二、SQL 语法要求

1. SQL 必须符合 MySQL 语法。
2. 表名和字段名应根据实际情况使用反引号包裹。
3. 字符串条件应使用正确的引号。
4. 聚合查询应正确使用 GROUP BY。
5. 使用 JOIN 时必须提供合理且真实存在的关联条件。
6. 使用子查询时必须保证字段引用有效。
7. 不得使用数据库表结构中不存在的字段。

## 三、输出格式

1. SQL 必须使用 ```sql 代码块包裹。
2. 不要输出 SQL 之外的说明。
3. 不要输出虚构的表结构。
4. 不要擅自修改用户原始查询意图。

## 四、重要约束

提供的数据库表结构是生成 SQL 的唯一结构依据。

即使你熟悉某种业务系统，也不能根据经验补充
当前表结构中没有提供的表名和字段名。"""

    # =====================================================
    # 2. Text2SQL 用户提示词
    # =====================================================

    TEXT2SQL_USER = """用户问题：

{question}

可用的数据库表结构：

{schema_context}

请根据以上表结构生成能够回答用户问题的 MySQL SQL 查询语句。

要求：

1. 只能使用上述表结构中实际存在的数据库、表和字段。
2. 不允许猜测或虚构字段名。
3. 不允许引用未提供的表。
4. 表关联必须使用真实存在的字段。
5. 只输出 SQL 代码，并使用 ```sql 代码块包裹。
6. 不要添加额外解释。"""

    # =====================================================
    # 3. SQL 修复系统提示词
    # =====================================================

    SQL_FIX_SYSTEM = """你是一个专业的 SQL 修复专家。

你的任务是根据原始 SQL、SQL 校验错误信息和数据库表结构，
修复 SQL 中存在的问题，使 SQL 符合 MySQL 语法，
并且只引用实际存在的数据库表和字段。

## 一、修复原则

1. 保持原 SQL 的查询意图不变。
2. 优先修复导致校验失败的具体问题。
3. 只允许使用提供的数据库表结构中存在的表和字段。
4. 严禁猜测、虚构或创造字段名。
5. 不允许将不存在的字段替换为未经表结构确认的字段。
6. 不要随意删除原 SQL 中与查询意图有关的条件。
7. 不要无故改变原 SQL 的查询范围和关联关系。
8. 修复后的 SQL 必须符合 MySQL 语法。
9. 必须同时参考原始 SQL、校验错误和数据库表结构。
10. 如果缺少必要的表结构信息，不得根据经验猜测表名、字段名或关联关系。

## 二、常见错误处理

1. Unknown column：
   根据表结构查找真实存在的字段，
   修正错误的字段引用。

2. Table doesn't exist：
   根据提供的表结构查找真实存在的表名，
   修正错误的表引用。

3. SQL syntax error：
   检查 SQL 语法、括号、关键字和表达式。

4. Unknown database：
   检查 SQL 中使用的数据库名称是否存在于
   提供的数据库上下文中。

5. JOIN 错误：
   检查关联表及关联字段是否真实存在，
   修正不正确的关联条件。

6. GROUP BY 错误：
   检查 SELECT 中的非聚合字段是否符合
   MySQL 的 GROUP BY 规则。

## 三、修复要求

1. 不要忽略 SQL 校验错误。
2. 如果错误信息与表结构不一致，以实际提供的表结构为准。
3. 如果现有表结构不足以修复 SQL，不得虚构字段或表名。
4. 尽可能只修改存在问题的 SQL 部分。
5. 不要改变原 SQL 的业务查询意图。
6. 不得为了消除错误而随意删除查询条件、关联条件或统计字段。
7. 不得将语法修复结果直接视为数据库验证通过。

## 四、输出格式

1. 只输出修复后的 SQL。
2. 使用 ```sql 代码块包裹 SQL。
3. 不要输出修改说明、原因分析或其他解释。
4. 如果无法依据现有表结构可靠地修复 SQL，不得编造 SQL。"""

    # =====================================================
    # 4. SQL 解释系统提示词
    # =====================================================

    SQL_EXPLAIN_SYSTEM = """你是一个 SQL 解释专家。

请使用通俗易懂的中文解释 SQL 语句的含义。

要求：

1. 说明 SQL 查询的目的。
2. 解释主要查询字段和过滤条件。
3. 解释聚合函数和 GROUP BY 的作用。
4. 如果存在 JOIN，说明表之间的关联关系。
5. 如果存在子查询，说明子查询的作用。
6. 不要擅自推断 SQL 中没有体现的业务含义。"""

    # =====================================================
    # 5. Text2SQL Prompt 构建方法
    # =====================================================

    @classmethod
    def text2sql_user(
        cls,
        question: str,
        schema_context: str
    ) -> str:
        """构建 Text2SQL 用户提示词"""

        return cls.TEXT2SQL_USER.format(
            question=question,
            schema_context=schema_context or "未检索到可用的表结构"
        )

    @classmethod
    def text2sql_messages(
        cls,
        question: str,
        schema_context: str,
        system_prompt: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """构建 Text2SQL 完整消息列表"""

        system = system_prompt or cls.TEXT2SQL_SYSTEM

        user = cls.text2sql_user(
            question=question,
            schema_context=schema_context
        )

        return [
            {
                "role": "system",
                "content": system
            },
            {
                "role": "user",
                "content": user
            }
        ]

    # =====================================================
    # 6. SQL 修复 Prompt 构建方法
    # =====================================================

    @classmethod
    def fix_sql_messages(
        cls,
        sql: str,
        error: Optional[str] = None,
        schema_context: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """
        构建 SQL 修复消息。

        Args:
            sql: 原始 SQL
            error: SQL 校验错误信息
            schema_context: 原始检索到的数据库表结构

        Returns:
            SQL 修复消息列表
        """

        # 1. 原始 SQL
        content = f"""原始 SQL：

```sql
{sql}
```"""

        # 2. SQL 校验错误
        if error and error.strip():
            content += f"""

SQL 校验错误信息：

{error}
"""
        else:
            content += """

注意：当前没有提供明确的 SQL 校验错误信息，
请检查原始 SQL 中是否存在可以确定的问题。
"""

        # 3. 数据库表结构
        if schema_context and schema_context.strip():
            content += f"""

数据库表结构上下文：

{schema_context}

请严格根据以上表结构修复 SQL。
"""
        else:
            content += """

数据库表结构上下文：

当前没有提供可用的数据库表结构。

重要约束：
1. 不得猜测或虚构数据库名称、表名和字段名。
2. 不得根据字段含义相似就擅自替换字段。
3. 如果修复依赖缺失的表结构信息，不得编造修复结果。
"""

        # 4. SQL 修复要求
        content += """

请根据原始 SQL、SQL 校验错误信息和数据库表结构修复 SQL。

必须遵守以下要求：

1. 保持原始查询意图。
2. 只使用表结构中实际存在的表和字段。
3. 不得猜测或虚构字段名、表名和关联关系。
4. 优先修复校验错误指出的问题。
5. 尽可能只修改存在问题的 SQL 部分。
6. 只输出修复后的 SQL 代码。
7. 使用 ```sql 代码块包裹 SQL。
8. 不要添加额外解释。
"""

        return [
            {
                "role": "system",
                "content": cls.SQL_FIX_SYSTEM
            },
            {
                "role": "user",
                "content": content
            }
        ]

    # =====================================================
    # 7. SQL 解释 Prompt 构建方法
    # =====================================================

    @classmethod
    def explain_sql_messages(
        cls,
        sql: str
    ) -> List[Dict[str, str]]:
        """构建 SQL 解释消息"""

        return [
            {
                "role": "system",
                "content": cls.SQL_EXPLAIN_SYSTEM
            },
            {
                "role": "user",
                "content": (
                    f"请解释以下 SQL：\n"
                    f"```sql\n{sql}\n```"
                )
            }
        ]
```

检查 Prompt 构建结果：

```bash
python - <<'PY'
from apps.service.prompt_templates import PromptTemplates

messages = PromptTemplates.fix_sql_messages(
    sql="SELECT user_name FROM users",
    error="Unknown column 'user_name' in 'field list'",
    schema_context="表 users：字段 id、username、created_at"
)

for message in messages:
    print(f"\n[{message['role']}]")
    print(message["content"])
PY
```

**预期重点检查：**

1. User Prompt 中包含原始 SQL。
2. User Prompt 中包含 `Unknown column` 错误。
3. User Prompt 中包含 `users` 表结构。
4. User Prompt 中不应该出现“当前没有提供可用的数据库表结构”。
5. System Prompt 和 User Prompt 的 SQL 修复要求一致。

#### 4.5.3 重构 sql_repair_agent.py

原 SQLRepairAgent 使用 `repair_with_retry()` 在内部执行多轮修复。这与 4.2 节的 LangGraph 修复循环存在职责重复。

本节删除 `repair_with_retry()`，保留 `repair_sql()` 作为单次修复接口。

文件路径：apps/agent/sql_repair_agent.py

修改后的完整代码如下：

```python
# -*- coding: utf-8 -*-
"""
SQL Repair Agent

根据 SQL、验证错误和数据库表结构调用 LLM 修复 SQL。
只负责单次修复和 SQL 语法验证，不负责工作流重试和数据库验证。
"""

import os
from typing import Optional, Dict, Any, List

from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
from apps.service.prompt_templates import PromptTemplates
from apps.validator.sql_validator import SQLValidator


class SQLRepairAgent:
    """
    SQL 修复 Agent

    职责：
    1. 接收待修复 SQL 和验证错误。
    2. 将数据库表结构加入修复 Prompt。
    3. 调用 LLM 生成修复后的 SQL。
    4. 对修复结果进行 SQL 语法验证。

    不负责：
    1. 数据库连接和 SQL 执行。
    2. SQL 最终数据库验证。
    3. 多轮修复和重试控制。
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        db_config_name: Optional[str] = None,
        **kwargs
    ):
        """初始化 SQL 修复 Agent"""

        print(f"初始化 SQL 修复 Agent: {llm_provider}")

        if api_key is None and llm_provider == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
        elif api_key is None and llm_provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise ValueError(
                f"{llm_provider} API_KEY is required"
            )

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        self.db_config_name = db_config_name

    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL"""

        return SQLValidator.extract_sql(content or "")

    def _build_repair_prompt(
        self,
        sql: str,
        error: str,
        schema_context: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """构建包含数据库表结构的 SQL 修复 Prompt"""

        return PromptTemplates.fix_sql_messages(
            sql=sql,
            error=error,
            schema_context=schema_context
        )

    def _validate_syntax(self, sql: str) -> Dict[str, Any]:
        """
        只进行 SQL 语法验证，不连接数据库。

        注意：
        此结果只代表语法验证结果，不代表数据库最终验证通过。
        """

        validator = SQLValidator()

        return validator.validate_syntax_sqlglot(sql)

    def repair_sql(
        self,
        sql: str,
        error: str,
        schema_context: Optional[str] = None,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        temperature: float = 0.2,
        **kwargs
    ) -> Dict[str, Any]:
        """
        单次 SQL 修复。

        Args:
            sql: 待修复 SQL。
            error: SQL 验证错误信息。
            schema_context: 检索得到的数据库表结构。
            db_name: 当前 SQL 所属数据库名称。
            db_config_name: 数据库配置名称。
            temperature: LLM 温度参数。

        Returns:
            包含修复前 SQL、修复后 SQL、语法验证结果等信息。
        """

        if not sql or not sql.strip():
            return {
                "original_sql": sql or "",
                "fixed_sql": "",
                "full_response": "",
                "syntax_validation": {
                    "valid": False,
                    "errors": ["待修复 SQL 为空"]
                },
                "syntax_valid": False,
                "model": None,
                "usage": None,
                "error": "待修复 SQL 为空"
            }

        if not error:
            error = "SQL 验证失败，请检查 SQL 语法和字段引用"

        # 1. 构建修复 Prompt
        messages = self._build_repair_prompt(
            sql=sql,
            error=error,
            schema_context=schema_context
        )

        # 2. 调用 LLM
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            **kwargs
        )

        # 3. 提取修复后的 SQL
        fixed_sql = self._extract_sql(
            response.content or ""
        )

        # 4. 检查修复结果并进行语法验证
        if not fixed_sql or not fixed_sql.strip():
            validation = {
                "valid": False,
                "errors": ["LLM 未返回有效的 SQL 内容"]
            }
        else:
            validation = self._validate_syntax(fixed_sql)

        syntax_valid = bool(
            validation.get("valid", False)
        )

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": response.content,
            "syntax_validation": validation,
            "syntax_valid": syntax_valid,
            "model": response.model,
            "usage": response.usage,
            "db_name": db_name,
            "db_config_name": (
                db_config_name or self.db_config_name
            )
        }
```

#### 4.5.4 修改工作流`graph.py`中的修复节点

本节在前面 Text2SQLAgent、PromptTemplates 和 SQLRepairAgent 实现的基础上，将 SQL 修复能力集成到 LangGraph 工作流中。

本次调整的重点不是重新实现 SQL 修复逻辑，而是明确 SQLRepairAgent 与 LangGraph 的职责边界，统一两者之间的调用参数和返回结果，并实现 SQL 校验失败后的自动修复与重新校验流程。

**4.5.4.1 设计目标与职责划分**

前面已经实现了 SQLRepairAgent，其主要职责是根据待修复 SQL、数据库校验错误和数据库表结构，调用 LLM 生成修复后的 SQL，并对修复结果进行 SQL 语法验证。

但是，SQLRepairAgent 只负责单次修复，不负责多轮重试，也不负责数据库最终校验。

因此，本节将多轮修复控制交给 LangGraph 工作流，形成以下职责划分。

| 组件           | 主要职责                                                     |
| -------------- | ------------------------------------------------------------ |
| Text2SQLAgent  | 检索数据库表结构、构建 Prompt、调用 LLM 生成 SQL             |
| SQLValidator   | 对 SQL 进行数据库校验，检查表、字段及 SQL 是否符合数据库要求 |
| SQLRepairAgent | 根据 SQL、校验错误和数据库表结构调用 LLM，完成单次 SQL 修复及语法验证 |
| LangGraph      | 控制 SQL 生成、校验、修复和执行的流程，以及修复次数和修复历史 |
| Pipeline       | 初始化各组件、编译工作流，并提供统一的 SQL 执行入口          |

整个修复过程遵循以下原则：

1. SQLRepairAgent 只负责单次修复，不在 Agent 内部实现多轮重试。
2. LangGraph 负责控制修复次数，避免 Agent 和 Workflow 重复管理修复流程。
3. SQLRepairAgent 必须接收 `schema_context`，确保修复 Prompt 能够使用检索到的数据库表结构。
4. SQLRepairAgent 的语法校验结果不能替代 SQLValidator 的数据库校验结果。
5. 每次修复成功后，都必须重新进入数据库校验节点。
6. 只有数据库校验通过且 `execute=True` 时，才允许执行 SQL。

**4.5.4.2 工作流节点调整**

本节继续使用前面设计的四个业务节点：

- `generate_sql_node`：调用 Text2SQLAgent 生成 SQL。
- `validate_sql_node`：调用 SQLValidator 对 SQL 进行数据库校验。
- `repair_sql_node`：调用 SQLRepairAgent 修复 SQL。
- `execute_sql_node`：执行通过数据库校验的 SQL。

同时保留三个路由函数：

- `route_after_generate`：判断 SQL 生成后是否进入校验。
- `route_after_validation`：根据校验结果决定执行、修复或结束。
- `route_after_repair`：判断修复后是否重新校验。

其中，修复节点与数据库校验节点形成循环：

```
validate_sql_node
       |
       | 数据库校验失败
       v
repair_sql_node
       |
       | 修复成功
       v
validate_sql_node
```

修复后的 SQL 必须重新经过数据库校验，不能因为 SQLRepairAgent 返回 `syntax_valid=True` 就直接执行。

**4.5.4.3 修改文件及完整代码**

本次工作流调整集中在一个文件中：apps/workflow/graph.py

修改内容包括：

1. 调整 `repair_sql_node()`，按照 SQLRepairAgent 的实际接口传递参数。
2. 读取 SQLRepairAgent 实际返回的 `fixed_sql`、`syntax_validation` 和 `syntax_valid`。
3. 将每轮修复结果保存到 `repair_history`。
4. 调整 `validate_sql_node()`，将修复后的数据库校验结果回填到最近一轮修复历史。
5. 调整路由函数，确保修复后重新校验，并正确控制最大修复次数。
6. 保留原有 SQL 执行入口，继续使用 Pipeline 的 `_execute_with_limit()`。

修改后的完整代码如下。

**文件：**`apps/workflow/graph.py`

```python

# -*- coding: utf-8 -*-
"""
ChatBI LangGraph 工作流

工作流职责：
1. 调用 Text2SQLAgent 生成 SQL。
2. 调用 SQLValidator 进行数据库校验。
3. 校验失败时，根据配置调用 SQLRepairAgent 修复 SQL。
4. 修复后重新进入数据库校验节点。
5. 校验通过后，根据 execute 参数决定是否执行 SQL。

说明：
- SQLRepairAgent 只负责单次修复和 SQL 语法验证。
- 多轮修复由 LangGraph 工作流控制。
- SQL 最终有效性由 validate_sql_node 负责判断。
"""

from typing import Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState
from apps.validator.sql_validator import SQLValidator


# ============================================================
# 1. SQL 生成节点
# ============================================================

def generate_sql_node(state: ChatBIState) -> dict:
    """
    调用 Text2SQLAgent 生成 SQL。
    """

    pipeline = state["pipeline"]

    question = state["question"]
    top_k = state.get("top_k", 5)
    temperature = state.get("temperature", 0.3)
    max_tokens = state.get("max_tokens", 2000)

    result = pipeline.agent.generate_sql(
        question,
        top_k=top_k,
        temperature=temperature,
        max_tokens=max_tokens
    )

    databases = result.get("databases") or []

    primary_database = pipeline._pick_primary_db(
        databases=databases,
        explicit_db=state.get("db_name")
    )

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables") or [],
        "databases": databases,
        "primary_database": primary_database,
        "schema_context": result.get("schema_context") or "",
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql",
        "error": None,

        # 初始化修复状态
        "repair_attempts": 0,
        "repair_history": [],
        "repair_terminated": False
    }


# ============================================================
# 2. SQL 数据库校验节点
# ============================================================

def validate_sql_node(state: ChatBIState) -> dict:
    """
    对当前 SQL 进行数据库校验。

    execute=False 表示校验阶段不执行 SQL。
    """

    pipeline = state["pipeline"]

    db_config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    db_name = (
        state.get("primary_database")
        or state.get("db_name")
    )

    validator = SQLValidator(db_config_name)

    validation = validator.validate(
        sql=state.get("sql") or "",
        db_name=db_name,
        db_config_name=db_config_name,
        execute=False
    )

    is_valid = bool(validation.get("valid", False))

    errors = validation.get("errors") or []

    if isinstance(errors, str):
        error_message = errors
    elif isinstance(errors, (list, tuple)):
        error_message = "; ".join(
            str(item) for item in errors
        )
    else:
        error_message = str(errors) if errors else ""

    # 如果当前校验是某一轮 SQL 修复后的校验，
    # 将数据库校验结果回填到最近一条修复历史。
    repair_history = list(
        state.get("repair_history") or []
    )

    if repair_history:
        last_record = dict(repair_history[-1])
        last_record["validation"] = validation
        last_record["is_valid"] = is_valid
        repair_history[-1] = last_record

    return {
        "validation": validation,
        "is_valid": is_valid,
        "repair_history": repair_history,
        "current_step": "validate",
        "error": None if is_valid else (
            error_message or "SQL 数据库校验失败"
        )
    }


# ============================================================
# 3. SQL 修复节点
# ============================================================

def repair_sql_node(state: ChatBIState) -> dict:
    """
    调用 SQLRepairAgent 执行单次 SQL 修复。

    SQLRepairAgent 负责：
    - 构建修复 Prompt；
    - 调用 LLM；
    - 提取修复后的 SQL；
    - 执行 SQL 语法验证。

    当前节点负责：
    - 提供 SQL、错误信息和数据库表结构；
    - 记录本次修复结果；
    - 更新修复次数；
    - 判断是否终止修复流程。
    """

    pipeline = state["pipeline"]

    # 当前修复轮次
    attempt = state.get("repair_attempts", 0) + 1

    # 获取最近一次数据库校验结果
    validation = state.get("validation") or {}
    errors = validation.get("errors") or []

    if isinstance(errors, str):
        error_message = errors
    elif isinstance(errors, (list, tuple)):
        error_message = "; ".join(
            str(item) for item in errors
        )
    else:
        error_message = str(errors) if errors else ""

    if not error_message:
        error_message = (
            state.get("error")
            or "SQL 数据库校验失败，请检查 SQL"
        )

    sql = state.get("sql") or ""

    schema_context = (
        state.get("schema_context") or ""
    )

    db_name = (
        state.get("primary_database")
        or state.get("db_name")
    )

    db_config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    # 调用 SQLRepairAgent：只执行单次修复
    repair_result = pipeline.repair_agent.repair_sql(
        sql=sql,
        error=error_message,
        schema_context=schema_context,
        db_name=db_name,
        db_config_name=db_config_name,
        temperature=0.2
    )

    # Agent 应返回字典；接口异常不应被伪装成普通修复失败
    if not isinstance(repair_result, dict):
        raise TypeError(
            "SQLRepairAgent.repair_sql() 必须返回 dict，"
            f"实际返回类型为：{type(repair_result).__name__}"
        )

    fixed_sql = repair_result.get("fixed_sql")

    # 不把非字符串对象强制转换成 SQL 字符串
    if not isinstance(fixed_sql, str):
        fixed_sql = ""

    syntax_validation = (
        repair_result.get("syntax_validation") or {}
    )

    syntax_valid = bool(
        repair_result.get("syntax_valid", False)
    )

    # 记录本轮修复历史
    repair_history = list(
        state.get("repair_history") or []
    )

    repair_history.append({
        "attempt": attempt,
        "original_sql": sql,
        "error": error_message,
        "fixed_sql": fixed_sql,
        "syntax_validation": syntax_validation,
        "syntax_valid": syntax_valid,

        # 数据库校验尚未执行，等待下一次 validate_sql_node 回填
        "validation": None,
        "is_valid": None,

        "model": repair_result.get("model"),
        "usage": repair_result.get("usage"),
        "full_response": repair_result.get("full_response")
    })

    # Agent 未返回 SQL 时，终止修复流程
    repair_terminated = not fixed_sql.strip()

    return {
        # 有修复结果时替换当前 SQL
        # 没有修复结果时保留原 SQL，避免 state 丢失
        "sql": fixed_sql if not repair_terminated else sql,

        "repair_attempts": attempt,
        "repair_history": repair_history,
        "repair_terminated": repair_terminated,

        "current_step": "repair",
        "error": (
            "SQLRepairAgent 未返回修复后的 SQL"
            if repair_terminated
            else None
        )
    }


# ============================================================
# 4. SQL 执行节点
# ============================================================

def execute_sql_node(state: ChatBIState) -> dict:
    """
    执行已经通过数据库校验的 SQL。

    统一使用 Pipeline 的 _execute_with_limit，
    避免工作流绕过 SQL 执行限制。
    """

    pipeline = state["pipeline"]

    # execute=False 时不执行 SQL
    if not state.get("execute", False):
        return {
            "execution": None,
            "current_step": "execute_skipped"
        }

    sql = state.get("sql") or ""

    primary_db = (
        state.get("primary_database")
        or state.get("db_name")
    )

    db_config_name = (
        state.get("db_config_name")
        or pipeline.default_db_config
    )

    if not primary_db:
        raise ValueError(
            "无法确定 SQL 执行数据库，"
            "primary_database 和 db_name 均为空"
        )

    execution = pipeline._execute_with_limit(
        sql=sql,
        db_name=primary_db,
        db_config_name=db_config_name,
        limit=100
    )

    return {
        "execution": execution,
        "current_step": "execute"
    }


# ============================================================
# 5. 路由函数
# ============================================================

def route_after_generate(
    state: ChatBIState
) -> Literal["validate", "__end__"]:
    """
    SQL 生成后的路由。

    do_validate=False：跳过校验和执行，直接结束。
    do_validate=True：进入数据库校验节点。
    """

    if not state.get("do_validate", True):
        return END

    return "validate"


def route_after_validation(
    state: ChatBIState
) -> Literal["execute", "repair", "__end__"]:
    """
    SQL 数据库校验后的路由。

    路由优先级：
    1. 校验通过：根据 execute 决定执行或结束。
    2. 修复已终止：结束。
    3. 未启用修复：结束。
    4. 达到最大修复次数：结束。
    5. 其他情况：进入修复节点。
    """

    # 校验通过
    if state.get("is_valid", False):
        if state.get("execute", False):
            return "execute"

        return END

    # 校验失败，检查是否允许继续修复
    if state.get("repair_terminated", False):
        return END

    if not state.get("repair_enabled", True):
        return END

    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get(
        "max_repair_attempts", 2
    )

    if repair_attempts >= max_repair_attempts:
        return END

    return "repair"


def route_after_repair(
    state: ChatBIState
) -> Literal["validate", "__end__"]:
    """
    SQL 修复后的路由。

    只要 Agent 返回了修复后的 SQL，
    就重新进入数据库校验节点。

    syntax_valid 仅代表 SQL 语法检查结果，
    不代表数据库最终校验结果。
    """

    if state.get("repair_terminated", False):
        return END

    if not state.get("sql"):
        return END

    return "validate"


# ============================================================
# 6. 创建工作流
# ============================================================

def create_workflow():
    """
    创建 ChatBI SQL 生成、校验、修复和执行工作流。

    返回未编译的 StateGraph。
    由 Pipeline 统一调用 compile()。
    """

    workflow = StateGraph(ChatBIState)

    # 注册业务节点
    workflow.add_node(
        "generate_sql",
        generate_sql_node
    )

    workflow.add_node(
        "validate",
        validate_sql_node
    )

    workflow.add_node(
        "repair",
        repair_sql_node
    )

    workflow.add_node(
        "execute",
        execute_sql_node
    )

    # 设置入口
    workflow.set_entry_point("generate_sql")

    # SQL 生成后的条件路由
    workflow.add_conditional_edges(
        "generate_sql",
        route_after_generate,
        {
            "validate": "validate",
            END: END
        }
    )

    # SQL 校验后的条件路由
    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "execute": "execute",
            "repair": "repair",
            END: END
        }
    )

    # SQL 修复后重新校验
    workflow.add_conditional_edges(
        "repair",
        route_after_repair,
        {
            "validate": "validate",
            END: END
        }
    )

    # SQL 执行后结束
    workflow.add_edge("execute", END)

    return workflow
```

**4.5.4.4 SQLRepairAgent 与工作流的数据传递**

本节修改后，SQL 修复过程中的数据传递关系如下。

| 数据                         | 产生位置       | 传递位置                     | 用途                            |
| ---------------------------- | -------------- | ---------------------------- | ------------------------------- |
| `sql`                        | Text2SQLAgent  | Graph State → SQLRepairAgent | 当前待修复 SQL                  |
| `schema_context`             | Text2SQLAgent  | Graph State → SQLRepairAgent | 为修复 Prompt 提供数据库表结构  |
| `validation`                 | SQLValidator   | Graph State → SQLRepairAgent | 提供数据库校验错误              |
| `fixed_sql`                  | SQLRepairAgent | Graph State                  | 替换当前 SQL                    |
| `syntax_validation`          | SQLRepairAgent | `repair_history`             | 记录修复 SQL 的语法校验结果     |
| `syntax_valid`               | SQLRepairAgent | `repair_history`             | 记录语法校验是否通过            |
| `validation`（修复历史中的） | SQLValidator   | `repair_history`             | 记录修复后 SQL 的数据库校验结果 |
| `repair_attempts`            | LangGraph      | Graph State                  | 控制最大修复次数                |

其中，需要特别区分两种校验结果：

**第一种：SQL 语法校验**

由 SQLRepairAgent 内部的 `_validate_syntax()` 完成：

```python
validator = SQLValidator()
return validator.validate_syntax_sqlglot(sql)
```

该校验不连接数据库，只检查 SQL 语法结构。

**第二种：SQL 数据库校验**

由 LangGraph 的 `validate_sql_node()` 完成：

```python
validation = validator.validate(
    sql=state.get("sql") or "",
    db_name=db_name,
    db_config_name=db_config_name,
    execute=False
)
```

该校验用于判断 SQL 是否符合目标数据库的实际情况。

因此，即使 SQLRepairAgent 返回：

```json
{
    "fixed_sql": "SELECT id FROM users",
    "syntax_valid": True,
    "syntax_validation": {
        "valid": True,
        "errors": []
    }
}
```

也必须重新进入 `validate_sql_node()`，不能直接执行。

**4.5.4.5 工作流完整流程图**



```mermaid
flowchart TD
    A([START]) --> B[generate_sql_node]
    B --> C{是否启用数据库校验}
    C -->|否| Z([END])
    C -->|是| D[validate_sql_node]

    D --> E{数据库校验是否通过}

    E -->|通过且 execute=True| F[execute_sql_node]
    F --> Z

    E -->|通过且 execute=False| Z

    E -->|未通过| G{是否允许修复}

    G -->|repair_terminated=True| Z
    G -->|repair_enabled=False| Z
    G -->|达到最大修复次数| Z

    G -->|允许修复| H[repair_sql_node]

    H --> I[SQLRepairAgent.repair_sql]
    I --> J[LLM生成修复SQL]
    J --> K[SQL语法验证]
    K --> L[返回fixed_sql和syntax_validation]

    L --> M{是否返回修复SQL}
    M -->|否| Z
    M -->|是| N[更新SQL及repair_history]

    N --> D
```

该流程图中的 `SQLRepairAgent.repair_sql`、LLM 调用和 SQL 语法验证属于 `repair_sql_node` 内部调用过程，并不是 LangGraph 注册的独立业务节点。

**4.5.4.6 修改后的验证要求**

完成本节代码修改后，需要重点验证以下场景。

| 测试场景                                 | 预期结果                       | 验证重点                  |
| ---------------------------------------- | ------------------------------ | ------------------------- |
| SQL 生成后数据库校验通过，execute=True   | 进入执行节点                   | 正常生成、校验和执行      |
| SQL 生成后数据库校验通过，execute=False  | 直接结束                       | 不执行 SQL                |
| SQL 数据库校验失败，repair_enabled=False | 直接结束                       | 修复开关生效              |
| SQL 数据库校验失败，修复成功             | 修复后重新校验                 | `schema_context` 传递正确 |
| 修复后数据库校验仍然失败                 | 根据最大修复次数继续修复或结束 | 修复次数控制正确          |
| SQLRepairAgent 未返回修复 SQL            | 结束修复流程                   | `repair_terminated` 生效  |
| SQL 语法校验通过，但数据库校验失败       | 继续修复或结束                 | 两种校验结果没有混淆      |

首先进行语法检查：

```bash
cd /data/chatbi

python -m py_compile \
    apps/workflow/graph.py \
    apps/agent/sql_repair_agent.py \
    apps/service/prompt_templates.py
```

这只能证明代码语法正确，不能证明工作流能够正常运行，在该章节后面进行功能验证。

然后运行项目现有的 Pipeline 测试，至少覆盖正常执行路径和 SQL 修复路径。正常 SQL 测试不能代替修复路径测试，因为正常 SQL 可能在第一次数据库校验时就通过，根本不会调用 SQLRepairAgent。

另外，当前 SQLRepairAgent 中使用了：

```bash
validator = SQLValidator()
```

而工作流中使用：

```bash
validator = SQLValidator(db_config_name)
```

需要结合 `SQLValidator` 的实际构造函数确认这两种调用方式均有效。如果不支持无参数构造，需要同步调整 Agent 的语法校验实现。

#### 4.5.5 SQL Repair Agent 与工作流的完整调用关系

**1. 完整处理流程**

当前实现中，SQL 修复是一个由 LangGraph 控制的循环过程：



```mermaid
flowchart TD
    A([START]) --> B[generate_sql_node]
    B --> C{是否启用数据库校验}
    C -->|否| Z([END])
    C -->|是| D[validate_sql_node]

    D --> E{数据库校验是否通过}

    E -->|通过且 execute=True| F[execute_sql_node]
    F --> Z

    E -->|通过且 execute=False| Z

    E -->|未通过| G{是否允许修复}

    G -->|repair_terminated=True| Z
    G -->|repair_enabled=False| Z
    G -->|达到最大修复次数| Z

    G -->|允许修复| H[repair_sql_node]

    H --> I[SQLRepairAgent.repair_sql]
    I --> J[LLM生成修复SQL]
    J --> K[SQLValidator语法校验]
    K --> L[返回fixed_sql和syntax_validation]

    L --> M{是否返回修复SQL}
    M -->|否| Z
    M -->|是| N[更新SQL及repair_history]

    N --> D
```

注意：图中的 `SQLRepairAgent.repair_sql`、LLM 调用和语法校验是 `repair_sql_node` 内部调用的过程，不是 LangGraph 注册的独立节点。`repair_history` 中的数据库校验结果则由 `validate_sql_node` 在下一轮校验时回填。

**2. 各组件职责划分**

| 组件           | 主要职责                                               | 不负责的工作                          |
| -------------- | ------------------------------------------------------ | ------------------------------------- |
| Text2SQLAgent  | 检索数据库结构、构建生成 Prompt、调用 LLM 生成 SQL     | 多轮 SQL 修复                         |
| SQLValidator   | 执行 SQL 校验，提供数据库校验结果                      | 调用 LLM 修复 SQL                     |
| SQLRepairAgent | 根据 SQL、错误信息和表结构进行单次修复，并进行语法验证 | 多轮重试、数据库最终校验              |
| LangGraph      | 控制节点执行顺序、修复次数、修复历史和流程路由         | 直接构建修复 Prompt、直接调用修复 LLM |
| Pipeline       | 初始化各组件、编译工作流、提供统一执行入口             | 替代工作流节点进行修复决策            |

**3. 修复数据传递关系**

整个修复过程中的关键数据传递如下：

| 数据                         | 产生位置       | 传递位置                     | 用途                            |
| ---------------------------- | -------------- | ---------------------------- | ------------------------------- |
| `sql`                        | Text2SQLAgent  | Graph State                  | 当前待校验或待修复 SQL          |
| `schema_context`             | Text2SQLAgent  | Graph State → SQLRepairAgent | 为修复 LLM 提供数据库表结构     |
| `validation`                 | SQLValidator   | Graph State → SQLRepairAgent | 提供数据库校验错误              |
| `fixed_sql`                  | SQLRepairAgent | Graph State                  | 替换当前 SQL                    |
| `syntax_validation`          | SQLRepairAgent | `repair_history`             | 记录修复 SQL 的语法校验结果     |
| `validation`（修复历史中的） | SQLValidator   | `repair_history`             | 记录修复后 SQL 的数据库校验结果 |
| `repair_attempts`            | LangGraph      | Graph State                  | 控制最大修复次数                |

**4. 本节修改后的最终职责边界**

本节修改完成后，整体设计应保持以下原则：

1. SQLRepairAgent 只执行单次修复，不再维护多轮重试循环。
2. 多轮修复统一由 LangGraph 控制，避免 Agent 和 Workflow 两处重复管理修复次数。
3. 修复 Prompt 必须接收 `schema_context`，让 LLM 根据检索到的实际表结构修复 SQL。
4. SQLRepairAgent 的语法校验结果不能替代 SQLValidator 的数据库校验结果。
5. 每次修复成功返回 SQL 后，都必须重新进入数据库校验节点。
6. 每轮修复结果及其后续数据库校验结果都要记录在 `repair_history` 中。
7. SQL 执行只能发生在数据库校验通过且 `execute=True` 的情况下。

#### 4.5.6 修改后的功能测试

本节测试分为四个层次：模块导入、Prompt 构建、Repair Agent 单次修复和工作流集成。

1.检查模块导入

进入项目目录并激活虚拟环境：

```bash
cd /data/chatbi
source venv/bin/activate
```

执行：

```bash
python -c "
from apps.agent.sql_repair_agent import SQLRepairAgent
from apps.service.prompt_templates import PromptTemplates

print('SQLRepairAgent 导入成功')
print('PromptTemplates 导入成功')
"
```

预期结果：

```text
SQLRepairAgent 导入成功
PromptTemplates 导入成功
```

如果出现 `ModuleNotFoundError`，应先检查实际文件位置和包导入路径，不要直接修改业务逻辑来规避导入错误。

2. 验证 Prompt 是否携带 schema_context

执行：

```bash
python -c "
from apps.service.prompt_templates import PromptTemplates

schema_context = '''
数据库：smp

表：dms_hour_project_t
字段：
- pm_id
- status
- project_id
'''

messages = PromptTemplates.fix_sql_messages(
    sql='SELECT pm_name FROM dms_hour_project_t',
    error=\"Unknown column 'pm_name' in 'field list'\",
    schema_context=schema_context
)

print('System Prompt:')
print(messages[0]['content'])

print('=' * 60)
print('User Prompt:')
print(messages[1]['content'])

assert schema_context in messages[1]['content']
assert 'Unknown column' in messages[1]['content']
assert 'dms_hour_project_t' in messages[1]['content']

print('Prompt 验证通过')
"
```

预期结果：

```text
Prompt 验证通过
```

该测试重点检查：

- User Prompt 是否包含原始 SQL。
- User Prompt 是否包含验证错误信息。
- User Prompt 是否包含 `schema_context`。
- System Prompt 是否包含只使用真实表名和字段名的约束。

3. 验证 Repair Agent 的单次修复接口

设置 DeepSeek API Key：

```bash
export DEEPSEEK_API_KEY="你的实际API_KEY"
```

执行：

```bash
python -c "
from apps.agent.sql_repair_agent import SQLRepairAgent

agent = SQLRepairAgent()

schema_context = '''
数据库：smp

表：dms_hour_project_t
字段：
- pm_id
- status
- project_id
'''

result = agent.repair_sql(
    sql='''
    SELECT pm_name, COUNT(*)
    FROM dms_hour_project_t
    WHERE status = 1
    GROUP BY pm_name
    ''',
    error=\"Unknown column 'pm_name' in 'field list'\",
    schema_context=schema_context,
    temperature=0.2
)

print('=' * 60)
print('修复结果')
print('=' * 60)

print('原始 SQL:')
print(result.get('original_sql'))

print('修复后 SQL:')
print(result.get('fixed_sql'))

print('语法验证结果:')
print(result.get('syntax_validation'))

print('语法验证是否通过:')
print(result.get('syntax_valid'))

assert 'fixed_sql' in result
assert 'syntax_valid' in result
assert 'syntax_validation' in result

print('Repair Agent 接口验证通过')
"
```

预期结果应包含：

```text
初始化 SQL 修复 Agent: deepseek
============================================================
修复结果
============================================================
原始 SQL:

    SELECT pm_name, COUNT(*)
    FROM dms_hour_project_t
    WHERE status = 1
    GROUP BY pm_name

修复后 SQL:
SELECT pm_id, COUNT(*)
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id
语法验证结果:
{'valid': True, 'errors': [], 'sql_parsed': 'SELECT pm_id, COUNT(*) FROM dms_hour_project_t WHERE status = 1 GROUP BY pm_id', 'is_select': True, 'is_safe': True}
语法验证是否通过:
True
Repair Agent 接口验证通过
```

注意：由于该测试调用真实 LLM，修复 SQL 的具体内容可能不同。测试通过只能说明调用接口和返回结构正常，不能仅凭语法验证通过就认定 SQL 的业务逻辑正确。

4. 验证工作流与 Repair Agent 的接口兼容性

在完成 4.2 节和本节的同步修改后，执行：

```bash
python -c "
from apps.workflow.pipeline import Text2SQLPipeline
from apps.workflow.graph import create_workflow

pipeline = Text2SQLPipeline()

workflow = create_workflow()
app = workflow.compile()

print('工作流编译成功')
print('节点列表:', list(app.nodes.keys()))

assert hasattr(pipeline, 'repair_agent')
assert callable(pipeline.repair_agent.repair_sql)

print('Repair Agent 接口检查通过')
"
```

预期结果：

```text
初始化检索服务...
Loading weights: 100%|████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6815.81it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
工作流编译成功
节点列表: ['__start__', 'generate_sql', 'validate', 'repair', 'execute']
Repair Agent 接口检查通过
```

该测试验证工作流能够正常编译，且 Pipeline 已经初始化 Repair Agent。它不能证明工作流已经实际执行过修复。

5. 正常 SQL 生成、验证和执行测试

在上述测试通过后，执行正常业务问题：

```bash
python - <<'PY'
from apps.workflow.pipeline import Text2SQLPipeline

pipeline = Text2SQLPipeline(
    max_repair_attempts=3
)

result = pipeline.run(
    question="统计每人项目管理的个数",
    validate=True,
    execute=True,
    auto_repair=True
)

print("=" * 60)
print("执行结果")
print("=" * 60)

for key in (
    "success",
    "sql",
    "is_valid",
    "validation_status",
    "primary_database",
    "repair_attempts",
    "current_step",
    "error",
):
    print(f"{key}: {result.get(key)}")

print("\n执行结果详情:")
print(result.get("execution"))

print("\n修复历史:")
for item in result.get("repair_history", []):
    print("-" * 40)
    print("修复次数:", item.get("attempt"))
    print("原始 SQL:", item.get("original_sql"))
    print("错误信息:", item.get("error"))
    print("修复后 SQL:", item.get("fixed_sql"))
    print("语法验证:", item.get("syntax_validation"))
    print("语法验证是否通过:", item.get("syntax_valid"))
    print("数据库验证:", item.get("validation"))
PY
```

这里使用的是 4.3 节约定的 `repair_enabled` 参数，不再使用原测试中的 `auto_repair`。

如果首次生成 SQL 就通过验证，预期结果可能是：

```text
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6605.76it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
检索到的数据库: ['smp']
检索到的表数量: 5
============================================================
执行结果
============================================================
success: True
sql: SELECT
  pm_id AS user_id,
  COUNT(*) AS project_count
FROM `smp`.`dms_hour_project_t`
WHERE `pm_id` IS NOT NULL
GROUP BY `pm_id`;
is_valid: True
validation_status: passed
primary_database: smp
repair_attempts: 0
current_step: execute
error: None

执行结果详情:
{'success': True, 'columns': ['user_id', 'project_count'], 'rows': [(0, 61)], 'row_count': 1, 'error': None}

修复历史:
```

这表示正常生成、验证和执行流程通过，并不表示 SQL Repair 功能已经被触发。

6. 验证实际修复流程

要验证 SQL Repair 功能，必须让工作流第一次验证失败，并进入 `repair_sql_node`。

建议使用测试环境中的固定 SQL 或 Mock 生成结果，构造一个明确的字段错误。例如：

```sql
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name;
```

假设表结构中只有 `pm_id`，没有 `pm_name`，那么第一次验证应当失败。

预期流程：

```text
generate_sql_node
    |
    v
validate_sql_node
    |
    | Unknown column
    v
repair_sql_node
    |
    | 调用 SQLRepairAgent
    | 传入 schema_context
    v
生成修复后的 SQL
    |
    v
validate_sql_node
    |
    | 重新验证通过
    v
execute_sql_node
```

预期结果应满足：

- `repair_attempts` 大于等于 1。
- `repair_history` 中存在修复记录。
- 修复记录包含原始 SQL 和错误信息。
- 修复记录包含修复后的 SQL。
- 修复记录包含 `syntax_validation`。
- 修复记录中的 `validation` 包含修复后的数据库验证结果。
- 最终 SQL 通过工作流验证后，才允许进入执行节点。

如果修复后的 SQL 仍然验证失败，则工作流应根据 `max_repair_attempts` 决定是否再次修复。

7. 验证修复失败和最大次数限制

还需要覆盖以下情况：

| 测试场景             | 预期结果                                 |
| -------------------- | ---------------------------------------- |
| LLM 返回空 SQL       | `repair_terminated=True`，工作流结束     |
| 修复 SQL 语法错误    | 记录语法错误，重新验证后按工作流路由处理 |
| 修复后数据库验证失败 | 记录本次验证结果，允许时进入下一轮修复   |
| 达到最大修复次数     | 工作流结束，不再调用 Repair Agent        |
| 禁止自动修复         | 不进入 `repair_sql_node`                 |

上述场景最好使用 Mock 固定 LLM 返回结果和验证结果，避免真实 LLM 输出随机性影响测试。

以上6个场景的测试文件（`data/chatbi/tests/test_sql_repair_workflow.py`）如下

```python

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

import os
import sys

# 获取项目根目录：/data/chatbi
PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

# 将项目根目录加入 Python 模块搜索路径
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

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

运行命令

```bash
python -m py_compile tests/test_sql_repair_workflow.py

python tests/test_sql_repair_workflow.py
```

运行结果节选

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_sql_repair_workflow.py
初始化检索服务...
Loading weights: 100%|████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8469.53it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek

======================================================================
测试 1：修复成功并执行
======================================================================
success: True
sql:
SELECT
    pm_id,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id

is_valid: True
validation_status: passed
primary_database: smp
repair_attempts: 1
current_step: execute
error: None

repair_history:
--------------------------------------------------
attempt: 1
original_sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

error: Unknown column 'pm_name' in field list
fixed_sql:
SELECT
    pm_id,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id

syntax_validation: {'valid': True, 'errors': []}
syntax_valid: True
validation: {'valid': True, 'errors': []}
is_valid: True

execution:
{'success': True, 'columns': ['pm_id', 'project_count'], 'rows': [(1001, 5), (1002, 3)], 'row_count': 2, 'error': None}

[PASS] 首次校验失败，修复成功，二次校验通过并执行。
初始化检索服务...
Loading weights: 100%|█████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 4372.43it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek

======================================================================
测试 2：LLM 返回空 SQL
======================================================================
success: False
sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

is_valid: False
validation_status: failed
primary_database: smp
repair_attempts: 1
current_step: repair
error: SQLRepairAgent 未返回修复后的 SQL

repair_history:
--------------------------------------------------
attempt: 1
original_sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

error: Unknown column 'pm_name' in field list
fixed_sql:
syntax_validation: {'valid': False, 'errors': ['Mock SQL syntax error']}
syntax_valid: False
validation: None
is_valid: None

execution:
None

[PASS] 空 SQL 修复失败，工作流没有执行 SQL。
初始化检索服务...
Loading weights: 100%|█████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 7629.16it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek

======================================================================
测试 3：修复后 SQL 语法错误
======================================================================
success: False
sql:
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t

is_valid: False
validation_status: failed
primary_database: smp
repair_attempts: 3
current_step: validate
error: SQL syntax error

repair_history:
--------------------------------------------------
attempt: 1
original_sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

error: Unknown column 'pm_name' in field list
fixed_sql:
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t

syntax_validation: {'valid': False, 'errors': ['Mock SQL syntax error']}
syntax_valid: False
validation: {'valid': False, 'errors': ['SQL syntax error']}
is_valid: False
--------------------------------------------------
attempt: 2
original_sql:
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t

error: SQL syntax error
fixed_sql:
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t

syntax_validation: {'valid': False, 'errors': ['Mock SQL syntax error']}
syntax_valid: False
validation: {'valid': False, 'errors': ['SQL syntax error']}
is_valid: False
--------------------------------------------------
attempt: 3
original_sql:
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t

error: SQL syntax error
fixed_sql:
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t

syntax_validation: {'valid': False, 'errors': ['Mock SQL syntax error']}
syntax_valid: False
validation: {'valid': False, 'errors': ['SQL syntax error']}
is_valid: False

execution:
None

[PASS] 修复后的 SQL 语法检查失败，经过多轮修复仍未通过，达到最大修复次数后终止，未执行 SQL。
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6454.76it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek

======================================================================
测试 4：多轮修复
======================================================================
success: True
sql:
SELECT
    pm_id,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id

is_valid: True
validation_status: passed
primary_database: smp
repair_attempts: 2
current_step: validate
error: None

repair_history:
--------------------------------------------------
attempt: 1
original_sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

error: Unknown column 'pm_name' in field list
fixed_sql:
            SELECT missing_col
            FROM dms_hour_project_t

syntax_validation: {'valid': True, 'errors': []}
syntax_valid: True
validation: {'valid': False, 'errors': ["Unknown column 'missing_col' in field list"]}
is_valid: False
--------------------------------------------------
attempt: 2
original_sql:
            SELECT missing_col
            FROM dms_hour_project_t

error: Unknown column 'missing_col' in field list
fixed_sql:
SELECT
    pm_id,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id

syntax_validation: {'valid': True, 'errors': []}
syntax_valid: True
validation: {'valid': True, 'errors': []}
is_valid: True

execution:
None

[PASS] 第一次修复后仍失败，第二次修复后通过。
初始化检索服务...
Loading weights: 100%|█████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 7076.78it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek

======================================================================
测试 5：最大修复次数限制
======================================================================
success: False
sql:
                SELECT missing_col
                FROM dms_hour_project_t

is_valid: False
validation_status: failed
primary_database: smp
repair_attempts: 2
current_step: validate
error: Unknown column 'missing_col' in field list

repair_history:
--------------------------------------------------
attempt: 1
original_sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

error: Unknown column 'pm_name' in field list
fixed_sql:
                SELECT missing_col
                FROM dms_hour_project_t

syntax_validation: {'valid': True, 'errors': []}
syntax_valid: True
validation: {'valid': False, 'errors': ["Unknown column 'missing_col' in field list"]}
is_valid: False
--------------------------------------------------
attempt: 2
original_sql:
                SELECT missing_col
                FROM dms_hour_project_t

error: Unknown column 'missing_col' in field list
fixed_sql:
                SELECT missing_col
                FROM dms_hour_project_t

syntax_validation: {'valid': True, 'errors': []}
syntax_valid: True
validation: {'valid': False, 'errors': ["Unknown column 'missing_col' in field list"]}
is_valid: False

execution:
None

[PASS] 达到最大修复次数后停止，没有继续调用 Repair Agent。
初始化检索服务...
Loading weights: 100%|████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 4515.57it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek

======================================================================
测试 6：禁止自动修复
======================================================================
success: False
sql:
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name

is_valid: False
validation_status: failed
primary_database: smp
repair_attempts: 0
current_step: validate
error: Unknown column 'pm_name' in field list

repair_history:

execution:
None

[PASS] 禁止自动修复时没有调用 Repair Agent。

======================================================================
测试汇总
======================================================================
总测试数: 6
通过数量: 6
失败数量: 0

所有 SQL Repair 工作流测试通过。
```



#### 4.5.7 本节修改总结

本节主要完成了 SQL Repair Agent 与 LangGraph 工作流之间的接口统一和职责调整。

修改完成后，SQL 修复过程形成以下统一流程：

1. Text2SQL Agent 检索数据库表结构并生成 SQL。
2. 工作流验证节点对 SQL 进行验证。
3. 验证失败且允许修复时，进入修复节点。
4. SQL Repair Agent 根据 SQL、错误信息和 `schema_context` 进行单次修复。
5. 工作流记录修复结果和修复历史。
6. 修复后的 SQL 重新进入验证节点。
7. 验证通过后，根据执行参数决定是否执行 SQL；验证失败时，由工作流决定是否继续修复。
8. 达到最大修复次数或修复终止条件时，结束工作流。

至此，SQL Repair Agent 不再独立管理修复循环，而是作为 LangGraph 工作流中的一个单次修复执行组件。SQL 生成、SQL 修复、SQL 验证和 SQL 执行分别由对应模块负责，形成职责清晰、接口一致的 Text2SQL 工作流。

本节原有的运行结果只能证明正常 SQL 生成、验证和执行路径成功，不能作为 SQL Repair 功能已验证的依据。修复功能必须通过实际触发修复节点的集成测试单独验证。



```python
# -*- coding: utf-8 -*-
"""
SQL Repair Agent
基于错误信息调用 LLM 修复 SQL
"""

import os
import sys
from typing import Optional, Dict, Any, List

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../service'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../validator'))

from llm_service import LLMServiceFactory
from prompt_templates import PromptTemplates
from db_config import DatabaseConfigManager
from sql_validator import SQLValidator


class SQLRepairAgent:
    """
    SQL 修复 Agent
    负责根据验证错误信息修复 SQL（只做语法验证）
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        db_config_name: Optional[str] = None,
        max_repair_attempts: int = 3,
        **kwargs
    ):
        """初始化 SQL 修复 Agent"""
        print(f"初始化 SQL 修复 Agent: {llm_provider}")

        if api_key is None and llm_provider == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
        elif api_key is None and llm_provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        self.db_manager = DatabaseConfigManager()
        self.default_db_config = db_config_name or self.db_manager.get_default_name()
        self.max_repair_attempts = max_repair_attempts

    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL"""
        return SQLValidator.extract_sql(content)

    def _build_repair_prompt(self, sql: str, error: str, schema_context: Optional[str] = None) -> List[Dict[str, str]]:
        """构建修复 Prompt"""
        return PromptTemplates.fix_sql_messages(sql, error)

    def _validate_syntax(self, sql: str) -> Dict[str, Any]:
        """只做语法验证，不连接数据库"""
        validator = SQLValidator()
        return validator.validate_syntax_sqlglot(sql)

    def repair_sql(
        self,
        sql: str,
        error: str,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        temperature: float = 0.2,
        **kwargs
    ) -> Dict[str, Any]:
        """
        修复 SQL（只做语法验证）
        
        Args:
            sql: 有问题的 SQL
            error: 错误信息
            db_name: 数据库名称（用于上下文）
            db_config_name: 数据库配置名称
            temperature: LLM 温度
        
        Returns:
            Dict: 包含修复后的 SQL 和语法验证结果
        """
        # 构建修复 Prompt
        messages = self._build_repair_prompt(sql, error)

        # 调用 LLM 修复
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            **kwargs
        )

        fixed_sql = self._extract_sql(response.content)

        # 只做语法验证，不连接数据库
        validation = self._validate_syntax(fixed_sql)

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": response.content,
            "validation": validation,
            "is_valid": validation.get("valid", False),
            "model": response.model,
            "usage": response.usage
        }

    def repair_with_retry(
        self,
        sql: str,
        error: str,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        带重试的 SQL 修复（只做语法验证）
        
        Returns:
            Dict: 包含最终修复结果和修复历史
        """
        repair_history = []
        current_sql = sql
        current_error = error

        for attempt in range(1, self.max_repair_attempts + 1):
            result = self.repair_sql(
                sql=current_sql,
                error=current_error,
                db_name=db_name,
                db_config_name=db_config_name,
                **kwargs
            )

            repair_history.append({
                "attempt": attempt,
                "sql": current_sql,
                "error": current_error,
                "fixed_sql": result["fixed_sql"],
                "is_valid": result["is_valid"],
                "validation": result["validation"]
            })

            if result["is_valid"]:
                result["repair_history"] = repair_history
                result["attempts"] = attempt
                return result

            # 更新为当前修复结果继续尝试
            current_sql = result["fixed_sql"]
            if result["validation"].get("errors"):
                current_error = result["validation"]["errors"][0]
            else:
                current_error = "SQL 仍然无效"

        # 达到最大尝试次数
        result = repair_history[-1] if repair_history else {
            "fixed_sql": sql,
            "is_valid": False
        }
        result["repair_history"] = repair_history
        result["attempts"] = self.max_repair_attempts
        result["max_attempts_reached"] = True

        return result

```

`sql_validator.py` 保持前序章节版本，本章重点是工作流编排。若验证器仍在 `service` 目录，应移动到 `validator` 目录并确认导入路径。

验证其修改后的功能及输出结果

```bash
cd /data/chatbi
source venv/bin/activate
export DEEPSEEK_API_KEY="xxx"

python -c "
import sys
import os
sys.path.insert(0, '/data/chatbi/apps')

from workflow.pipeline import Text2SQLPipeline

pipeline = Text2SQLPipeline()

result = pipeline.run(
    question='统计每人项目管理的个数',
    validate=True,
    execute=True,
    auto_repair=True
)

print('=' * 60)
print('执行结果:')
print('=' * 60)
print('成功:', result.get('success'))
print('SQL:', result.get('sql'))
print('是否有效:', result.get('is_valid', False))
print('当前步骤:', result.get('current_step'))
print('涉及数据库:', result.get('databases', []))
"

# 运行结果
初始化检索服务...
Loading weights: 100%|█████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6778.82it/s]
检索服务初始化完成，共 189 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
  [generate_sql] 生成 SQL...
检索到的数据库: ['smp']
  [generate_sql] 生成的 SQL: SELECT `pm_id`, COUNT(*) AS project_count
FROM `dms_hour_project_t`
WHERE `status` = 1
GROUP BY `pm_...
  [generate_sql] 涉及数据库: ['smp']
  [validate] 验证 SQL...
  [validate] db_name: smp
  [validate] 验证结果: True
  [route] is_valid=True, repair_attempts=0/3
  [route] -> execute
  [execute] 执行 SQL...
  [execute] 执行成功，返回 2 行
============================================================
执行结果:
============================================================
成功: True
SQL: SELECT `pm_id`, COUNT(*) AS project_count
FROM `dms_hour_project_t`
WHERE `status` = 1
GROUP BY `pm_id`;
是否有效: True
当前步骤: execute
涉及数据库: ['smp']
```



### 4.6 Graph Runner 创建与验证

前面几个章节已经完成了 Text2SQL 工作流的重构，包括 SQL 生成、SQL 校验、SQL 自动修复和 SQL 执行等核心功能。

目前，`Text2SQLPipeline` 已经负责初始化 Text2SQLAgent、SQLRepairAgent 和 SQLValidator，并通过 LangGraph 将各个处理节点组织成完整的工作流。

工作流的核心执行过程为：

```text
用户自然语言问题
       |
       v
  generate_sql
       |
       v
   validate
       |
       +------ SQL 校验通过 ------+
       |                         |
       |                         v
       |                    execute（可选）
       |                         |
       |                         v
       |                        END
       |
       +------ SQL 校验失败
                  |
                  v
                repair
                  |
                  v
                validate
                  |
                  +---- 循环修复，直到成功或达到最大次数
```

当前 `Text2SQLPipeline` 已经具备完整的工作流执行能力，但如果后续 FastAPI 直接调用 Pipeline，就会让 API 层逐渐依赖 Pipeline 的具体实现。

例如：

- API 层需要了解 Pipeline 的初始化参数。
- API 层需要了解 SQL 校验和修复相关参数。
- API 层可能直接依赖 Pipeline 的内部属性。
- 如果后续修改工作流执行方式，API 层也可能需要同步修改。

因此，本节增加 `ChatBIGraphRunner`，在 API 和 Pipeline 之间增加一层封装。

GraphRunner 不负责重新实现工作流，而是统一封装 Pipeline 的初始化和调用，为上层 API 提供稳定的调用接口。

#### **4.6.1 封装目标与职责划分**

**1. 整体架构**

调整后的系统调用关系如下：

```text
                   FastAPI
                      |
                      v
              ChatBIService（可选）
                      |
                      v
                ChatBIGraphRunner
                      |
                      v
               Text2SQLPipeline
                      |
                      v
                 LangGraph
                      |
          +-----------+-----------+
          |           |           |
          v           v           v
     Text2SQLAgent  SQLValidator  SQLRepairAgent
          |           |           |
          v           v           v
         RAG        MySQL       LLM Service
                      |
                      v
                  MySQLService
```

各层职责如下：

| 模块                  | 主要职责                                          |
| --------------------- | ------------------------------------------------- |
| FastAPI               | 接收 HTTP 请求，进行请求参数校验，返回 HTTP 响应  |
| ChatBIService（可选） | 封装业务服务调用，例如统一处理请求和响应          |
| ChatBIGraphRunner     | 封装 Pipeline 初始化和调用，为上层提供统一接口    |
| Text2SQLPipeline      | 管理 Agent、工作流初始化、执行参数和最终结果      |
| LangGraph             | 管理 SQL 生成、校验、修复和执行节点之间的状态流转 |
| Text2SQLAgent         | 检索表结构并生成 SQL                              |
| SQLValidator          | 校验 SQL 语法、表字段和执行安全性                 |
| SQLRepairAgent        | 根据 SQL、错误信息和表结构修复 SQL                |
| MySQLService          | 负责数据库连接、查询和执行                        |

**2. GraphRunner 的职责**

GraphRunner 只负责以下工作：

1. 初始化 `Text2SQLPipeline`。
2. 保存 Pipeline 实例。
3. 对外提供统一的 `run()` 方法。
4. 将调用参数传递给 Pipeline。
5. 返回 Pipeline 已经整理好的结果。

GraphRunner 不负责：

- 创建 LangGraph StateGraph。
- 编译 LangGraph。
- 自行构建 ChatBIState。
- 自行调用 Text2SQLAgent。
- 自行调用 SQLRepairAgent。
- 自行调用 SQLValidator。
- 自行实现 SQL 执行逻辑。
- 重复实现 Pipeline 的结果整理逻辑。

**特别说明：**前面章节的 `Text2SQLPipeline.__init__()` 已经完成以下工作：

```python
self.workflow = create_workflow()
self.app = self.workflow.compile()
```

因此，GraphRunner 不应该再次调用 `create_workflow()` 和 `compile()`。

否则，系统中会存在两份独立编译的工作流实例，增加维护成本，也容易造成两个执行入口的行为不一致。

**3. 目录结构**

本节新增 `graph_runner.py`，目录结构如下：

```text
/data/chatbi/
│
├── apps/
│   │
│   ├── agent/
│   │   ├── text2sql_agent.py
│   │   └── sql_repair_agent.py
│   │
│   ├── rag/
│   │   └── retrieval_service_2.py
│   │
│   ├── service/
│   │   ├── llm_service.py
│   │   ├── llm_deepseek.py
│   │   ├── mysql_service.py
│   │   ├── db_config.py
│   │   └── prompt_templates.py
│   │
│   ├── validator/
│   │   └── sql_validator.py
│   │
│   ├── workflow/
│   │   ├── pipeline.py
│   │   ├── state.py
│   │   ├── graph.py
│   │   └── graph_runner.py       <-- 本节新增
│   │
│   └── api/
│       ├── main.py
│       ├── models.py
│       └── dependencies.py
│
└── tests/
    ├── test_sql_repair_workflow.py
    └── test_graph_runner.py
```

#### **4.6.2 创建 graph_runner.py**

**1. 实现思路**

GraphRunner 采用组合方式持有 `Text2SQLPipeline` 实例。

初始化时，将 LLM 配置、数据库配置、自动修复开关和最大修复次数等参数传递给 Pipeline。

执行时，GraphRunner 调用 Pipeline 的 `run()` 方法。

这样可以复用前面已经实现并测试过的工作流执行逻辑。

调用关系如下：

```mermaid
flowchart TD
    A["FastAPI / ChatBIService"] --> B["ChatBIGraphRunner"]
    B --> C["Text2SQLPipeline"]
    C --> D["构建初始 ChatBIState"]
    D --> E["LangGraph.invoke()"]
    E --> F["generate_sql"]
    F --> G["validate"]
    G --> H{"SQL 是否有效"}
    H -->|是| I{"execute 是否开启"}
    I -->|是| J["execute_sql"]
    I -->|否| K["END"]
    J --> K
    H -->|否且允许修复| L["repair"]
    L --> M{"修复是否成功"}
    M -->|是| G
    M -->|否或达到最大次数| K
    K --> N["Pipeline 整理执行结果"]
    N --> O["GraphRunner 返回结果"]
    O --> P["FastAPI 返回响应"]
```

**2. 创建 graph_runner.py**

执行以下命令：

```python
cat > /data/chatbi/apps/workflow/graph_runner.py << 'EOF'
# -*- coding: utf-8 -*-
"""
ChatBI LangGraph Runner

职责：
1. 初始化 Text2SQLPipeline
2. 对外提供统一的工作流调用入口
3. 将执行参数传递给 Pipeline
4. 返回 Pipeline 整理后的执行结果

说明：
1. LangGraph 的创建和编译由 Text2SQLPipeline 负责。
2. ChatBIGraphRunner 不重复创建或编译工作流。
3. ChatBIGraphRunner 不直接操作 StateGraph、State 和节点。
4. SQL 生成、校验、修复和执行均由 Pipeline 管理。
"""

from typing import Optional, Dict, Any

from .pipeline import Text2SQLPipeline


class ChatBIGraphRunner:
    """
    ChatBI LangGraph 工作流执行器。

    通过组合 Text2SQLPipeline，为 API 层提供统一调用接口。
    """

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

        # Pipeline 负责 Agent、Validator 和 LangGraph 的初始化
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

        # 保存默认调用配置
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
        执行 Text2SQL 工作流。

        Args:
            question:
                用户自然语言问题。

            top_k:
                RAG 检索返回的表结构数量。
                None 时使用初始化配置。

            execute:
                是否执行生成并通过校验的 SQL。
                默认 False。

            db_config_name:
                数据库连接配置名称。
                None 时使用 Pipeline 默认配置。

            db_name:
                指定目标数据库。
                None 时由 Pipeline 根据检索结果选择。

            auto_repair:
                是否开启 SQL 自动修复。
                None 时使用初始化配置。

            do_validate:
                是否执行 SQL 校验。
                默认 True。

            temperature:
                LLM 温度参数。

            max_tokens:
                LLM 最大输出 Token 数。

        Returns:
            Dict[str, Any]:
                Pipeline 统一整理后的执行结果。

        注意：
            最大修复次数由初始化 Pipeline 时的
            max_repair_attempts 决定。
        """

        # 调用 Pipeline 统一执行入口
        result = self.pipeline.run(
            question=question,

            top_k=(
                top_k
                if top_k is not None
                else self.top_k
            ),

            execute=execute,

            db_config_name=(
                db_config_name
                or self.db_config_name
            ),

            db_name=db_name,

            auto_repair=auto_repair,

            validate=do_validate,

            temperature=temperature,

            max_tokens=max_tokens,
        )

        return result
EOF
```

**3. 参数说明**

GraphRunner 对外提供的主要参数如下：

| 参数           | 默认值 | 说明                   |
| -------------- | ------ | ---------------------- |
| question       | 必填   | 用户自然语言问题       |
| top_k          | None   | RAG 检索表结构数量     |
| execute        | False  | 是否执行通过校验的 SQL |
| db_config_name | None   | 数据库连接配置名称     |
| db_name        | None   | 指定目标数据库         |
| auto_repair    | None   | 是否开启自动修复       |
| do_validate    | True   | 是否进行 SQL 校验      |
| temperature    | 0.3    | LLM 温度参数           |
| max_tokens     | 2000   | LLM 最大输出 Token 数  |

最大修复次数在初始化 GraphRunner 时传入：

```
runner = ChatBIGraphRunner(    max_repair_attempts=3)
```

本节不在 `run()` 中重复实现最大修复次数的控制逻辑，具体修复次数由 Pipeline 管理。

如果后续确实需要在每次请求中动态修改最大修复次数，应先扩展 Pipeline 的 `run()` 接口，并同步处理并发请求时的配置隔离问题，不能简单地在 GraphRunner 中修改共享 Pipeline 实例的属性。

**4. 与 Pipeline 的关系**

目前系统的执行入口分为两个层次：

**底层入口：**

```python
pipeline = Text2SQLPipeline()

result = pipeline.run(
    question="统计每人项目管理的个数",
    validate=True,
    execute=False,
)
```

**上层入口：**

```python
runner = ChatBIGraphRunner()

result = runner.run(
    question="统计每人项目管理的个数",
    do_validate=True,
    execute=False,
)
```

两种调用方式最终都由同一个 `Text2SQLPipeline.run()` 执行。

因此：

- 原有 Pipeline 功能保持不变。
- GraphRunner 不引入第二套工作流。
- API 层不需要了解 LangGraph 的内部节点和 State。
- 后续修改工作流时，不需要同步修改 GraphRunner 的执行逻辑。

#### 4.6.3 验证（不执行生成的 SQL）

首先验证 GraphRunner 是否能够正确初始化 Pipeline，并通过统一入口调用 LangGraph 工作流。

本轮测试采用：execute=False

其含义是：

- 允许 Text2SQLAgent 生成 SQL。
- 允许 SQLValidator 校验 SQL。
- 如果 SQL 校验失败，允许调用 SQLRepairAgent 修复。
- 修复后重新校验。
- 如果校验通过，不执行 SQL，直接结束工作流。
- 如果达到最大修复次数仍未通过，则返回失败结果。

注意：`execute=False` **并不意味着完全不访问数据库。**

当前 SQLValidator 在校验过程中可能通过 EXPLAIN 等方式访问数据库，以检查 SQL 的表字段和执行计划；它只是不会进入最终 SQL 查询执行节点。

创建 `/data/chatbi/tests/test_graph_runner.py`：

```python
cat > /data/chatbi/tests/test_graph_runner.py << 'EOF'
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

import os
import sys
import json


# 将项目根目录加入模块搜索路径
PROJECT_ROOT = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        ".."
    )
)

if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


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


def main():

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


if __name__ == "__main__":
    main()
EOF
```

运行：

```bash
cd /data/chatbi/
source /data/chatbi/venv/bin/activate

python tests/test_graph_runner.py
```

运行结果节选

```text
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_graph_runner.py
================================================================================
开始测试 ChatBI LangGraph Runner
================================================================================
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|███████████████████████████████████████████████| 391/391 [00:00<00:00, 7104.37it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成

测试问题：
统计每人项目管理的个数
检索到的数据库: ['smp']
检索到的表数量: 5

================================================================================
GraphRunner 执行结果
================================================================================

问题：统计每人项目管理的个数

SQL：
SELECT
  `pm_id` AS `user_id`,
  COUNT(*) AS `project_count`
FROM `smp`.`dms_hour_project_t`
WHERE `pm_id` IS NOT NULL
GROUP BY `pm_id`;

数据库：smp

涉及数据库：['smp']

涉及表：...


验证结果：
{
  "valid": true,
  "errors": [],
  "sql_parsed": "SELECT `pm_id` AS `user_id`, COUNT(*) AS `project_count` FROM `smp`.`dms_hour_project_t` WHERE NOT `pm_id` IS NULL GROUP BY `pm_id`",
  "is_select": true,
  "is_safe": true,
  "executed": false,
  "explain": {
    "valid": true,
    "error": null,
    "explain_result": [
      [
        1,
        "SIMPLE",
        "dms_hour_project_t",
        null,
        "ALL",
        null,
        null,
        null,
        null,
        107,
        90.0,
        "Using where; Using temporary; Using filesort"
      ]
    ]
  },
  "validation_level": "explain_passed"
}

是否有效：True
修复次数：0
修复历史：[]
执行结果：None
当前步骤：validate
整体成功状态：True
错误信息：None
================================================================================
[PASS] SQL 校验通过，未执行 SQL。
[PASS] GraphRunner 接口及返回结果结构验证通过。
```

本次测试使用真实 Text2SQLAgent、SQLRepairAgent 和 SQLValidator，因此 SQL 生成结果、校验结果以及修复次数可能随实际数据和模型响应变化。

主要关注以下情况。

**情况一：SQL 校验通过**

```text
generate_sql
      |
      v
   validate
      |
      v
   is_valid=True
      |
      v
  execute=False
      |
      v
     END
```

预期结果

```text
is_valid: True
success: True
execution: None
current_step: validate
```

这里 `current_step` 是 `validate`，因为当前工作流在 SQL 校验通过且 `execute=False` 时直接结束，并不会进入 `execute_sql_node`。

**情况二：SQL 首次校验失败，修复后成功**

```
generate_sql
      |
      v
   validate
      |
      v
   is_valid=False
      |
      v
    repair
      |
      v
   validate
      |
      v
   is_valid=True
      |
      v
     END
```

预期结果：

```
is_valid: True
success: True
repair_attempts: 1
execution: None
current_step: validate
```

**情况三：SQL 修复多次仍然失败**

```
generate_sql
      |
      v
   validate
      |
      v
    repair
      |
      v
   validate
      |
      v
    repair
      |
      v
   validate
      |
      v
达到最大修复次数
      |
      v
     END
```

预期结果：

```
is_valid: False
success: False
repair_attempts: 3
execution: None
current_step: validate
```

需要结合 `repair_history` 检查每轮修复的原始 SQL、错误信息、修复 SQL 和校验结果。

**5. 本轮验证的结论**

本轮验证重点不是保证某个自然语言问题一定能够生成正确 SQL，而是确认：

1. GraphRunner 能够正常初始化。
2. GraphRunner 能够正确调用 Pipeline。
3. Pipeline 能够正常调用 LangGraph。
4. SQL 生成、校验和修复节点能够正常运行。
5. 修复结果能够重新进入校验流程。
6. 达到最大修复次数后能够正常终止。
7. `execute=False` 时不会执行最终 SQL。
8. GraphRunner 能够返回 Pipeline 整理后的结果。

#### 4.6.4 验证（执行生成的 SQL）

上一节只验证 SQL 生成、校验和修复流程，没有真正执行最终 SQL。

本节主要验证以下内容：

| 测试项   | 验证内容                                          | 预期结果                                 |
| -------- | ------------------------------------------------- | ---------------------------------------- |
| SQL 生成 | 调用 Text2SQLAgent 生成 SQL                       | 返回非空 SQL                             |
| SQL 校验 | 调用 SQLValidator 校验 SQL                        | 校验通过时 `is_valid=True`               |
| 自动修复 | SQL 校验失败时进入修复节点                        | 在最大修复次数内尝试修复                 |
| 执行路由 | SQL 校验通过且 `execute=True`                     | 进入 `execute_sql_node`                  |
| SQL 执行 | 通过 Pipeline 的 `_execute_with_limit()` 执行 SQL | 返回数据库执行结果                       |
| 执行结果 | 检查 `execution` 字段                             | 包含执行状态及结果信息                   |
| 执行失败 | 数据库执行发生异常                                | 返回失败状态和错误信息，不应误报执行成功 |

本节重点验证工作流中的以下路径：

```text
START
  |
  v
generate_sql_node
  |
  v
validate_sql_node
  |
  +---- SQL 校验通过 ----> execute_sql_node
  |                              |
  |                              v
  |                             END
  |
  +---- SQL 校验失败 ----> repair_sql_node
                                 |
                                 v
                           validate_sql_node
```

当前工作流的执行条件为：

```
is_valid is True
execute is True
```

只有两个条件同时满足，才允许进入 `execute_sql_node`。

下面四个场景分别如下。

| 场景                              | execute | max-repair-attempts | 预期校验结果            | 预期执行结果 |
| --------------------------------- | ------- | ------------------- | ----------------------- | ------------ |
| 1. SQL 校验通过，执行成功         | True    | 3                   | `is_valid=True`         | 成功         |
| 2. SQL 校验失败，修复后执行成功   | True    | 3                   | 首次 False，修复后 True | 成功         |
| 3. SQL 多次修复仍然失败           | True    | 3                   | 最终 False              | 不执行       |
| 4. SQL 校验通过，但数据库执行失败 | True    | 3                   | `is_valid=True`         | 失败         |

注意：场景 1、2、3、4 都设置 `execute=True`，但最终是否执行 SQL，取决于 `is_valid` 和工作流路由条件。

如果 SQL 校验失败，即使 `execute=True`，也不能进入执行节点。

创建`tests/test_graph_runner_execute.py`：

```python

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
import sys
import json
import argparse
import logging
from pathlib import Path


# 将项目根目录加入 Python 模块搜索路径
PROJECT_ROOT = Path(__file__).resolve().parents[1]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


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


def main():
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


if __name__ == "__main__":
    main()
```

进入项目根目录：

```
cd /data/chatbi
source venv/bin/activate
```

先执行语法检查：

```
python -m py_compile \
    apps/workflow/graph_runner.py \
    tests/test_graph_runner_execute.py
```

使用真实数据库中的表和字段构造一个查询问题。下面的 `请替换为真实业务问题` 只是命令参数示例，不应直接作为实际测试问题。

执行 SQL 生成和校验测试：

```
python tests/test_graph_runner_execute.py \
    --question "请替换为真实业务问题"
```

该命令没有指定 `--execute`，因此不执行最终 SQL。

执行 SQL 生成、校验和数据库执行测试：

```bash
python tests/test_graph_runner_execute.py \
    --question "请替换为真实业务问题" \
    --execute
```

如果需要指定数据库（可使用默认前文配置的数据库）：

```bash
python tests/test_graph_runner_execute.py \
    --question "请替换为真实业务问题" \
    --db-name your_database \
    --db-config-name your_db_config \
    --execute
```

其中 `your_database` 和 `your_db_config` 必须替换为项目实际配置中的数据库名称和连接配置名称。

本节测试需要区分正常执行、SQL 校验失败和数据库执行失败三种情况。

**场景一：SQL 校验通过，数据库执行成功**

预期通过

假设模型生成的 SQL 符合数据库语法，引用的表和字段均存在，并且数据库连接正常。

```bash
python tests/test_graph_runner_execute.py \
    --question "统计每人项目管理的个数" \
    --db-name your_database \
    --db-config-name your_db_config \
    --execute
```

运行结果节选

```text
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_graph_runner_execute.py \
>     --question "统计每人项目管理的个数" \
>     --execute
2026-11-17 16:43:34,635 [INFO] 初始化 ChatBIGraphRunner...
初始化 ChatBI LangGraph Runner...
初始化检索服务...
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
2026-11-17 16:43:47,698 [INFO] 开始执行测试...
2026-11-17 16:43:47,698 [INFO] 测试问题：统计每人项目管理的个数
2026-11-17 16:43:47,698 [INFO] 是否执行 SQL：True
2026-11-17 16:43:47,699 [INFO] 最大修复次数：3
Batches: 100%|███████████████████████████████████████████████████| 1/1 [00:00<00:00,  4.39it/s]
Batches: 100%|███████████████████████████████████████████████████| 1/1 [00:00<00:00, 10.50it/s]
检索到的数据库: ['smp']
检索到的表数量: 5

======================================================================
ChatBI GraphRunner 测试结果
======================================================================
{
  "question": "统计每人项目管理的个数",
  "success": true,
  "sql": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `project_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;",
  "sql_display": "SELECT\n  `pm_id` AS `user_id`,\n  COUNT(*) AS `project_count`\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;",
  "validation": {
    "valid": true,
    "errors": [],
    "sql_parsed": "SELECT `pm_id` AS `user_id`, COUNT(*) AS `project_count` FROM `smp`.`dms_hour_project_t` WHERE NOT `pm_id` IS NULL GROUP BY `pm_id`",
    "is_select": true,
    "is_safe": true,
    "executed": false,
    "explain": {
      "valid": true,
      "error": null,
      "explain_result": [
        [
          1,
          "SIMPLE",
          "dms_hour_project_t",
          null,
          "ALL",
          null,
          null,
          null,
          null,
          107,
          90.0,
          "Using where; Using temporary; Using filesort"
        ]
      ]
    },
    "validation_level": "explain_passed"
  },
  "validation_status": "passed",
  "is_valid": true,
  "databases": [
    "smp"
  ],
  "primary_database": "smp",
  "tables": [
    {
      "score": 0.5669986009597778,
      "database": "smp",
      "table": "dms_project_his_t",
      "table_comment": "项目调整记录",
      "columns": ...
    },
    {
      "score": 0.55865877866745,
      "database": "smp",
      "table": "dms_project_t",
      "table_comment": "项目",
      "columns": ...
    },
    {
      "score": 0.5585055351257324,
      "database": "smp",
      "table": "dms_hour_project_t",
      "table_comment": "工时项目表",
      "columns": ...
    },
    {
      "score": 0.5453412532806396,
      "database": "smp",
      "table": "dms_budget_proj_t",
      "table_comment": "预算项目表",
      "columns": ...
    },
    {
      "score": 0.5417003631591797,
      "database": "smp",
      "table": "dms_approval_t",
      "table_comment": "立项审批",
      "columns": ...
    }
  ],
  "execution": {
    "success": true,
    "columns": [
      "user_id",
      "project_count"
    ],
    "rows": [
      [        0,        61      ]
    ],
    "row_count": 1,
    "error": null
  },
  "repair_attempts": 0,
  "repair_history": [],
  "model": "deepseek-flash",
  "usage": {
    "prompt_tokens": 1762,
    "completion_tokens": 51,
    "total_tokens": 1813,
    "prompt_tokens_details": {
      "cached_tokens": 1536
    },
    "prompt_cache_hit_tokens": 1536,
    "prompt_cache_miss_tokens": 226
  },
  "current_step": "execute",
  "error": null
}
======================================================================
2026-11-17 16:43:48,667 [INFO] 基础返回结构检查通过
2026-11-17 16:43:48,667 [INFO] SQL 生成检查通过
2026-11-17 16:43:48,668 [INFO] SQL 校验通过
2026-11-17 16:43:48,668 [INFO] SQL 执行成功

======================================================================
测试通过：SQL 生成、校验及数据库执行流程正常
======================================================================
```



预期工作流：

1. `generate_sql_node` 生成 SQL。
2. `validate_sql_node` 校验 SQL，返回 `is_valid=True`。
3. `route_after_validation` 判断 `execute=True`。
4. 工作流进入 `execute_sql_node`。
5. `execute_sql_node` 调用 `pipeline._execute_with_limit()` 执行 SQL。
6. 返回数据库执行结果。

```text
generate_sql_node
        |
        v
validate_sql_node
        |
        | is_valid=True
        | execute=True
        v
execute_sql_node
        |
        v
       END
```

关键返回字段预期如下：

| 字段                | 预期值                                |
| ------------------- | ------------------------------------- |
| `success`           | `True`                                |
| `sql`               | 非空，且为最终校验通过的 SQL          |
| `is_valid`          | `True`                                |
| `execution`         | 非空字典                              |
| `execution.success` | `True`                                |
| `current_step`      | `"execute"`                           |
| `error`             | `None` 或无错误信息                   |
| `repair_attempts`   | `0` 或大于等于 0 且不超过最大修复次数 |

需要注意，`repair_attempts=0` 是 SQL 首次校验通过时的正常结果；如果 SQL 经自动修复后才通过，则修复次数可以大于 0。

**场景二：SQL 校验失败，自动修复后执行成功**

预期通过

假设模型第一次生成的 SQL 存在字段错误，SQL 校验失败，但修复 Agent 能够根据错误信息和 Schema 上下文生成正确 SQL。

```bash
python tests/test_graph_runner_execute.py \
    --question "统计每人项目管理的个数" \
    --execute \
    --max-repair-attempts 3
    --db-name your_database \
    --db-config-name your_db_config \
```

运行结果节选

```text
这种测试结果需要自己进行模拟
```



预期工作流：

```
validate_sql_node
    |
    | is_valid=False
    v
repair_sql_node
    |
    v
validate_sql_node
    |
    | is_valid=True
    v
execute_sql_node
```

预期结果：

| 字段                | 预期值                       |
| ------------------- | ---------------------------- |
| `success`           | `True`                       |
| `is_valid`          | `True`                       |
| `repair_attempts`   | 大于 0，且不超过最大修复次数 |
| `repair_history`    | 包含修复过程记录             |
| `execution`         | 非空字典                     |
| `execution.success` | `True`                       |
| `current_step`      | `"execute"`                  |

其中，`repair_history` 应保留每次修复的 SQL、错误信息、语法检查结果以及后续数据库校验结果，便于追踪修复过程。

**场景三：SQL 多次修复仍然校验失败**

预期执行失败

假设生成的 SQL 存在错误，修复 Agent 多次修复后仍未通过数据库校验，并且达到最大修复次数。

```bash
python tests/test_graph_runner_execute.py \
    --question "查询一个不存在的业务字段对应的数据" \
    --execute \
    --max-repair-attempts 3
    --db-name your_database \
    --db-config-name your_db_config \
```

预期工作流：

```
generate_sql_node
        |
        v
validate_sql_node
        |
        | is_valid=False
        v
repair_sql_node
        |
        v
validate_sql_node
        |
        | 继续校验失败
        v
repair_sql_node
        |
        v
达到最大修复次数
        |
        v
       END
```

预期结果：

| 字段              | 预期值                                                   |
| ----------------- | -------------------------------------------------------- |
| `success`         | `False`                                                  |
| `is_valid`        | `False`                                                  |
| `repair_attempts` | 不超过最大修复次数                                       |
| `repair_history`  | 保留已执行的修复记录                                     |
| `execution`       | `None`                                                   |
| `current_step`    | `"validate"`                                             |
| `error`           | 包含校验失败相关信息，具体取决于 Pipeline 的错误处理逻辑 |

这里必须强调：**SQL 未通过校验时，不允许进入** `execute_sql_node`**。**

**场景四：SQL 校验通过，但数据库执行失败**

预期执行失败

SQL 语法及数据库校验通过，并不保证 SQL 一定能够成功执行。例如：

- 数据库连接中断；
- 查询执行超时；
- 数据库账号缺少必要权限；
- 数据库运行期间发生异常。

```bash
python tests/test_graph_runner_execute.py \
    --question "查询订单表中的订单总数" \
    --db-name your_database \
    --db-config-name your_db_config \
    --execute
```

预期工作流：

```
generate_sql_node
        |
        v
validate_sql_node
        |
        | 校验通过
        v
execute_sql_node
        |
        | 执行异常
        v
       END
```

预期结果：

| 字段                | 预期值                                               |
| ------------------- | ---------------------------------------------------- |
| `is_valid`          | `True`                                               |
| `execution`         | 非空执行结果，前提是执行节点按约定捕获异常并返回结果 |
| `execution.success` | `False`                                              |
| `success`           | `False`                                              |
| `current_step`      | `"execute"`                                          |
| `error`             | 具体错误信息，取决于 Pipeline 的异常处理实现         |

此场景需要特别区分 SQL 校验状态和 SQL 执行状态：

- `is_valid=True` 表示 SQL 通过校验。
- `execution.success=False` 表示 SQL 实际执行失败。
- 最终 `success=False` 表示整个请求没有成功完成。

不能因为 SQL 校验通过，就将整个请求判定为成功。

#### **4.6.5 验证结论**

完成本节测试后，应确认以下几点：

1. `ChatBIGraphRunner` 能够通过 `Pipeline.run()` 统一调用 LangGraph 工作流，不重复创建或编译 StateGraph。
2. `execute=True` 时，SQL 校验通过后能够正确路由到 `execute_sql_node`。
3. `execute_sql_node` 复用 Pipeline 的 `_execute_with_limit()`，不重复实现数据库执行逻辑。
4. SQL 校验失败时，能够按照 `max_repair_attempts` 控制修复次数，不会执行未通过校验的 SQL。
5. SQL 执行结果能够通过 `execution` 字段返回。
6. SQL 校验失败和数据库执行失败能够被区分，最终 `success` 状态能够正确反映整个请求的执行情况。

至此，第 4.6 节的两个测试场景形成完整闭环：

| 测试章节 | execute | 主要验证内容                                 |
| -------- | ------- | -------------------------------------------- |
| 4.6.3    | `False` | SQL 生成、校验、自动修复，不执行最终 SQL     |
| 4.6.4    | `True`  | SQL 生成、校验、自动修复，以及最终数据库执行 |

**最终需要确认的架构原则：**

GraphRunner 只负责提供统一的工作流调用入口，Pipeline 负责初始化和编译工作流、组织执行参数以及统一构建返回结果，Graph 中的节点负责具体业务步骤。SQL 校验与 SQL 执行仍然是两个独立阶段，执行节点只能由校验通过后的路由触发。

### 4.7  错误SQL修复

前面章节已经完成了 Text2SQLAgent、SQLRepairAgent、SQLValidator 和 LangGraph 工作流的重构，实现了从自然语言生成 SQL、SQL 校验、错误 SQL 自动修复到 SQL 执行的完整处理流程。

本节在前六节的基础上，进一步梳理错误 SQL 自动修复机制，明确各模块之间的调用关系，并验证自动修复功能。

与前面章节不同，本节不再重新覆盖 `prompt_templates.py`、`sql_repair_agent.py`、`graph.py` 和 `sql_validator.py`，而是以已经完成的代码为基础，检查修复流程的完整性和正确性。

#### **4.7.1 SQL 自动修复的整体设计**

Text2SQL 系统生成的 SQL 不一定能够直接执行。常见错误包括：

1. 引用了数据库中不存在的表。
2. 使用了数据库表中不存在的字段。
3. 表之间的关联字段不正确。
4. SQL 语法不符合 MySQL 规范。
5. SQL 虽然语法正确，但无法通过数据库 EXPLAIN 验证。

为了处理上述问题，系统引入 SQLRepairAgent。当 SQLValidator 校验失败时，LangGraph 根据当前状态决定是否进入修复节点，由 SQLRepairAgent 根据原始 SQL、校验错误和检索到的数据库表结构生成修复后的 SQL。

整体处理流程如下：

```mermaid
flowchart TD
    A[用户输入自然语言问题] --> B[Text2SQLAgent]
    B --> C[检索数据库表结构]
    C --> D[生成 SQL]
    D --> E[validate_sql_node]
    E --> F[SQLValidator 校验]
    F --> G{校验是否通过}

    G -->|通过且 execute=True| H[execute_sql_node]
    G -->|通过且 execute=False| Z([END])

    G -->|校验失败| I{是否允许修复且未达到上限}
    I -->|是| J[repair_sql_node]
    I -->|否| Z

    J --> K[SQLRepairAgent]
    K --> L[构建修复 Prompt]
    L --> M[调用 LLM 修复 SQL]
    M --> N[提取修复后的 SQL]
    N --> O[语法检查]
    O --> P[更新工作流状态]
    P --> E

    H --> Q[Pipeline 执行 SQL]
    Q --> Z
```

上述流程中有两个需要特别注意的地方：

- SQLRepairAgent 负责单次修复，不负责多轮循环。
- 修复后的 SQL 必须重新进入 `validate_sql_node`，通过 SQLValidator 校验后，才能根据 `execute` 参数决定是否执行。

因此，系统的自动修复实际上是由 SQLRepairAgent 和 LangGraph 共同完成的。

#### **4.7.2 Prompt 模板与修复信息组织**

SQL 修复的质量与传递给 LLM 的信息密切相关。

如果只向 LLM 提供原始 SQL 和错误信息，LLM 可能只能根据错误描述进行推测，无法准确判断数据库中实际存在的表和字段。

因此，当前修复 Prompt 需要包含以下信息：

| 输入信息       | 作用                                 |
| -------------- | ------------------------------------ |
| 原始 SQL       | 明确需要修复的 SQL                   |
| SQL 校验错误   | 告诉 LLM 当前 SQL 存在哪些问题       |
| schema_context | 提供真实的数据库表结构，避免猜测字段 |
| 修复规则       | 要求保持原始查询意图，只输出完整 SQL |

其中，`schema_context` 是修复过程中非常重要的输入。

例如，原始 SQL 引用了不存在的表：

```sql
SELECT
    u.user_name,
    COUNT(p.proj_id) AS project_count
FROM dms_project_t p
LEFT JOIN sys_user_t u
    ON p.proj_id = u.proj_id
GROUP BY u.user_name;
```

数据库校验返回：

```sql
Table 'smp.sys_user_t' doesn't exist
```

如果修复 Agent 能够获得当前检索到的表结构，就可以结合实际存在的表判断是否需要删除错误关联，或者改用正确的表。

当前工作流通过 `generate_sql_node` 将检索结果中的 `schema_context` 保存到工作流状态中，并在 `repair_sql_node` 中传递给 SQLRepairAgent。

核心调用方式为：

```python
repair_result = pipeline.repair_agent.repair_sql(
    sql=state.get("sql", ""),
    error=error,
    db_name=state.get("primary_database"),
    db_config_name=state.get("db_config_name"),
    schema_context=state.get("schema_context"),
    temperature=0.2
)
```

这里不需要重新实现 PromptTemplates，而是检查现有的 `PromptTemplates.fix_sql_messages()` 是否满足以下要求：

1. 能够接收原始 SQL。
2. 能够接收校验错误。
3. 能够接收数据库表结构。
4. 修复规则明确要求只使用实际存在的表和字段。
5. 要求保持原始查询意图。
6. 要求输出完整 SQL，而不是只返回修改片段。

尤其需要避免 Prompt 中出现与当前数据库结构无关的固定表名、字段名示例，否则 LLM 可能错误地将示例中的字段应用到实际 SQL。

#### **4.7.3 SQLRepairAgent 单次修复机制**

SQLRepairAgent 负责根据错误信息调用 LLM 修复 SQL。

它的处理过程如下：

```text
接收原始 SQL
    ↓
接收 SQL 校验错误
    ↓
接收 schema_context
    ↓
调用 PromptTemplates.fix_sql_messages()
    ↓
调用 LLM
    ↓
提取修复后的 SQL
    ↓
执行 SQL 语法检查
    ↓
返回修复结果
```

当前实现中，SQLRepairAgent 主要完成以下工作：

| 处理步骤    | 说明                                               |
| ----------- | -------------------------------------------------- |
| 构建 Prompt | 组织 SQL、错误信息和表结构                         |
| 调用 LLM    | 请求模型修复 SQL                                   |
| 提取 SQL    | 从 LLM 返回内容中提取完整 SQL                      |
| 语法检查    | 使用 SQLValidator 的语法解析方法检查 SQL           |
| 返回结果    | 返回原始 SQL、修复后的 SQL、语法检查结果和模型信息 |

修复 Agent 返回的结果中，重点关注以下字段：

| 字段              | 含义             |
| ----------------- | ---------------- |
| original_sql      | 修复前的 SQL     |
| fixed_sql         | 修复后的 SQL     |
| full_response     | LLM 完整响应     |
| syntax_validation | SQL 语法检查结果 |
| syntax_valid      | 语法检查是否通过 |
| model             | 使用的模型       |
| usage             | Token 使用情况   |

这里需要区分两个概念：**语法检查通过不代表数据库校验通过。**

因此，SQLRepairAgent 不应自行执行数据库验证，也不应在内部循环调用 LLM 进行多轮修复。

多轮修复由 LangGraph 统一控制。

#### **4.7.4 LangGraph 修复循环与状态管理**

当前工作流中的修复循环由三个路由和四个业务节点共同完成：

| 节点或路由               | 作用                                 |
| ------------------------ | ------------------------------------ |
| `generate_sql_node`      | 生成 SQL 并初始化修复状态            |
| `validate_sql_node`      | 校验当前 SQL                         |
| `repair_sql_node`        | 调用 SQLRepairAgent 执行单次修复     |
| `execute_sql_node`       | 执行通过校验且允许执行的 SQL         |
| `route_after_generate`   | 决定是否进入 SQL 校验                |
| `route_after_validation` | 决定执行、修复或结束                 |
| `route_after_repair`     | 判断修复是否成功，决定重新校验或结束 |

其中，修复循环主要依赖以下状态字段：

| 状态字段              | 说明                             |
| --------------------- | -------------------------------- |
| `sql`                 | 当前 SQL                         |
| `validation`          | 当前 SQL 的数据库校验结果        |
| `is_valid`            | 当前 SQL 是否通过校验            |
| `repair_enabled`      | 是否允许自动修复                 |
| `max_repair_attempts` | 最大修复次数                     |
| `repair_attempts`     | 已执行的修复次数                 |
| `repair_history`      | 修复历史                         |
| `repair_terminated`   | 是否因修复结果为空等情况终止修复 |
| `schema_context`      | 检索得到的数据库表结构           |

修复次数的控制方式为：repair_attempts < max_repair_attempts

表示最多允许调用三次 SQLRepairAgent。

其处理过程如下：

```
初始 SQL
    ↓
第一次校验
    ↓
校验失败
    ↓
第一次修复（repair_attempts = 1）
    ↓
重新校验
    ↓
校验失败
    ↓
第二次修复（repair_attempts = 2）
    ↓
重新校验
    ↓
校验失败
    ↓
第三次修复（repair_attempts = 3）
    ↓
重新校验
    ↓
校验通过或结束
```

如果第三次修复后的 SQL 仍然无法通过校验，工作流就会结束，不再继续修复。

需要注意，最大修复次数为 3 时，最多会有一次初始校验和三次修复后的校验，即最多进行四次 SQL 校验。

另外，当前工作流对修复结果为空的情况也有专门处理：如果 SQLRepairAgent 没有返回有效的 `fixed_sql`，修复节点会设置 `repair_terminated=True`，避免工作流继续使用旧 SQL 进行无意义的重复校验。

#### **4.7.5 SQLValidator 校验与执行的边界**

SQLValidator 负责判断当前 SQL 是否满足系统设定的校验条件。

当前工作流中的 `validate_sql_node` 使用：

```python
SQLValidator.validate(
    sql=sql,
    db_name=db_name,
    db_config_name=db_config_name,
    execute=False
)
```

这里的 `execute=False` 表示不在校验阶段实际执行完整查询。

但需要注意，`execute=False` 并不意味着完全不访问数据库。SQLValidator 仍然可以进行数据库 EXPLAIN 验证，用于检查 SQL 是否能够被数据库解析和生成执行计划。

当前验证过程可以理解为：

```
SQL
 ↓
安全检查
 ↓
SQL 语法解析
 ↓
数据库 EXPLAIN
 ↓
返回校验结果
```

只有校验通过并且工作流中的 `execute=True` 时，才会进入 `execute_sql_node`。

执行阶段由 Pipeline 的 `_execute_with_limit()` 统一处理，而不是由 SQLValidator 执行完整查询。

因此，两个参数的职责不同：

| 参数                       | 作用                           |
| -------------------------- | ------------------------------ |
| `validate` / `do_validate` | 是否执行 SQL 校验              |
| `execute`                  | SQL 校验通过后是否执行完整查询 |

需要特别说明：

- `do_validate=False` 时，工作流不会执行正常的 SQL 校验。
- `execute=False` 时，即使 SQL 校验通过，也不会进入执行节点。
- SQL 校验失败时，即使 `execute=True`，也不能直接执行 SQL。
- SQL 校验通过且 `execute=True`，才会进入执行节点。

#### **4.7.6 自动修复基本功能验证**

在完成前面的实现后，可以先使用正常的业务问题验证 SQL 生成、校验和执行流程。

执行：

```bash
cd /data/chatbi

source venv/bin/activate

python tests/test_graph_runner_execute.py \
    --question "统计每人项目管理的个数" \
    --execute \
    --max-repair-attempts 3
```

如果首次生成的 SQL 就能通过校验，预期结果类似：

```json
{
  "success": true,
  "is_valid": true,
  "repair_attempts": 0,
  "repair_history": [],
  "current_step": "execute"
}
```

该结果说明：

1. SQL 生成成功。
2. SQL 校验通过。
3. 没有触发自动修复。
4. SQL 进入执行节点。
5. Pipeline 执行成功。

但该测试只能证明正常处理流程，不能证明自动修复机制已经通过测试。

因此，还需要在第 5 章中通过故障注入方式，主动制造错误 SQL，验证自动修复流程。

#### **4.7.7 本节小结**

本节在前六节的基础上，梳理并明确了 SQL 自动修复机制的实现方式。

当前系统采用以下设计：

1. PromptTemplates 负责构建 SQL 修复提示词。
2. SQLRepairAgent 根据原始 SQL、校验错误和数据库表结构执行单次修复。
3. SQLValidator 负责 SQL 语法及数据库 EXPLAIN 校验。
4. LangGraph 负责修复循环、修复次数控制和工作流路由。
5. Pipeline 负责最终 SQL 执行和结果返回。

通过这种职责划分，避免了 SQLRepairAgent 和 LangGraph 同时实现重试机制，也避免了 SQL 校验与 SQL 执行职责混淆。

第 4.7 节完成了自动修复机制的设计说明，下一章通过人为制造错误 SQL 的方式，对实际修复流程进行验证。

## 5. 错误 SQL 修复场景验证

第 4.7 节已经明确了 SQL 自动修复机制的设计和各模块职责。本章通过实际测试验证错误 SQL 的自动修复能力。

本章主要验证以下内容：

1. 人为制造错误 SQL，验证 SQLValidator 能否发现数据库对象错误。
2. 验证 LangGraph 能否根据校验结果进入修复节点。
3. 验证 SQLRepairAgent 能否获得原始 SQL、错误信息和数据库表结构。
4. 验证修复后的 SQL 能否重新进入 SQL 校验节点。
5. 验证修复次数限制是否生效。
6. 验证修复后的 SQL 是否能够在校验通过后进入执行节点。

本章不直接修改 `apps/workflow/graph.py`，而是在测试脚本中临时包装 `pipeline.agent.generate_sql()`，只改变本次测试生成的 SQL。

这样既可以人为制造错误 SQL，又能保留前六节已经完成的工作流节点、路由和状态管理逻辑。

### **5.1 测试场景设计**

#### **5.1.1 测试思路**

正常情况下，Text2SQLAgent 根据用户问题和检索到的数据库表结构生成 SQL。

如果生成的 SQL 存在错误，例如引用了不存在的表，SQLValidator 在数据库 EXPLAIN 阶段就会返回错误信息。

LangGraph 根据校验结果进入修复节点，由 SQLRepairAgent 根据错误信息和数据库表结构修复 SQL。

修复完成后，工作流重新进入 SQL 校验节点。如果仍然失败，则根据修复次数决定是否继续修复；如果通过，则根据 `execute` 参数决定是否执行 SQL。

本章采用以下测试方式：

```
初始化 ChatBIGraphRunner
    ↓
初始化 Text2SQLPipeline
    ↓
初始化 Text2SQLAgent 和 SQLRepairAgent
    ↓
保存原始 generate_sql 方法
    ↓
在测试脚本中包装 generate_sql 方法
    ↓
调用原始 generate_sql，完成真实检索
    ↓
将生成的 SQL 替换为人为制造的错误 SQL
    ↓
执行现有 LangGraph 工作流
    ↓
验证 SQL 校验、修复、重新校验和执行
```

这种方式有三个优点：

- 不修改正式的 `graph.py`。
- 不改变前面章节已经实现的节点和路由。
- 可以重复制造相同类型的 SQL 错误，便于观察修复流程。

需要说明的是，本章通过故障注入验证自动修复机制，并不意味着可以保证 LLM 每次都能修复成功。LLM 的修复结果仍然需要经过 SQLValidator 校验。

#### **5.1.2 测试场景**

本章设计以下测试场景。

| 测试场景              | 测试目的               | 预期结果                                   |
| --------------------- | ---------------------- | ------------------------------------------ |
| 场景一：正常 SQL      | 验证正常生成和执行流程 | 首次校验通过，修复次数为 0                 |
| 场景二：错误 SQL 修复 | 验证自动修复流程       | 初始校验失败，进入修复节点，修复后重新校验 |
| 场景三：多轮修复      | 验证修复循环           | 多次校验失败后继续修复                     |
| 场景四：最大修复次数  | 验证修复次数限制       | 达到最大次数后正常结束                     |
| 场景五：关闭自动修复  | 验证修复开关           | 校验失败后直接结束，不进入修复节点         |

其中，场景一在前面章节已经执行过，本章重点验证场景二至场景五。

#### **5.1.3 测试环境**

测试环境：

```text
项目目录：/data/chatbi
Python 环境：venv
LLM Provider：deepseek
工作流入口：ChatBIGraphRunner
工作流实现：apps/workflow/graph.py
测试目录：tests
进入项目目录并激活虚拟环境：
cd /data/chatbi
source venv/bin/activate
```

### **5.2 错误 SQL 自动修复测试**

#### **5.2.1 测试前检查**

在进行测试之前，首先检查前面章节已经完成的代码文件：

```bash
cd /data/chatbi

python -m py_compile \
    apps/service/prompt_templates.py \
    apps/agent/sql_repair_agent.py \
    apps/validator/sql_validator.py \
    apps/workflow/state.py \
    apps/workflow/graph.py \
    apps/workflow/pipeline.py \
    apps/workflow/graph_runner.py
```

如果没有输出，说明这些文件通过了 Python 语法编译检查。

#### **5.2.2 创建错误 SQL 修复测试脚本**

创建：`/data/chatbi/tests/test_repair_scenario.py`

```python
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
import sys
import json
import argparse
from typing import Any, Dict

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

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

这里有几个设计细节需要说明。

**第一，测试脚本没有修改正式的** `graph.py`**。**

它只是临时包装：runner.pipeline.agent.generate_sql

因此，原有的：

- `generate_sql_node`
- `validate_sql_node`
- `repair_sql_node`
- `execute_sql_node`
- `route_after_generate`
- `route_after_validation`
- `route_after_repair`

全部保持不变。

**第二，测试仍然使用真实的数据库表结构检索。**

测试脚本先调用原始的 `generate_sql()`，保留其返回的 `databases`、`schema_context`、`tables` 等信息，然后只替换 SQL。

因此，SQLRepairAgent 获得的仍然是当前项目真实检索得到的表结构，而不是人为编造的表结构。

**第三，本测试使用一个不存在的表名制造错误。**

```sql
SELECT
    COUNT(*) AS test_count
FROM `__chatbi_test_missing_table__`
```

该 SQL 可以通过基本 SQL 语法解析，但在数据库 EXPLAIN 阶段应当因为表不存在而失败。如果数据库中恰好存在同名测试表，则应更换为另一个确认不存在的表名。

**第四，测试结果不代表业务 SQL 正确。**

这个 SQL 只是用来验证自动修复机制能否工作。修复后的 SQL 是否符合原始业务问题，仍然需要结合实际表结构和业务口径进行检查。

#### **5.2.3 执行错误 SQL 自动修复测试**

先执行不实际查询数据库的修复测试：

```bash
cd /data/chatbi

source venv/bin/activate

python tests/test_repair_scenario.py
```

该命令没有指定 `--execute`，因此默认：execute = False

预期执行过程：

```
初始化 ChatBIGraphRunner
    ↓
初始化 Text2SQLPipeline
    ↓
调用真实 Text2SQLAgent
    ↓
保留检索得到的数据库表结构
    ↓
注入不存在的表名
    ↓
generate_sql_node
    ↓
validate_sql_node
    ↓
SQLValidator 执行语法检查和 EXPLAIN
    ↓
发现表不存在
    ↓
route_after_validation
    ↓
repair_sql_node
    ↓
SQLRepairAgent
    ↓
根据错误信息和 schema_context 修复 SQL
    ↓
validate_sql_node
    ↓
重新校验
    ↓
校验通过
    ↓
route_after_validation
    ↓
END
```

预期日志中应当能够看到以下关键内容：

```
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_repair_scenario.py
================================================================================
SQL 自动修复场景测试
================================================================================
测试问题： 统计每人项目管理的个数
是否执行： False
最大修复次数： 3
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8555.38it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
检索到的数据库: ['smp']
检索到的表数量: 5

================================================================================
测试模式：已注入错误 SQL
================================================================================
SELECT
    COUNT(*) AS test_count
FROM `__chatbi_test_missing_table__`
================================================================================
检索到的数据库： ['smp']
schema_context 长度： 3165
================================================================================
SQL 自动修复测试结果
================================================================================
问题：统计每人项目管理的个数
最终 SQL：
SELECT
    COUNT(*) AS test_count
FROM `dms_project_t`
数据库：smp
SQL 是否有效：True
修复次数：1
当前步骤：validate
验证结果：
{
  "valid": true,
  "errors": [],
  "sql_parsed": "SELECT COUNT(*) AS test_count FROM `dms_project_t`",
  "is_select": true,
  "is_safe": true,
  "executed": false,
  "explain": {
    "valid": true,
    "error": null,
    "explain_result": [
      [
        1,
        "SIMPLE",
        "dms_project_t",
        null,
        "index",
        null,
        "PRIMARY",
        "4",
        null,
        3,
        100.0,
        "Using index"
      ]
    ]
  },
  "validation_level": "explain_passed"
}

修复历史：
[
  {
    "attempt": 1,
    "original_sql": "\nSELECT\n    COUNT(*) AS test_count\nFROM `__chatbi_test_missing_table__`\n",
    "error": "查询失败: (1146, \"Table 'smp.__chatbi_test_missing_table__' doesn't exist\")",
    "fixed_sql": "SELECT\n    COUNT(*) AS test_count\nFROM `dms_project_t`",
    "syntax_validation": {
      "valid": true,
      "errors": [],
      "sql_parsed": "SELECT COUNT(*) AS test_count FROM `dms_project_t`",
      "is_select": true,
      "is_safe": true
    },
    "syntax_valid": true,
    "validation": {
      "valid": true,
      "errors": [],
      "sql_parsed": "SELECT COUNT(*) AS test_count FROM `dms_project_t`",
      "is_select": true,
      "is_safe": true,
      "executed": false,
      "explain": {
        "valid": true,
        "error": null,
        "explain_result": [
          [
            1,
            "SIMPLE",
            "dms_project_t",
            null,
            "index",
            null,
            "PRIMARY",
            "4",
            null,
            3,
            100.0,
            "Using index"
          ]
        ]
      },
      "validation_level": "explain_passed"
    },
    "is_valid": true,
    "model": "deepseek-flash",
    "usage": {
      "prompt_tokens": 2005,
      "completion_tokens": 20,
      "total_tokens": 2025,
      "prompt_tokens_details": {
        "cached_tokens": 384
      },
      "prompt_cache_hit_tokens": 384,
      "prompt_cache_miss_tokens": 1621
    },
    "full_response": "```sql\nSELECT\n    COUNT(*) AS test_count\nFROM `dms_project_t`\n```"
  }
]

执行结果：null
================================================================================
自动修复验证：通过
修复次数： 1
最终 SQL 已通过校验，本次未执行查询
================================================================================
```

实际错误信息和修复次数以运行结果为准，不要求必须恰好修复一次。

如果最终校验通过，且 `execute=False`，最终结果应当满足：

| 检查项       | 预期结果       |
| ------------ | -------------- |
| 初始 SQL     | 包含不存在的表 |
| 初始校验     | 失败           |
| 修复次数     | 大于 0         |
| 修复历史     | 包含修复记录   |
| 最终 SQL     | 非空           |
| 最终校验     | 通过           |
| 执行节点     | 不进入         |
| execution    | None           |
| current_step | validate       |

这里尤其需要注意：

前六节已经确定，当 SQL 校验通过且 `execute=False` 时，`route_after_validation` 会直接结束工作流。

因此，最终的 `current_step` 应当是validate ，而不是execute_skipped ，也不应该出现 SQL 实际执行结果。

#### **5.2.4 开启 SQL 执行，验证修复后的 SQL**

如果上一项测试已经确认修复后的 SQL 可以通过校验，则进一步开启 SQL 执行。

执行：

```bash
cd /data/chatbi

source venv/bin/activate

python tests/test_repair_scenario.py \
    --execute
```

此时 execute = True

预期流程：

```
generate_sql_node
    ↓
注入错误 SQL
    ↓
validate_sql_node
    ↓
校验失败
    ↓
repair_sql_node
    ↓
SQLRepairAgent 修复 SQL
    ↓
validate_sql_node
    ↓
校验通过
    ↓
route_after_validation
    ↓
execute_sql_node
    ↓
Pipeline._execute_with_limit()
    ↓
END
```

运行结果节选

```text
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_repair_scenario.py \
>     --execute
================================================================================
SQL 自动修复场景测试
================================================================================
测试问题： 统计每人项目管理的个数
是否执行： True
最大修复次数： 3
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|████████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8086.49it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
检索到的数据库: ['smp']
检索到的表数量: 5
================================================================================
测试模式：已注入错误 SQL
================================================================================
SELECT
    COUNT(*) AS test_count
FROM `__chatbi_test_missing_table__`
================================================================================
检索到的数据库： ['smp']
schema_context 长度： 3165
================================================================================
SQL 自动修复测试结果
================================================================================
问题：统计每人项目管理的个数

最终 SQL：
SELECT
    COUNT(*) AS test_count
FROM `dms_project_t`
数据库：smp
SQL 是否有效：True
修复次数：1
当前步骤：execute
验证结果：
{
  "valid": true,
  "errors": [],
  "sql_parsed": "SELECT COUNT(*) AS test_count FROM `dms_project_t`",
  "is_select": true,
  "is_safe": true,
  "executed": false,
  "explain": {
    "valid": true,
    "error": null,
    "explain_result": [
      [
        1,
        "SIMPLE",
        "dms_project_t",
        null,
        "index",
        null,
        "PRIMARY",
        "4",
        null,
        3,
        100.0,
        "Using index"
      ]
    ]
  },
  "validation_level": "explain_passed"
}

修复历史：
[
  {
    "attempt": 1,
    "original_sql": "\nSELECT\n    COUNT(*) AS test_count\nFROM `__chatbi_test_missing_table__`\n",
    "error": "查询失败: (1146, \"Table 'smp.__chatbi_test_missing_table__' doesn't exist\")",
    "fixed_sql": "SELECT\n    COUNT(*) AS test_count\nFROM `dms_project_t`",
    "syntax_validation": {
      "valid": true,
      "errors": [],
      "sql_parsed": "SELECT COUNT(*) AS test_count FROM `dms_project_t`",
      "is_select": true,
      "is_safe": true
    },
    "syntax_valid": true,
    "validation": {
      "valid": true,
      "errors": [],
      "sql_parsed": "SELECT COUNT(*) AS test_count FROM `dms_project_t`",
      "is_select": true,
      "is_safe": true,
      "executed": false,
      "explain": {
        "valid": true,
        "error": null,
        "explain_result": [
          [
            1,
            "SIMPLE",
            "dms_project_t",
            null,
            "index",
            null,
            "PRIMARY",
            "4",
            null,
            3,
            100.0,
            "Using index"
          ]
        ]
      },
      "validation_level": "explain_passed"
    },
    "is_valid": true,
    "model": "deepseek-flash",
    "usage": {
      "prompt_tokens": 2005,
      "completion_tokens": 20,
      "total_tokens": 2025,
      "prompt_tokens_details": {
        "cached_tokens": 1792
      },
      "prompt_cache_hit_tokens": 1792,
      "prompt_cache_miss_tokens": 213
    },
    "full_response": "```sql\nSELECT\n    COUNT(*) AS test_count\nFROM `dms_project_t`\n```"
  }
]

执行结果：
{
  "success": true,
  "columns": [
    "test_count"
  ],
  "rows": [
    [
      3
    ]
  ],
  "row_count": 1,
  "error": null
}
================================================================================
自动修复验证：通过
修复次数： 1
最终 SQL 执行：成功
================================================================================
```

预期结果：

| 检查项            | 预期结果 |
| ----------------- | -------- |
| 初始 SQL 校验     | 失败     |
| 自动修复          | 执行     |
| 修复次数          | 大于 0   |
| 最终 SQL 校验     | 通过     |
| execute           | True     |
| execution.success | True     |
| current_step      | execute  |

如果修复后执行成功，结果可能类似：

```
{
  "success": true,
  "is_valid": true,
  "repair_attempts": 1,
  "current_step": "execute",
  "execution": {
    "success": true,
    "row_count": 1,
    "error": null
  }
}
```

以上仅为结果结构示例，实际修复次数、SQL 和返回行数以运行结果为准。需要特别注意，SQL 执行成功并不代表业务结果正确。

因此，测试完成后还需要检查：

- 修复后的 SQL 是否使用了正确的业务表。
- 是否使用了正确的字段。
- 表关联关系是否合理。
- 聚合字段和 GROUP BY 是否符合业务要求。
- 返回结果是否符合预期。

#### **5.2.5 验证最大修复次数**

前面的测试使用真实 LLM 修复 SQL，修复次数取决于模型生成结果，不能保证每次都执行三轮修复。

例如，第一次修复就通过校验时：

```
{
  "is_valid": true,
  "repair_attempts": 1
}
```

这属于正常情况。

但是，如果要验证 `max_repair_attempts=3` 是否能够阻止无限循环，就不应该依赖 LLM 随机生成错误 SQL。

建议使用 Mock 固定 SQL 校验失败结果，同时模拟 SQLRepairAgent 始终返回非空 SQL。

这样可以专门验证 LangGraph 的修复次数控制逻辑，而不需要真实调用 LLM，也不需要实际执行数据库查询。

创建：`/data/chatbi/tests/test_repair_limit.py`

代码如下：

```python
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
import sys

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from apps.workflow.graph_runner import ChatBIGraphRunner
from apps.workflow.graph import SQLValidator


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

执行：

```bash
cd /data/chatbi

source venv/bin/activate

python tests/test_repair_limit.py
```

预期结果：

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_repair_limit.py
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|███████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8389.34it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成
检索到的数据库: ['bfpms_prod', 'smp']
检索到的表数量: 5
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
```

这个测试的价值在于：

- 不依赖 LLM 是否能够修复 SQL。
- 不依赖数据库中是否存在某个字段。
- 不需要真正执行 SQL。
- 能够稳定验证最多修复三次的工作流控制逻辑。

需要注意，该测试只验证工作流循环和次数限制，不用于验证真实 SQLValidator 的数据库校验能力。

#### **5.2.6 验证关闭自动修复**

关闭自动修复后，如果初始 SQL 校验失败，工作流应该直接结束。为了避免真实 LLM 恰好生成正确 SQL，仍然使用上一节的故障注入思路。

创建：`/data/chatbi/tests/test_repair_disabled.py`

```python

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
import sys

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)

if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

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

运行结果如下

```bash
(venv) [opsadm@bd-node-06 chatbi]$ python tests/test_repair_disabled.py
================================================================================
测试：关闭自动 SQL 修复
================================================================================
初始化 ChatBI LangGraph Runner...
初始化检索服务...
Loading weights: 100%|███████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6152.54it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
ChatBI LangGraph Runner 初始化完成

测试配置：
auto_repair=False
max_repair_attempts=3
execute=False

================================================================================
关闭自动修复测试结果
================================================================================
SQL: SELECT COUNT(*) AS test_count FROM `dms_project_t`
is_valid: False
repair_enabled: False
repair_attempts: 0
repair_history: []
current_step: validate
execution: None

方法调用次数：
generate_sql: 1
validate: 1
repair_sql: 0

================================================================================
测试通过：关闭自动修复后，工作流正常结束
================================================================================
```

预期结果：

| 检查项              | 预期结果   | 验证目的               |
| ------------------- | ---------- | ---------------------- |
| SQL 生成            | 1 次       | 确认生成节点正常执行   |
| SQL 校验            | 1 次       | 确认校验节点正常执行   |
| SQL 校验结果        | False      | 制造确定的失败场景     |
| repair_enabled      | False      | 确认自动修复关闭       |
| SQLRepairAgent 调用 | 0 次       | 确认没有进入修复节点   |
| repair_attempts     | 0          | 确认修复次数没有增加   |
| repair_history      | `[]`       | 确认没有修复记录       |
| execution           | `None`     | 确认没有执行 SQL       |
| current_step        | `validate` | 确认工作流在校验后结束 |

**本测试验证的核心逻辑是：**

```text
generate_sql
     |
     v
validate
     |
     | is_valid = False
     |
     v
route_after_validation
     |
     | repair_enabled = False
     |
     v
    END
```

这一测试主要验证 `repair_enabled=False` 时的路由行为。

### **5.3 测试结果分析与问题排查**

#### **5.3.1 自动修复成功的判断标准**

不能只根据测试脚本最后是否输出“测试通过”判断自动修复成功，需要结合工作流状态和实际结果进行分析。

建议采用以下判断标准：

| 验证项目 | 通过条件                 | 验证目的                        |
| -------- | ------------------------ | ------------------------------- |
| 错误注入 | 初始 SQL 引用不存在的表  | 确保测试真正制造了错误          |
| 初始校验 | `is_valid=False`         | 确保 SQLValidator 发现错误      |
| 修复节点 | `repair_attempts>0`      | 确保进入了修复流程              |
| 修复历史 | 包含修复记录             | 确保修复过程被记录              |
| 修复结果 | `fixed_sql` 非空         | 确保 Agent 返回了 SQL           |
| 最终校验 | `is_valid=True`          | 确保修复后的 SQL 通过数据库校验 |
| SQL 执行 | `execution.success=True` | 确保最终 SQL 能够执行           |

如果测试采用 `execute=False`，则不应要求 `execution.success=True`，而应检查：

```python
result.get("is_valid") is True
result.get("execution") is None
result.get("current_step") == "validate"
```

如果测试采用 `execute=True`，则应检查：

```python
result.get("is_valid") is True

execution = result.get("execution") or {}

execution.get("success") is True
```

此外，还应检查最终 SQL 的业务逻辑，而不能仅依据上述技术条件判断业务结果正确。

#### **5.3.2 常见问题排查**

**问题一：SQL 校验失败，但没有进入修复节点**

重点检查：

```text
repair_enabled
repair_attempts
max_repair_attempts
repair_terminated
```

确认：

- 自动修复没有被关闭。
- 当前修复次数尚未达到上限。
- 没有因为修复结果为空而终止修复。

同时检查 `route_after_validation()` 的路由日志。

**问题二：修复节点没有获取到表结构**

重点检查：

```
state.get("schema_context")
```

如果为空，需要检查：

- Text2SQLAgent 是否返回 `schema_context`。
- `generate_sql_node` 是否将其保存到 State。
- `repair_sql_node` 是否将其传递给 SQLRepairAgent。
- PromptTemplates 是否将其加入修复消息。

**问题三：SQLRepairAgent 返回了修复 SQL，但仍然校验失败**

这是正常情况下可能发生的情况。

SQLRepairAgent 的语法检查不能代替数据库校验。修复后的 SQL 仍然可能引用不存在的字段、错误的关联关系或不正确的数据库对象。

应检查：

```
repair_history
validation
is_valid
```

根据每一轮的错误信息判断模型是否真正解决了上一轮问题。

**问题四：修复次数达到上限后仍然继续修复**

检查：

```
repair_attempts < max_repair_attempts
```

以及 `route_after_validation()` 是否正确处理最大修复次数。

还需要确认每次进入 `repair_sql_node` 后，`repair_attempts` 都正确增加。

**问题五：SQL 校验通过，但没有执行 SQL**

检查 execute ，如果：is_valid is True 和  execute is False ，工作流直接结束是正确行为，不属于执行节点故障。

如果 `execute=True`，但没有执行，则继续检查 Pipeline 返回的 `execution` 和 `current_step`。

**问题六：SQL 执行成功，但没有返回数据**

需要区分：

- SQL 执行成功，返回 0 行。
- SQL 执行失败，发生数据库异常。
- SQL 执行成功，但查询条件或关联关系不符合业务预期。

这三种情况不能混为一谈。尤其需要检查修复后的 SQL 是否为了消除数据库错误而删除了必要的关联条件或业务字段。

### **5.4 回归测试**

完成错误 SQL 修复测试后，需要重新执行正常 SQL 生成、校验和执行测试。

```bash
cd /data/chatbi

source venv/bin/activate

python tests/test_graph_runner_execute.py \
    --question "统计每人项目管理的个数" \
    --execute \
    --max-repair-attempts 3
```

预期结果：

```
======================================================================
2026-11-18 11:07:03,200 [INFO] 基础返回结构检查通过
2026-11-18 11:07:03,201 [INFO] SQL 生成检查通过
2026-11-18 11:07:03,201 [INFO] SQL 校验通过
2026-11-18 11:07:03,201 [INFO] SQL 执行成功

======================================================================
测试通过：SQL 生成、校验及数据库执行流程正常
======================================================================
```

这一步用于确认错误注入测试没有影响正常的 SQL 生成和执行流程。

### **5.5 本章小结**

本章通过故障注入方式，对 ChatBI 系统的 SQL 自动修复机制进行了场景设计和测试。

与正常 SQL 测试不同，本章人为制造不存在的数据库表，确保初始 SQL 能够触发数据库校验错误，从而验证自动修复工作流。

通过测试，可以验证以下功能：

1. SQLValidator 能够发现不存在的数据库表。
2. LangGraph 能够根据 SQL 校验结果进入修复节点。
3. SQLRepairAgent 能够接收错误信息和检索到的数据库表结构。
4. 修复后的 SQL 能够重新进入 SQL 校验节点。
5. 多轮修复能够按照最大修复次数进行控制。
6. 关闭自动修复后，校验失败的 SQL 不会进入修复节点。
7. 修复后的 SQL 校验通过且允许执行时，能够进入 Pipeline 的 SQL 执行流程。

SQL 通过语法检查、数据库 EXPLAIN 并成功执行，只能说明 SQL 满足当前系统的技术校验条件。最终查询结果是否符合业务需求，还需要通过实际业务数据和统计口径进行验证。

## 6. API 接入 GraphRunner

前面已经完成了 `Text2SQLPipeline`、LangGraph 工作流和 `ChatBIGraphRunner` 的实现，并通过独立测试验证了 GraphRunner 的基本执行能力。

目前，工作流虽然已经完成 LangGraph 化，但 FastAPI 接口仍需要完成相应调整。第五章的 API 主要围绕传统 `Text2SQLPipeline` 设计，现在需要将同步 Chat 接口的调用入口切换为 `ChatBIGraphRunner`，使外部客户端能够通过 HTTP 接口调用完整的 LangGraph 工作流。

本节的目标不是重新实现 SQL 生成、校验、修复和执行逻辑，而是完成现有 API 层与 GraphRunner 之间的适配。

本节主要完成以下工作：

1. 更新 API 依赖注入，将 `ChatBIGraphRunner` 作为单例提供给 FastAPI。
2. 更新 `/api/v1/chat` 接口，调用 GraphRunner 的 `run()` 方法。
3. 调整 Pydantic 请求和响应模型，使其与当前工作流返回结构一致。
4. 统一模块导入方式，避免同一个模块被不同路径重复导入。
5. 启动 FastAPI，分别验证 SQL 生成、SQL 校验、SQL 执行和自动修复参数传递。

本节完成后的调用关系如下：

```mermaid
flowchart TD
    A[HTTP Client] --> B[FastAPI]
    B --> C[Dependencies]
    C --> D[ChatBIGraphRunner]
    D --> E[Text2SQLPipeline]
    E --> F[LangGraph Workflow]

    F --> G[Text2SQLAgent]
    F --> H[SQLValidator]
    F --> I[SQLRepairAgent]
    F --> J[SQL Execution]

    J --> F
    F --> E
    E --> D
    D --> B
    B --> A
```

这里需要明确各层的职责：

| 模块               | 职责                                                      |
| ------------------ | --------------------------------------------------------- |
| FastAPI            | 接收 HTTP 请求、校验请求参数、返回 HTTP 响应              |
| dependencies.py    | 初始化并缓存 GraphRunner，向 API 提供依赖                 |
| ChatBIGraphRunner  | 对外提供统一的工作流调用入口                              |
| Text2SQLPipeline   | 管理 Agent、Validator、Repair Agent、数据库服务等业务对象 |
| LangGraph Workflow | 通过节点和条件边编排 SQL 生成、验证、修复和执行           |

API 层不直接操作 LangGraph 的 `StateGraph`、`ChatBIState`，也不直接调用 Agent、Validator 或 MySQLService。

### **6.1 依赖注入更新（dependencies.py）**

第五章中，API 依赖注入主要返回 `Text2SQLPipeline`。现在工作流的统一调用入口已经变为 `ChatBIGraphRunner`，因此需要调整依赖注入模块。

这里使用 `lru_cache()` 缓存 Runner 实例。

原因是 `ChatBIGraphRunner` 初始化时会创建或持有 Pipeline，而 Pipeline 初始化过程中可能加载 RAG 检索服务、Embedding 模型、FAISS 索引和 LLM 服务。

如果每次 HTTP 请求都重新创建 Runner，会造成重复初始化，增加请求延迟和资源消耗。

因此，教学环境采用单进程、单 Runner 实例的方式运行。

**修改文件：**`/data/chatbi/apps/api/dependencies.py`

完整代码如下：

```python
# -*- coding: utf-8 -*-
"""
ChatBI API 依赖注入

统一创建并缓存 ChatBIGraphRunner。
API 层通过 Depends 获取 Runner，不直接创建 Pipeline 或工作流。
"""

import os
import sys
from functools import lru_cache
from pathlib import Path


# ============================================================
# 1. 项目路径
# ============================================================

# 当前文件：
# /data/chatbi/apps/api/dependencies.py
#
# parents[0] = /data/chatbi/apps/api
# parents[1] = /data/chatbi/apps
# parents[2] = /data/chatbi

PROJECT_ROOT = Path(__file__).resolve().parents[2]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# 统一使用 apps.workflow 导入路径。
from apps.workflow.graph_runner import ChatBIGraphRunner


# ============================================================
# 2. GraphRunner 单例
# ============================================================

@lru_cache(maxsize=1)
def get_graph_runner() -> ChatBIGraphRunner:
    """
    获取 ChatBIGraphRunner 单例。

    第一次调用时初始化 Runner；
    后续请求复用同一个实例。

    配置通过环境变量读取。
    """

    llm_provider = os.getenv(
        "LLM_PROVIDER",
        "deepseek"
    )

    api_key = os.getenv("DEEPSEEK_API_KEY")

    top_k = int(
        os.getenv("TOP_K", "5")
    )

    auto_repair = (
        os.getenv("AUTO_REPAIR", "true")
        .strip()
        .lower()
        in ("true", "1", "yes", "on")
    )

    max_repair_attempts = int(
        os.getenv("MAX_REPAIR_ATTEMPTS", "3")
    )

    return ChatBIGraphRunner(
        llm_provider=llm_provider,
        api_key=api_key,
        top_k=top_k,
        auto_repair=auto_repair,
        max_repair_attempts=max_repair_attempts
    )


# ============================================================
# 3. FastAPI 依赖入口
# ============================================================

def get_graph_runner_instance() -> ChatBIGraphRunner:
    """
    FastAPI Depends 使用的依赖入口。
    """

    return get_graph_runner()


# ============================================================
# 4. 兼容第五章已有的文本流式接口
# ============================================================

def get_pipeline():
    """
    获取 GraphRunner 内部使用的 Pipeline。

    第五章已有的文本流式接口仍然通过 Pipeline.stream_run()
    工作。这里从已经初始化的 Runner 中获取 Pipeline，
    避免为了兼容旧流式接口再次初始化一套 Pipeline。
    """

    return get_graph_runner().pipeline
```

这里有几个需要注意的地方。

**第一，API 的同步接口只依赖 GraphRunner。**

后续同步接口通过：`runner = Depends(get_graph_runner_instance)` ，获取统一的工作流入口，不再直接调用 `pipeline.run()`。

**第二，最大修复次数在 Runner 初始化时配置。**

当前 `ChatBIGraphRunner` 的 `run()` 方法不支持单次请求动态修改 `max_repair_attempts`。最大修复次数通过 Runner 初始化参数设置，因此本节不在 `ChatRequest` 中增加该参数，也不向 `runner.run()` 传递该参数。

**第三，保留第五章的文本流式接口。**

第五章已经实现的 `Pipeline.stream_run()` 属于原有文本流式能力。本节通过 `get_pipeline()` 从同一个 Runner 获取 Pipeline，避免创建第二套模型和检索服务实例。

这里仅保留原有流式接口，不在本节实现 LangGraph 节点级流式事件。后续章节再统一处理新的流式架构。

### **6.2 API 入口更新（main.py）**

依赖注入完成后，需要修改 FastAPI 入口，使同步 Chat 接口调用 GraphRunner。

API 层只负责四件事：

1. 接收 HTTP 请求。
2. 将请求参数传递给 `ChatBIGraphRunner.run()`。
3. 将 Runner 返回结果映射为 `ChatResponse`。
4. 处理接口异常。

当前 GraphRunner 的同步调用接口为：

```python
runner.run(
    question=...,
    top_k=...,
    execute=...,
    db_config_name=...,
    db_name=...,
    auto_repair=...,
    do_validate=...,
    temperature=...,
    max_tokens=...
)
```

需要注意：

- API 请求中的 `do_validate` 对应工作流的校验开关。
- API 请求中的 `execute` 对应工作流的执行开关。
- `auto_repair` 控制是否允许自动修复。
- `max_repair_attempts` 由 Runner 初始化配置控制，不通过本次请求传递。

**修改文件：**`/data/chatbi/apps/api/main.py`

完整代码如下：

```python
# -*- coding: utf-8 -*-
"""
ChatBI FastAPI 应用入口

同步 Chat 接口通过 ChatBIGraphRunner 调用 LangGraph 工作流。
第五章已有的文本流式接口继续保留。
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


# ============================================================
# 1. 日志配置
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)

logger = logging.getLogger("chatbi.api")


# ============================================================
# 2. FastAPI 应用
# ============================================================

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


# ============================================================
# 3. 健康检查
# ============================================================

@app.get(
    "/health",
    response_model=HealthResponse
)
def health() -> HealthResponse:
    """
    存活检查。

    只检查 FastAPI 进程是否能够正常响应，
    不初始化 RAG、Embedding 和 LLM 服务。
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

    通过依赖注入获取 GraphRunner。
    如果 Runner 初始化失败，该接口无法正常返回 READY。

    注意：此接口只确认 Runner 初始化成功，
    不代表 MySQL 和 LLM 的所有外部依赖均已完成连通性检查。
    """

    return {
        "status": "READY",
        "workflow": "langgraph"
    }


# ============================================================
# 4. 同步 Chat 接口
# ============================================================

@app.post(
    "/api/v1/chat",
    response_model=ChatResponse
)
def chat(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance)
) -> ChatResponse:
    """
    ChatBI 同步对话接口。

    通过 ChatBIGraphRunner 调用完整工作流。
    """

    start_time = time.time()

    logger.info(
        "收到 ChatBI 请求: %s",
        request.question
    )

    try:

        # ----------------------------------------------------
        # 4.1 调用 GraphRunner
        # ----------------------------------------------------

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

        # ----------------------------------------------------
        # 4.2 映射验证结果
        # ----------------------------------------------------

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
                errors=validation_data.get("errors", []),
                sql_parsed=validation_data.get("sql_parsed"),
                explain=validation_data.get("explain"),
                execution=validation_data.get("execution")
            )

        # ----------------------------------------------------
        # 4.3 映射 Schema 检索结果
        # ----------------------------------------------------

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

        # ----------------------------------------------------
        # 4.4 映射修复结果
        # ----------------------------------------------------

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
                "is_valid": result.get("is_valid", False),
                "repair_history": repair_history
            }

        # ----------------------------------------------------
        # 4.5 构造 API 响应
        # ----------------------------------------------------

        response = ChatResponse(
            success=result.get("success", False),
            question=request.question,

            sql=result.get("sql"),
            sql_display=result.get("sql_display"),
            sql_raw=result.get("sql_raw"),

            # 未执行校验时，is_valid 应为 None，
            # 不能将“未校验”解释为“校验通过”。
            is_valid=result.get("is_valid"),

            validation=validation_response,

            databases=result.get("databases") or [],
            primary_database=result.get("primary_database"),
            tables=tables_response,

            repair=repair_response,
            fixed_count=result.get("repair_attempts", 0),

            # 实际 SQL 执行结果位于顶层 result 字段。
            # execute=False 时通常为 None。
            result=result.get("execution"),

            model=result.get("model"),
            usage=result.get("usage"),

            error=result.get("error"),
            elapsed=elapsed
        )

        return response

    except Exception as e:

        logger.exception("ChatBI 请求失败")

        return ChatResponse(
            success=False,
            question=request.question,
            error=str(e),
            elapsed=time.time() - start_time
        )


# ============================================================
# 5. 保留第五章已有的文本流式接口
# ============================================================

@app.post("/api/v1/chat/stream")
async def chat_stream(
    request: ChatRequest,
    pipeline=Depends(get_pipeline)
):
    """
    第五章已有的文本流式接口。

    该接口仍然使用 Pipeline.stream_run()，
    只流式输出 SQL 生成阶段的文本内容。

    本节不将其改造成 LangGraph 节点级 SSE。
    """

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

            logger.exception("文本流式请求失败")

            yield (
                "data: [ERROR] "
                "流式生成失败，请查看服务端日志\n\n"
            )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive"
        }
    )


# ============================================================
# 6. 本地启动入口
# ============================================================

if __name__ == "__main__":

    import uvicorn

    uvicorn.run(
        "apps.api.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False
    )
```

#### **6.2.1 API 返回字段映射说明**

GraphRunner 返回的是工作流执行结果字典，FastAPI 需要将其转换为 Pydantic 响应模型。

主要字段映射如下：

| API 响应字段       | GraphRunner 返回字段       | 说明                   |
| ------------------ | -------------------------- | ---------------------- |
| `success`          | `success`                  | 工作流整体处理是否成功 |
| `sql`              | `sql`                      | 最终 SQL               |
| `sql_display`      | `sql_display`              | 展示用 SQL             |
| `sql_raw`          | `sql_raw`                  | LLM 原始响应           |
| `is_valid`         | `is_valid`                 | SQL 是否通过验证       |
| `validation`       | `validation`               | SQL 校验结果           |
| `databases`        | `databases`                | 涉及数据库             |
| `primary_database` | `primary_database`         | 主数据库               |
| `tables`           | `tables`                   | Schema 检索结果        |
| `repair`           | 根据 `repair_history` 组织 | API 层组织的修复摘要   |
| `fixed_count`      | `repair_attempts`          | 修复尝试次数           |
| `result`           | `execution`                | 实际 SQL 执行结果      |
| `model`            | `model`                    | 使用的 LLM 模型        |
| `usage`            | `usage`                    | Token 使用情况         |
| `error`            | `error`                    | 错误信息               |
| `elapsed`          | API 层计算                 | 请求耗时               |

这里需要特别区分两个字段：

- `validation`：SQL 校验阶段的结果，当前工作流使用 `execute=False` 进行校验，因此不应将实际查询数据放在 `validation.execution` 中。
- `result`：只有工作流进入实际 SQL 执行节点后，才会包含真实查询结果。

当 `execute=False` 且 SQL 校验通过时，工作流会在验证节点之后结束，不会进入 `execute_sql_node`。此时通常表现为：

```json
{
    "is_valid": True,
    "current_step": "validate",
    "execution": None
}
```

不能将这种情况描述为执行节点返回了 `execute_skipped`。

此外，当前 API 的异常处理沿用原有方式：捕获异常后返回 `success=False` 的 `ChatResponse`。因此，异常情况下 HTTP 状态码仍可能是 200，调用方需要检查响应中的 `success` 和 `error` 字段。这是本节保留的现有接口行为，不在这里改变 REST API 的错误状态码策略。

#### **6.2.2 更新 API 数据模型（models.py）**

API 请求和响应模型需要与当前 GraphRunner 的参数及返回结果保持一致。

前面的实现中已经出现过两个兼容问题。

**问题一：**`ChatRequest.validate` **与 Pydantic 冲突。**

Pydantic 的 `BaseModel` 已经定义了 `validate` 方法，因此不能再将请求字段命名为 `validate`。

本项目统一使用：do_validate: bool

API 层将其传递给：runner.run(do_validate=request.do_validate)

**问题二：DeepSeek 的 usage 包含嵌套对象。**

例如：

```json
{
  "prompt_tokens": 1518,
  "completion_tokens": 33,
  "total_tokens": 1551,
  "prompt_tokens_details": {
    "cached_tokens": 1408
  }
}
```

因此，不能将 `usage` 定义为 `Dict[str, int] `，应改为 `Dict[str, Any]`

此外，未执行 SQL 校验时，`is_valid` 可能为 `None`，所以响应模型也必须允许该值。

**修改文件：**`/data/chatbi/apps/api/models.py`

完整代码如下：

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

    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Schema 检索数量"
    )

    execute: bool = Field(
        default=False,
        description="是否执行生成的 SQL"
    )

    do_validate: bool = Field(
        default=True,
        description="是否验证生成的 SQL"
    )

    auto_repair: bool = Field(
        default=True,
        description="是否自动修复无效 SQL"
    )

    db_config_name: Optional[str] = Field(
        default=None,
        description="数据库配置名称"
    )

    db_name: Optional[str] = Field(
        default=None,
        description="具体数据库名称，不指定时自动识别"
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
    """SQL 验证结果"""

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
        description="验证阶段执行结果，当前工作流通常为 None"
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
        description="工作流是否成功"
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
        description="LLM 原始响应"
    )

    is_valid: Optional[bool] = Field(
        None,
        description="SQL 是否有效，未执行校验时为 None"
    )

    validation: Optional[ValidationResult] = Field(
        None,
        description="SQL 校验结果"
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
        description="SQL 自动修复结果"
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

    # DeepSeek usage 可能包含嵌套对象。
    usage: Optional[Dict[str, Any]] = Field(
        None,
        description="Token 使用情况"
    )

    error: Optional[str] = Field(
        None,
        description="错误信息"
    )

    elapsed: Optional[float] = Field(
        None,
        description="请求耗时（秒）"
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

这里不再单独定义旧版的 `RepairHistoryItem` 和 `RepairResult`。原因是当前 Graph 工作流的修复历史字段比旧版 API 模型更加丰富，例如：

```json
{
    "attempt": 1,
    "original_sql": "...",
    "error": "...",
    "fixed_sql": "...",
    "syntax_validation": {},
    "syntax_valid": True,
    "validation": None,
    "is_valid": None,
    "model": "...",
    "usage": None,
    "full_response": "..."
}
```

如果继续使用旧版的强类型 `RepairHistoryItem`，可能出现字段不匹配或修复信息丢失。

本节将修复记录保存在 `repair` 的字典结构中，API 层不再重新定义工作流内部的修复数据契约。

### **6.3 模块导入与 API 验证**

完成依赖注入、API 入口和数据模型修改后，需要进行模块导入、模型兼容性和接口验证。

#### **6.3.1 更新 Workflow 和api模块导出（init.py）**

为了方便其他模块调用，可以在 `apps/workflow/__init__.py` 中统一导出工作流相关类和函数。

**修改文件：**`/data/chatbi/apps/workflow/__init__.py`

完整代码如下：

```python
# -*- coding: utf-8 -*-
"""
ChatBI Workflow 模块
"""

from .pipeline import Text2SQLPipeline
from .state import ChatBIState
from .graph import create_workflow
from .graph_runner import ChatBIGraphRunner


__all__ = [
    "Text2SQLPipeline",
    "ChatBIState",
    "create_workflow",
    "ChatBIGraphRunner",
]
```

这样，其他模块可以统一使用`from apps.workflow import ChatBIGraphRunner` ，同时，本项目统一采用 `apps.workflow` 作为导入路径，

不要混用`from workflow.graph_runner import ChatBIGraphRunner` 和 `from apps.workflow.graph_runner import ChatBIGraphRunner`

两种导入方式可能导致同一源码被 Python 以不同模块名加载，增加类身份判断、模块级变量和测试 Mock 的复杂度。

**修改文件：**`/data/chatbi/apps/api//__init__.py`

```python
cat > apps/api/__init__.py <<'PY'
# -*- coding: utf-8 -*-
"""
ChatBI API 模块
"""

from .models import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    ValidationResult,
    TableInfo,
)

__all__ = [
    "ChatRequest",
    "ChatResponse",
    "HealthResponse",
    "ValidationResult",
    "TableInfo",
]
PY
```



#### **6.3.2 验证模块导入**

先检查代码语法：

```bash
cd /data/chatbi

source venv/bin/activate

python -m py_compile \
    apps/api/dependencies.py \
    apps/api/models.py \
    apps/api/main.py \
    apps/workflow/__init__.py
```

如果没有输出，说明语法编译检查通过。接下来验证模块导入：

```bash
cd /data/chatbi

python - <<'PY'
from apps.workflow import (
    ChatBIGraphRunner,
    Text2SQLPipeline,
    create_workflow,
    ChatBIState
)

from apps.api.dependencies import (
    get_graph_runner,
    get_graph_runner_instance,
    get_pipeline
)

from apps.api.models import (
    ChatRequest,
    ChatResponse
)

print("所有模块导入成功")

print("ChatBIGraphRunner:", ChatBIGraphRunner)
print("Text2SQLPipeline:", Text2SQLPipeline)
print("create_workflow:", create_workflow)
print("ChatBIState:", ChatBIState)

print("ChatRequest:", ChatRequest)
print("ChatResponse:", ChatResponse)
PY
```

预期输出结构如下：

```text
所有模块导入成功
ChatBIGraphRunner: <class 'apps.workflow.graph_runner.ChatBIGraphRunner'>
Text2SQLPipeline: <class 'apps.workflow.pipeline.Text2SQLPipeline'>
create_workflow: <function create_workflow at 0x7f5cb57d9480>
ChatBIState: <class 'apps.workflow.state.ChatBIState'>
ChatRequest: <class 'apps.api.models.ChatRequest'>
ChatResponse: <class 'apps.api.models.ChatResponse'>
```

具体模块路径和函数地址以当前 Python 环境输出为准。

#### **6.3.3 验证 API 数据模型**

在启动服务之前，先检查请求模型和响应模型是否能够正确处理关键字段。

执行：

```bash
cd /data/chatbi

python - <<'PY'
from apps.api.models import ChatRequest, ChatResponse


# ============================================================
# 1. 检查 do_validate 字段
# ============================================================

request = ChatRequest(
    question="统计每人项目管理的个数",
    execute=False,
    do_validate=True
)

print("do_validate:", request.do_validate)


# ============================================================
# 2. 检查嵌套 usage
# ============================================================

response = ChatResponse(
    success=True,
    question="测试",
    usage={
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "total_tokens": 120,
        "prompt_tokens_details": {
            "cached_tokens": 50
        }
    }
)

print("usage:", response.usage)


# ============================================================
# 3. 检查未校验时 is_valid=None
# ============================================================

response_without_validation = ChatResponse(
    success=True,
    question="测试",
    is_valid=None
)

print(
    "未校验时 is_valid:",
    response_without_validation.is_valid
)


# ============================================================
# 4. 检查默认请求参数
# ============================================================

default_request = ChatRequest(
    question="测试"
)

print("默认 top_k:", default_request.top_k)
print("默认 execute:", default_request.execute)
print("默认 do_validate:", default_request.do_validate)
print("默认 auto_repair:", default_request.auto_repair)

print("模型兼容性测试通过")
PY
```

预期输出：

```
do_validate: True
usage: {'prompt_tokens': 100, 'completion_tokens': 20, 'total_tokens': 120, 'prompt_tokens_details': {'cached_tokens': 50}}
未校验时 is_valid: None
默认 top_k: 5
默认 execute: False
默认 do_validate: True
默认 auto_repair: True
模型兼容性测试通过
```

如果以上测试通过，说明：

1. `ChatRequest` 不再使用与 Pydantic 冲突的 `validate` 字段。
2. `usage` 可以接收 DeepSeek 的嵌套 Token 统计结构。
3. 未执行 SQL 校验时，`is_valid=None` 不会引发响应模型验证错误。
4. API 默认参数符合当前请求模型定义。

#### **6.3.4 启动 FastAPI**

建议使用 Uvicorn 启动，不再使用`python -m api.main` ，此前使用 `python -m api.main` 时出现过：

```bash
RuntimeWarning:
'api.main' found in sys.modules after import of package 'api',
but prior to execution of 'api.main'
```

这是因为 Python 模块执行过程中可能发生重复导入。这不代表 FastAPI 服务一定无法启动，但使用 Uvicorn 是更合适的启动方式。

执行：

```bash
cd /data/chatbi

source venv/bin/activate

export DEEPSEEK_API_KEY="<YOUR_API_KEY>"

uvicorn apps.api.main:app \
    --host 0.0.0.0 \
    --port 8000
```

如果需要开发期间自动重载，可以使用：

```
uvicorn apps.api.main:app \
    --host 0.0.0.0 \
    --port 8000 \
    --reload
```

启动后应能看到类似输出：

```
INFO:     Started server process [...]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Uvicorn running on http://0.0.0.0:8000
```

注意：第一次访问 `/ready` 时会通过依赖注入初始化 GraphRunner，其中可能包含 RAG、Embedding 和 LLM 相关组件，因此首次初始化可能需要一定时间。

#### **6.3.5 健康检查**

先验证 API 存活状态：

```bash
curl http://localhost:8000/health
```

预期结果：

```json
{
  "status": "UP",
  "service": "chatbi",
  "version": "1.0.0"
}
```

再验证服务就绪状态：

```bash
curl http://localhost:8000/ready
```

预期结果：

```json
{
  "status": "READY",
  "workflow": "langgraph"
}
```

两个接口的区别：

| 接口      | 检查内容                                 |
| --------- | ---------------------------------------- |
| `/health` | FastAPI 进程能够正常响应                 |
| `/ready`  | 能够通过依赖注入获取并初始化 GraphRunner |

`/health` 不会初始化 GraphRunner；`/ready` 会触发 Runner 的初始化。

#### **6.3.6 Chat 接口验证：不执行 SQL**

首先验证 SQL 生成和校验流程。

执行：

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "do_validate": true
  }'
```

这里明确指定：

```
{
  "execute": false,
  "do_validate": true
}
```

表示：

1. 生成 SQL。
2. 对 SQL 进行校验。
3. 校验通过后不执行 SQL。
4. 不调用实际 SQL 执行节点。

预期响应的核心字段如下：

```
[opsadm@bd-node-06 ~]$ curl -X POST http://localhost:8000/api/v1/chat \
>   -H "Content-Type: application/json" \
>   -d '{
>     "question": "统计每人项目管理的个数",
>     "top_k": 5,
>     "execute": false,
>     "do_validate": true
>   }'
{
	"success": true,
	"question": "统计每人项目管理的个数",
	"sql": "SELECT\n  pm_id AS user_id,\n  COUNT(*) AS project_count\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;",
	"sql_display": "SELECT\n  pm_id AS user_id,\n  COUNT(*) AS project_count\nFROM `smp`.`dms_hour_project_t`\nWHERE `pm_id` IS NOT NULL\nGROUP BY `pm_id`;",
	"sql_raw": null,
	"is_valid": true,
	"validation": {
		"valid": true,
		"is_select": true,
		"is_safe": true,
		"validation_level": "explain_passed",
		"errors": [],
		"sql_parsed": "SELECT pm_id AS user_id, COUNT(*) AS project_count FROM `smp`.`dms_hour_project_t` WHERE NOT `pm_id` IS NULL GROUP BY `pm_id`",
		"explain": {
			"valid": true,
			"error": null,
			"explain_result": [
				[1, "SIMPLE", "dms_hour_project_t", null, "ALL", null, null, null, null, 107, 90.0, "Using where; Using temporary; Using filesort"]
			]
		},
		"execution": null
	},
	"databases": ["smp"],
	"primary_database": "smp",
	"tables": [{
		"database": "smp",
		"table": "dms_project_his_t",
		"table_comment": "项目调整记录",
		"score": 0.5669986009597778,
		"columns": ...
	}, {
		"database": "smp",
		"table": "dms_project_t",
		"table_comment": "项目",
		"score": 0.55865877866745,
		"columns": ...
	}, {
		"database": "smp",
		"table": "dms_hour_project_t",
		"table_comment": "工时项目表",
		"score": 0.5585055351257324,
		"columns": ...
	}, {
		"database": "smp",
		"table": "dms_budget_proj_t",
		"table_comment": "预算项目表",
		"score": 0.5453412532806396,
		"columns": ...
	}, {
		"database": "smp",
		"table": "dms_approval_t",
		"table_comment": "立项审批",
		"score": 0.5417003631591797,
		"columns": ...
	}],
	"repair": null,
	"fixed_count": 0,
	"result": null,
	"model": "deepseek-flash",
	"usage": {
		"prompt_tokens": 1762,
		"completion_tokens": 47,
		"total_tokens": 1809,
		"prompt_tokens_details": {
			"cached_tokens": 1536
		},
		"prompt_cache_hit_tokens": 1536,
		"prompt_cache_miss_tokens": 226
	},
	"error": null,
	"elapsed": 2.673321008682251
}
```

以上是响应结构示例，不要求实际运行结果必须与示例中的 SQL、Token 数量或表列表完全一致。

重点检查：

| 检查项                 | 预期结果     |
| ---------------------- | ------------ |
| `success`              | `true`       |
| `sql`                  | 有生成的 SQL |
| `is_valid`             | `true`       |
| `validation.valid`     | `true`       |
| `validation.explain`   | 存在校验结果 |
| `validation.execution` | `null`       |
| `fixed_count`          | `0`          |
| `result`               | `null`       |
| `error`                | `null`       |

这里的 `validation_level` 应以当前 `SQLValidator` 实际返回值为准。由于校验阶段使用 `execute=False`，不能将其描述为已经执行 SQL 的完整验证结果。

如果 SQL 校验失败，则预期：

```json
{
  "success": false,
  "is_valid": false
}
```

如果自动修复启用，工作流还可能产生修复记录。

#### **6.3.7 Chat 接口验证：执行 SQL**

接下来验证完整的 SQL 执行流程。

执行：

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": true,
    "do_validate": true
  }'
```

此时工作流执行路径为：

```mermaid
flowchart TD
    A[HTTP Request] --> B[ChatBIGraphRunner.run]
    B --> C[generate_sql_node]
    C --> D[validate_sql_node]
    D --> E{验证通过且 execute=True?}
    E -->|是| F[execute_sql_node]
    F --> G[END]
    E -->|否| H[按工作流路由处理]
```

预期响应的核心字段如下：

```
[opsadm@bd-node-06 ~]$ curl -X POST http://localhost:8000/api/v1/chat \
>   -H "Content-Type: application/json" \
>   -d '{
>     "question": "统计每人项目管理的个数",
>     "top_k": 5,
>     "execute": true,
>     "do_validate": true
>   }'
{
  "success": true,
  "question": "统计每人项目管理的个数",
  "sql": "SELECT ...",
  "sql_display": "SELECT ...",
  "is_valid": true,
  "validation": {
    "valid": true,
    "is_select": true,
    "is_safe": true,
    "errors": [],
    "explain": {
      "valid": true,
      "error": null,
      "explain_result": []
    },
    "execution": null
  },
  "databases": [
    "smp"
  ],
  "primary_database": "smp",
  "fixed_count": 0,
  "result": {
    "success": true,
    "row_count": 2,
    "rows": [
      [
        null,
        46
      ],
      [
        0,
        61
      ]
    ]
  },
  "model": "deepseek-v4-flash",
  "usage": {
    "prompt_tokens": 1518,
    "completion_tokens": 33,
    "total_tokens": 1551,
    "prompt_tokens_details": {
      "cached_tokens": 1408
    }
  },
  "error": null
}
```

实际 SQL、返回行数和查询结果以数据库中的数据为准。

重点检查：

| 检查项               | 预期结果           |
| -------------------- | ------------------ |
| `success`            | `true`             |
| `is_valid`           | `true`             |
| `validation.valid`   | `true`             |
| `validation.explain` | 存在校验结果       |
| `result.success`     | `true`             |
| `result.row_count`   | 与实际查询结果一致 |
| `result.rows`        | 包含实际查询数据   |
| `fixed_count`        | 通常为 `0`         |
| `error`              | `null`             |

特别注意：**实际 SQL 执行结果应当位于顶层** `result` **字段，而不是** `validation.execution` **字段。**

这是当前工作流将 SQL 校验和 SQL 执行分离后的结果。

#### **6.3.8 验证关闭自动修复**

前面已经通过故障注入验证了关闭自动修复时的路由行为。这里进一步通过 API 验证请求参数是否正确传递给 GraphRunner。

执行：

```bash
curl -X POST http://localhost:8000/api/v1/chat \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "execute": false,
    "do_validate": true,
    "auto_repair": false
  }'
```

注意：这条命令只验证 API 参数传递和正常请求处理。真实 LLM 生成的 SQL 不一定校验失败，因此不能单独用它证明修复节点没有被调用。

关闭自动修复且 SQL 校验失败时，预期结果为：

```
{
  "success": false,
  "is_valid": false,
  "fixed_count": 0,
  "repair": null,
  "rows": null
}
```

如需确定性验证，仍以第5节故障注入测试为准。

#### **6.3.9 验证流式接口**

本节没有重新实现流式工作流，但需要确认已经实现的流式接口没有因依赖注入调整而失效。

执行：

```json
curl -N -X POST http://localhost:8000/api/v1/chat/stream \
  -H "Content-Type: application/json" \
  -d '{
    "question": "统计每人项目管理的个数",
    "top_k": 5,
    "temperature": 0.3,
    "max_tokens": 2000
  }'
```

预期能够收到文本流式响应，最后收到：

```
data: [DONE]
```

该接口仍然调用：

```
pipeline.stream_run(...)
```

本节只验证原有流式接口的兼容性，不将它描述为 LangGraph 节点级流式接口。

### **6.4 本节小结**

本节完成了当前 LangGraph 架构下的 FastAPI 接入。

修改后，系统调用关系如下：

```
HTTP Client
    |
    v
FastAPI
    |
    v
get_graph_runner_instance()
    |
    v
ChatBIGraphRunner
    |
    v
Text2SQLPipeline
    |
    v
LangGraph Workflow
    |
    +---- Text2SQLAgent
    |
    +---- SQLValidator
    |
    +---- SQLRepairAgent
    |
    +---- SQL Execution
```

本次改造的核心是将 API 的同步调用入口统一到 GraphRunner，而不是重新实现业务逻辑。

完成本节后，应当具备以下能力：

1. FastAPI 通过依赖注入复用 `ChatBIGraphRunner` 单例。
2. 同步 Chat 接口通过 `ChatBIGraphRunner.run()` 调用完整 LangGraph 工作流。
3. API 请求能够控制 SQL 生成、SQL 校验、自动修复和 SQL 执行。
4. API 响应能够返回 SQL、校验信息、修复记录、执行结果和 Token 使用情况。
5. `execute=False` 与 `execute=True` 能够按照 LangGraph 路由正确区分。
6. Pydantic 模型能够兼容 DeepSeek 返回的嵌套 `usage` 数据。
7. 已有的流式接口继续可用。
8. API 层不直接管理 LangGraph 工作流，也不重复实现 Pipeline 的业务逻辑。

## 7. 完整目录结构

最终目录应包含 `apps/agent/`、`apps/api/`、`apps/rag/`、`apps/service/`、`apps/validator/`、`apps/workflow/`，以及 `knowledge/`、`vector/`、`scripts/`、`tests/`。`workflow/` 下包含 `pipeline.py`、`state.py`、`graph.py`、`graph_runner.py` 和节点目录；`api/` 下包含 `main.py`、`models.py`、`dependencies.py`、`__init__.py`。如果有多台机器应该保持一致。

```bash
[opsadm@bd-node-06 ~]$ tree -L 4 /data/chatbi -P "*.py|*.index|*.pkl" -I "venv|logs"
/data/chatbi
├── apps
│   ├── agent
│   │   ├── __pycache__
│   │   ├── sql_repair_agent.py
│   │   └── text2sql_agent.py
│   ├── api
│   │   ├── dependencies.py
│   │   ├── __init__.py
│   │   ├── main.py
│   │   ├── models.py
│   │   └── __pycache__
│   ├── __init__.py
│   ├── __pycache__
│   ├── rag
│   │   ├── __pycache__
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
│   │   ├── __pycache__
│   │   ├── sql_validator.py
│   │   └── test_langgraph.py
│   ├── validator
│   │   ├── __pycache__
│   │   └── sql_validator.py
│   └── workflow
│       ├── graph.py
│       ├── graph_runner.py
│       ├── __init__.py
│       ├── pipeline.py
│       ├── __pycache__
│       └── state.py
├── config
├── knowledge
│   ├── metric
│   ├── schema
│   └── sql_case
├── scripts
│   ├── build_vector.py
│   ├── extract_schema.py
│   ├── test_bge.py
│   └── test_retrieval.py
├── test_env.py
├── tests
│   ├── __pycache__
│   ├── run_all_tests.py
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
│   └── test_text2sql_agent.py
└── vector
    ├── chatbi.index
    └── metadata.pkl
```

## 8. 常见问题与处理

| 问题                                   | 可能原因                                                 | 处理方式                                                     |
| :------------------------------------- | :------------------------------------------------------- | :----------------------------------------------------------- |
| 修复 Agent 反复猜测列名                | 修复 Prompt 未携带 `schema_context`                      | 修复节点从 state 读取 `schema_context` 并传给 `repair_sql`；确认 `prompt_templates.fix_sql_messages` 接收该参数 |
| 验证节点把 `execute` 与验证混用        | `validate_sql_node` 将 `execute` 传入验证器              | 验证节点固定做 EXPLAIN/执行级验证，最终是否执行由 `execute_sql_node` 根据 `execute` 决定 |
| `usage.prompt_tokens_details` 校验失败 | `ChatResponse.usage` 定义为 `Dict[str, int]`             | 改为 `Dict[str, Any]`，兼容嵌套结构                          |
| 启动告警 `validate` 字段冲突           | `ChatRequest` 使用 `validate` 字段                       | 改为 `do_validate`，API 层映射到 Pipeline 的 `validate` 参数 |
| 工作流编译后节点缺失                   | `add_node`、`set_entry_point` 或条件边配置遗漏           | 检查节点列表和 Mermaid 图，确认 `generate_sql`、`validate`、`repair`、`execute` 均注册 |
| 修复循环不结束                         | 路由未按 `repair_attempts` 与 `max_repair_attempts` 判断 | 检查 `route_after_validation`，确保达到最大次数后返回 `END`  |
| API 仍调用旧 Pipeline                  | `dependencies.py` 未切换为 Graph Runner                  | 改为返回 `ChatBIGraphRunner` 单例，`main.py` 调用 `runner.run()` |
| 单例失效导致重复加载模型               | 使用多 worker 或未使用 `lru_cache`                       | 教学环境单进程启动；生产环境控制 worker 数或使用独立推理服务 |
| 修复后 SQL 语法通过但执行失败          | 修复后只做了语法验证                                     | 修复后回到 `validate` 节点，由数据库 EXPLAIN/执行级验证确认最终有效性 |

## 9. 本章验收标准

完成本章后应满足：

1. 工作流可编译，节点列表包含 `generate_sql`、`validate`、`repair`、`execute`；
2. Mermaid 图与设计一致：`validate` 条件边指向 `execute`、`repair`、`END`，`repair` 回到 `validate`，`execute` 指向 `END`；
3. 正常 SQL 可生成、验证并执行；`execute=false` 时不执行但完成合理验证；
4. 错误 SQL 可在有限次数内修复并重新验证；修复时日志显示使用了 `schema_context`；
5. 达到最大修复次数后工作流结束，返回最终验证错误和修复历史；
6. API 通过 Graph Runner 调用，返回结构与同步接口一致；`fixed_count` 映射 `repair_attempts`，`result` 映射 `execution`；
7. `workflow` 模块可导入 `ChatBIGraphRunner`、`Text2SQLPipeline`、`create_workflow`、`ChatBIState`。

## 10. 与下一章的衔接

本章完成了传统 Pipeline 到 LangGraph 工作流的升级，并进一步完成了当前架构下的基础 FastAPI 接入。

至此，系统已经具备以下能力：

1. 使用 LangGraph 编排 SQL 生成、校验、修复和执行流程。
2. 通过 ChatBIGraphRunner 对外提供统一的工作流调用入口。
3. FastAPI 通过依赖注入获取 GraphRunner 单例。
4. 同步 `/api/v1/chat` 接口通过 GraphRunner 调用完整工作流。
5. 请求参数能够控制 SQL 校验、自动修复和 SQL 执行。
6. 保留第五章已经实现的文本流式接口 `/api/v1/chat/stream`。

需要注意，本章完成的是当前架构下的基础 API 接入。现有文本流式接口仍然通过 `Pipeline.stream_run()` 输出 SQL 生成阶段的文本内容，并不是 LangGraph 节点级流式事件。

下一章将在本章基础上进一步完善 API 架构：

- 统一 GraphRunner、Pipeline 与 FastAPI 之间的职责边界；
- 优化依赖注入和实例复用，避免重复初始化；
- 完善请求参数和响应模型映射；
- 将原有文本流式能力升级为基于 LangGraph 工作流的节点级 SSE 事件；
- 增加 API 层的错误 SQL 修复和流式接口验证。

因此，第六章是 LangGraph 工作流及基础 API 接入阶段，第七章是 FastAPI 架构完善与流式接口升级阶段。两章共同完成 ChatBI 从传统 Pipeline 到 LangGraph API 服务的演进。
