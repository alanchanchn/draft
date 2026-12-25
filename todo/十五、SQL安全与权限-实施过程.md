# 十五、SQL安全与权限-需求规划-实施过程

## 阶段 12.1 完整实施文档：SQL 安全基线

## 一、目标

在 SQL 进入权限检查、LIMIT、性能检测、执行之前，先做 SQL 安全基线校验，确保：

- 只允许只读查询：`SELECT`、`WITH ... SELECT`
- 拒绝写操作、DDL、DCL
- 拒绝多语句
- 拒绝注释绕过
- 拒绝危险函数与危险模式
- 维持阶段 11 的 `SELECT *` 拒绝规则，`COUNT(*)` 例外
- 为后续 12.2～12.6 提供统一安全入口

------

## 二、前置条件

- 阶段 11 已完成并验证。
- 当前项目可运行 `pytest`。
- 已安装 `sqlparse`；若未安装，需先加入 `requirements.txt`。

------

## 三、关键任务

1、新增 `apps/sql_guard/` 包。

```bash
# 用 python3 安装 sqlparse
cd /data/chatbi
python3 -m pip install "sqlparse>=0.4.4"

# 用 python3 验证
python3 -c "import sqlparse; print(sqlparse.__version__)"

# 更新 requirements.txt
grep -q '^sqlparse' requirements.txt || echo 'sqlparse>=0.4.4' >> requirements.txt

# 检查
grep -n 'sqlparse' requirements.txt
```

2、实现 `SQLSecurity` 核心类。

3、实现安全结果模型 `SecurityResult` 与错误码 `SecurityCode`。

4、新增 `tests/test_sql_security.py`。

5、修改 `apps/workflow/state.py`，新增 SQL 安全字段。

6、修改 `apps/workflow/graph.py`，插入 `sql_security` 节点，并调整边顺序。

------

## 四、交付物列表

### 新增文件

| 编号 | 文件                             | 功能点                                         |
| :--- | :------------------------------- | :--------------------------------------------- |
| 01   | `apps/sql_guard/__init__.py`     | 导出 SQLSecurity、SecurityResult、SecurityCode |
| 02   | `apps/sql_guard/sql_security.py` | SQL 安全基线核心实现                           |
| 03   | `tests/test_sql_security.py`     | SQL 安全基线单元测试                           |

### 修改文件

| 编号     | 文件                     | 修改点                                                       |
| :------- | :----------------------- | :----------------------------------------------------------- |
| D12.1-04 | `apps/workflow/state.py` | 新增 SQL 安全结果字段：`sql_security_allowed`、`sql_security_code`、`sql_security_reason`、`sql_security_normalized_sql` |
| 05       | `apps/workflow/graph.py` | 新增 `sql_security` 节点；新增 `route_after_sql_security`；修改 `route_after_validation`；调整 `validate → sql_security → permission_check` 边顺序 |

------

## 五、新增文件全部内容

### 新增`apps/sql_guard/__init__.py`

```python
from .sql_security import SQLSecurity, SecurityResult, SecurityCode

__all__ = [
    "SQLSecurity",
    "SecurityResult",
    "SecurityCode",
]
```



### 新增`apps/sql_guard/sql_security.py`

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional

import sqlparse
from sqlparse import tokens as T


class SecurityCode(str, Enum):
    OK = "OK"
    EMPTY_SQL = "EMPTY_SQL"
    PARSE_ERROR = "PARSE_ERROR"
    MULTI_STATEMENT = "MULTI_STATEMENT"
    NOT_SELECT = "NOT_SELECT"
    DANGEROUS_KEYWORD = "DANGEROUS_KEYWORD"
    DANGEROUS_FUNCTION = "DANGEROUS_FUNCTION"
    COMMENT_BYPASS = "COMMENT_BYPASS"
    SELECT_STAR = "SELECT_STAR"


@dataclass(frozen=True)
class SecurityResult:
    allowed: bool
    code: SecurityCode
    reason: str
    statement_type: Optional[str] = None
    normalized_sql: Optional[str] = None


class SQLSecurity:
    """
    SQL 安全基线校验。

    职责：
    - 只允许 SELECT / WITH ... SELECT
    - 拒绝写操作、DDL、DCL
    - 拒绝多语句
    - 拒绝注释绕过
    - 拒绝危险函数与危险模式
    - 维持 SELECT * 拒绝，COUNT(*) 例外
    """

    DENY_KEYWORDS = {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "TRUNCATE",
        "CREATE",
        "GRANT",
        "REVOKE",
        "REPLACE",
        "MERGE",
        "CALL",
        "EXEC",
        "EXECUTE",
        "LOAD",
        "OUTFILE",
        "DUMPFILE",
    }

    # 语句开头是这些词时，直接判为非 SELECT 语句
    NON_SELECT_LEADING_KEYWORDS = {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "TRUNCATE",
        "CREATE",
        "GRANT",
        "REVOKE",
        "REPLACE",
        "MERGE",
        "CALL",
        "EXEC",
        "EXECUTE",
        "LOAD",
    }

    DANGEROUS_FUNCTIONS = {
        "SLEEP",
        "BENCHMARK",
        "LOAD_FILE",
    }

    DANGEROUS_PATTERNS = [
        (re.compile(r"\bINTO\s+OUTFILE\b", re.IGNORECASE), "INTO OUTFILE"),
        (re.compile(r"\bINTO\s+DUMPFILE\b", re.IGNORECASE), "INTO DUMPFILE"),
    ]

    def __init__(
        self,
        enable_select_star_check: bool = True,
        allow_comments: bool = False,
    ) -> None:
        self.enable_select_star_check = enable_select_star_check
        self.allow_comments = allow_comments

    def check(self, sql: str) -> SecurityResult:
        if not sql or not sql.strip():
            return SecurityResult(
                allowed=False,
                code=SecurityCode.EMPTY_SQL,
                reason="SQL 为空",
            )

        try:
            parsed = sqlparse.parse(sql)
        except Exception as exc:
            return SecurityResult(
                allowed=False,
                code=SecurityCode.PARSE_ERROR,
                reason=f"SQL 解析失败: {exc}",
            )

        statements = [s for s in parsed if str(s).strip()]
        if len(statements) != 1:
            return SecurityResult(
                allowed=False,
                code=SecurityCode.MULTI_STATEMENT,
                reason="仅允许单条 SQL 语句",
            )

        stmt = statements[0]

        if not self.allow_comments:
            for token in stmt.flatten():
                if token.ttype in T.Comment:
                    return SecurityResult(
                        allowed=False,
                        code=SecurityCode.COMMENT_BYPASS,
                        reason="禁止使用 SQL 注释",
                    )

        stmt_type = self._detect_statement_type(stmt)
        if stmt_type != "SELECT":
            return SecurityResult(
                allowed=False,
                code=SecurityCode.NOT_SELECT,
                reason=f"仅允许 SELECT 查询，当前语句类型: {stmt_type or 'UNKNOWN'}",
                statement_type=stmt_type,
            )

        normalized_sql = sqlparse.format(str(stmt), strip_comments=False).strip()
        clean_sql = self._sql_without_strings_and_comments(stmt)

        for keyword in self.DENY_KEYWORDS:
            if re.search(rf"\b{re.escape(keyword)}\b", clean_sql, re.IGNORECASE):
                return SecurityResult(
                    allowed=False,
                    code=SecurityCode.DANGEROUS_KEYWORD,
                    reason=f"禁止使用关键字: {keyword}",
                    statement_type=stmt_type,
                    normalized_sql=normalized_sql,
                )

        for func in self.DANGEROUS_FUNCTIONS:
            if re.search(rf"\b{re.escape(func)}\s*\(", clean_sql, re.IGNORECASE):
                return SecurityResult(
                    allowed=False,
                    code=SecurityCode.DANGEROUS_FUNCTION,
                    reason=f"禁止使用危险函数: {func}",
                    statement_type=stmt_type,
                    normalized_sql=normalized_sql,
                )

        for pattern, name in self.DANGEROUS_PATTERNS:
            if pattern.search(clean_sql):
                return SecurityResult(
                    allowed=False,
                    code=SecurityCode.DANGEROUS_FUNCTION,
                    reason=f"禁止使用危险模式: {name}",
                    statement_type=stmt_type,
                    normalized_sql=normalized_sql,
                )

        if self.enable_select_star_check and self._has_select_star(clean_sql):
            return SecurityResult(
                allowed=False,
                code=SecurityCode.SELECT_STAR,
                reason="禁止使用 SELECT *，请显式指定字段；COUNT(*) 除外",
                statement_type=stmt_type,
                normalized_sql=normalized_sql,
            )

        return SecurityResult(
            allowed=True,
            code=SecurityCode.OK,
            reason="SQL 安全校验通过",
            statement_type=stmt_type,
            normalized_sql=normalized_sql,
        )

    def _detect_statement_type(self, stmt) -> Optional[str]:
        """
        优先看语句开头的第一个单词来判定类型。

        这样可以避免 sqlparse 的 stmt.get_type() 把
        `GRANT SELECT ...` / `REVOKE SELECT ...` 误判为 SELECT。
        """
        raw = str(stmt).lstrip()
        first_word_match = re.match(r"([A-Za-z_]+)", raw)
        if first_word_match:
            first_word = first_word_match.group(1).upper()

            if first_word == "SELECT":
                return "SELECT"

            if first_word == "WITH":
                # WITH ... SELECT / WITH ... DELETE 等，这里只允许最终 SELECT
                # 简化处理：以 WITH 开头都按 SELECT 处理，后续黑名单会拦掉危险部分
                return "SELECT"

            if first_word in self.NON_SELECT_LEADING_KEYWORDS:
                return first_word

        # 兜底：退回 sqlparse 原逻辑
        stmt_type = stmt.get_type()
        if stmt_type and stmt_type != "UNKNOWN":
            return stmt_type.upper()

        for token in stmt.tokens:
            if token.is_whitespace:
                continue
            value = token.value.upper()
            if value == "WITH":
                continue
            if token.ttype in T.Keyword.DML or token.ttype in T.Keyword:
                if value in {"SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE", "MERGE"}:
                    return value

        for token in stmt.flatten():
            if token.ttype in T.Keyword.DML:
                return token.value.upper()

        return None

    def _sql_without_strings_and_comments(self, stmt) -> str:
        parts = []
        for token in stmt.flatten():
            if token.ttype in T.Comment:
                continue
            if token.ttype in T.String or token.ttype in T.Literal.String:
                continue
            parts.append(token.value)
        return "".join(parts)

    def _has_select_star(self, clean_sql: str) -> bool:
        sql_no_count = re.sub(
            r"\bCOUNT\s*\(\s*\*\s*\)",
            "COUNT_STAR",
            clean_sql,
            flags=re.IGNORECASE,
        )

        if re.search(r"\bSELECT\s+\*", sql_no_count, re.IGNORECASE):
            return True

        if re.search(r",\s*\*", sql_no_count, re.IGNORECASE):
            return True

        return False
```



### 新增`tests/test_sql_security.py`

```python
import pytest

from apps.sql_guard.sql_security import SQLSecurity, SecurityCode


@pytest.fixture
def guard():
    return SQLSecurity(
        enable_select_star_check=True,
        allow_comments=False,
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT id, name FROM users",
        "SELECT COUNT(*) FROM users",
        "WITH cte AS (SELECT id FROM users) SELECT id FROM cte",
        "SELECT u.id FROM users u JOIN dept d ON u.dept_id = d.id",
        "SELECT dept_id, COUNT(*) FROM users GROUP BY dept_id",
        "SELECT id FROM users ORDER BY id",
    ],
)
def test_allowed_sql(guard, sql):
    result = guard.check(sql)
    assert result.allowed is True, result


@pytest.mark.parametrize(
    "sql, expected_code",
    [
        ("INSERT INTO users(id) VALUES (1)", SecurityCode.NOT_SELECT),
        ("UPDATE users SET name='x'", SecurityCode.NOT_SELECT),
        ("DELETE FROM users", SecurityCode.NOT_SELECT),
        ("DROP TABLE users", SecurityCode.NOT_SELECT),
        ("ALTER TABLE users ADD COLUMN x INT", SecurityCode.NOT_SELECT),
        ("TRUNCATE TABLE users", SecurityCode.NOT_SELECT),
        ("CREATE TABLE x(id INT)", SecurityCode.NOT_SELECT),
        ("GRANT SELECT ON *.* TO 'x'@'%'", SecurityCode.NOT_SELECT),
        ("REVOKE SELECT ON *.* FROM 'x'@'%'", SecurityCode.NOT_SELECT),
        ("SELECT 1; DROP TABLE users", SecurityCode.MULTI_STATEMENT),
        ("SELECT 1 -- comment", SecurityCode.COMMENT_BYPASS),
        ("SELECT 1 /* comment */", SecurityCode.COMMENT_BYPASS),
        ("SELECT SLEEP(1)", SecurityCode.DANGEROUS_FUNCTION),
        ("SELECT BENCHMARK(1000000, MD5('x'))", SecurityCode.DANGEROUS_FUNCTION),
        ("SELECT * FROM users", SecurityCode.SELECT_STAR),
        ("SELECT id FROM users INTO OUTFILE '/tmp/x'", SecurityCode.DANGEROUS_KEYWORD),
    ],
)
def test_denied_sql(guard, sql, expected_code):
    result = guard.check(sql)
    assert result.allowed is False, result
    assert result.code == expected_code, result
```



### 修改`apps/workflow/state.py`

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
    is_valid: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== 查询结果 ==========
    result_columns: List[str]
    result_rows: List[List[Any]]
    result_row_count: int
    result_limit: int

    # ========== 结果分析 ==========
    analysis_enabled: bool
    analysis: Optional[Dict[str, Any]]

    # ========== 图表推荐 ==========
    chart_enabled: bool
    chart_recommendation: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]
    pipeline: Any  # Text2SQLPipeline 实例

    # ========== 多轮对话 ==========
    session_id: Optional[str]
    turn_id: Optional[int]
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    rewritten_question: Optional[str]
    previous_question: Optional[str]
    previous_sql: Optional[str]
    previous_result: Optional[Dict[str, Any]]
    previous_chart: Optional[Dict[str, Any]]

    # ========== 权限校验（Phase 6） ==========
    role_name: Optional[str]
    permission_ok: bool
    permission_error: Optional[str]
    permission_details: Optional[List[Dict[str, Any]]]

    # ========== 数据脱敏（Phase 7） ==========
    mask_applied: bool
    mask_summary: Optional[List[Dict[str, Any]]]

    # ========== 行级过滤 + 用户上下文（Phase 9） ==========
    sql_filtered: Optional[str]
    row_filter_applied: bool
    user_id: Optional[int]
    dept_id: Optional[int]
    username: Optional[str]

    # ========== SQL 安全基线（Phase 12.1） ==========
    sql_security_allowed: bool
    sql_security_code: Optional[str]
    sql_security_reason: Optional[str]
    sql_security_normalized_sql: Optional[str]
```



### 修改`apps/workflow/graph.py`

```python
# -*- coding: utf-8 -*-
"""
LangGraph Workflow 定义
START -> generate_sql -> validate
      -> (通过) sql_security -> permission_check -> (ok) row_filter -> execute -> mask_result -> analyze -> chart -> END
                                 -> (deny) END
      -> (失败) repair -> validate

Phase 6：permission_check（生成后、执行前做库/表/列权限校验）。
Phase 7：mask_result（执行后、分析前对结果集脱敏）。
Phase 9：row_filter（权限通过后、执行前注入行级过滤）。
Phase 12.1：sql_security（验证通过后、权限校验前做 SQL 安全基线校验）。
"""

import sys
import time
from typing import Dict, Any, Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState

# 统一路径配置
from config.paths import APPS_DIR
sys.path.insert(0, str(APPS_DIR))

from apps.service.mysql_service import MySQLService
from apps.agent.result_analysis_agent import ResultAnalysisAgent
from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.sql_guard.sql_security import SQLSecurity


_sql_security = SQLSecurity(
    enable_select_star_check=True,
    allow_comments=False,
)


def generate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 1: 生成 SQL

    Phase 6 补充（需求 7.8）：
    - 从 state 读取 role_name，传给 Text2SQLAgent；
    - Text2SQLAgent 在 RAG 检索阶段按角色权限过滤候选表，
      避免 LLM 看到无权库/表并生成 SQL。
    """
    print("  [generate_sql] 生成 SQL...")

    pipeline = state["pipeline"]
    role_name = state.get("role_name") or "guest"

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        previous_sql=state.get("previous_sql"),    # 新增
        intent=state.get("current_intent"),        # 新增
        role_name=role_name,                       # 新增：RAG 权限过滤
    )

    print(f"  [generate_sql] 生成的 SQL: {result.get('sql', '')[:100]}...")
    print(f"  [generate_sql] 涉及数据库: {result.get('databases', [])}")
    print(f"  [generate_sql] 检索到的表数: {len(result.get('tables', []))}")

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": result.get("databases", []),
        "primary_database": (
            result.get("databases", [None])[0]
            if result.get("databases")
            else None
        ),
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql"
    }


def validate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2: 验证 SQL
    """
    print("  [validate] 验证 SQL...")

    pipeline = state["pipeline"]

    sql = state.get("sql", "")
    if not sql:
        print("  [validate] SQL 为空")
        return {
            "validation": {"valid": False, "errors": ["SQL 为空"]},
            "is_valid": False,
            "current_step": "validate_failed"
        }

    db_name = state.get("primary_database")
    print(f"  [validate] db_name: {db_name}")

    validation = pipeline.agent.validator.validate(
        sql,
        execute=state.get("execute", False),
        db_config_name=state.get("db_config_name"),
        db_name=db_name
    )

    is_valid = validation.get("valid", False)
    print(f"  [validate] 验证结果: {is_valid}")
    if not is_valid:
        errors = validation.get("errors", [])
        print(f"  [validate] 错误: {errors}")

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate"
    }


def sql_security_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2.5: SQL 安全基线校验（验证后、权限校验前）。

    - 只允许 SELECT / WITH ... SELECT
    - 拒绝写操作、DDL、DCL
    - 拒绝多语句、注释绕过、危险函数
    - 维持 SELECT * 拒绝，COUNT(*) 例外
    """
    print("  [sql_security] SQL 安全校验...")

    sql = state.get("sql") or ""
    result = _sql_security.check(sql)

    if not result.allowed:
        print(f"  [sql_security] 拒绝: {result.reason}")
        return {
            "sql_security_allowed": False,
            "sql_security_code": result.code.value,
            "sql_security_reason": result.reason,
            "sql_security_normalized_sql": None,
            "error": f"SQL安全校验未通过: {result.reason}",
            "current_step": "sql_security_denied",
        }

    print("  [sql_security] 通过")
    return {
        "sql_security_allowed": True,
        "sql_security_code": result.code.value,
        "sql_security_reason": "",
        "sql_security_normalized_sql": result.normalized_sql or sql,
        "sql": result.normalized_sql or sql,
        "current_step": "sql_security",
    }


def route_after_validation(state: ChatBIState) -> Literal["sql_security", "repair", "__end__"]:
    """
    Router: 根据验证结果决定下一步。

    Phase 6 变更：通过验证 → sql_security（执行前安全校验）。
    Phase 12.1 变更：通过验证 → sql_security。
    """
    is_valid = state.get("is_valid", False)
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)
    repair_enabled = state.get("repair_enabled", True)

    print(f"  [route] is_valid={is_valid}, repair_attempts={repair_attempts}/{max_repair_attempts}")

    if is_valid:
        print("  [route] -> sql_security")
        return "sql_security"

    if repair_enabled and repair_attempts < max_repair_attempts:
        print(f"  [route] -> repair (attempt {repair_attempts + 1})")
        return "repair"

    print("  [route] -> END (修复失败或禁用)")
    return END


def route_after_sql_security(state: ChatBIState) -> Literal["permission_check", "__end__"]:
    """Router: sql_security_allowed → permission_check；否则 → END"""
    allowed = state.get("sql_security_allowed", False)
    if allowed:
        print("  [route] sql_security ok -> permission_check")
        return "permission_check"
    print("  [route] sql_security denied -> END")
    return END


def repair_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3: 修复 SQL
    """
    print(f"  [repair] 修复 SQL (尝试 {state.get('repair_attempts', 0) + 1})...")

    pipeline = state["pipeline"]

    validation = state.get("validation") or {}
    errors = validation.get("errors", [])
    error = errors[0] if errors else "SQL 验证失败"
    print(f"  [repair] 错误信息: {error}")

    schema_context = state.get("schema_context")
    if schema_context:
        print(f"  [repair] 使用表结构信息辅助修复 (长度: {len(schema_context)} 字符)")
    else:
        print("  [repair] 警告: 没有表结构信息，修复可能不准确")

    repair_result = pipeline.repair_agent.repair_sql(
        sql=state.get("sql", ""),
        error=error,
        db_name=state.get("primary_database"),
        db_config_name=state.get("db_config_name"),
        schema_context=schema_context
    )

    fixed_sql = repair_result.get("fixed_sql")
    print(f"  [repair] 修复后的 SQL: {fixed_sql[:100] if fixed_sql else 'None'}...")

    return {
        "sql": fixed_sql,
        "validation": repair_result.get("validation"),
        "is_valid": repair_result.get("is_valid", False),
        "repair_attempts": state.get("repair_attempts", 0) + 1,
        "repair_history": (
            state.get("repair_history", []) + [repair_result]
        ),
        "current_step": "repair"
    }


def permission_check_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.5: SQL 权限校验（生成后、执行前）。

    - role_name 为空 → 按 guest 处理
    - admin → 直接放行
    - 其他：调用 sql_checker 校验库/表/列
    - 失败：permission_ok=False + permission_error
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    primary_db = state.get("primary_database")

    print(f"  [permission_check] role={role_name} db={primary_db}")

    if not sql:
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_skipped",
        }

    if role_name == "admin":
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_admin",
        }

    try:
        from apps.auth.sql_checker import check as check_sql
        result = check_sql(role_name=role_name, sql=sql, default_db=primary_db)
    except Exception as e:  # noqa: BLE001
        print(f"  [permission_check] 校验异常，放行: {e}")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_error_skip",
        }

    if result.allowed:
        print("  [permission_check] 通过")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_check",
        }

    message = result.first_message() or "您没有权限访问该 SQL 涉及的数据"
    print(f"  [permission_check] 拒绝: {message}")
    return {
        "permission_ok": False,
        "permission_error": message,
        "permission_details": [
            {"code": e.code, "message": e.message} for e in result.errors
        ],
        "current_step": "permission_denied",
    }


def row_filter_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.7: 行级过滤注入（权限校验通过后、执行前）。

    - 从 permission_manager 拿 row_filter 模板
    - 用包裹法：SELECT * FROM (原SQL) AS _p WHERE (权限条件)
    - 找不到安全注入点 → 打日志放行（本阶段接受风险）
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    tables = state.get("tables") or []
    primary_db = state.get("primary_database")
    user_id = state.get("user_id")
    dept_id = state.get("dept_id")
    username = state.get("username")

    print(f"  [row_filter] role={role_name} db={primary_db}")

    if not sql:
        return {
            "sql_filtered": None,
            "row_filter_applied": False,
            "current_step": "row_filter_skipped",
        }

    if role_name == "admin":
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_admin",
        }

    user_ctx = {
        "user_id": user_id,
        "dept_id": dept_id,
        "username": username,
    }

    # tables 在 state 里是检索到的表列表（含 database/table 字典），
    # 转换为 [(db, table), ...] 形态
    pairs = []
    for t in tables:
        if isinstance(t, dict):
            db = t.get("database") or primary_db
            tbl = t.get("table")
            if tbl:
                pairs.append((db, tbl))

    # 兜底：从 SQL 直接解析
    if not pairs and sql:
        try:
            from apps.auth.sql_parser import parse as parse_sql
            parsed = parse_sql(sql, default_db=primary_db)
            for t in parsed.tables:
                pairs.append((t.db, t.name))
        except Exception:  # noqa: BLE001
            pass

    try:
        from apps.auth.permission_manager import apply_row_filter
        filtered_sql = apply_row_filter(
            role_name=role_name,
            user_ctx=user_ctx,
            sql=sql,
            tables=pairs,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [row_filter] 注入异常，放行: {e}")
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_error_skip",
        }

    if filtered_sql == sql:
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_none",
        }

    print(f"  [row_filter] 已注入: {filtered_sql[:120]}...")
    return {
        "sql_filtered": filtered_sql,
        "row_filter_applied": True,
        "current_step": "row_filter",
    }


def route_after_permission_check(state: ChatBIState) -> Literal["row_filter", "__end__"]:
    """Router: permission_ok → row_filter；否则 → END"""
    ok = state.get("permission_ok", True)
    if ok:
        print("  [route] permission ok -> row_filter")
        return "row_filter"
    print("  [route] permission denied -> END")
    return END


def execute_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4: 执行 SQL 并返回统一格式的数据集
    """
    if not state.get("execute", False):
        print("  [execute] 跳过执行 (execute=False)")
        return {
            "execution": {"success": True, "skipped": True, "message": "执行已禁用"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_skipped"
        }

    print("  [execute] 执行 SQL...")

    pipeline = state["pipeline"]
    sql = state.get("sql_filtered") or state.get("sql") or ""

    if not sql:
        print("  [execute] SQL 为空")
        return {
            "execution": {"success": False, "error": "SQL 为空"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    config = pipeline.db_manager.get_config(state.get("db_config_name"))
    if not config:
        return {
            "execution": {"success": False, "error": "数据库配置未找到"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    result_limit = state.get("result_limit", 100)
    mysql_service = MySQLService(config, state.get("primary_database"))

    start_time = time.time()

    try:
        mysql_service.connect()
        rows = mysql_service.fetch_all(sql)
        elapsed = time.time() - start_time

        columns = []
        if rows and mysql_service.cursor:
            columns = [desc[0] for desc in mysql_service.cursor.description]

        result_rows = []
        for row in rows[:result_limit]:
            if columns:
                result_rows.append(list(row))
            else:
                result_rows.append(row)

        row_count = len(rows)
        has_more = row_count > result_limit

        print(f"  [execute] 执行成功，返回 {row_count} 行，限制 {result_limit} 行，耗时 {elapsed:.3f}s")

        return {
            "execution": {
                "success": True,
                "row_count": row_count,
                "limit": result_limit,
                "has_more": has_more,
                "elapsed": elapsed
            },
            "result_columns": columns,
            "result_rows": result_rows[:result_limit],
            "result_row_count": row_count,
            "result_limit": result_limit,
            "current_step": "execute"
        }
    except Exception as e:
        print(f"  [execute] 执行失败: {e}")
        return {
            "execution": {"success": False, "error": str(e)},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }
    finally:
        mysql_service.close()


def mask_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4.5: 结果集脱敏（执行后、分析前）。

    - 无 SQL / 无结果 → 原样返回
    - admin / 无 role → 原样返回
    - 按 YAML mask 规则对结果集逐列打码
    - 写回 result_rows，并追加 mask_summary
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    db_name = state.get("primary_database")
    columns = state.get("result_columns") or []
    rows = state.get("result_rows") or []

    print(f"  [mask_result] role={role_name} cols={len(columns)} rows={len(rows)}")

    if not sql or not columns or not rows:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_skipped",
        }

    if role_name == "admin":
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_admin",
        }

    try:
        from apps.auth.data_masker import mask_result_rows
        masked_rows, summary = mask_result_rows(
            role_name=role_name,
            sql=sql,
            db_name=db_name,
            columns=columns,
            rows=rows,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [mask_result] 脱敏异常，放行: {e}")
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_error_skip",
        }

    if not summary:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_none",
        }

    print(f"  [mask_result] 脱敏列: {[s['column'] for s in summary]}")
    return {
        "result_rows": masked_rows,
        "mask_applied": True,
        "mask_summary": summary,
        "current_step": "mask",
    }


def analyze_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 5: 分析查询结果，生成自然语言解释
    """
    analysis_enabled = state.get("analysis_enabled", True)

    if not analysis_enabled:
        print("  [analyze_result] 跳过分析 (analysis_enabled=False)")
        return {
            "analysis": None,
            "current_step": "analyze_skipped"
        }

    print("  [analyze_result] 分析查询结果...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    print(f"  [analyze_result] 数据行数: {result_row_count}, 列数: {len(result_columns)}")

    if not result_rows or result_row_count == 0:
        print("  [analyze_result] 没有数据需要分析")
        return {
            "analysis": {
                "summary": "查询执行成功，但未返回数据。可能原因：没有符合条件的数据，或查询条件需要调整。",
                "insights": ["查询返回 0 行数据"],
                "full_response": "查询成功，返回 0 行数据。"
            },
            "current_step": "analyze_empty"
        }

    try:
        analysis_agent = ResultAnalysisAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        analysis = analysis_agent.analyze(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count,
            limit=state.get("result_limit", 100)
        )

        print(f"  [analyze_result] 分析完成")
        return {
            "analysis": analysis,
            "current_step": "analyze"
        }
    except Exception as e:
        print(f"  [analyze_result] 分析失败: {e}")
        try:
            analysis_agent = ResultAnalysisAgent()
            quick_analysis = analysis_agent.analyze_quick(
                question=state.get("question", ""),
                columns=result_columns,
                rows=result_rows,
                row_count=result_row_count,
                limit=state.get("result_limit", 100)
            )
            return {
                "analysis": quick_analysis,
                "current_step": "analyze_quick"
            }
        except Exception as e2:
            print(f"  [analyze_result] 快速分析也失败: {e2}")
            return {
                "analysis": {
                    "summary": f"数据已返回（{result_row_count} 行），但分析生成失败。",
                    "insights": [],
                    "full_response": "分析失败。"
                },
                "current_step": "analyze_failed"
            }


def chart_recommendation_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 6: 图表推荐
    """
    chart_enabled = state.get("chart_enabled", True)

    if not chart_enabled:
        print("  [chart_recommendation] 跳过图表推荐 (chart_enabled=False)")
        return {
            "chart_recommendation": None,
            "current_step": "chart_skipped"
        }

    print("  [chart_recommendation] 推荐图表...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    if not result_rows or result_row_count == 0:
        print("  [chart_recommendation] 没有数据，跳过图表推荐")
        return {
            "chart_recommendation": {
                "chart": {
                    "chart_type": "none",
                    "title": "暂无数据",
                    "x": None,
                    "y": None
                }
            },
            "current_step": "chart_empty"
        }

    try:
        chart_agent = ChartRecommendationAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        chart_result = chart_agent.recommend(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )

        print(f"  [chart_recommendation] 推荐完成: {chart_result.get('chart', {}).get('chart_type', 'unknown')}")
        return {
            "chart_recommendation": chart_result,
            "current_step": "chart"
        }
    except Exception as e:
        print(f"  [chart_recommendation] 推荐失败: {e}")
        chart_agent = ChartRecommendationAgent()
        quick_result = chart_agent.recommend_quick(
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )
        return {
            "chart_recommendation": quick_result,
            "current_step": "chart_quick"
        }


def create_workflow() -> StateGraph:
    """
    创建 LangGraph 工作流

    流程:
    START -> generate_sql -> validate
          -> (通过) sql_security
                  -> (ok) permission_check
                          -> (ok) row_filter -> execute -> mask_result -> analyze -> chart -> END
                          -> (deny) END
                  -> (deny) END
          -> (失败) repair -> validate
    """

    workflow = StateGraph(ChatBIState)

    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("sql_security", sql_security_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("permission_check", permission_check_node)
    workflow.add_node("row_filter", row_filter_node)
    workflow.add_node("execute", execute_sql_node)
    workflow.add_node("mask_result", mask_result_node)
    workflow.add_node("analyze", analyze_result_node)
    workflow.add_node("chart", chart_recommendation_node)

    workflow.set_entry_point("generate_sql")

    workflow.add_edge("generate_sql", "validate")

    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "sql_security": "sql_security",
            "repair": "repair",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "sql_security",
        route_after_sql_security,
        {
            "permission_check": "permission_check",
            END: END
        }
    )

    workflow.add_edge("repair", "validate")

    workflow.add_conditional_edges(
        "permission_check",
        route_after_permission_check,
        {
            "row_filter": "row_filter",
            END: END
        }
    )

    workflow.add_edge("row_filter", "execute")
    workflow.add_edge("execute", "mask_result")
    workflow.add_edge("mask_result", "analyze")
    workflow.add_edge("analyze", "chart")
    workflow.add_edge("chart", END)

    return workflow
```



## 六、验收标准

阶段 12.1 完成后，必须满足：

| #    | 验收项        | 标准                                                         |
| :--- | :------------ | :----------------------------------------------------------- |
| 1    | 安全 SELECT   | `SELECT`、`WITH ... SELECT`、`JOIN`、`GROUP BY`、`ORDER BY` 通过 |
| 2    | 写操作拒绝    | `INSERT`、`UPDATE`、`DELETE` 拒绝                            |
| 3    | DDL 拒绝      | `DROP`、`ALTER`、`TRUNCATE`、`CREATE` 拒绝                   |
| 4    | DCL 拒绝      | `GRANT`、`REVOKE` 拒绝                                       |
| 5    | 多语句拒绝    | `SELECT 1; DROP TABLE users` 拒绝                            |
| 6    | 注释绕过拒绝  | `--`、`/* */`、`#` 拒绝                                      |
| 7    | 危险函数拒绝  | `SLEEP`、`BENCHMARK`、`LOAD_FILE` 拒绝                       |
| 8    | 危险模式拒绝  | `INTO OUTFILE`、`INTO DUMPFILE` 拒绝                         |
| 9    | SELECT * 拒绝 | `SELECT * FROM users` 拒绝                                   |
| 10   | COUNT(*) 例外 | `SELECT COUNT(*) FROM users` 通过                            |
| 11   | 单元测试      | `tests/test_sql_security.py` 全部通过                        |
| 12   | 工作流接入    | `sql_security` 节点位于权限检查之前，安全拒绝后工作流终止    |

## 七、测试步骤

### 步骤 1：确认文件就位

```bash
cd /data/chatbi

ls -l apps/sql_guard/__init__.py
ls -l apps/sql_guard/sql_security.py
ls -l tests/test_sql_security.py
ls -l apps/workflow/state.py
ls -l apps/workflow/graph.py

grep -n "sql_security_allowed" apps/workflow/state.py
grep -n "sql_security" apps/workflow/graph.py | head -20

# 运行结果
[opsadm@bd-node-04 chatbi]$ ls -l apps/sql_guard/__init__.py
ls -l tests/test_sql_security.py
ls -l apps/workflow/state.py
ls -l apps/workflow/graph.py

grep -n "sql_security_allowed" apps/workflow/state.py
grep -n "sql_security" apps/workflow/graph.py | head -20-rw-rw-r-- 1 opsadm opsadm 143 Sep 24 17:21 apps/sql_guard/__init__.py
[opsadm@bd-node-04 chatbi]$ ls -l apps/sql_guard/sql_security.py
-rw-rw-r-- 1 opsadm opsadm 6913 Sep 24 17:21 apps/sql_guard/sql_security.py
[opsadm@bd-node-04 chatbi]$ ls -l tests/test_sql_security.py
-rw-rw-r-- 1 opsadm opsadm 2013 Sep 24 17:22 tests/test_sql_security.py
[opsadm@bd-node-04 chatbi]$ ls -l apps/workflow/state.py
-rw-rw-r-- 1 opsadm opsadm 2693 Sep 24 17:22 apps/workflow/state.py
[opsadm@bd-node-04 chatbi]$ ls -l apps/workflow/graph.py
-rw-rw-r-- 1 opsadm opsadm 24612 Sep 24 17:23 apps/workflow/graph.py
[opsadm@bd-node-04 chatbi]$
[opsadm@bd-node-04 chatbi]$ grep -n "sql_security_allowed" apps/workflow/state.py
95:    sql_security_allowed: bool
[opsadm@bd-node-04 chatbi]$ grep -n "sql_security" apps/workflow/graph.py | head -20
5:      -> (通过) sql_security -> permission_check -> (ok) row_filter -> execute -> mask_result -> analyze -> chart -> END
12:Phase 12.1：sql_security（验证通过后、权限校验前做 SQL 安全基线校验）。
30:from apps.sql_guard.sql_security import SQLSecurity
33:_sql_security = SQLSecurity(
122:def sql_security_node(state: ChatBIState) -> Dict[str, Any]:
131:    print("  [sql_security] SQL 安全校验...")
134:    result = _sql_security.check(sql)
137:        print(f"  [sql_security] 拒绝: {result.reason}")
139:            "sql_security_allowed": False,
140:            "sql_security_code": result.code.value,
141:            "sql_security_reason": result.reason,
142:            "sql_security_normalized_sql": None,
144:            "current_step": "sql_security_denied",
147:    print("  [sql_security] 通过")
149:        "sql_security_allowed": True,
150:        "sql_security_code": result.code.value,
151:        "sql_security_reason": "",
152:        "sql_security_normalized_sql": result.normalized_sql or sql,
154:        "current_step": "sql_security",
158:def route_after_validation(state: ChatBIState) -> Literal["sql_security", "repair", "__end__"]:
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m py_compile apps/sql_guard/__init__.py
venv/bin/python -m py_compile apps/sql_guard/sql_security.py
venv/bin/python -m py_compile tests/test_sql_security.py
venv/bin/python -m py_compile apps/workflow/state.py
venv/bin/python -m py_compile apps/workflow/graph.py
```

无输出即通过。

### 步骤 3：运行 12.1 单元测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_security.py -v
```

预期：

```
23 passed
```

如果 `pytest` 没装在 venv：

```bash
venv/bin/python -m pip install pytest
```

### 步骤 4：工作流节点冒烟

```
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import create_workflow
wf = create_workflow()
print("nodes:", sorted(wf.nodes.keys()))
assert "sql_security" in wf.nodes, "sql_security node missing"
print("sql_security node OK")
PY
```

预期：

```
nodes: ['analyze', 'chart', 'execute', 'generate_sql', 'mask_result', 'permission_check', 'repair', 'row_filter', 'sql_security', 'validate']
sql_security node OK
```

### 步骤 5：安全拒绝路由冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

echo "== grant/revoke =="
venv/bin/python - <<'PY'
from apps.sql_guard.sql_security import SQLSecurity, SecurityCode
g = SQLSecurity()
for sql, expected in [
    ("GRANT SELECT ON *.* TO 'x'@'%'", SecurityCode.NOT_SELECT),
    ("REVOKE SELECT ON *.* FROM 'x'@'%'", SecurityCode.NOT_SELECT),
]:
    r = g.check(sql)
    print(r.allowed, r.code.value, "|", sql)
    assert r.code == expected, r
print("grant/revoke OK")
PY

echo "== pytest =="
venv/bin/python -m pytest tests/test_sql_security.py -v
```

预期：

看到 `grant/revoke OK` 和 `23 passed`

## 阶段 12.2 完整实施文档：查询数据量治理

## 一、目标

1. 无 LIMIT 的 SELECT，自动加默认 LIMIT 100。
2. 已有 LIMIT 超过最大值 1000，拒绝，不静默截断。
3. LIMIT 在 SQL 层完成改写，不再依赖 Python 侧全量截断。
4. 支持子查询、UNION、CTE 的顶层 LIMIT 识别与改写。
5. 分页参数 `page` / `page_size` 优先于默认 LIMIT。
6. 自动加 LIMIT 后，返回结果中携带“已应用 LIMIT”“是否截断”等元信息。
7. LIMIT 改写发生在 `row_filter` 之后、`execute` 之前。

------

## 二、前置条件

- 阶段 12.1 已验收通过（`apps/sql_guard/sql_security.py` 测试 23 passed）。
- `venv/bin/python` Python 3.10.13，`sqlparse` 0.6.0 已安装。
- `apps/workflow/graph.py` 已含 `sql_security` 节点。
- `apps/workflow/state.py` 已含 `sql_security_*` 字段。
- 当前链路为：`validate → sql_security → permission_check → row_filter → execute`。

------

## 三、关键任务

1. 新增 `apps/sql_guard/sql_limit.py`：LIMIT 识别、改写、分页。
2. 新增 `tests/test_sql_limit.py`：单元测试。
3. 修改 `apps/workflow/state.py`：新增 LIMIT / 分页字段。
4. 修改 `apps/workflow/graph.py`：新增 `sql_limit` 节点；调整 `row_filter → sql_limit → execute`；改造 `execute_sql_node` 使用 `sql_limited` 并不再依赖 Python 全量截断。
5. 更新 `apps/sql_guard/__init__.py`：导出 `SQLLimit`、`LimitResult`、`LimitCode`。

------

## 四、交付物列表

### 新增文件

| 编号 | 文件                          | 功能点                                          |
| :--- | :---------------------------- | :---------------------------------------------- |
| 01   | `apps/sql_guard/sql_limit.py` | LIMIT 识别 / 自动加 LIMIT / 超限拒绝 / 分页改写 |
| 02   | `tests/test_sql_limit.py`     | LIMIT 治理单元测试                              |

### 修改文件

| 编号 | 文件                         | 修改点                                                       |
| :--- | :--------------------------- | :----------------------------------------------------------- |
| 03   | `apps/sql_guard/__init__.py` | 新增导出 `SQLLimit`、`LimitResult`、`LimitCode`              |
| 04   | `apps/workflow/state.py`     | 新增 `sql_limit_*` 与 `page` / `page_size` 字段              |
| 05   | `apps/workflow/graph.py`     | 新增 `sql_limit` 节点；新增 `route_after_sql_limit`；调整 `row_filter → sql_limit → execute`；改造 `execute_sql_node` 使用 `sql_limited`，移除 Python 全量截断 |

------

## 五、新增文件全部内容

### 新增`apps/sql_guard/sql_limit.py`

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class LimitCode(str, Enum):
    OK = "OK"
    EMPTY_SQL = "EMPTY_SQL"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    INVALID_PAGE = "INVALID_PAGE"
    NOT_SELECT = "NOT_SELECT"


@dataclass(frozen=True)
class LimitResult:
    allowed: bool
    code: LimitCode
    reason: str
    sql: str
    applied_limit: Optional[int] = None
    applied_offset: Optional[int] = None
    was_truncated: bool = False
    has_existing_limit: bool = False


class SQLLimit:
    """
    查询数据量治理：
    - 无 LIMIT → 自动加默认 LIMIT
    - 有 LIMIT 且 ≤ max_limit → 保留
    - 有 LIMIT 且 > max_limit → 拒绝
    - 分页参数优先，改写成 LIMIT page_size OFFSET (page-1)*page_size
    """

    DEFAULT_LIMIT = 100
    MAX_LIMIT = 1000

    _LIMIT_PATTERNS = [
        # LIMIT N
        re.compile(r"\bLIMIT\s+(\d+)\s*$", re.IGNORECASE),
        # LIMIT offset, count
        re.compile(r"\bLIMIT\s+(\d+)\s*,\s*(\d+)\s*$", re.IGNORECASE),
        # LIMIT count OFFSET offset
        re.compile(r"\bLIMIT\s+(\d+)\s+OFFSET\s+(\d+)\s*$", re.IGNORECASE),
    ]

    _STRIP_LIMIT_PATTERNS = [
        re.compile(r"\s+LIMIT\s+\d+\s*$", re.IGNORECASE),
        re.compile(r"\s+LIMIT\s+\d+\s*,\s*\d+\s*$", re.IGNORECASE),
        re.compile(r"\s+LIMIT\s+\d+\s+OFFSET\s+\d+\s*$", re.IGNORECASE),
    ]

    def __init__(
        self,
        default_limit: Optional[int] = None,
        max_limit: Optional[int] = None,
    ) -> None:
        self.default_limit = default_limit or self.DEFAULT_LIMIT
        self.max_limit = max_limit or self.MAX_LIMIT

    def enforce(
        self,
        sql: str,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
    ) -> LimitResult:
        if not sql or not sql.strip():
            return LimitResult(
                allowed=False,
                code=LimitCode.EMPTY_SQL,
                reason="SQL 为空",
                sql=sql or "",
            )

        head = self._first_word(sql)
        if head not in {"SELECT", "WITH"}:
            return LimitResult(
                allowed=False,
                code=LimitCode.NOT_SELECT,
                reason=f"仅支持对 SELECT / WITH 查询做 LIMIT 治理，当前: {head}",
                sql=sql,
            )

        # 分页参数优先
        if page is not None or page_size is not None:
            return self._apply_pagination(sql, page, page_size)

        existing = self._detect_top_level_limit(sql)
        if existing is None:
            new_sql = self._append_limit(sql, self.default_limit)
            return LimitResult(
                allowed=True,
                code=LimitCode.OK,
                reason=f"已自动添加 LIMIT {self.default_limit}",
                sql=new_sql,
                applied_limit=self.default_limit,
                applied_offset=None,
                was_truncated=True,
                has_existing_limit=False,
            )

        limit_value = existing[0]
        offset_value = existing[1]

        if limit_value > self.max_limit:
            return LimitResult(
                allowed=False,
                code=LimitCode.LIMIT_EXCEEDED,
                reason=f"LIMIT {limit_value} 超过最大值 {self.max_limit}，拒绝执行",
                sql=sql,
                applied_limit=limit_value,
                applied_offset=offset_value,
                was_truncated=False,
                has_existing_limit=True,
            )

        return LimitResult(
            allowed=True,
            code=LimitCode.OK,
            reason=f"保留原有 LIMIT {limit_value}",
            sql=sql,
            applied_limit=limit_value,
            applied_offset=offset_value,
            was_truncated=False,
            has_existing_limit=True,
        )

    # ---------------- 内部工具 ----------------

    def _apply_pagination(
        self,
        sql: str,
        page: Optional[int],
        page_size: Optional[int],
    ) -> LimitResult:
        p = page if page is not None else 1
        ps = page_size if page_size is not None else 20

        if not isinstance(p, int) or p < 1:
            return LimitResult(
                allowed=False,
                code=LimitCode.INVALID_PAGE,
                reason=f"page 必须为 >=1 的整数，当前: {page!r}",
                sql=sql,
            )
        if not isinstance(ps, int) or ps < 1 or ps > self.max_limit:
            return LimitResult(
                allowed=False,
                code=LimitCode.INVALID_PAGE,
                reason=f"page_size 必须为 1~{self.max_limit} 的整数，当前: {page_size!r}",
                sql=sql,
            )

        stripped = self._strip_top_level_limit(sql)
        offset = (p - 1) * ps
        new_sql = self._append_limit_offset(stripped, ps, offset)

        return LimitResult(
            allowed=True,
            code=LimitCode.OK,
            reason=f"分页改写：page={p}, page_size={ps}, offset={offset}",
            sql=new_sql,
            applied_limit=ps,
            applied_offset=offset,
            was_truncated=True,
            has_existing_limit=False,
        )

    def _first_word(self, sql: str) -> str:
        m = re.match(r"\s*([A-Za-z_]+)", sql)
        if not m:
            return ""
        return m.group(1).upper()

    def _detect_top_level_limit(self, sql: str):
        """
        返回 (limit, offset) 或 None。
        只识别位于 SQL 末尾的顶层 LIMIT。
        """
        s = sql.rstrip().rstrip(";").rstrip()
        for pattern in self._LIMIT_PATTERNS:
            m = pattern.search(s)
            if not m:
                continue
            groups = m.groups()
            if len(groups) == 1:
                return int(groups[0]), None
            if pattern.pattern.strip().startswith(r"\bLIMIT\s+(\d+)\s*,"):
                # LIMIT offset, count
                return int(groups[1]), int(groups[0])
            # LIMIT count OFFSET offset
            return int(groups[0]), int(groups[1])
        return None

    def _strip_top_level_limit(self, sql: str) -> str:
        s = sql.rstrip().rstrip(";").rstrip()
        for pattern in self._STRIP_LIMIT_PATTERNS:
            new_s = pattern.sub("", s)
            if new_s != s:
                return new_s.strip()
        return s.strip()

    def _append_limit(self, sql: str, limit: int) -> str:
        base = sql.rstrip().rstrip(";").rstrip()
        return f"{base} LIMIT {limit}"

    def _append_limit_offset(self, sql: str, limit: int, offset: int) -> str:
        base = sql.rstrip().rstrip(";").rstrip()
        return f"{base} LIMIT {limit} OFFSET {offset}"
```

### 新增`tests/test_sql_limit.py`

```python
import pytest

from apps.sql_guard.sql_limit import SQLLimit, LimitCode


@pytest.fixture
def limiter():
    return SQLLimit(default_limit=100, max_limit=1000)


# ---------------- 自动加 LIMIT ----------------

def test_auto_limit_when_missing(limiter):
    r = limiter.enforce("SELECT id FROM users")
    assert r.allowed is True
    assert r.code == LimitCode.OK
    assert r.applied_limit == 100
    assert r.was_truncated is True
    assert r.sql.lower().endswith("limit 100")


def test_auto_limit_with_where_order_by(limiter):
    sql = "SELECT id FROM users WHERE dept_id = 1 ORDER BY id"
    r = limiter.enforce(sql)
    assert r.allowed is True
    assert r.applied_limit == 100
    assert r.sql.lower().endswith("limit 100")


def test_auto_limit_cte(limiter):
    sql = "WITH cte AS (SELECT id FROM users) SELECT id FROM cte"
    r = limiter.enforce(sql)
    assert r.allowed is True
    assert r.applied_limit == 100
    assert r.sql.lower().endswith("limit 100")


def test_auto_limit_union(limiter):
    sql = "SELECT id FROM a UNION SELECT id FROM b"
    r = limiter.enforce(sql)
    assert r.allowed is True
    assert r.applied_limit == 100


# ---------------- 保留已有 LIMIT ----------------

def test_keep_existing_limit_within_max(limiter):
    sql = "SELECT id FROM users LIMIT 50"
    r = limiter.enforce(sql)
    assert r.allowed is True
    assert r.applied_limit == 50
    assert r.was_truncated is False
    assert r.has_existing_limit is True
    assert r.sql == sql


def test_keep_existing_limit_comma_form(limiter):
    sql = "SELECT id FROM users LIMIT 10, 50"
    r = limiter.enforce(sql)
    assert r.allowed is True
    assert r.applied_limit == 50
    assert r.applied_offset == 10
    assert r.has_existing_limit is True


def test_keep_existing_limit_offset_form(limiter):
    sql = "SELECT id FROM users LIMIT 50 OFFSET 10"
    r = limiter.enforce(sql)
    assert r.allowed is True
    assert r.applied_limit == 50
    assert r.applied_offset == 10
    assert r.has_existing_limit is True


# ---------------- 超限拒绝 ----------------

def test_reject_limit_exceeded(limiter):
    sql = "SELECT id FROM users LIMIT 5000"
    r = limiter.enforce(sql)
    assert r.allowed is False
    assert r.code == LimitCode.LIMIT_EXCEEDED
    assert r.sql == sql


def test_reject_limit_exceeded_comma_form(limiter):
    sql = "SELECT id FROM users LIMIT 0, 5000"
    r = limiter.enforce(sql)
    assert r.allowed is False
    assert r.code == LimitCode.LIMIT_EXCEEDED


# ---------------- 分页 ----------------

def test_pagination_basic(limiter):
    sql = "SELECT id FROM users"
    r = limiter.enforce(sql, page=2, page_size=20)
    assert r.allowed is True
    assert r.applied_limit == 20
    assert r.applied_offset == 20
    assert r.sql.lower().endswith("limit 20 offset 20")


def test_pagination_replaces_existing_limit(limiter):
    sql = "SELECT id FROM users LIMIT 500"
    r = limiter.enforce(sql, page=1, page_size=50)
    assert r.allowed is True
    assert r.applied_limit == 50
    assert r.applied_offset == 0
    assert "limit 500" not in r.sql.lower()
    assert r.sql.lower().endswith("limit 50 offset 0")


def test_pagination_page_invalid(limiter):
    r = limiter.enforce("SELECT id FROM users", page=0, page_size=20)
    assert r.allowed is False
    assert r.code == LimitCode.INVALID_PAGE


def test_pagination_page_size_invalid(limiter):
    r = limiter.enforce("SELECT id FROM users", page=1, page_size=99999)
    assert r.allowed is False
    assert r.code == LimitCode.INVALID_PAGE


# ---------------- 其他 ----------------

def test_empty_sql(limiter):
    r = limiter.enforce("")
    assert r.allowed is False
    assert r.code == LimitCode.EMPTY_SQL


def test_non_select_rejected(limiter):
    r = limiter.enforce("UPDATE users SET name='x'")
    assert r.allowed is False
    assert r.code == LimitCode.NOT_SELECT
```

### 修改`apps/sql_guard/__init__.py`

```python
from .sql_security import SQLSecurity, SecurityResult, SecurityCode
from .sql_limit import SQLLimit, LimitResult, LimitCode

__all__ = [
    "SQLSecurity",
    "SecurityResult",
    "SecurityCode",
    "SQLLimit",
    "LimitResult",
    "LimitCode",
]
```

### 修改`apps/workflow/state.py`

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
    is_valid: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== 查询结果 ==========
    result_columns: List[str]
    result_rows: List[List[Any]]
    result_row_count: int
    result_limit: int

    # ========== 结果分析 ==========
    analysis_enabled: bool
    analysis: Optional[Dict[str, Any]]

    # ========== 图表推荐 ==========
    chart_enabled: bool
    chart_recommendation: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]
    pipeline: Any  # Text2SQLPipeline 实例

    # ========== 多轮对话 ==========
    session_id: Optional[str]
    turn_id: Optional[int]
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    rewritten_question: Optional[str]
    previous_question: Optional[str]
    previous_sql: Optional[str]
    previous_result: Optional[Dict[str, Any]]
    previous_chart: Optional[Dict[str, Any]]

    # ========== 权限校验（Phase 6） ==========
    role_name: Optional[str]
    permission_ok: bool
    permission_error: Optional[str]
    permission_details: Optional[List[Dict[str, Any]]]

    # ========== 数据脱敏（Phase 7） ==========
    mask_applied: bool
    mask_summary: Optional[List[Dict[str, Any]]]

    # ========== 行级过滤 + 用户上下文（Phase 9） ==========
    sql_filtered: Optional[str]
    row_filter_applied: bool
    user_id: Optional[int]
    dept_id: Optional[int]
    username: Optional[str]

    # ========== SQL 安全基线（Phase 12.1） ==========
    sql_security_allowed: bool
    sql_security_code: Optional[str]
    sql_security_reason: Optional[str]
    sql_security_normalized_sql: Optional[str]

    # ========== 查询数据量治理（Phase 12.2） ==========
    sql_limited: Optional[str]
    sql_limit_applied: bool
    sql_limit_value: Optional[int]
    sql_limit_offset: Optional[int]
    sql_limit_code: Optional[str]
    sql_limit_reason: Optional[str]
    sql_limit_was_truncated: bool
    sql_limit_has_existing: bool
    page: Optional[int]
    page_size: Optional[int]
```

### 修改`apps/workflow/graph.py`

| 位置                  | 修改内容                                                     |
| :-------------------- | :----------------------------------------------------------- |
| 顶部                  | 新增 `from apps.sql_guard.sql_limit import SQLLimit`；新增 `_sql_limit = SQLLimit(default_limit=100, max_limit=1000)` |
| 新增节点              | `sql_limit_node(state)`                                      |
| 新增路由              | `route_after_sql_limit(state)`                               |
| `execute_sql_node`    | SQL 来源改为 `sql_limited`；移除 Python 侧 `rows[:result_limit]` 截断；`result_limit` 取 `sql_limit_value`；`has_more` 取 `sql_limit_was_truncated` |
| `analyze_result_node` | `limit` 参数优先取 `sql_limit_value`                         |
| `create_workflow`     | 注册 `sql_limit` 节点；边改为 `row_filter → sql_limit → execute` |

```python
# -*- coding: utf-8 -*-
"""
LangGraph Workflow 定义
START -> generate_sql -> validate
      -> (通过) sql_security -> permission_check -> (ok) row_filter -> sql_limit
              -> execute -> mask_result -> analyze -> chart -> END
      -> (失败) repair -> validate

Phase 6：permission_check（生成后、执行前做库/表/列权限校验）。
Phase 7：mask_result（执行后、分析前对结果集脱敏）。
Phase 9：row_filter（权限通过后、执行前注入行级过滤）。
Phase 12.1：sql_security（验证通过后、权限校验前做 SQL 安全基线校验）。
Phase 12.2：sql_limit（行级过滤后、执行前做数据量治理：自动 LIMIT / 分页）。
"""

import sys
import time
from typing import Dict, Any, Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState

# 统一路径配置
from config.paths import APPS_DIR
sys.path.insert(0, str(APPS_DIR))

from apps.service.mysql_service import MySQLService
from apps.agent.result_analysis_agent import ResultAnalysisAgent
from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.sql_guard.sql_security import SQLSecurity
from apps.sql_guard.sql_limit import SQLLimit


_sql_security = SQLSecurity(
    enable_select_star_check=True,
    allow_comments=False,
)

_sql_limit = SQLLimit(default_limit=100, max_limit=1000)


def generate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 1: 生成 SQL

    Phase 6 补充（需求 7.8）：
    - 从 state 读取 role_name，传给 Text2SQLAgent；
    - Text2SQLAgent 在 RAG 检索阶段按角色权限过滤候选表，
      避免 LLM 看到无权库/表并生成 SQL。
    """
    print("  [generate_sql] 生成 SQL...")

    pipeline = state["pipeline"]
    role_name = state.get("role_name") or "guest"

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        previous_sql=state.get("previous_sql"),
        intent=state.get("current_intent"),
        role_name=role_name,
    )

    print(f"  [generate_sql] 生成的 SQL: {result.get('sql', '')[:100]}...")
    print(f"  [generate_sql] 涉及数据库: {result.get('databases', [])}")
    print(f"  [generate_sql] 检索到的表数: {len(result.get('tables', []))}")

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": result.get("databases", []),
        "primary_database": (
            result.get("databases", [None])[0]
            if result.get("databases")
            else None
        ),
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql"
    }


def validate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2: 验证 SQL
    """
    print("  [validate] 验证 SQL...")

    pipeline = state["pipeline"]

    sql = state.get("sql", "")
    if not sql:
        print("  [validate] SQL 为空")
        return {
            "validation": {"valid": False, "errors": ["SQL 为空"]},
            "is_valid": False,
            "current_step": "validate_failed"
        }

    db_name = state.get("primary_database")
    print(f"  [validate] db_name: {db_name}")

    validation = pipeline.agent.validator.validate(
        sql,
        execute=state.get("execute", False),
        db_config_name=state.get("db_config_name"),
        db_name=db_name
    )

    is_valid = validation.get("valid", False)
    print(f"  [validate] 验证结果: {is_valid}")
    if not is_valid:
        errors = validation.get("errors", [])
        print(f"  [validate] 错误: {errors}")

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate"
    }


def sql_security_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2.5: SQL 安全基线校验（验证后、权限校验前）。
    """
    print("  [sql_security] SQL 安全校验...")

    sql = state.get("sql") or ""
    result = _sql_security.check(sql)

    if not result.allowed:
        print(f"  [sql_security] 拒绝: {result.reason}")
        return {
            "sql_security_allowed": False,
            "sql_security_code": result.code.value,
            "sql_security_reason": result.reason,
            "sql_security_normalized_sql": None,
            "error": f"SQL安全校验未通过: {result.reason}",
            "current_step": "sql_security_denied",
        }

    print("  [sql_security] 通过")
    return {
        "sql_security_allowed": True,
        "sql_security_code": result.code.value,
        "sql_security_reason": "",
        "sql_security_normalized_sql": result.normalized_sql or sql,
        "sql": result.normalized_sql or sql,
        "current_step": "sql_security",
    }


def route_after_validation(state: ChatBIState) -> Literal["sql_security", "repair", "__end__"]:
    """
    Router: 根据验证结果决定下一步。

    Phase 6 变更：通过验证 → sql_security（执行前安全校验）。
    """
    is_valid = state.get("is_valid", False)
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)
    repair_enabled = state.get("repair_enabled", True)

    print(f"  [route] is_valid={is_valid}, repair_attempts={repair_attempts}/{max_repair_attempts}")

    if is_valid:
        print("  [route] -> sql_security")
        return "sql_security"

    if repair_enabled and repair_attempts < max_repair_attempts:
        print(f"  [route] -> repair (attempt {repair_attempts + 1})")
        return "repair"

    print("  [route] -> END (修复失败或禁用)")
    return END


def route_after_sql_security(state: ChatBIState) -> Literal["permission_check", "__end__"]:
    """Router: sql_security_allowed → permission_check；否则 → END"""
    allowed = state.get("sql_security_allowed", False)
    if allowed:
        print("  [route] sql_security ok -> permission_check")
        return "permission_check"
    print("  [route] sql_security denied -> END")
    return END


def repair_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3: 修复 SQL
    """
    print(f"  [repair] 修复 SQL (尝试 {state.get('repair_attempts', 0) + 1})...")

    pipeline = state["pipeline"]

    validation = state.get("validation") or {}
    errors = validation.get("errors", [])
    error = errors[0] if errors else "SQL 验证失败"
    print(f"  [repair] 错误信息: {error}")

    schema_context = state.get("schema_context")
    if schema_context:
        print(f"  [repair] 使用表结构信息辅助修复 (长度: {len(schema_context)} 字符)")
    else:
        print("  [repair] 警告: 没有表结构信息，修复可能不准确")

    repair_result = pipeline.repair_agent.repair_sql(
        sql=state.get("sql", ""),
        error=error,
        db_name=state.get("primary_database"),
        db_config_name=state.get("db_config_name"),
        schema_context=schema_context
    )

    fixed_sql = repair_result.get("fixed_sql")
    print(f"  [repair] 修复后的 SQL: {fixed_sql[:100] if fixed_sql else 'None'}...")

    return {
        "sql": fixed_sql,
        "validation": repair_result.get("validation"),
        "is_valid": repair_result.get("is_valid", False),
        "repair_attempts": state.get("repair_attempts", 0) + 1,
        "repair_history": (
            state.get("repair_history", []) + [repair_result]
        ),
        "current_step": "repair"
    }


def permission_check_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.5: SQL 权限校验（生成后、执行前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    primary_db = state.get("primary_database")

    print(f"  [permission_check] role={role_name} db={primary_db}")

    if not sql:
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_skipped",
        }

    if role_name == "admin":
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_admin",
        }

    try:
        from apps.auth.sql_checker import check as check_sql
        result = check_sql(role_name=role_name, sql=sql, default_db=primary_db)
    except Exception as e:  # noqa: BLE001
        print(f"  [permission_check] 校验异常，放行: {e}")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_error_skip",
        }

    if result.allowed:
        print("  [permission_check] 通过")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_check",
        }

    message = result.first_message() or "您没有权限访问该 SQL 涉及的数据"
    print(f"  [permission_check] 拒绝: {message}")
    return {
        "permission_ok": False,
        "permission_error": message,
        "permission_details": [
            {"code": e.code, "message": e.message} for e in result.errors
        ],
        "current_step": "permission_denied",
    }


def row_filter_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.7: 行级过滤注入（权限校验通过后、执行前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    tables = state.get("tables") or []
    primary_db = state.get("primary_database")
    user_id = state.get("user_id")
    dept_id = state.get("dept_id")
    username = state.get("username")

    print(f"  [row_filter] role={role_name} db={primary_db}")

    if not sql:
        return {
            "sql_filtered": None,
            "row_filter_applied": False,
            "current_step": "row_filter_skipped",
        }

    if role_name == "admin":
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_admin",
        }

    user_ctx = {
        "user_id": user_id,
        "dept_id": dept_id,
        "username": username,
    }

    pairs = []
    for t in tables:
        if isinstance(t, dict):
            db = t.get("database") or primary_db
            tbl = t.get("table")
            if tbl:
                pairs.append((db, tbl))

    if not pairs and sql:
        try:
            from apps.auth.sql_parser import parse as parse_sql
            parsed = parse_sql(sql, default_db=primary_db)
            for t in parsed.tables:
                pairs.append((t.db, t.name))
        except Exception:  # noqa: BLE001
            pass

    try:
        from apps.auth.permission_manager import apply_row_filter
        filtered_sql = apply_row_filter(
            role_name=role_name,
            user_ctx=user_ctx,
            sql=sql,
            tables=pairs,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [row_filter] 注入异常，放行: {e}")
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_error_skip",
        }

    if filtered_sql == sql:
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_none",
        }

    print(f"  [row_filter] 已注入: {filtered_sql[:120]}...")
    return {
        "sql_filtered": filtered_sql,
        "row_filter_applied": True,
        "current_step": "row_filter",
    }


def route_after_permission_check(state: ChatBIState) -> Literal["row_filter", "__end__"]:
    """Router: permission_ok → row_filter；否则 → END"""
    ok = state.get("permission_ok", True)
    if ok:
        print("  [route] permission ok -> row_filter")
        return "row_filter"
    print("  [route] permission denied -> END")
    return END


def sql_limit_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.9: 数据量治理（行级过滤后、执行前）。

    - 无 LIMIT → 自动加默认 LIMIT（100）
    - 有 LIMIT 且 > max_limit（1000） → 拒绝
    - 有分页参数 → 优先按分页改写
    - 权限过滤后的 SQL 才能进入本节点
    """
    print("  [sql_limit] 数据量治理...")

    sql = state.get("sql_filtered") or state.get("sql") or ""
    page = state.get("page")
    page_size = state.get("page_size")

    result = _sql_limit.enforce(sql, page=page, page_size=page_size)

    if not result.allowed:
        print(f"  [sql_limit] 拒绝: {result.reason}")
        return {
            "sql_limit_applied": False,
            "sql_limit_code": result.code.value,
            "sql_limit_reason": result.reason,
            "sql_limit_value": result.applied_limit,
            "sql_limit_offset": result.applied_offset,
            "sql_limit_was_truncated": False,
            "sql_limit_has_existing": result.has_existing_limit,
            "sql_limited": None,
            "error": f"数据量治理未通过: {result.reason}",
            "current_step": "sql_limit_denied",
        }

    print(f"  [sql_limit] 通过: {result.reason}")
    print(f"  [sql_limit] 改写 SQL: {result.sql[:140]}...")

    return {
        "sql_limited": result.sql,
        "sql_limit_applied": True,
        "sql_limit_code": result.code.value,
        "sql_limit_reason": result.reason,
        "sql_limit_value": result.applied_limit,
        "sql_limit_offset": result.applied_offset,
        "sql_limit_was_truncated": result.was_truncated,
        "sql_limit_has_existing": result.has_existing_limit,
        "current_step": "sql_limit",
    }


def route_after_sql_limit(state: ChatBIState) -> Literal["execute", "__end__"]:
    """Router: sql_limit_applied → execute；否则 → END"""
    ok = state.get("sql_limit_applied", False)
    if ok:
        print("  [route] sql_limit ok -> execute")
        return "execute"
    print("  [route] sql_limit denied -> END")
    return END


def execute_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4: 执行 SQL 并返回统一格式的数据集

    Phase 12.2：
    - 使用 sql_limited（已 LIMIT / 分页改写后的 SQL）执行；
    - 不在 Python 侧再做全量截断；
    - result_limit 使用 sql_limit_value。
    """
    if not state.get("execute", False):
        print("  [execute] 跳过执行 (execute=False)")
        return {
            "execution": {"success": True, "skipped": True, "message": "执行已禁用"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_skipped"
        }

    print("  [execute] 执行 SQL...")

    pipeline = state["pipeline"]
    sql = (
        state.get("sql_limited")
        or state.get("sql_filtered")
        or state.get("sql")
        or ""
    )

    if not sql:
        print("  [execute] SQL 为空")
        return {
            "execution": {"success": False, "error": "SQL 为空"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    config = pipeline.db_manager.get_config(state.get("db_config_name"))
    if not config:
        return {
            "execution": {"success": False, "error": "数据库配置未找到"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    result_limit = state.get("sql_limit_value") or state.get("result_limit", 100)
    mysql_service = MySQLService(config, state.get("primary_database"))

    start_time = time.time()

    try:
        mysql_service.connect()
        rows = mysql_service.fetch_all(sql)
        elapsed = time.time() - start_time

        columns = []
        if rows and mysql_service.cursor:
            columns = [desc[0] for desc in mysql_service.cursor.description]

        result_rows = []
        for row in rows:
            if columns:
                result_rows.append(list(row))
            else:
                result_rows.append(row)

        row_count = len(rows)

        print(
            f"  [execute] 执行成功，返回 {row_count} 行，"
            f"limit={result_limit}，耗时 {elapsed:.3f}s"
        )

        return {
            "execution": {
                "success": True,
                "row_count": row_count,
                "limit": result_limit,
                "has_more": state.get("sql_limit_was_truncated", False),
                "elapsed": elapsed,
            },
            "result_columns": columns,
            "result_rows": result_rows,
            "result_row_count": row_count,
            "result_limit": result_limit,
            "current_step": "execute"
        }
    except Exception as e:
        print(f"  [execute] 执行失败: {e}")
        return {
            "execution": {"success": False, "error": str(e)},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }
    finally:
        mysql_service.close()


def mask_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4.5: 结果集脱敏（执行后、分析前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    db_name = state.get("primary_database")
    columns = state.get("result_columns") or []
    rows = state.get("result_rows") or []

    print(f"  [mask_result] role={role_name} cols={len(columns)} rows={len(rows)}")

    if not sql or not columns or not rows:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_skipped",
        }

    if role_name == "admin":
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_admin",
        }

    try:
        from apps.auth.data_masker import mask_result_rows
        masked_rows, summary = mask_result_rows(
            role_name=role_name,
            sql=sql,
            db_name=db_name,
            columns=columns,
            rows=rows,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [mask_result] 脱敏异常，放行: {e}")
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_error_skip",
        }

    if not summary:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_none",
        }

    print(f"  [mask_result] 脱敏列: {[s['column'] for s in summary]}")
    return {
        "result_rows": masked_rows,
        "mask_applied": True,
        "mask_summary": summary,
        "current_step": "mask",
    }


def analyze_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 5: 分析查询结果，生成自然语言解释
    """
    analysis_enabled = state.get("analysis_enabled", True)

    if not analysis_enabled:
        print("  [analyze_result] 跳过分析 (analysis_enabled=False)")
        return {
            "analysis": None,
            "current_step": "analyze_skipped"
        }

    print("  [analyze_result] 分析查询结果...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    print(f"  [analyze_result] 数据行数: {result_row_count}, 列数: {len(result_columns)}")

    if not result_rows or result_row_count == 0:
        print("  [analyze_result] 没有数据需要分析")
        return {
            "analysis": {
                "summary": "查询执行成功，但未返回数据。可能原因：没有符合条件的数据，或查询条件需要调整。",
                "insights": ["查询返回 0 行数据"],
                "full_response": "查询成功，返回 0 行数据。"
            },
            "current_step": "analyze_empty"
        }

    try:
        analysis_agent = ResultAnalysisAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        analysis = analysis_agent.analyze(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count,
            limit=state.get("sql_limit_value") or state.get("result_limit", 100),
        )

        print(f"  [analyze_result] 分析完成")
        return {
            "analysis": analysis,
            "current_step": "analyze"
        }
    except Exception as e:
        print(f"  [analyze_result] 分析失败: {e}")
        try:
            analysis_agent = ResultAnalysisAgent()
            quick_analysis = analysis_agent.analyze_quick(
                question=state.get("question", ""),
                columns=result_columns,
                rows=result_rows,
                row_count=result_row_count,
                limit=state.get("sql_limit_value") or state.get("result_limit", 100),
            )
            return {
                "analysis": quick_analysis,
                "current_step": "analyze_quick"
            }
        except Exception as e2:
            print(f"  [analyze_result] 快速分析也失败: {e2}")
            return {
                "analysis": {
                    "summary": f"数据已返回（{result_row_count} 行），但分析生成失败。",
                    "insights": [],
                    "full_response": "分析失败。"
                },
                "current_step": "analyze_failed"
            }


def chart_recommendation_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 6: 图表推荐
    """
    chart_enabled = state.get("chart_enabled", True)

    if not chart_enabled:
        print("  [chart_recommendation] 跳过图表推荐 (chart_enabled=False)")
        return {
            "chart_recommendation": None,
            "current_step": "chart_skipped"
        }

    print("  [chart_recommendation] 推荐图表...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    if not result_rows or result_row_count == 0:
        print("  [chart_recommendation] 没有数据，跳过图表推荐")
        return {
            "chart_recommendation": {
                "chart": {
                    "chart_type": "none",
                    "title": "暂无数据",
                    "x": None,
                    "y": None
                }
            },
            "current_step": "chart_empty"
        }

    try:
        chart_agent = ChartRecommendationAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        chart_result = chart_agent.recommend(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )

        print(f"  [chart_recommendation] 推荐完成: {chart_result.get('chart', {}).get('chart_type', 'unknown')}")
        return {
            "chart_recommendation": chart_result,
            "current_step": "chart"
        }
    except Exception as e:
        print(f"  [chart_recommendation] 推荐失败: {e}")
        chart_agent = ChartRecommendationAgent()
        quick_result = chart_agent.quick_recommend(
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )
        return {
            "chart_recommendation": quick_result,
            "current_step": "chart_quick"
        }


def create_workflow() -> StateGraph:
    """
    创建 LangGraph 工作流

    流程:
    START -> generate_sql -> validate
          -> (通过) sql_security
                  -> (ok) permission_check
                          -> (ok) row_filter -> sql_limit -> execute
                                  -> mask_result -> analyze -> chart -> END
                          -> (deny) END
                  -> (deny) END
          -> (失败) repair -> validate
    """

    workflow = StateGraph(ChatBIState)

    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("sql_security", sql_security_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("permission_check", permission_check_node)
    workflow.add_node("row_filter", row_filter_node)
    workflow.add_node("sql_limit", sql_limit_node)
    workflow.add_node("execute", execute_sql_node)
    workflow.add_node("mask_result", mask_result_node)
    workflow.add_node("analyze", analyze_result_node)
    workflow.add_node("chart", chart_recommendation_node)

    workflow.set_entry_point("generate_sql")

    workflow.add_edge("generate_sql", "validate")

    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "sql_security": "sql_security",
            "repair": "repair",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "sql_security",
        route_after_sql_security,
        {
            "permission_check": "permission_check",
            END: END
        }
    )

    workflow.add_edge("repair", "validate")

    workflow.add_conditional_edges(
        "permission_check",
        route_after_permission_check,
        {
            "row_filter": "row_filter",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "row_filter",
        lambda s: "sql_limit",
        {
            "sql_limit": "sql_limit",
        }
    )

    workflow.add_conditional_edges(
        "sql_limit",
        route_after_sql_limit,
        {
            "execute": "execute",
            END: END
        }
    )

    workflow.add_edge("execute", "mask_result")
    workflow.add_edge("mask_result", "analyze")
    workflow.add_edge("analyze", "chart")
    workflow.add_edge("chart", END)

    return workflow
```

## 六、验收标准

| #    | 验收项                           | 通过标准                                                     |
| :--- | :------------------------------- | :----------------------------------------------------------- |
| 1    | 文件就位                         | `apps/sql_guard/sql_limit.py`、`tests/test_sql_limit.py` 存在 |
| 2    | 语法编译                         | `py_compile` 无输出                                          |
| 3    | 12.2 单测                        | `15 passed`                                                  |
| 4    | 自动加 LIMIT                     | `SELECT id FROM users` → `... LIMIT 100`                     |
| 5    | 保留已有 LIMIT                   | `LIMIT 50` 保留，`LIMIT 10, 50` 保留                         |
| 6    | 超限拒绝                         | `LIMIT 5000` → `LIMIT_EXCEEDED`                              |
| 7    | 分页改写                         | `page=2, page_size=20` → `LIMIT 20 OFFSET 20`                |
| 8    | 分页覆盖已有 LIMIT               | 原有 `LIMIT 500` 被分页参数替换                              |
| 9    | 非法分页参数                     | `page=0` / `page_size=99999` → `INVALID_PAGE`                |
| 10   | 空 SQL / 非 SELECT               | `EMPTY_SQL` / `NOT_SELECT`                                   |
| 11   | 工作流节点                       | `sql_limit` 在 `row_filter` 与 `execute` 之间                |
| 12   | 工作流路由                       | 允许 → `execute`；拒绝 → `END`                               |
| 13   | execute 不再依赖 Python 全量截断 | `execute_sql_node` 不再做 `rows[:result_limit]`              |
| 14   | 12.1 回归                        | `tests/test_sql_security.py` 仍 `23 passed`                  |
| 15   | 组合回归                         | 12.1 + 12.2 合计 `38 passed`                                 |

## 七、测试步骤

### 步骤 1：确认文件就位

```bash
cd /data/chatbi

ls -l apps/sql_guard/sql_limit.py
ls -l tests/test_sql_limit.py
grep -n "sql_limit_applied" apps/workflow/state.py
grep -n "sql_limit" apps/workflow/graph.py | head -20
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m py_compile apps/sql_guard/sql_limit.py
venv/bin/python -m py_compile apps/sql_guard/__init__.py
venv/bin/python -m py_compile tests/test_sql_limit.py
venv/bin/python -m py_compile apps/workflow/state.py
venv/bin/python -m py_compile apps/workflow/graph.py
```

无输出即通过。

### 步骤 3：运行 12.2 全部单元测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_limit.py -v
```

预期：`15 passed`。

用例分布：

| 分组                       | 数量 |
| :------------------------- | :--- |
| 自动加 LIMIT               | 4    |
| 保留已有 LIMIT             | 3    |
| 超限拒绝                   | 2    |
| 分页                       | 4    |
| 其他（空 SQL / 非 SELECT） | 2    |
| 合计                       | 15   |

### 步骤 4：手工冒烟 SQLLimit

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.sql_guard.sql_limit import SQLLimit, LimitCode

lim = SQLLimit(default_limit=100, max_limit=1000)

cases = [
    # (sql, page, page_size, expected_code, expected_limit, expected_offset)
    ("SELECT id FROM users", None, None, LimitCode.OK, 100, None),
    ("SELECT id FROM users LIMIT 50", None, None, LimitCode.OK, 50, None),
    ("SELECT id FROM users LIMIT 10, 50", None, None, LimitCode.OK, 50, 10),
    ("SELECT id FROM users LIMIT 50 OFFSET 10", None, None, LimitCode.OK, 50, 10),
    ("SELECT id FROM users LIMIT 5000", None, None, LimitCode.LIMIT_EXCEEDED, 5000, None),
    ("SELECT id FROM users", 2, 20, LimitCode.OK, 20, 20),
    ("SELECT id FROM users LIMIT 500", 1, 50, LimitCode.OK, 50, 0),
    ("SELECT id FROM users", 0, 20, LimitCode.INVALID_PAGE, None, None),
    ("SELECT id FROM users", 1, 99999, LimitCode.INVALID_PAGE, None, None),
    ("", None, None, LimitCode.EMPTY_SQL, None, None),
    ("UPDATE users SET name='x'", None, None, LimitCode.NOT_SELECT, None, None),
]

for sql, p, ps, code, lim_val, off in cases:
    r = lim.enforce(sql, page=p, page_size=ps)
    print(r.allowed, r.code.value, "limit=", r.applied_limit, "offset=", r.applied_offset, "|", sql)
    assert r.code == code, (sql, r.code, code)
    if lim_val is not None:
        assert r.applied_limit == lim_val, (sql, r.applied_limit, lim_val)
    if off is not None:
        assert r.applied_offset == off, (sql, r.applied_offset, off)

print("sql_limit smoke OK")
PY
```

预期最后一行：

```
sql_limit smoke OK
```

### 步骤 5：验证 SQL 改写结果

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.sql_guard.sql_limit import SQLLimit

lim = SQLLimit()

print(lim.enforce("SELECT id FROM users").sql)
print(lim.enforce("SELECT id FROM users WHERE dept_id=1 ORDER BY id").sql)
print(lim.enforce("WITH cte AS (SELECT id FROM users) SELECT id FROM cte").sql)
print(lim.enforce("SELECT id FROM a UNION SELECT id FROM b").sql)
print(lim.enforce("SELECT id FROM users LIMIT 500", page=1, page_size=50).sql)
print(lim.enforce("SELECT id FROM users LIMIT 0, 500", page=2, page_size=20).sql)
PY
```

预期每条结尾都带 `LIMIT ...`，分页那两条带 `LIMIT <page_size> OFFSET <offset>`。

```bash
SELECT id FROM users LIMIT 100
SELECT id FROM users WHERE dept_id=1 ORDER BY id LIMIT 100
WITH cte AS (SELECT id FROM users) SELECT id FROM cte LIMIT 100
SELECT id FROM a UNION SELECT id FROM b LIMIT 100
SELECT id FROM users LIMIT 50 OFFSET 0
SELECT id FROM users LIMIT 20 OFFSET 20
```

### 步骤 6：工作流节点冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import create_workflow

wf = create_workflow()
nodes = sorted(wf.nodes.keys())
print("nodes:", nodes)
for n in ["sql_security", "sql_limit", "row_filter", "execute"]:
    assert n in wf.nodes, f"missing node: {n}"
print("sql_limit node OK")
PY
```

预期：

```
sql_limit node OK
```

### 步骤 7：节点与路由冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import sql_limit_node, route_after_sql_limit

# 1. 无 LIMIT → 自动加 100
s1 = {"sql_filtered": "SELECT id FROM users"}
o1 = sql_limit_node(s1)
print("auto:", o1["sql_limit_applied"], o1["sql_limit_value"], o1["sql_limited"])
assert o1["sql_limit_applied"] is True
assert o1["sql_limit_value"] == 100
assert o1["sql_limited"].lower().endswith("limit 100")
assert route_after_sql_limit({**s1, **o1}) == "execute"

# 2. LIMIT 5000 → 拒绝
s2 = {"sql_filtered": "SELECT id FROM users LIMIT 5000"}
o2 = sql_limit_node(s2)
print("exceeded:", o2["sql_limit_applied"], o2["sql_limit_code"])
assert o2["sql_limit_applied"] is False
assert o2["sql_limit_code"] == "LIMIT_EXCEEDED"
assert route_after_sql_limit({**s2, **o2}) == "__end__"

# 3. 分页
s3 = {"sql_filtered": "SELECT id FROM users", "page": 2, "page_size": 20}
o3 = sql_limit_node(s3)
print("paged:", o3["sql_limit_applied"], o3["sql_limit_value"], o3["sql_limit_offset"])
assert o3["sql_limit_applied"] is True
assert o3["sql_limit_value"] == 20
assert o3["sql_limit_offset"] == 20
assert o3["sql_limited"].lower().endswith("limit 20 offset 20")

print("sql_limit routing OK")
PY
```

预期：

```
sql_limit routing OK
```

### 步骤 8：回归 12.1

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_security.py tests/test_sql_limit.py -v
```

预期：

```
38 passed
```

### 步骤 9：启动服务冒烟（可选）

```bash
cd /data/chatbi
bash scripts/start_server.sh
```

另开终端：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```

预期非 500，日志中不出现 `ImportError`。确认后 `Ctrl+C` 停止。

## 阶段 12.3 完整实施文档：查询超时

- 采用 **`SQLTimeout` 包装器 + `MySQLService` 原生超时 + `kill_current_query()`** 三件套。
- `_build_kill_callback` 仍保留防御分支，但实际会命中 `kill_current_query()`。

## 一、目标

1. 数据库连接超时默认 **5 秒**。
2. 查询执行超时默认 **30 秒**。
3. 超时后触发 kill query 回调（如 `mysql_service` 暴露 kill 能力则调用，否则只记录日志，不阻断错误返回）。
4. 超时错误标准化：返回独立 `TimeoutCode`，不混同 `NOT_SELECT` / `LIMIT_EXCEEDED` 等安全类错误。
5. 同步 `/chat` 与流式 `/chat/stream` 的错误格式保持一致。
6. 用户不能因为一个慢查询把服务拖死。
7. 与 12.1（SQL 安全）、12.2（LIMIT 治理）链路串行：`sql_security → permission_check → row_filter → sql_limit → execute`。

## 二、前置条件

- 阶段 12.1、12.2 已验收通过。
- `venv/bin/python` Python 3.10.13，`sqlparse` 0.6.0 已安装。
- `apps/workflow/graph.py` 已含 `sql_security`、`sql_limit` 节点。
- `apps/workflow/state.py` 已含 `sql_security_*`、`sql_limit_*` 字段。
- 当前链路：`validate → sql_security → permission_check → row_filter → sql_limit → execute`。

## 三、关键任务

1. 新增 `apps/sql_guard/sql_timeout.py`：超时配置、线程执行包装、标准化错误结果、kill query 回调。
2. 新增 `tests/test_sql_timeout.py`：单元测试。
3. 修改 `apps/sql_guard/__init__.py`：导出 `SQLTimeout`、`TimeoutResult`、`TimeoutCode`。
4. 修改 `apps/workflow/state.py`：新增 `sql_timeout_*` 字段。
5. 修改 `apps/workflow/graph.py`：
   - 新增 `_sql_timeout = SQLTimeout(connect_timeout=5, query_timeout=30)`；
   - 改造 `execute_sql_node`：`connect` 与 `fetch_all` 都用 `_sql_timeout.run` 包裹；
   - 超时后写回 `sql_timeout_*` 字段并终止；
   - 移除 `mysql_service.connect()` 与 `fetch_all` 的裸调用。

## 四、交付物列表

### 新增文件

| 编号 | 文件                            | 功能点                                       |
| :--- | :------------------------------ | :------------------------------------------- |
| 01   | `apps/sql_guard/sql_timeout.py` | 连接超时 / 查询超时 / 标准化错误 / kill 回调 |
| 02   | `tests/test_sql_timeout.py`     | 超时治理单元测试                             |

### 修改文件

| 编号 | 文件                            | 修改点                                                       |
| :--- | :------------------------------ | :----------------------------------------------------------- |
| 03   | `apps/sql_guard/__init__.py`    | 导出 `SQLTimeout`、`TimeoutResult`、`TimeoutCode`            |
| 04   | `apps/workflow/state.py`        | 新增 `sql_timeout_*` 字段                                    |
| 05   | `apps/workflow/graph.py`        | 新增 `_sql_timeout`；改造 `execute_sql_node` 用超时包装；超时后写回 `sql_timeout_*` |
| 06   | `apps/service/mysql_service.py` | 新增连接/读写超时参数；新增 `kill_current_query()`           |

## 五、新增文件全部内容

### 新增`apps/sql_guard/sql_timeout.py`

```python
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional


class TimeoutCode(str, Enum):
    OK = "OK"
    CONNECT_TIMEOUT = "CONNECT_TIMEOUT"
    QUERY_TIMEOUT = "QUERY_TIMEOUT"
    INVALID_TIMEOUT = "INVALID_TIMEOUT"
    EXECUTION_ERROR = "EXECUTION_ERROR"


@dataclass(frozen=True)
class TimeoutResult:
    success: bool
    code: TimeoutCode
    reason: str
    elapsed: float
    value: Any = None
    error: Optional[str] = None


class SQLTimeout:
    """
    查询超时治理：

    - 连接超时默认 5 秒
    - 查询超时默认 30 秒
    - 通过线程包装实现超时中止
    - 超时后触发 on_timeout 回调（用于 kill query）
    - 标准化错误码，与安全类错误分离
    """

    DEFAULT_CONNECT_TIMEOUT = 5
    DEFAULT_QUERY_TIMEOUT = 30

    def __init__(
        self,
        connect_timeout: Optional[int] = None,
        query_timeout: Optional[int] = None,
    ) -> None:
        self.connect_timeout = (
            connect_timeout
            if connect_timeout is not None
            else self.DEFAULT_CONNECT_TIMEOUT
        )
        self.query_timeout = (
            query_timeout
            if query_timeout is not None
            else self.DEFAULT_QUERY_TIMEOUT
        )

    def run(
        self,
        fn: Callable[..., Any],
        *args: Any,
        timeout: Optional[float] = None,
        on_timeout: Optional[Callable[[], None]] = None,
        **kwargs: Any,
    ) -> TimeoutResult:
        t = timeout if timeout is not None else self.query_timeout
        if not isinstance(t, (int, float)) or t <= 0:
            return TimeoutResult(
                success=False,
                code=TimeoutCode.INVALID_TIMEOUT,
                reason=f"超时参数非法: {t!r}",
                elapsed=0.0,
            )

        start = time.time()
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(fn, *args, **kwargs)

        try:
            value = future.result(timeout=t)
            elapsed = time.time() - start
            executor.shutdown(wait=False)
            return TimeoutResult(
                success=True,
                code=TimeoutCode.OK,
                reason="执行成功",
                elapsed=elapsed,
                value=value,
            )
        except FuturesTimeoutError:
            elapsed = time.time() - start
            if on_timeout is not None:
                try:
                    on_timeout()
                except Exception as cb_err:  # noqa: BLE001
                    print(f"  [sql_timeout] on_timeout 回调异常: {cb_err}")
            future.cancel()
            executor.shutdown(wait=False)
            return TimeoutResult(
                success=False,
                code=TimeoutCode.QUERY_TIMEOUT,
                reason=f"查询执行超过 {t} 秒，已中止",
                elapsed=elapsed,
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = time.time() - start
            executor.shutdown(wait=False)
            return TimeoutResult(
                success=False,
                code=TimeoutCode.EXECUTION_ERROR,
                reason=f"执行异常: {exc}",
                elapsed=elapsed,
                error=str(exc),
            )

    def run_connect(
        self,
        fn: Callable[..., Any],
        *args: Any,
        on_timeout: Optional[Callable[[], None]] = None,
        **kwargs: Any,
    ) -> TimeoutResult:
        return self.run(
            fn,
            *args,
            timeout=self.connect_timeout,
            on_timeout=on_timeout,
            **kwargs,
        )

    def run_query(
        self,
        fn: Callable[..., Any],
        *args: Any,
        on_timeout: Optional[Callable[[], None]] = None,
        **kwargs: Any,
    ) -> TimeoutResult:
        return self.run(
            fn,
            *args,
            timeout=self.query_timeout,
            on_timeout=on_timeout,
            **kwargs,
        )
```

### 新增`tests/test_sql_timeout.py`

```python
import time

import pytest

from apps.sql_guard.sql_timeout import SQLTimeout, TimeoutCode


@pytest.fixture
def timeout_mgr():
    return SQLTimeout(connect_timeout=5, query_timeout=30)


# ---------------- 配置 ----------------

def test_default_timeouts():
    mgr = SQLTimeout()
    assert mgr.connect_timeout == 5
    assert mgr.query_timeout == 30


def test_custom_timeouts():
    mgr = SQLTimeout(connect_timeout=2, query_timeout=10)
    assert mgr.connect_timeout == 2
    assert mgr.query_timeout == 10


# ---------------- 正常执行 ----------------

def test_run_success(timeout_mgr):
    def fn(a, b):
        return a + b

    r = timeout_mgr.run(fn, 1, 2, timeout=1)
    assert r.success is True
    assert r.code == TimeoutCode.OK
    assert r.value == 3
    assert r.elapsed >= 0


def test_run_with_kwargs(timeout_mgr):
    def fn(x, y=0):
        return x * y

    r = timeout_mgr.run(fn, 5, y=4, timeout=1)
    assert r.success is True
    assert r.value == 20


# ---------------- 查询超时 ----------------

def test_run_query_timeout(timeout_mgr):
    def slow():
        time.sleep(1.0)
        return "done"

    r = timeout_mgr.run(slow, timeout=0.1)
    assert r.success is False
    assert r.code == TimeoutCode.QUERY_TIMEOUT
    assert "0.1" in r.reason


def test_run_connect_timeout():
    mgr = SQLTimeout(connect_timeout=1, query_timeout=30)

    def slow_connect():
        time.sleep(0.5)
        return "connected"

    r = mgr.run_connect(slow_connect)
    # connect_timeout=1 不够，但 sleep=0.5，应该成功
    assert r.success is True


def test_run_connect_timeout_triggered():
    mgr = SQLTimeout(connect_timeout=1, query_timeout=30)

    def slow_connect():
        time.sleep(1.0)
        return "connected"

    r = mgr.run(slow_connect, timeout=0.1)
    assert r.success is False
    assert r.code == TimeoutCode.QUERY_TIMEOUT


# ---------------- 回调 ----------------

def test_on_timeout_called():
    mgr = SQLTimeout(connect_timeout=5, query_timeout=30)
    called = {"flag": False}

    def slow():
        time.sleep(1.0)

    def cb():
        called["flag"] = True

    r = mgr.run(slow, timeout=0.1, on_timeout=cb)
    assert r.success is False
    assert r.code == TimeoutCode.QUERY_TIMEOUT
    assert called["flag"] is True


def test_on_timeout_exception_not_propagated():
    mgr = SQLTimeout()

    def slow():
        time.sleep(1.0)

    def cb():
        raise RuntimeError("kill failed")

    r = mgr.run(slow, timeout=0.1, on_timeout=cb)
    assert r.success is False
    assert r.code == TimeoutCode.QUERY_TIMEOUT


# ---------------- 异常 ----------------

def test_run_execution_error():
    mgr = SQLTimeout()

    def boom():
        raise ValueError("bad sql")

    r = mgr.run(boom, timeout=1)
    assert r.success is False
    assert r.code == TimeoutCode.EXECUTION_ERROR
    assert "bad sql" in r.reason


def test_run_invalid_timeout():
    mgr = SQLTimeout()

    def fn():
        return 1

    r = mgr.run(fn, timeout=0)
    assert r.success is False
    assert r.code == TimeoutCode.INVALID_TIMEOUT

    r2 = mgr.run(fn, timeout=-1)
    assert r2.success is False
    assert r2.code == TimeoutCode.INVALID_TIMEOUT
```

### 修改`apps/sql_guard/__init__.py`

```python
from .sql_security import SQLSecurity, SecurityResult, SecurityCode
from .sql_limit import SQLLimit, LimitResult, LimitCode
from .sql_timeout import SQLTimeout, TimeoutResult, TimeoutCode

__all__ = [
    "SQLSecurity",
    "SecurityResult",
    "SecurityCode",
    "SQLLimit",
    "LimitResult",
    "LimitCode",
    "SQLTimeout",
    "TimeoutResult",
    "TimeoutCode",
]
```

### 修改`apps/workflow/state.py`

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
    is_valid: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== 查询结果 ==========
    result_columns: List[str]
    result_rows: List[List[Any]]
    result_row_count: int
    result_limit: int

    # ========== 结果分析 ==========
    analysis_enabled: bool
    analysis: Optional[Dict[str, Any]]

    # ========== 图表推荐 ==========
    chart_enabled: bool
    chart_recommendation: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]
    pipeline: Any  # Text2SQLPipeline 实例

    # ========== 多轮对话 ==========
    session_id: Optional[str]
    turn_id: Optional[int]
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    rewritten_question: Optional[str]
    previous_question: Optional[str]
    previous_sql: Optional[str]
    previous_result: Optional[Dict[str, Any]]
    previous_chart: Optional[Dict[str, Any]]

    # ========== 权限校验（Phase 6） ==========
    role_name: Optional[str]
    permission_ok: bool
    permission_error: Optional[str]
    permission_details: Optional[List[Dict[str, Any]]]

    # ========== 数据脱敏（Phase 7） ==========
    mask_applied: bool
    mask_summary: Optional[List[Dict[str, Any]]]

    # ========== 行级过滤 + 用户上下文（Phase 9） ==========
    sql_filtered: Optional[str]
    row_filter_applied: bool
    user_id: Optional[int]
    dept_id: Optional[int]
    username: Optional[str]

    # ========== SQL 安全基线（Phase 12.1） ==========
    sql_security_allowed: bool
    sql_security_code: Optional[str]
    sql_security_reason: Optional[str]
    sql_security_normalized_sql: Optional[str]

    # ========== 查询数据量治理（Phase 12.2） ==========
    sql_limited: Optional[str]
    sql_limit_applied: bool
    sql_limit_value: Optional[int]
    sql_limit_offset: Optional[int]
    sql_limit_code: Optional[str]
    sql_limit_reason: Optional[str]
    sql_limit_was_truncated: bool
    sql_limit_has_existing: bool
    page: Optional[int]
    page_size: Optional[int]

    # ========== 查询超时（Phase 12.3） ==========
    sql_timeout_applied: bool
    sql_timeout_code: Optional[str]
    sql_timeout_reason: Optional[str]
    sql_timeout_connect: Optional[int]
    sql_timeout_query: Optional[int]
    sql_timeout_elapsed: Optional[float]
```

### 修改`apps/workflow/graph.py`

| 位置               | 修改内容                                                     |
| :----------------- | :----------------------------------------------------------- |
| 顶部               | 新增 `from apps.sql_guard.sql_timeout import SQLTimeout`；新增 `_sql_timeout = SQLTimeout(connect_timeout=5, query_timeout=30)` |
| 新增函数           | `_build_kill_callback(mysql_service)`：返回 kill query 回调  |
| `execute_sql_node` | 连接与查询都用 `_sql_timeout` 包裹；connect 失败 / query 失败 / 成功均写回 `sql_timeout_*` 字段；超时触发 kill 回调；不再裸调 `mysql_service.connect()` 与 `fetch_all` |

```python
# -*- coding: utf-8 -*-
"""
LangGraph Workflow 定义
START -> generate_sql -> validate
      -> (通过) sql_security -> permission_check -> (ok) row_filter -> sql_limit
              -> execute -> mask_result -> analyze -> chart -> END
      -> (失败) repair -> validate

Phase 6：permission_check（生成后、执行前做库/表/列权限校验）。
Phase 7：mask_result（执行后、分析前对结果集脱敏）。
Phase 9：row_filter（权限通过后、执行前注入行级过滤）。
Phase 12.1：sql_security（验证通过后、权限校验前做 SQL 安全基线校验）。
Phase 12.2：sql_limit（行级过滤后、执行前做数据量治理：自动 LIMIT / 分页）。
Phase 12.3：execute（连接 5s 超时、查询 30s 超时、超时 kill query、错误标准化）。
"""

import sys
import time
from typing import Dict, Any, Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState

# 统一路径配置
from config.paths import APPS_DIR
sys.path.insert(0, str(APPS_DIR))

from apps.service.mysql_service import MySQLService
from apps.agent.result_analysis_agent import ResultAnalysisAgent
from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.sql_guard.sql_security import SQLSecurity
from apps.sql_guard.sql_limit import SQLLimit
from apps.sql_guard.sql_timeout import SQLTimeout


_sql_security = SQLSecurity(
    enable_select_star_check=True,
    allow_comments=False,
)

_sql_limit = SQLLimit(default_limit=100, max_limit=1000)

_sql_timeout = SQLTimeout(
    connect_timeout=5,
    query_timeout=30,
)


def _build_kill_callback(mysql_service):
    """
    返回一个 kill query 回调：
    - 如果 mysql_service 暴露 kill_current_query，直接调用
    - 否则尝试 connection.thread_id() + 新连接 KILL QUERY
    - 失败只记日志，不抛出
    """
    def _kill():
        try:
            if hasattr(mysql_service, "kill_current_query"):
                mysql_service.kill_current_query()
                print("  [sql_timeout] kill query via kill_current_query")
                return
            conn = getattr(mysql_service, "connection", None)
            if conn is not None and hasattr(conn, "thread_id"):
                tid = conn.thread_id()
                print(f"  [sql_timeout] kill query requested for thread_id={tid} (no executor)")
        except Exception as exc:  # noqa: BLE001
            print(f"  [sql_timeout] kill query 失败: {exc}")

    return _kill


def generate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 1: 生成 SQL
    """
    print("  [generate_sql] 生成 SQL...")

    pipeline = state["pipeline"]
    role_name = state.get("role_name") or "guest"

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        previous_sql=state.get("previous_sql"),
        intent=state.get("current_intent"),
        role_name=role_name,
    )

    print(f"  [generate_sql] 生成的 SQL: {result.get('sql', '')[:100]}...")
    print(f"  [generate_sql] 涉及数据库: {result.get('databases', [])}")
    print(f"  [generate_sql] 检索到的表数: {len(result.get('tables', []))}")

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": result.get("databases", []),
        "primary_database": (
            result.get("databases", [None])[0]
            if result.get("databases")
            else None
        ),
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql"
    }


def validate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2: 验证 SQL
    """
    print("  [validate] 验证 SQL...")

    pipeline = state["pipeline"]

    sql = state.get("sql", "")
    if not sql:
        print("  [validate] SQL 为空")
        return {
            "validation": {"valid": False, "errors": ["SQL 为空"]},
            "is_valid": False,
            "current_step": "validate_failed"
        }

    db_name = state.get("primary_database")
    print(f"  [validate] db_name: {db_name}")

    validation = pipeline.agent.validator.validate(
        sql,
        execute=state.get("execute", False),
        db_config_name=state.get("db_config_name"),
        db_name=db_name
    )

    is_valid = validation.get("valid", False)
    print(f"  [validate] 验证结果: {is_valid}")
    if not is_valid:
        errors = validation.get("errors", [])
        print(f"  [validate] 错误: {errors}")

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate"
    }


def sql_security_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2.5: SQL 安全基线校验（验证后、权限校验前）。
    """
    print("  [sql_security] SQL 安全校验...")

    sql = state.get("sql") or ""
    result = _sql_security.check(sql)

    if not result.allowed:
        print(f"  [sql_security] 拒绝: {result.reason}")
        return {
            "sql_security_allowed": False,
            "sql_security_code": result.code.value,
            "sql_security_reason": result.reason,
            "sql_security_normalized_sql": None,
            "error": f"SQL安全校验未通过: {result.reason}",
            "current_step": "sql_security_denied",
        }

    print("  [sql_security] 通过")
    return {
        "sql_security_allowed": True,
        "sql_security_code": result.code.value,
        "sql_security_reason": "",
        "sql_security_normalized_sql": result.normalized_sql or sql,
        "sql": result.normalized_sql or sql,
        "current_step": "sql_security",
    }


def route_after_validation(state: ChatBIState) -> Literal["sql_security", "repair", "__end__"]:
    """Router: 根据验证结果决定下一步。"""
    is_valid = state.get("is_valid", False)
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)
    repair_enabled = state.get("repair_enabled", True)

    print(f"  [route] is_valid={is_valid}, repair_attempts={repair_attempts}/{max_repair_attempts}")

    if is_valid:
        print("  [route] -> sql_security")
        return "sql_security"

    if repair_enabled and repair_attempts < max_repair_attempts:
        print(f"  [route] -> repair (attempt {repair_attempts + 1})")
        return "repair"

    print("  [route] -> END (修复失败或禁用)")
    return END


def route_after_sql_security(state: ChatBIState) -> Literal["permission_check", "__end__"]:
    """Router: sql_security_allowed → permission_check；否则 → END"""
    allowed = state.get("sql_security_allowed", False)
    if allowed:
        print("  [route] sql_security ok -> permission_check")
        return "permission_check"
    print("  [route] sql_security denied -> END")
    return END


def repair_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3: 修复 SQL
    """
    print(f"  [repair] 修复 SQL (尝试 {state.get('repair_attempts', 0) + 1})...")

    pipeline = state["pipeline"]

    validation = state.get("validation") or {}
    errors = validation.get("errors", [])
    error = errors[0] if errors else "SQL 验证失败"
    print(f"  [repair] 错误信息: {error}")

    schema_context = state.get("schema_context")
    if schema_context:
        print(f"  [repair] 使用表结构信息辅助修复 (长度: {len(schema_context)} 字符)")
    else:
        print("  [repair] 警告: 没有表结构信息，修复可能不准确")

    repair_result = pipeline.repair_agent.repair_sql(
        sql=state.get("sql", ""),
        error=error,
        db_name=state.get("primary_database"),
        db_config_name=state.get("db_config_name"),
        schema_context=schema_context
    )

    fixed_sql = repair_result.get("fixed_sql")
    print(f"  [repair] 修复后的 SQL: {fixed_sql[:100] if fixed_sql else 'None'}...")

    return {
        "sql": fixed_sql,
        "validation": repair_result.get("validation"),
        "is_valid": repair_result.get("is_valid", False),
        "repair_attempts": state.get("repair_attempts", 0) + 1,
        "repair_history": (
            state.get("repair_history", []) + [repair_result]
        ),
        "current_step": "repair"
    }


def permission_check_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.5: SQL 权限校验（生成后、执行前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    primary_db = state.get("primary_database")

    print(f"  [permission_check] role={role_name} db={primary_db}")

    if not sql:
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_skipped",
        }

    if role_name == "admin":
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_admin",
        }

    try:
        from apps.auth.sql_checker import check as check_sql
        result = check_sql(role_name=role_name, sql=sql, default_db=primary_db)
    except Exception as e:  # noqa: BLE001
        print(f"  [permission_check] 校验异常，放行: {e}")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_error_skip",
        }

    if result.allowed:
        print("  [permission_check] 通过")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_check",
        }

    message = result.first_message() or "您没有权限访问该 SQL 涉及的数据"
    print(f"  [permission_check] 拒绝: {message}")
    return {
        "permission_ok": False,
        "permission_error": message,
        "permission_details": [
            {"code": e.code, "message": e.message} for e in result.errors
        ],
        "current_step": "permission_denied",
    }


def row_filter_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.7: 行级过滤注入（权限校验通过后、执行前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    tables = state.get("tables") or []
    primary_db = state.get("primary_database")
    user_id = state.get("user_id")
    dept_id = state.get("dept_id")
    username = state.get("username")

    print(f"  [row_filter] role={role_name} db={primary_db}")

    if not sql:
        return {
            "sql_filtered": None,
            "row_filter_applied": False,
            "current_step": "row_filter_skipped",
        }

    if role_name == "admin":
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_admin",
        }

    user_ctx = {
        "user_id": user_id,
        "dept_id": dept_id,
        "username": username,
    }

    pairs = []
    for t in tables:
        if isinstance(t, dict):
            db = t.get("database") or primary_db
            tbl = t.get("table")
            if tbl:
                pairs.append((db, tbl))

    if not pairs and sql:
        try:
            from apps.auth.sql_parser import parse as parse_sql
            parsed = parse_sql(sql, default_db=primary_db)
            for t in parsed.tables:
                pairs.append((t.db, t.name))
        except Exception:  # noqa: BLE001
            pass

    try:
        from apps.auth.permission_manager import apply_row_filter
        filtered_sql = apply_row_filter(
            role_name=role_name,
            user_ctx=user_ctx,
            sql=sql,
            tables=pairs,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [row_filter] 注入异常，放行: {e}")
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_error_skip",
        }

    if filtered_sql == sql:
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_none",
        }

    print(f"  [row_filter] 已注入: {filtered_sql[:120]}...")
    return {
        "sql_filtered": filtered_sql,
        "row_filter_applied": True,
        "current_step": "row_filter",
    }


def route_after_permission_check(state: ChatBIState) -> Literal["row_filter", "__end__"]:
    """Router: permission_ok → row_filter；否则 → END"""
    ok = state.get("permission_ok", True)
    if ok:
        print("  [route] permission ok -> row_filter")
        return "row_filter"
    print("  [route] permission denied -> END")
    return END


def sql_limit_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.9: 数据量治理（行级过滤后、执行前）。
    """
    print("  [sql_limit] 数据量治理...")

    sql = state.get("sql_filtered") or state.get("sql") or ""
    page = state.get("page")
    page_size = state.get("page_size")

    result = _sql_limit.enforce(sql, page=page, page_size=page_size)

    if not result.allowed:
        print(f"  [sql_limit] 拒绝: {result.reason}")
        return {
            "sql_limit_applied": False,
            "sql_limit_code": result.code.value,
            "sql_limit_reason": result.reason,
            "sql_limit_value": result.applied_limit,
            "sql_limit_offset": result.applied_offset,
            "sql_limit_was_truncated": False,
            "sql_limit_has_existing": result.has_existing_limit,
            "sql_limited": None,
            "error": f"数据量治理未通过: {result.reason}",
            "current_step": "sql_limit_denied",
        }

    print(f"  [sql_limit] 通过: {result.reason}")
    print(f"  [sql_limit] 改写 SQL: {result.sql[:140]}...")

    return {
        "sql_limited": result.sql,
        "sql_limit_applied": True,
        "sql_limit_code": result.code.value,
        "sql_limit_reason": result.reason,
        "sql_limit_value": result.applied_limit,
        "sql_limit_offset": result.applied_offset,
        "sql_limit_was_truncated": result.was_truncated,
        "sql_limit_has_existing": result.has_existing_limit,
        "current_step": "sql_limit",
    }


def route_after_sql_limit(state: ChatBIState) -> Literal["execute", "__end__"]:
    """Router: sql_limit_applied → execute；否则 → END"""
    ok = state.get("sql_limit_applied", False)
    if ok:
        print("  [route] sql_limit ok -> execute")
        return "execute"
    print("  [route] sql_limit denied -> END")
    return END


def execute_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4: 执行 SQL 并返回统一格式的数据集

    Phase 12.2：
    - 使用 sql_limited（已 LIMIT / 分页改写后的 SQL）执行；
    - 不在 Python 侧再做全量截断。

    Phase 12.3：
    - connect 与 fetch_all 都用 _sql_timeout 包裹；
    - connect 超时 5s，query 超时 30s；
    - 超时触发 kill query 回调；
    - 超时错误写入 sql_timeout_* 字段并终止。
    """
    if not state.get("execute", False):
        print("  [execute] 跳过执行 (execute=False)")
        return {
            "execution": {"success": True, "skipped": True, "message": "执行已禁用"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_skipped"
        }

    print("  [execute] 执行 SQL...")

    pipeline = state["pipeline"]
    sql = (
        state.get("sql_limited")
        or state.get("sql_filtered")
        or state.get("sql")
        or ""
    )

    if not sql:
        print("  [execute] SQL 为空")
        return {
            "execution": {"success": False, "error": "SQL 为空"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    config = pipeline.db_manager.get_config(state.get("db_config_name"))
    if not config:
        return {
            "execution": {"success": False, "error": "数据库配置未找到"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    result_limit = state.get("sql_limit_value") or state.get("result_limit", 100)
    mysql_service = MySQLService(config, state.get("primary_database"))

    connect_timeout = _sql_timeout.connect_timeout
    query_timeout = _sql_timeout.query_timeout
    kill_cb = _build_kill_callback(mysql_service)

    # ---------- 连接（5s 超时） ----------
    connect_result = _sql_timeout.run_connect(
        mysql_service.connect,
        on_timeout=kill_cb,
    )
    if not connect_result.success:
        print(f"  [execute] 连接失败: {connect_result.reason}")
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass
        return {
            "execution": {
                "success": False,
                "error": connect_result.reason,
                "timeout_code": connect_result.code.value,
            },
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "sql_timeout_applied": True,
            "sql_timeout_code": connect_result.code.value,
            "sql_timeout_reason": connect_result.reason,
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": connect_result.elapsed,
            "current_step": "execute_connect_failed",
        }

    # ---------- 查询（30s 超时） ----------
    query_result = _sql_timeout.run_query(
        mysql_service.fetch_all,
        sql,
        on_timeout=kill_cb,
    )

    if not query_result.success:
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass

        code = query_result.code.value
        reason = query_result.reason
        print(f"  [execute] 查询失败: {reason}")

        return {
            "execution": {
                "success": False,
                "error": reason,
                "timeout_code": code,
            },
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "sql_timeout_applied": True,
            "sql_timeout_code": code,
            "sql_timeout_reason": reason,
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": query_result.elapsed,
            "current_step": "execute_query_failed",
        }

    rows = query_result.value or []
    elapsed = query_result.elapsed

    try:
        columns = []
        if rows and mysql_service.cursor:
            columns = [desc[0] for desc in mysql_service.cursor.description]

        result_rows = []
        for row in rows:
            if columns:
                result_rows.append(list(row))
            else:
                result_rows.append(row)

        row_count = len(rows)

        print(
            f"  [execute] 执行成功，返回 {row_count} 行，"
            f"limit={result_limit}，耗时 {elapsed:.3f}s"
        )

        return {
            "execution": {
                "success": True,
                "row_count": row_count,
                "limit": result_limit,
                "has_more": state.get("sql_limit_was_truncated", False),
                "elapsed": elapsed,
            },
            "result_columns": columns,
            "result_rows": result_rows,
            "result_row_count": row_count,
            "result_limit": result_limit,
            "sql_timeout_applied": False,
            "sql_timeout_code": "OK",
            "sql_timeout_reason": "",
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": elapsed,
            "current_step": "execute"
        }
    finally:
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass


def mask_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4.5: 结果集脱敏（执行后、分析前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    db_name = state.get("primary_database")
    columns = state.get("result_columns") or []
    rows = state.get("result_rows") or []

    print(f"  [mask_result] role={role_name} cols={len(columns)} rows={len(rows)}")

    if not sql or not columns or not rows:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_skipped",
        }

    if role_name == "admin":
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_admin",
        }

    try:
        from apps.auth.data_masker import mask_result_rows
        masked_rows, summary = mask_result_rows(
            role_name=role_name,
            sql=sql,
            db_name=db_name,
            columns=columns,
            rows=rows,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [mask_result] 脱敏异常，放行: {e}")
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_error_skip",
        }

    if not summary:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_none",
        }

    print(f"  [mask_result] 脱敏列: {[s['column'] for s in summary]}")
    return {
        "result_rows": masked_rows,
        "mask_applied": True,
        "mask_summary": summary,
        "current_step": "mask",
    }


def analyze_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 5: 分析查询结果，生成自然语言解释
    """
    analysis_enabled = state.get("analysis_enabled", True)

    if not analysis_enabled:
        print("  [analyze_result] 跳过分析 (analysis_enabled=False)")
        return {
            "analysis": None,
            "current_step": "analyze_skipped"
        }

    print("  [analyze_result] 分析查询结果...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    print(f"  [analyze_result] 数据行数: {result_row_count}, 列数: {len(result_columns)}")

    if not result_rows or result_row_count == 0:
        print("  [analyze_result] 没有数据需要分析")
        return {
            "analysis": {
                "summary": "查询执行成功，但未返回数据。可能原因：没有符合条件的数据，或查询条件需要调整。",
                "insights": ["查询返回 0 行数据"],
                "full_response": "查询成功，返回 0 行数据。"
            },
            "current_step": "analyze_empty"
        }

    try:
        analysis_agent = ResultAnalysisAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        analysis = analysis_agent.analyze(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count,
            limit=state.get("sql_limit_value") or state.get("result_limit", 100),
        )

        print(f"  [analyze_result] 分析完成")
        return {
            "analysis": analysis,
            "current_step": "analyze"
        }
    except Exception as e:
        print(f"  [analyze_result] 分析失败: {e}")
        try:
            analysis_agent = ResultAnalysisAgent()
            quick_analysis = analysis_agent.analyze_quick(
                question=state.get("question", ""),
                columns=result_columns,
                rows=result_rows,
                row_count=result_row_count,
                limit=state.get("sql_limit_value") or state.get("result_limit", 100),
            )
            return {
                "analysis": quick_analysis,
                "current_step": "analyze_quick"
            }
        except Exception as e2:
            print(f"  [analyze_result] 快速分析也失败: {e2}")
            return {
                "analysis": {
                    "summary": f"数据已返回（{result_row_count} 行），但分析生成失败。",
                    "insights": [],
                    "full_response": "分析失败。"
                },
                "current_step": "analyze_failed"
            }


def chart_recommendation_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 6: 图表推荐
    """
    chart_enabled = state.get("chart_enabled", True)

    if not chart_enabled:
        print("  [chart_recommendation] 跳过图表推荐 (chart_enabled=False)")
        return {
            "chart_recommendation": None,
            "current_step": "chart_skipped"
        }

    print("  [chart_recommendation] 推荐图表...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    if not result_rows or result_row_count == 0:
        print("  [chart_recommendation] 没有数据，跳过图表推荐")
        return {
            "chart_recommendation": {
                "chart": {
                    "chart_type": "none",
                    "title": "暂无数据",
                    "x": None,
                    "y": None
                }
            },
            "current_step": "chart_empty"
        }

    try:
        chart_agent = ChartRecommendationAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        chart_result = chart_agent.recommend(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )

        print(f"  [chart_recommendation] 推荐完成: {chart_result.get('chart', {}).get('chart_type', 'unknown')}")
        return {
            "chart_recommendation": chart_result,
            "current_step": "chart"
        }
    except Exception as e:
        print(f"  [chart_recommendation] 推荐失败: {e}")
        chart_agent = ChartRecommendationAgent()
        quick_result = chart_agent.recommend_quick(
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )
        return {
            "chart_recommendation": quick_result,
            "current_step": "chart_quick"
        }


def create_workflow() -> StateGraph:
    """
    创建 LangGraph 工作流

    流程:
    START -> generate_sql -> validate
          -> (通过) sql_security
                  -> (ok) permission_check
                          -> (ok) row_filter -> sql_limit -> execute
                                  -> mask_result -> analyze -> chart -> END
                          -> (deny) END
                  -> (deny) END
          -> (失败) repair -> validate
    """

    workflow = StateGraph(ChatBIState)

    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("sql_security", sql_security_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("permission_check", permission_check_node)
    workflow.add_node("row_filter", row_filter_node)
    workflow.add_node("sql_limit", sql_limit_node)
    workflow.add_node("execute", execute_sql_node)
    workflow.add_node("mask_result", mask_result_node)
    workflow.add_node("analyze", analyze_result_node)
    workflow.add_node("chart", chart_recommendation_node)

    workflow.set_entry_point("generate_sql")

    workflow.add_edge("generate_sql", "validate")

    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "sql_security": "sql_security",
            "repair": "repair",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "sql_security",
        route_after_sql_security,
        {
            "permission_check": "permission_check",
            END: END
        }
    )

    workflow.add_edge("repair", "validate")

    workflow.add_conditional_edges(
        "permission_check",
        route_after_permission_check,
        {
            "row_filter": "row_filter",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "row_filter",
        lambda s: "sql_limit",
        {
            "sql_limit": "sql_limit",
        }
    )

    workflow.add_conditional_edges(
        "sql_limit",
        route_after_sql_limit,
        {
            "execute": "execute",
            END: END
        }
    )

    workflow.add_edge("execute", "mask_result")
    workflow.add_edge("mask_result", "analyze")
    workflow.add_edge("analyze", "chart")
    workflow.add_edge("chart", END)

    return workflow
```



### 修改`apps/service/mysql_service.py`

| 位置                        | 修改内容                                                     |
| :-------------------------- | :----------------------------------------------------------- |
| 类常量                      | 新增 `DEFAULT_CONNECT_TIMEOUT=5`、`DEFAULT_READ_TIMEOUT=30`、`DEFAULT_WRITE_TIMEOUT=30` |
| `__init__`                  | 新增实例属性 `connect_timeout` / `read_timeout` / `write_timeout` |
| 新增 `_build_conn_config()` | 把超时参数合并到 `pymysql.connect` 的 kwargs，只在未显式设置时填默认 |
| `connect()`                 | 改用 `_build_conn_config()`                                  |
| `close()`                   | 关闭游标/连接时吞掉异常，避免超时后清理再次抛错              |
| 新增 `kill_current_query()` | 用独立连接执行 `KILL QUERY <thread_id>`，只杀 QUERY 不杀 CONNECTION |

```python
"""
MySQL 数据库服务
统一封装数据库连接和执行操作
"""

from typing import Optional, List, Dict, Any, Tuple
import pymysql
from pymysql import Error

from apps.service.db_config import DatabaseConfig


class MySQLService:
    """MySQL 数据库服务"""

    DEFAULT_CONNECT_TIMEOUT = 5
    DEFAULT_READ_TIMEOUT = 30
    DEFAULT_WRITE_TIMEOUT = 30

    def __init__(self, config: DatabaseConfig, database: Optional[str] = None):
        """
        初始化 MySQL 服务

        Args:
            config: 数据库配置
            database: 数据库名称（可选）
        """
        self.config = config
        self.database = database or config.default_database
        self.connection = None
        self.cursor = None

        # Phase 12.3：连接/读写超时，可由外部覆盖
        self.connect_timeout = self.DEFAULT_CONNECT_TIMEOUT
        self.read_timeout = self.DEFAULT_READ_TIMEOUT
        self.write_timeout = self.DEFAULT_WRITE_TIMEOUT

    # ---------------- 内部工具 ----------------

    def _build_conn_config(self) -> Dict[str, Any]:
        conn_config = self.config.to_dict()
        if self.database:
            conn_config["database"] = self.database
        # 只在调用方未显式设置时填默认，避免覆盖上层配置
        conn_config.setdefault("connect_timeout", self.connect_timeout)
        conn_config.setdefault("read_timeout", self.read_timeout)
        conn_config.setdefault("write_timeout", self.write_timeout)
        return conn_config

    # ---------------- 连接管理 ----------------

    def connect(self) -> None:
        """连接数据库"""
        if self.connection is not None:
            return

        conn_config = self._build_conn_config()

        try:
            self.connection = pymysql.connect(**conn_config)
            self.cursor = self.connection.cursor()
        except Error as e:
            raise RuntimeError(f"数据库连接失败: {e}")

    def close(self) -> None:
        """关闭连接"""
        if self.cursor:
            try:
                self.cursor.close()
            except Exception:  # noqa: BLE001
                pass
            self.cursor = None
        if self.connection:
            try:
                self.connection.close()
            except Exception:  # noqa: BLE001
                pass
            self.connection = None

    def ping(self, reconnect: bool = True) -> bool:
        """检查连接是否有效"""
        if self.connection is None:
            if reconnect:
                self.connect()
            return False
        try:
            self.connection.ping(reconnect)
            return True
        except Error:
            return False

    # ---------------- Phase 12.3：kill query ----------------

    def kill_current_query(self) -> bool:
        """
        向 MySQL 发送 KILL QUERY，终止当前连接上正在执行的查询。

        实现要点：
        - 用独立连接执行 KILL，避免污染当前连接的游标状态；
        - 只杀 QUERY，不杀 CONNECTION，保护长连接复用；
        - 任何异常都吞掉，只返回布尔值，避免超时回调再次抛错。
        """
        if self.connection is None:
            return False

        try:
            tid = self.connection.thread_id()
        except Exception:  # noqa: BLE001
            return False

        if not tid:
            return False

        kill_conn = None
        try:
            kill_config = self.config.to_dict()
            if self.database:
                kill_config["database"] = self.database
            kill_config.setdefault("connect_timeout", self.connect_timeout)
            kill_config.setdefault("read_timeout", self.connect_timeout)
            kill_config.setdefault("write_timeout", self.connect_timeout)

            kill_conn = pymysql.connect(**kill_config)
            with kill_conn.cursor() as cur:
                cur.execute(f"KILL QUERY {tid}")
            print(f"  [mysql_service] KILL QUERY {tid} 已发送")
            return True
        except Exception as e:  # noqa: BLE001
            print(f"  [mysql_service] KILL QUERY {tid} 失败: {e}")
            return False
        finally:
            if kill_conn is not None:
                try:
                    kill_conn.close()
                except Exception:  # noqa: BLE001
                    pass

    # ---------------- 执行 ----------------

    def execute(self, sql: str) -> int:
        """
        执行 SQL

        Returns:
            int: 影响的行数
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            self.connection.commit()
            return self.cursor.rowcount
        except Error as e:
            self.connection.rollback()
            raise RuntimeError(f"SQL 执行失败: {e}")

    def fetch_all(self, sql: str) -> List[Tuple]:
        """
        执行查询并返回所有结果
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            return self.cursor.fetchall()
        except Error as e:
            raise RuntimeError(f"查询失败: {e}")

    def fetch_one(self, sql: str) -> Optional[Tuple]:
        """
        执行查询并返回一条结果
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            return self.cursor.fetchone()
        except Error as e:
            raise RuntimeError(f"查询失败: {e}")

    def execute_explain(self, sql: str) -> List[Tuple]:
        """
        执行 EXPLAIN 验证 SQL
        """
        explain_sql = f"EXPLAIN {sql.rstrip(';')}"
        return self.fetch_all(explain_sql)

    def get_tables(self, db_name: Optional[str] = None) -> List[str]:
        """
        获取数据库中的表列表
        """
        target_db = db_name or self.database
        if not target_db:
            raise ValueError("未指定数据库名称")

        sql = """
            SELECT TABLE_NAME
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = %s
            ORDER BY TABLE_NAME
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql, (target_db,))
            return [row[0] for row in self.cursor.fetchall()]
        except Error as e:
            raise RuntimeError(f"获取表列表失败: {e}")

    def get_columns(self, table_name: str,
                    db_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取表的字段信息
        """
        target_db = db_name or self.database
        if not target_db:
            raise ValueError("未指定数据库名称")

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
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql, (target_db, table_name))
            columns = self.cursor.fetchall()
            return [
                {
                    "name": col[0],
                    "type": col[1],
                    "nullable": col[2],
                    "key": col[3],
                    "comment": col[4]
                }
                for col in columns
            ]
        except Error as e:
            raise RuntimeError(f"获取字段信息失败: {e}")

    def __enter__(self):
        """上下文管理器入口"""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """上下文管理器出口"""
        self.close()
```





## 六、验收标准

| #    | 验收项                | 通过标准                                                     |
| :--- | :-------------------- | :----------------------------------------------------------- |
| 1    | 文件就位              | `sql_timeout.py`、`test_sql_timeout.py`、`mysql_service.py` 修改到位 |
| 2    | 语法编译              | 6 个文件 `py_compile` 无输出                                 |
| 3    | MySQLService 超时配置 | `connect_timeout=5` / `read_timeout=30` / `write_timeout=30` |
| 4    | `_build_conn_config`  | 合并超时参数，未显式设置时填默认                             |
| 5    | `kill_current_query`  | 存在；未连接时返回 `False`，不抛异常                         |
| 6    | 12.3 单测             | `11 passed`                                                  |
| 7    | SQLTimeout 默认值     | `connect=5` / `query=30`                                     |
| 8    | 查询超时              | `sleep 1.0` + `timeout 0.1` → `QUERY_TIMEOUT`                |
| 9    | on_timeout 回调       | 超时时回调被调用                                             |
| 10   | 回调异常不传播        | 回调抛异常仍返回 `QUERY_TIMEOUT`                             |
| 11   | 执行异常              | `ValueError` → `EXECUTION_ERROR`                             |
| 12   | 非法超时参数          | `timeout<=0` → `INVALID_TIMEOUT`                             |
| 13   | graph 集成            | `_sql_timeout` 默认 5/30                                     |
| 14   | execute 连接超时      | Fake `connect` 超时 → `sql_timeout_applied=True`             |
| 15   | execute 查询超时      | Fake `fetch_all` 超时 → `QUERY_TIMEOUT`，`kill_current_query` 被调用 |
| 16   | 错误标准化            | 超时返回独立 `TimeoutCode`                                   |
| 17   | 12.1 回归             | `23 passed`                                                  |
| 18   | 12.2 回归             | `15 passed`                                                  |
| 19   | 组合回归              | `49 passed`                                                  |
| 20   | 5/30/30 边界说明      | 若线上出现 `EXECUTION_ERROR` 且来自 pymysql `ReadTimeoutError`，按“已被拦住”验收；如需强制 `QUERY_TIMEOUT` 优先，可后续把 `read_timeout` 调至 35 |

## 

## 七、测试步骤

### 步骤 1：文件就位

```bash
cd /data/chatbi

ls -l apps/service/mysql_service.py
ls -l apps/sql_guard/sql_timeout.py
ls -l tests/test_sql_timeout.py

grep -n "kill_current_query" apps/service/mysql_service.py
grep -n "DEFAULT_CONNECT_TIMEOUT\|DEFAULT_READ_TIMEOUT\|DEFAULT_WRITE_TIMEOUT" apps/service/mysql_service.py
grep -n "sql_timeout_applied" apps/workflow/state.py
grep -n "_sql_timeout" apps/workflow/graph.py
```

预期能看到：

```
kill_current_query
DEFAULT_CONNECT_TIMEOUT = 5
DEFAULT_READ_TIMEOUT = 30
DEFAULT_WRITE_TIMEOUT = 30
sql_timeout_applied
_sql_timeout
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m py_compile apps/service/mysql_service.py
venv/bin/python -m py_compile apps/sql_guard/sql_timeout.py
venv/bin/python -m py_compile apps/sql_guard/__init__.py
venv/bin/python -m py_compile tests/test_sql_timeout.py
venv/bin/python -m py_compile apps/workflow/state.py
venv/bin/python -m py_compile apps/workflow/graph.py
```

无输出即通过。

### 步骤 3：MySQLService 超时配置冒烟

不连真实库，只验证 `_build_conn_config` 与 `kill_current_query` 接口。

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.service.mysql_service import MySQLService

class FakeConfig:
    default_database = "testdb"
    def to_dict(self):
        return {"host": "127.0.0.1", "port": 3306, "user": "x", "password": "y"}

svc = MySQLService(FakeConfig(), "testdb")
print("connect_timeout:", svc.connect_timeout)
print("read_timeout:", svc.read_timeout)
print("write_timeout:", svc.write_timeout)
assert svc.connect_timeout == 5
assert svc.read_timeout == 30
assert svc.write_timeout == 30

cfg = svc._build_conn_config()
print("conn_config:", {k: cfg[k] for k in ("connect_timeout", "read_timeout", "write_timeout")})
assert cfg["connect_timeout"] == 5
assert cfg["read_timeout"] == 30
assert cfg["write_timeout"] == 30

assert hasattr(svc, "kill_current_query"), "kill_current_query missing"
# 未连接时 kill 应返回 False，不抛异常
print("kill before connect:", svc.kill_current_query())
assert svc.kill_current_query() is False

print("mysql_service timeout config OK")
PY
```

预期：

```
connect_timeout: 5
read_timeout: 30
write_timeout: 30
conn_config: {'connect_timeout': 5, 'read_timeout': 30, 'write_timeout': 30}
kill before connect: False
mysql_service timeout config OK
```

### 步骤 4：12.3 单元测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_timeout.py -v
```

预期：`11 passed`。

### 步骤 5：SQLTimeout 手工冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
import time
from apps.sql_guard.sql_timeout import SQLTimeout, TimeoutCode

mgr = SQLTimeout(connect_timeout=5, query_timeout=30)
assert mgr.connect_timeout == 5
assert mgr.query_timeout == 30

r = mgr.run(lambda a, b: a + b, 1, 2, timeout=1)
assert r.success is True and r.value == 3
print("ok:", r.code.value)

def slow():
    time.sleep(1.0)

called = {"flag": False}
def cb():
    called["flag"] = True

r = mgr.run(slow, timeout=0.1, on_timeout=cb)
print("timeout:", r.code.value, "cb:", called["flag"])
assert r.code == TimeoutCode.QUERY_TIMEOUT
assert called["flag"] is True

def boom():
    raise ValueError("bad sql")
r = mgr.run(boom, timeout=1)
print("error:", r.code.value)
assert r.code == TimeoutCode.EXECUTION_ERROR

r = mgr.run(lambda: 1, timeout=0)
print("invalid:", r.code.value)
assert r.code == TimeoutCode.INVALID_TIMEOUT

print("sql_timeout smoke OK")
PY
```

预期最后一行：

```
sql_timeout smoke OK
```

### 步骤 6：工作流节点冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import create_workflow, _sql_timeout

wf = create_workflow()
for n in ["sql_security", "sql_limit", "row_filter", "execute"]:
    assert n in wf.nodes, f"missing node: {n}"

print("connect_timeout:", _sql_timeout.connect_timeout)
print("query_timeout:", _sql_timeout.query_timeout)
assert _sql_timeout.connect_timeout == 5
assert _sql_timeout.query_timeout == 30
print("sql_timeout node OK")
PY
```

预期：

```
sql_timeout node OK
```

### 步骤 7：execute 连接超时冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
import time
import apps.workflow.graph as g

class FakeMySQLService:
    def __init__(self, config, db_name=None):
        self.cursor = None
    def connect(self):
        time.sleep(2.0)
    def fetch_all(self, sql):
        return []
    def kill_current_query(self):
        return True
    def close(self):
        pass

g.MySQLService = FakeMySQLService
g._sql_timeout.connect_timeout = 1
g._sql_timeout.query_timeout = 30

class FakeDBManager:
    def get_config(self, name):
        return {"host": "fake"}

class FakePipeline:
    db_manager = FakeDBManager()

state = {
    "pipeline": FakePipeline(),
    "execute": True,
    "sql_limited": "SELECT id FROM users LIMIT 10",
    "sql_limit_value": 10,
    "sql_limit_was_truncated": False,
    "primary_database": "testdb",
}

out = g.execute_sql_node(state)
print("success:", out["execution"]["success"])
print("code:", out.get("sql_timeout_code"))
print("step:", out["current_step"])
assert out["execution"]["success"] is False
assert out.get("sql_timeout_applied") is True
assert out["sql_timeout_code"] in ("CONNECT_TIMEOUT", "QUERY_TIMEOUT")
print("execute connect timeout OK")
PY
```

预期最后一行：

```
execute connect timeout OK
```

### 步骤 8：execute 查询超时冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
import time
import apps.workflow.graph as g

class FakeMySQLService:
    def __init__(self, config, db_name=None):
        self.cursor = None
    def connect(self):
        return None
    def fetch_all(self, sql):
        time.sleep(2.0)
        return []
    def kill_current_query(self):
        print("  [fake] kill_current_query called")
        return True
    def close(self):
        pass

g.MySQLService = FakeMySQLService
g._sql_timeout.connect_timeout = 5
g._sql_timeout.query_timeout = 1

class FakeDBManager:
    def get_config(self, name):
        return {"host": "fake"}

class FakePipeline:
    db_manager = FakeDBManager()

state = {
    "pipeline": FakePipeline(),
    "execute": True,
    "sql_limited": "SELECT id FROM users LIMIT 10",
    "sql_limit_value": 10,
    "sql_limit_was_truncated": False,
    "primary_database": "testdb",
}

out = g.execute_sql_node(state)
print("success:", out["execution"]["success"])
print("code:", out.get("sql_timeout_code"))
print("step:", out["current_step"])
assert out["execution"]["success"] is False
assert out.get("sql_timeout_code") == "QUERY_TIMEOUT"
assert out["current_step"] == "execute_query_failed"
print("execute query timeout OK")
PY
```

预期：

```
  [execute] 执行 SQL...
  [fake] kill_current_query called
  [sql_timeout] kill query via kill_current_query
  [execute] 查询失败: 查询执行超过 1 秒，已中止
success: False
code: QUERY_TIMEOUT
step: execute_query_failed
execute query timeout OK
```

看到 `kill_current_query called` 是关键，说明 `_build_kill_callback` 已正确命中 `MySQLService.kill_current_query`。

### 步骤 9：回归 12.1 + 12.2 + 12.3

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_security.py tests/test_sql_limit.py tests/test_sql_timeout.py -v
```

预期：

```
23 + 15 + 11 = 49 passed
```

### 步骤 10：服务启动冒烟

```bash
cd /data/chatbi
bash scripts/start_server.sh
```

另开终端：

```
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```

预期非 500，日志不出现 `ImportError` / `ModuleNotFoundError` / `RuntimeError: 数据库连接失败`（若配置正常）。确认后 `Ctrl+C` 停止。

------

## 六、请执行并贴回输出

bash



复制



下载

```
cd /data/chatbi
export PYTHONPATH=/data/chatbi

echo "== mysql_service config =="
venv/bin/python - <<'PY'
from apps.service.mysql_service import MySQLService
class C:
    default_database = "testdb"
    def to_dict(self):
        return {"host": "127.0.0.1", "port": 3306, "user": "x", "password": "y"}
s = MySQLService(C())
assert (s.connect_timeout, s.read_timeout, s.write_timeout) == (5, 30, 30)
assert hasattr(s, "kill_current_query")
print("mysql_service config OK")
PY

echo "== pytest 12.3 =="
venv/bin/python -m pytest tests/test_sql_timeout.py -v

echo "== pytest 12.1+12.2+12.3 =="
venv/bin/python -m pytest tests/test_sql_security.py tests/test_sql_limit.py tests/test_sql_timeout.py -v

echo "== execute query timeout =="
venv/bin/python - <<'PY'
import time
import apps.workflow.graph as g
class FakeMySQLService:
    def __init__(self, config, db_name=None):
        self.cursor = None
    def connect(self):
        return None
    def fetch_all(self, sql):
        time.sleep(2.0)
        return []
    def kill_current_query(self):
        print("  [fake] kill_current_query called")
        return True
    def close(self):
        pass
g.MySQLService = FakeMySQLService
g._sql_timeout.connect_timeout = 5
g._sql_timeout.query_timeout = 1
class DBM:
    def get_config(self, name):
        return {"host": "fake"}
class P:
    db_manager = DBM()
out = g.execute_sql_node({
    "pipeline": P(),
    "execute": True,
    "sql_limited": "SELECT id FROM users LIMIT 10",
    "sql_limit_value": 10,
    "sql_limit_was_truncated": False,
    "primary_database": "testdb",
})
assert out["execution"]["success"] is False
assert out["sql_timeout_code"] == "QUERY_TIMEOUT"
print("execute query timeout OK")
PY
```



看到 `49 passed` 与 `execute query timeout OK` 后，阶段 12.3 正式验收通过，我直接出 **12.4 分页** 完整实施文档。

本回答由 AI 生成，内容仅供参考，请仔细甄别









# 阶段 12.4 完整实施文档：分页

## 一、目标

1. 分页参数标准化：`page` 默认 1，`page_size` 默认 20，最大 100。
2. 分页场景与自动 LIMIT 分离：分页参数存在时，以分页语义改写 SQL。
3. `has_more` 通过 `page_size + 1` 探测获得，不改动 12.2 的 `SQLLimit`。
4. `total` 作为可选能力提供，默认不计算；启用时必须基于权限过滤后的 SQL。
5. 分页元信息回传：`page`、`page_size`、`page_offset`、`has_more`、可选 `total`。
6. `total` 使用独立数据库连接执行 `COUNT(*)`，不污染主查询游标。
7. `total` 的 SQL 必须去掉原 SQL 的顶层 `LIMIT / OFFSET`，避免被分页裁掉。
8. 不改变 12.2 的 `SQLLimit` 行为，也不改变 12.1、12.3 的链路顺序。

------

## 二、前置条件

- 阶段 12.1、12.2、12.3 已验收通过。
- `venv/bin/python` Python 3.10.13。
- `apps/workflow/graph.py` 已含 `sql_security`、`sql_limit` 节点，`execute_sql_node` 已用 `_sql_timeout` 包裹。
- `apps/workflow/state.py` 已含 `sql_security_*`、`sql_limit_*`、`sql_timeout_*` 字段。
- 当前链路：`validate → sql_security → permission_check → row_filter → sql_limit → execute`。
- `apps/sql_guard/sql_limit.py` 中 `SQLLimit.enforce` 已支持 `page` / `page_size`。

------

## 三、关键任务

1. 新增 `apps/sql_guard/sql_pagination.py`：分页参数标准化、`build_count_sql`、探测 LIMIT 计算。
2. 新增 `tests/test_sql_pagination.py`：分页单元测试。
3. 修改 `apps/sql_guard/__init__.py`：导出 `SQLPagination`、`PaginationResult`、`PaginationCode`。
4. 修改 `apps/workflow/state.py`：新增分页字段 `page_active`、`page_number`、`page_offset`、`page_has_more`、`page_total`、`compute_total`。
5. 修改 `apps/workflow/graph.py`：
   - 新增 `_sql_pagination`；
   - `sql_limit_node` 分页分支用 `page_size + 1` 探测 LIMIT，并写回分页字段；
   - `execute_sql_node` 分页场景截断为 `page_size` 行并计算 `has_more`，可选计算 `total`。

------

## 四、交付物列表

### 新增文件

| 编号 | 文件                               | 功能点                                          |
| :--- | :--------------------------------- | :---------------------------------------------- |
| 01   | `apps/sql_guard/sql_pagination.py` | 分页参数标准化、探测 LIMIT、`COUNT(*)` 包装 SQL |
| 02   | `tests/test_sql_pagination.py`     | 分页治理单元测试                                |

### 修改文件

| 编号 | 文件                         | 修改点                                                       |
| :--- | :--------------------------- | :----------------------------------------------------------- |
| 03   | `apps/sql_guard/__init__.py` | 新增导出 `SQLPagination`、`PaginationResult`、`PaginationCode` |
| 04   | `apps/workflow/state.py`     | 新增分页字段                                                 |
| 05   | `apps/workflow/graph.py`     | 新增 `_sql_pagination`；改造 `sql_limit_node` 分页分支；改造 `execute_sql_node` 分页截断与 `total` 计算 |

------

## 五、新增文件全部内容

### 新增`apps/sql_guard/sql_pagination.py`

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class PaginationCode(str, Enum):
    OK = "OK"
    DISABLED = "DISABLED"
    INVALID_PAGE = "INVALID_PAGE"
    INVALID_PAGE_SIZE = "INVALID_PAGE_SIZE"
    PAGE_SIZE_EXCEEDED = "PAGE_SIZE_EXCEEDED"
    NOT_SELECT = "NOT_SELECT"


@dataclass(frozen=True)
class PaginationResult:
    code: PaginationCode
    reason: str
    valid: bool
    page: Optional[int] = None
    page_size: Optional[int] = None
    offset: Optional[int] = None
    probe_limit: Optional[int] = None


class SQLPagination:
    """
    分页语义处理：

    - 标准化 page / page_size
    - 计算探测 LIMIT（page_size + 1），用于 has_more 判定
    - 构造 COUNT(*) 包装 SQL，用于可选 total
    """

    DEFAULT_PAGE = 1
    DEFAULT_PAGE_SIZE = 20
    MAX_PAGE_SIZE = 100

    _STRIP_LIMIT_PATTERNS = [
        re.compile(r"\s+LIMIT\s+\d+\s*$", re.IGNORECASE),
        re.compile(r"\s+LIMIT\s+\d+\s*,\s*\d+\s*$", re.IGNORECASE),
        re.compile(r"\s+LIMIT\s+\d+\s+OFFSET\s+\d+\s*$", re.IGNORECASE),
    ]

    def __init__(
        self,
        default_page_size: Optional[int] = None,
        max_page_size: Optional[int] = None,
    ) -> None:
        self.default_page_size = default_page_size or self.DEFAULT_PAGE_SIZE
        self.max_page_size = max_page_size or self.MAX_PAGE_SIZE

    # ---------------- 参数标准化 ----------------

    def normalize(
        self,
        page: Optional[int],
        page_size: Optional[int],
    ) -> PaginationResult:
        if page is None and page_size is None:
            return PaginationResult(
                code=PaginationCode.DISABLED,
                reason="未启用分页",
                valid=False,
            )

        p = page if page is not None else self.DEFAULT_PAGE
        ps = page_size if page_size is not None else self.default_page_size

        if not isinstance(p, int) or isinstance(p, bool) or p < 1:
            return PaginationResult(
                code=PaginationCode.INVALID_PAGE,
                reason=f"page 必须为 >=1 的整数，当前: {page!r}",
                valid=False,
            )

        if not isinstance(ps, int) or isinstance(ps, bool) or ps < 1:
            return PaginationResult(
                code=PaginationCode.INVALID_PAGE_SIZE,
                reason=f"page_size 必须为 >=1 的整数，当前: {page_size!r}",
                valid=False,
            )

        if ps > self.max_page_size:
            return PaginationResult(
                code=PaginationCode.PAGE_SIZE_EXCEEDED,
                reason=f"page_size {ps} 超过最大值 {self.max_page_size}",
                valid=False,
            )

        offset = (p - 1) * ps
        probe_limit = ps + 1

        return PaginationResult(
            code=PaginationCode.OK,
            reason=f"分页标准化：page={p}, page_size={ps}, offset={offset}",
            valid=True,
            page=p,
            page_size=ps,
            offset=offset,
            probe_limit=probe_limit,
        )

    # ---------------- COUNT(*) 包装 ----------------

    def build_count_sql(self, sql: str) -> str:
        """
        把任意 SELECT SQL 包装成 SELECT COUNT(*) FROM (...) AS _p。

        处理要点：
        - 去掉末尾分号；
        - 去掉顶层 LIMIT / OFFSET（避免被分页裁掉）；
        - 保留完整子查询 / CTE / UNION。
        """
        if not sql or not sql.strip():
            return ""

        head = self._first_word(sql)
        if head not in {"SELECT", "WITH"}:
            return ""

        stripped = self._strip_top_level_limit(sql)
        return f"SELECT COUNT(*) FROM ({stripped}) AS _p"

    # ---------------- 内部工具 ----------------

    def _first_word(self, sql: str) -> str:
        m = re.match(r"\s*([A-Za-z_]+)", sql)
        if not m:
            return ""
        return m.group(1).upper()

    def _strip_top_level_limit(self, sql: str) -> str:
        s = sql.rstrip().rstrip(";").rstrip()
        for pattern in self._STRIP_LIMIT_PATTERNS:
            new_s = pattern.sub("", s)
            if new_s != s:
                return new_s.strip()
        return s.strip()
```

### 新增`tests/test_sql_pagination.py`

```python
import pytest

from apps.sql_guard.sql_pagination import (
    SQLPagination,
    PaginationCode,
)


@pytest.fixture
def pg():
    return SQLPagination(default_page_size=20, max_page_size=100)


# ---------------- 参数标准化 ----------------

def test_disabled_when_no_params(pg):
    r = pg.normalize(page=None, page_size=None)
    assert r.valid is False
    assert r.code == PaginationCode.DISABLED


def test_default_page_size(pg):
    r = pg.normalize(page=1, page_size=None)
    assert r.valid is True
    assert r.page == 1
    assert r.page_size == 20
    assert r.offset == 0
    assert r.probe_limit == 21


def test_default_page(pg):
    r = pg.normalize(page=None, page_size=10)
    assert r.valid is True
    assert r.page == 1
    assert r.page_size == 10
    assert r.offset == 0
    assert r.probe_limit == 11


def test_normalize_basic(pg):
    r = pg.normalize(page=3, page_size=25)
    assert r.valid is True
    assert r.page == 3
    assert r.page_size == 25
    assert r.offset == 50
    assert r.probe_limit == 26


def test_invalid_page(pg):
    r = pg.normalize(page=0, page_size=20)
    assert r.valid is False
    assert r.code == PaginationCode.INVALID_PAGE

    r2 = pg.normalize(page=-1, page_size=20)
    assert r2.valid is False
    assert r2.code == PaginationCode.INVALID_PAGE


def test_invalid_page_type(pg):
    r = pg.normalize(page="1", page_size=20)  # type: ignore[arg-type]
    assert r.valid is False
    assert r.code == PaginationCode.INVALID_PAGE


def test_invalid_page_size(pg):
    r = pg.normalize(page=1, page_size=0)
    assert r.valid is False
    assert r.code == PaginationCode.INVALID_PAGE_SIZE

    r2 = pg.normalize(page=1, page_size=-5)
    assert r2.valid is False
    assert r2.code == PaginationCode.INVALID_PAGE_SIZE


def test_page_size_exceeded(pg):
    r = pg.normalize(page=1, page_size=101)
    assert r.valid is False
    assert r.code == PaginationCode.PAGE_SIZE_EXCEEDED


def test_page_size_at_limit(pg):
    r = pg.normalize(page=1, page_size=100)
    assert r.valid is True
    assert r.probe_limit == 101


# ---------------- COUNT(*) 包装 ----------------

def test_build_count_sql_basic(pg):
    sql = "SELECT id FROM users LIMIT 20 OFFSET 40"
    count_sql = pg.build_count_sql(sql)
    assert count_sql == "SELECT COUNT(*) FROM (SELECT id FROM users) AS _p"


def test_build_count_sql_without_limit(pg):
    sql = "SELECT id FROM users WHERE dept_id = 1"
    count_sql = pg.build_count_sql(sql)
    assert count_sql == "SELECT COUNT(*) FROM (SELECT id FROM users WHERE dept_id = 1) AS _p"


def test_build_count_sql_strips_comma_limit(pg):
    sql = "SELECT id FROM users LIMIT 10, 50"
    count_sql = pg.build_count_sql(sql)
    assert "LIMIT" not in count_sql.upper()
    assert count_sql.endswith("AS _p")


def test_build_count_sql_trailing_semicolon(pg):
    sql = "SELECT id FROM users LIMIT 20;"
    count_sql = pg.build_count_sql(sql)
    assert ";" not in count_sql
    assert "LIMIT" not in count_sql.upper()


def test_build_count_sql_cte(pg):
    sql = "WITH cte AS (SELECT id FROM users) SELECT id FROM cte LIMIT 20"
    count_sql = pg.build_count_sql(sql)
    assert count_sql.startswith("SELECT COUNT(*) FROM (WITH cte")
    assert "LIMIT" not in count_sql.upper()


def test_build_count_sql_union(pg):
    sql = "SELECT id FROM a UNION SELECT id FROM b LIMIT 20"
    count_sql = pg.build_count_sql(sql)
    assert count_sql.startswith("SELECT COUNT(*) FROM (SELECT id FROM a UNION")
    assert "LIMIT" not in count_sql.upper()


def test_build_count_sql_empty(pg):
    assert pg.build_count_sql("") == ""


def test_build_count_sql_non_select(pg):
    assert pg.build_count_sql("UPDATE users SET x=1") == ""
```

### 修改`apps/sql_guard/__init__.py`

```python
from .sql_security import SQLSecurity, SecurityResult, SecurityCode
from .sql_limit import SQLLimit, LimitResult, LimitCode
from .sql_timeout import SQLTimeout, TimeoutResult, TimeoutCode
from .sql_pagination import SQLPagination, PaginationResult, PaginationCode

__all__ = [
    "SQLSecurity",
    "SecurityResult",
    "SecurityCode",
    "SQLLimit",
    "LimitResult",
    "LimitCode",
    "SQLTimeout",
    "TimeoutResult",
    "TimeoutCode",
    "SQLPagination",
    "PaginationResult",
    "PaginationCode",
]
```

### 修改`apps/workflow/state.py`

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
    is_valid: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== 查询结果 ==========
    result_columns: List[str]
    result_rows: List[List[Any]]
    result_row_count: int
    result_limit: int

    # ========== 结果分析 ==========
    analysis_enabled: bool
    analysis: Optional[Dict[str, Any]]

    # ========== 图表推荐 ==========
    chart_enabled: bool
    chart_recommendation: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]
    pipeline: Any  # Text2SQLPipeline 实例

    # ========== 多轮对话 ==========
    session_id: Optional[str]
    turn_id: Optional[int]
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    rewritten_question: Optional[str]
    previous_question: Optional[str]
    previous_sql: Optional[str]
    previous_result: Optional[Dict[str, Any]]
    previous_chart: Optional[Dict[str, Any]]

    # ========== 权限校验（Phase 6） ==========
    role_name: Optional[str]
    permission_ok: bool
    permission_error: Optional[str]
    permission_details: Optional[List[Dict[str, Any]]]

    # ========== 数据脱敏（Phase 7） ==========
    mask_applied: bool
    mask_summary: Optional[List[Dict[str, Any]]]

    # ========== 行级过滤 + 用户上下文（Phase 9） ==========
    sql_filtered: Optional[str]
    row_filter_applied: bool
    user_id: Optional[int]
    dept_id: Optional[int]
    username: Optional[str]

    # ========== SQL 安全基线（Phase 12.1） ==========
    sql_security_allowed: bool
    sql_security_code: Optional[str]
    sql_security_reason: Optional[str]
    sql_security_normalized_sql: Optional[str]

    # ========== 查询数据量治理（Phase 12.2） ==========
    sql_limited: Optional[str]
    sql_limit_applied: bool
    sql_limit_value: Optional[int]
    sql_limit_offset: Optional[int]
    sql_limit_code: Optional[str]
    sql_limit_reason: Optional[str]
    sql_limit_was_truncated: bool
    sql_limit_has_existing: bool
    page: Optional[int]
    page_size: Optional[int]

    # ========== 查询超时（Phase 12.3） ==========
    sql_timeout_applied: bool
    sql_timeout_code: Optional[str]
    sql_timeout_reason: Optional[str]
    sql_timeout_connect: Optional[int]
    sql_timeout_query: Optional[int]
    sql_timeout_elapsed: Optional[float]

    # ========== 分页（Phase 12.4） ==========
    page_active: bool
    page_number: Optional[int]
    page_offset: Optional[int]
    page_has_more: bool
    page_total: Optional[int]
    compute_total: bool
    page_code: Optional[str]
    page_reason: Optional[str]
```

### 修改`apps/workflow/graph.py`

| 位置                  | 修改内容                                                     |
| :-------------------- | :----------------------------------------------------------- |
| 顶部                  | 新增 `from apps.sql_guard.sql_pagination import SQLPagination`；新增 `_sql_pagination` |
| `sql_limit_node`      | 分页分支：调用 `_sql_pagination.normalize`，用 `probe_limit = page_size + 1` 调 `_sql_limit.enforce`；写回分页字段 |
| `execute_sql_node`    | 分页场景截断为 `page_size` 行，计算 `page_has_more`；可选调用 `_try_compute_total` 计算 `page_total` |
| 新增函数              | `_try_compute_total(config, primary_database, count_sql)`    |
| `analyze_result_node` | `limit` 参数优先取 `page_size`                               |

```python
# -*- coding: utf-8 -*-
"""
LangGraph Workflow 定义
START -> generate_sql -> validate
      -> (通过) sql_security -> permission_check -> (ok) row_filter -> sql_limit
              -> execute -> mask_result -> analyze -> chart -> END
      -> (失败) repair -> validate

Phase 6：permission_check
Phase 7：mask_result
Phase 9：row_filter
Phase 12.1：sql_security
Phase 12.2：sql_limit（自动 LIMIT / 分页改写）
Phase 12.3：execute（连接 5s 超时、查询 30s 超时、超时 kill query）
Phase 12.4：分页（page / page_size 标准化、has_more 探测、可选 total）
"""

import sys
import time
from typing import Dict, Any, Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState

# 统一路径配置
from config.paths import APPS_DIR
sys.path.insert(0, str(APPS_DIR))

from apps.service.mysql_service import MySQLService
from apps.agent.result_analysis_agent import ResultAnalysisAgent
from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.sql_guard.sql_security import SQLSecurity
from apps.sql_guard.sql_limit import SQLLimit
from apps.sql_guard.sql_timeout import SQLTimeout
from apps.sql_guard.sql_pagination import SQLPagination


_sql_security = SQLSecurity(
    enable_select_star_check=True,
    allow_comments=False,
)

_sql_limit = SQLLimit(default_limit=100, max_limit=1000)

_sql_timeout = SQLTimeout(
    connect_timeout=5,
    query_timeout=30,
)

_sql_pagination = SQLPagination(
    default_page_size=20,
    max_page_size=100,
)


def _build_kill_callback(mysql_service):
    """
    返回一个 kill query 回调。
    """
    def _kill():
        try:
            if hasattr(mysql_service, "kill_current_query"):
                mysql_service.kill_current_query()
                print("  [sql_timeout] kill query via kill_current_query")
                return
            conn = getattr(mysql_service, "connection", None)
            if conn is not None and hasattr(conn, "thread_id"):
                tid = conn.thread_id()
                print(f"  [sql_timeout] kill query requested for thread_id={tid} (no executor)")
        except Exception as exc:  # noqa: BLE001
            print(f"  [sql_timeout] kill query 失败: {exc}")

    return _kill


def generate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 1: 生成 SQL
    """
    print("  [generate_sql] 生成 SQL...")

    pipeline = state["pipeline"]
    role_name = state.get("role_name") or "guest"

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        previous_sql=state.get("previous_sql"),
        intent=state.get("current_intent"),
        role_name=role_name,
    )

    print(f"  [generate_sql] 生成的 SQL: {result.get('sql', '')[:100]}...")
    print(f"  [generate_sql] 涉及数据库: {result.get('databases', [])}")
    print(f"  [generate_sql] 检索到的表数: {len(result.get('tables', []))}")

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": result.get("databases", []),
        "primary_database": (
            result.get("databases", [None])[0]
            if result.get("databases")
            else None
        ),
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql"
    }


def validate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2: 验证 SQL
    """
    print("  [validate] 验证 SQL...")

    pipeline = state["pipeline"]

    sql = state.get("sql", "")
    if not sql:
        print("  [validate] SQL 为空")
        return {
            "validation": {"valid": False, "errors": ["SQL 为空"]},
            "is_valid": False,
            "current_step": "validate_failed"
        }

    db_name = state.get("primary_database")
    print(f"  [validate] db_name: {db_name}")

    validation = pipeline.agent.validator.validate(
        sql,
        execute=state.get("execute", False),
        db_config_name=state.get("db_config_name"),
        db_name=db_name
    )

    is_valid = validation.get("valid", False)
    print(f"  [validate] 验证结果: {is_valid}")
    if not is_valid:
        errors = validation.get("errors", [])
        print(f"  [validate] 错误: {errors}")

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate"
    }


def sql_security_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2.5: SQL 安全基线校验（验证后、权限校验前）。
    """
    print("  [sql_security] SQL 安全校验...")

    sql = state.get("sql") or ""
    result = _sql_security.check(sql)

    if not result.allowed:
        print(f"  [sql_security] 拒绝: {result.reason}")
        return {
            "sql_security_allowed": False,
            "sql_security_code": result.code.value,
            "sql_security_reason": result.reason,
            "sql_security_normalized_sql": None,
            "error": f"SQL安全校验未通过: {result.reason}",
            "current_step": "sql_security_denied",
        }

    print("  [sql_security] 通过")
    return {
        "sql_security_allowed": True,
        "sql_security_code": result.code.value,
        "sql_security_reason": "",
        "sql_security_normalized_sql": result.normalized_sql or sql,
        "sql": result.normalized_sql or sql,
        "current_step": "sql_security",
    }


def route_after_validation(state: ChatBIState) -> Literal["sql_security", "repair", "__end__"]:
    """Router: 根据验证结果决定下一步。"""
    is_valid = state.get("is_valid", False)
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)
    repair_enabled = state.get("repair_enabled", True)

    print(f"  [route] is_valid={is_valid}, repair_attempts={repair_attempts}/{max_repair_attempts}")

    if is_valid:
        print("  [route] -> sql_security")
        return "sql_security"

    if repair_enabled and repair_attempts < max_repair_attempts:
        print(f"  [route] -> repair (attempt {repair_attempts + 1})")
        return "repair"

    print("  [route] -> END (修复失败或禁用)")
    return END


def route_after_sql_security(state: ChatBIState) -> Literal["permission_check", "__end__"]:
    """Router: sql_security_allowed → permission_check；否则 → END"""
    allowed = state.get("sql_security_allowed", False)
    if allowed:
        print("  [route] sql_security ok -> permission_check")
        return "permission_check"
    print("  [route] sql_security denied -> END")
    return END


def repair_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3: 修复 SQL
    """
    print(f"  [repair] 修复 SQL (尝试 {state.get('repair_attempts', 0) + 1})...")

    pipeline = state["pipeline"]

    validation = state.get("validation") or {}
    errors = validation.get("errors", [])
    error = errors[0] if errors else "SQL 验证失败"
    print(f"  [repair] 错误信息: {error}")

    schema_context = state.get("schema_context")
    if schema_context:
        print(f"  [repair] 使用表结构信息辅助修复 (长度: {len(schema_context)} 字符)")
    else:
        print("  [repair] 警告: 没有表结构信息，修复可能不准确")

    repair_result = pipeline.repair_agent.repair_sql(
        sql=state.get("sql", ""),
        error=error,
        db_name=state.get("primary_database"),
        db_config_name=state.get("db_config_name"),
        schema_context=schema_context
    )

    fixed_sql = repair_result.get("fixed_sql")
    print(f"  [repair] 修复后的 SQL: {fixed_sql[:100] if fixed_sql else 'None'}...")

    return {
        "sql": fixed_sql,
        "validation": repair_result.get("validation"),
        "is_valid": repair_result.get("is_valid", False),
        "repair_attempts": state.get("repair_attempts", 0) + 1,
        "repair_history": (
            state.get("repair_history", []) + [repair_result]
        ),
        "current_step": "repair"
    }


def permission_check_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.5: SQL 权限校验（生成后、执行前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    primary_db = state.get("primary_database")

    print(f"  [permission_check] role={role_name} db={primary_db}")

    if not sql:
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_skipped",
        }

    if role_name == "admin":
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_admin",
        }

    try:
        from apps.auth.sql_checker import check as check_sql
        result = check_sql(role_name=role_name, sql=sql, default_db=primary_db)
    except Exception as e:  # noqa: BLE001
        print(f"  [permission_check] 校验异常，放行: {e}")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_error_skip",
        }

    if result.allowed:
        print("  [permission_check] 通过")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_check",
        }

    message = result.first_message() or "您没有权限访问该 SQL 涉及的数据"
    print(f"  [permission_check] 拒绝: {message}")
    return {
        "permission_ok": False,
        "permission_error": message,
        "permission_details": [
            {"code": e.code, "message": e.message} for e in result.errors
        ],
        "current_step": "permission_denied",
    }


def row_filter_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.7: 行级过滤注入（权限校验通过后、执行前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    tables = state.get("tables") or []
    primary_db = state.get("primary_database")
    user_id = state.get("user_id")
    dept_id = state.get("dept_id")
    username = state.get("username")

    print(f"  [row_filter] role={role_name} db={primary_db}")

    if not sql:
        return {
            "sql_filtered": None,
            "row_filter_applied": False,
            "current_step": "row_filter_skipped",
        }

    if role_name == "admin":
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_admin",
        }

    user_ctx = {
        "user_id": user_id,
        "dept_id": dept_id,
        "username": username,
    }

    pairs = []
    for t in tables:
        if isinstance(t, dict):
            db = t.get("database") or primary_db
            tbl = t.get("table")
            if tbl:
                pairs.append((db, tbl))

    if not pairs and sql:
        try:
            from apps.auth.sql_parser import parse as parse_sql
            parsed = parse_sql(sql, default_db=primary_db)
            for t in parsed.tables:
                pairs.append((t.db, t.name))
        except Exception:  # noqa: BLE001
            pass

    try:
        from apps.auth.permission_manager import apply_row_filter
        filtered_sql = apply_row_filter(
            role_name=role_name,
            user_ctx=user_ctx,
            sql=sql,
            tables=pairs,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [row_filter] 注入异常，放行: {e}")
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_error_skip",
        }

    if filtered_sql == sql:
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_none",
        }

    print(f"  [row_filter] 已注入: {filtered_sql[:120]}...")
    return {
        "sql_filtered": filtered_sql,
        "row_filter_applied": True,
        "current_step": "row_filter",
    }


def route_after_permission_check(state: ChatBIState) -> Literal["row_filter", "__end__"]:
    """Router: permission_ok → row_filter；否则 → END"""
    ok = state.get("permission_ok", True)
    if ok:
        print("  [route] permission ok -> row_filter")
        return "row_filter"
    print("  [route] permission denied -> END")
    return END


def sql_limit_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.9: 数据量治理（行级过滤后、执行前）。

    Phase 12.2：
    - 无 LIMIT → 自动加默认 LIMIT（100）
    - 有 LIMIT 且 > max_limit（1000） → 拒绝
    - 有分页参数 → 优先按分页改写

    Phase 12.4：
    - 分页场景：用 SQLPagination 标准化，用 page_size + 1 探测 LIMIT
    - offset 由 SQLPagination 精确计算（(page-1)*page_size），不交给 SQLLimit 反算
    - 写回 page_active / page_number / page_offset 等字段
    """
    print("  [sql_limit] 数据量治理...")

    sql = state.get("sql_filtered") or state.get("sql") or ""
    page = state.get("page")
    page_size = state.get("page_size")

    # ---------------- 分页场景 ----------------
    if page is not None or page_size is not None:
        norm = _sql_pagination.normalize(page, page_size)
        if not norm.valid:
            print(f"  [sql_limit] 分页参数非法: {norm.reason}")
            return {
                "sql_limit_applied": False,
                "sql_limit_code": norm.code.value,
                "sql_limit_reason": norm.reason,
                "sql_limit_value": None,
                "sql_limit_offset": None,
                "sql_limit_was_truncated": False,
                "sql_limit_has_existing": False,
                "sql_limited": None,
                "page_active": False,
                "page_code": norm.code.value,
                "page_reason": norm.reason,
                "error": f"分页参数非法: {norm.reason}",
                "current_step": "sql_limit_page_invalid",
            }

        effective_page = norm.page
        effective_page_size = norm.page_size
        probe_limit = norm.probe_limit

        if probe_limit > _sql_limit.max_limit:
            probe_limit = _sql_limit.max_limit

        # 用 rebuild 精确控制 offset，避免 offset 按 probe_limit 计算
        result = _sql_limit.rebuild(
            sql,
            limit=probe_limit,
            offset=norm.offset,
        )

        if not result.allowed:
            print(f"  [sql_limit] 分页改写失败: {result.reason}")
            return {
                "sql_limit_applied": False,
                "sql_limit_code": result.code.value,
                "sql_limit_reason": result.reason,
                "sql_limit_value": result.applied_limit,
                "sql_limit_offset": result.applied_offset,
                "sql_limit_was_truncated": False,
                "sql_limit_has_existing": result.has_existing_limit,
                "sql_limited": None,
                "page_active": False,
                "page_code": result.code.value,
                "page_reason": result.reason,
                "error": f"分页改写失败: {result.reason}",
                "current_step": "sql_limit_denied",
            }

        print(f"  [sql_limit] 分页探测: {result.sql[:140]}...")
        return {
            "sql_limited": result.sql,
            "sql_limit_applied": True,
            "sql_limit_code": result.code.value,
            "sql_limit_reason": norm.reason,
            "sql_limit_value": probe_limit,
            "sql_limit_offset": norm.offset,
            "sql_limit_was_truncated": result.was_truncated,
            "sql_limit_has_existing": result.has_existing_limit,
            "page_active": True,
            "page_number": effective_page,
            "page_size": effective_page_size,
            "page_offset": norm.offset,
            "page_code": norm.code.value,
            "page_reason": norm.reason,
            "current_step": "sql_limit",
        }

    # ---------------- 非分页场景（保持 12.2 行为） ----------------
    result = _sql_limit.enforce(sql, page=None, page_size=None)

    if not result.allowed:
        print(f"  [sql_limit] 拒绝: {result.reason}")
        return {
            "sql_limit_applied": False,
            "sql_limit_code": result.code.value,
            "sql_limit_reason": result.reason,
            "sql_limit_value": result.applied_limit,
            "sql_limit_offset": result.applied_offset,
            "sql_limit_was_truncated": False,
            "sql_limit_has_existing": result.has_existing_limit,
            "sql_limited": None,
            "page_active": False,
            "error": f"数据量治理未通过: {result.reason}",
            "current_step": "sql_limit_denied",
        }

    print(f"  [sql_limit] 通过: {result.reason}")

    return {
        "sql_limited": result.sql,
        "sql_limit_applied": True,
        "sql_limit_code": result.code.value,
        "sql_limit_reason": result.reason,
        "sql_limit_value": result.applied_limit,
        "sql_limit_offset": result.applied_offset,
        "sql_limit_was_truncated": result.was_truncated,
        "sql_limit_has_existing": result.has_existing_limit,
        "page_active": False,
        "current_step": "sql_limit",
    }


def route_after_sql_limit(state: ChatBIState) -> Literal["execute", "__end__"]:
    """Router: sql_limit_applied → execute；否则 → END"""
    ok = state.get("sql_limit_applied", False)
    if ok:
        print("  [route] sql_limit ok -> execute")
        return "execute"
    print("  [route] sql_limit denied -> END")
    return END


def execute_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4: 执行 SQL 并返回统一格式的数据集

    Phase 12.2：使用 sql_limited 执行，不做 Python 全量截断。
    Phase 12.3：连接 / 查询超时治理。
    Phase 12.4：分页场景截断为 page_size 行、计算 has_more，可选 total。
    """
    if not state.get("execute", False):
        print("  [execute] 跳过执行 (execute=False)")
        return {
            "execution": {"success": True, "skipped": True, "message": "执行已禁用"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_skipped"
        }

    print("  [execute] 执行 SQL...")

    pipeline = state["pipeline"]
    sql = (
        state.get("sql_limited")
        or state.get("sql_filtered")
        or state.get("sql")
        or ""
    )

    if not sql:
        print("  [execute] SQL 为空")
        return {
            "execution": {"success": False, "error": "SQL 为空"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    config = pipeline.db_manager.get_config(state.get("db_config_name"))
    if not config:
        return {
            "execution": {"success": False, "error": "数据库配置未找到"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    result_limit = state.get("sql_limit_value") or state.get("result_limit", 100)
    mysql_service = MySQLService(config, state.get("primary_database"))

    connect_timeout = _sql_timeout.connect_timeout
    query_timeout = _sql_timeout.query_timeout
    kill_cb = _build_kill_callback(mysql_service)

    # ---------- 连接 ----------
    connect_result = _sql_timeout.run_connect(
        mysql_service.connect,
        on_timeout=kill_cb,
    )
    if not connect_result.success:
        print(f"  [execute] 连接失败: {connect_result.reason}")
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass
        return {
            "execution": {
                "success": False,
                "error": connect_result.reason,
                "timeout_code": connect_result.code.value,
            },
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "sql_timeout_applied": True,
            "sql_timeout_code": connect_result.code.value,
            "sql_timeout_reason": connect_result.reason,
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": connect_result.elapsed,
            "current_step": "execute_connect_failed",
        }

    # ---------- 查询 ----------
    query_result = _sql_timeout.run_query(
        mysql_service.fetch_all,
        sql,
        on_timeout=kill_cb,
    )

    if not query_result.success:
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass

        code = query_result.code.value
        reason = query_result.reason
        print(f"  [execute] 查询失败: {reason}")

        return {
            "execution": {
                "success": False,
                "error": reason,
                "timeout_code": code,
            },
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "sql_timeout_applied": True,
            "sql_timeout_code": code,
            "sql_timeout_reason": reason,
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": query_result.elapsed,
            "current_step": "execute_query_failed",
        }

    rows = list(query_result.value or [])
    elapsed = query_result.elapsed

    try:
        columns = []
        if rows and mysql_service.cursor:
            columns = [desc[0] for desc in mysql_service.cursor.description]

        # ---------------- 分页截断 ----------------
        page_active = state.get("page_active", False)
        page_size = state.get("page_size") or 0
        page_has_more = False

        if page_active and page_size > 0:
            page_has_more = len(rows) > page_size
            rows = rows[:page_size]

        result_rows = []
        for row in rows:
            if columns:
                result_rows.append(list(row))
            else:
                result_rows.append(row)

        row_count = len(rows)

        print(
            f"  [execute] 执行成功，返回 {row_count} 行，"
            f"limit={result_limit}，耗时 {elapsed:.3f}s，"
            f"page_active={page_active}, has_more={page_has_more}"
        )

        # ---------------- 可选 total ----------------
        page_total = None
        compute_total = state.get("compute_total", False)
        if page_active and compute_total:
            base_sql = state.get("sql_filtered") or state.get("sql") or ""
            count_sql = _sql_pagination.build_count_sql(base_sql)
            if count_sql:
                page_total = _try_compute_total(
                    config=config,
                    primary_database=state.get("primary_database"),
                    count_sql=count_sql,
                )
                print(f"  [execute] total={page_total}")

        return {
            "execution": {
                "success": True,
                "row_count": row_count,
                "limit": result_limit,
                "has_more": page_has_more if page_active else state.get("sql_limit_was_truncated", False),
                "elapsed": elapsed,
            },
            "result_columns": columns,
            "result_rows": result_rows,
            "result_row_count": row_count,
            "result_limit": result_limit,
            "page_has_more": page_has_more,
            "page_total": page_total,
            "sql_timeout_applied": False,
            "sql_timeout_code": "OK",
            "sql_timeout_reason": "",
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": elapsed,
            "current_step": "execute"
        }
    finally:
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass


def _try_compute_total(config, primary_database, count_sql: str):
    """
    用独立连接执行 COUNT(*)，失败返回 None，不抛出。
    """
    count_service = None
    try:
        count_service = MySQLService(config, primary_database)
        count_service.connect()
        row = count_service.fetch_one(count_sql)
        if row:
            return int(row[0])
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"  [execute] COUNT(*) 失败: {e}")
        return None
    finally:
        if count_service is not None:
            try:
                count_service.close()
            except Exception:  # noqa: BLE001
                pass


def mask_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4.5: 结果集脱敏（执行后、分析前）。
    """
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    db_name = state.get("primary_database")
    columns = state.get("result_columns") or []
    rows = state.get("result_rows") or []

    print(f"  [mask_result] role={role_name} cols={len(columns)} rows={len(rows)}")

    if not sql or not columns or not rows:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_skipped",
        }

    if role_name == "admin":
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_admin",
        }

    try:
        from apps.auth.data_masker import mask_result_rows
        masked_rows, summary = mask_result_rows(
            role_name=role_name,
            sql=sql,
            db_name=db_name,
            columns=columns,
            rows=rows,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [mask_result] 脱敏异常，放行: {e}")
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_error_skip",
        }

    if not summary:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_none",
        }

    print(f"  [mask_result] 脱敏列: {[s['column'] for s in summary]}")
    return {
        "result_rows": masked_rows,
        "mask_applied": True,
        "mask_summary": summary,
        "current_step": "mask",
    }


def analyze_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 5: 分析查询结果，生成自然语言解释
    """
    analysis_enabled = state.get("analysis_enabled", True)

    if not analysis_enabled:
        print("  [analyze_result] 跳过分析 (analysis_enabled=False)")
        return {
            "analysis": None,
            "current_step": "analyze_skipped"
        }

    print("  [analyze_result] 分析查询结果...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    print(f"  [analyze_result] 数据行数: {result_row_count}, 列数: {len(result_columns)}")

    if not result_rows or result_row_count == 0:
        print("  [analyze_result] 没有数据需要分析")
        return {
            "analysis": {
                "summary": "查询执行成功，但未返回数据。可能原因：没有符合条件的数据，或查询条件需要调整。",
                "insights": ["查询返回 0 行数据"],
                "full_response": "查询成功，返回 0 行数据。"
            },
            "current_step": "analyze_empty"
        }

    try:
        analysis_agent = ResultAnalysisAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        analysis = analysis_agent.analyze(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count,
            limit=state.get("page_size") or state.get("result_limit", 100),
        )

        print(f"  [analyze_result] 分析完成")
        return {
            "analysis": analysis,
            "current_step": "analyze"
        }
    except Exception as e:
        print(f"  [analyze_result] 分析失败: {e}")
        try:
            analysis_agent = ResultAnalysisAgent()
            quick_analysis = analysis_agent.analyze_quick(
                question=state.get("question", ""),
                columns=result_columns,
                rows=result_rows,
                row_count=result_row_count,
                limit=state.get("page_size") or state.get("result_limit", 100),
            )
            return {
                "analysis": quick_analysis,
                "current_step": "analyze_quick"
            }
        except Exception as e2:
            print(f"  [analyze_result] 快速分析也失败: {e2}")
            return {
                "analysis": {
                    "summary": f"数据已返回（{result_row_count} 行），但分析生成失败。",
                    "insights": [],
                    "full_response": "分析失败。"
                },
                "current_step": "analyze_failed"
            }


def chart_recommendation_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 6: 图表推荐
    """
    chart_enabled = state.get("chart_enabled", True)

    if not chart_enabled:
        print("  [chart_recommendation] 跳过图表推荐 (chart_enabled=False)")
        return {
            "chart_recommendation": None,
            "current_step": "chart_skipped"
        }

    print("  [chart_recommendation] 推荐图表...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    if not result_rows or result_row_count == 0:
        print("  [chart_recommendation] 没有数据，跳过图表推荐")
        return {
            "chart_recommendation": {
                "chart": {
                    "chart_type": "none",
                    "title": "暂无数据",
                    "x": None,
                    "y": None
                }
            },
            "current_step": "chart_empty"
        }

    try:
        chart_agent = ChartRecommendationAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        chart_result = chart_agent.recommend(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )

        print(f"  [chart_recommendation] 推荐完成: {chart_result.get('chart', {}).get('chart_type', 'unknown')}")
        return {
            "chart_recommendation": chart_result,
            "current_step": "chart"
        }
    except Exception as e:
        print(f"  [chart_recommendation] 推荐失败: {e}")
        chart_agent = ChartRecommendationAgent()
        quick_result = chart_agent.recommend_quick(
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )
        return {
            "chart_recommendation": quick_result,
            "current_step": "chart_quick"
        }


def create_workflow() -> StateGraph:
    """
    创建 LangGraph 工作流

    流程:
    START -> generate_sql -> validate
          -> (通过) sql_security
                  -> (ok) permission_check
                          -> (ok) row_filter -> sql_limit -> execute
                                  -> mask_result -> analyze -> chart -> END
                          -> (deny) END
                  -> (deny) END
          -> (失败) repair -> validate
    """

    workflow = StateGraph(ChatBIState)

    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("sql_security", sql_security_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("permission_check", permission_check_node)
    workflow.add_node("row_filter", row_filter_node)
    workflow.add_node("sql_limit", sql_limit_node)
    workflow.add_node("execute", execute_sql_node)
    workflow.add_node("mask_result", mask_result_node)
    workflow.add_node("analyze", analyze_result_node)
    workflow.add_node("chart", chart_recommendation_node)

    workflow.set_entry_point("generate_sql")

    workflow.add_edge("generate_sql", "validate")

    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "sql_security": "sql_security",
            "repair": "repair",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "sql_security",
        route_after_sql_security,
        {
            "permission_check": "permission_check",
            END: END
        }
    )

    workflow.add_edge("repair", "validate")

    workflow.add_conditional_edges(
        "permission_check",
        route_after_permission_check,
        {
            "row_filter": "row_filter",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "row_filter",
        lambda s: "sql_limit",
        {
            "sql_limit": "sql_limit",
        }
    )

    workflow.add_conditional_edges(
        "sql_limit",
        route_after_sql_limit,
        {
            "execute": "execute",
            END: END
        }
    )

    workflow.add_edge("execute", "mask_result")
    workflow.add_edge("mask_result", "analyze")
    workflow.add_edge("analyze", "chart")
    workflow.add_edge("chart", END)

    return workflow
```

### 修改`apps/sql_guard/sql_limit.py`

给 `SQLLimit` 增加一个公共方法 `rebuild(sql, limit, offset)`，**直接指定 LIMIT 与 OFFSET**，不再由 page 反算 offset。`sql_limit_node` 分页分支改用它。

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class LimitCode(str, Enum):
    OK = "OK"
    EMPTY_SQL = "EMPTY_SQL"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    INVALID_PAGE = "INVALID_PAGE"
    NOT_SELECT = "NOT_SELECT"


@dataclass(frozen=True)
class LimitResult:
    allowed: bool
    code: LimitCode
    reason: str
    sql: str
    applied_limit: Optional[int] = None
    applied_offset: Optional[int] = None
    was_truncated: bool = False
    has_existing_limit: bool = False


class SQLLimit:
    """
    查询数据量治理：
    - 无 LIMIT → 自动加默认 LIMIT
    - 有 LIMIT 且 ≤ max_limit → 保留
    - 有 LIMIT 且 > max_limit → 拒绝
    - 分页参数优先，改写成 LIMIT page_size OFFSET (page-1)*page_size
    """

    DEFAULT_LIMIT = 100
    MAX_LIMIT = 1000

    _LIMIT_PATTERNS = [
        re.compile(r"\bLIMIT\s+(\d+)\s*$", re.IGNORECASE),
        re.compile(r"\bLIMIT\s+(\d+)\s*,\s*(\d+)\s*$", re.IGNORECASE),
        re.compile(r"\bLIMIT\s+(\d+)\s+OFFSET\s+(\d+)\s*$", re.IGNORECASE),
    ]

    _STRIP_LIMIT_PATTERNS = [
        re.compile(r"\s+LIMIT\s+\d+\s*$", re.IGNORECASE),
        re.compile(r"\s+LIMIT\s+\d+\s*,\s*\d+\s*$", re.IGNORECASE),
        re.compile(r"\s+LIMIT\s+\d+\s+OFFSET\s+\d+\s*$", re.IGNORECASE),
    ]

    def __init__(
        self,
        default_limit: Optional[int] = None,
        max_limit: Optional[int] = None,
    ) -> None:
        self.default_limit = default_limit or self.DEFAULT_LIMIT
        self.max_limit = max_limit or self.MAX_LIMIT

    # ---------------- 主入口 ----------------

    def enforce(
        self,
        sql: str,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
    ) -> LimitResult:
        if not sql or not sql.strip():
            return LimitResult(
                allowed=False,
                code=LimitCode.EMPTY_SQL,
                reason="SQL 为空",
                sql=sql or "",
            )

        head = self._first_word(sql)
        if head not in {"SELECT", "WITH"}:
            return LimitResult(
                allowed=False,
                code=LimitCode.NOT_SELECT,
                reason=f"仅支持对 SELECT / WITH 查询做 LIMIT 治理，当前: {head}",
                sql=sql,
            )

        if page is not None or page_size is not None:
            return self._apply_pagination(sql, page, page_size)

        existing = self._detect_top_level_limit(sql)
        if existing is None:
            new_sql = self._append_limit(sql, self.default_limit)
            return LimitResult(
                allowed=True,
                code=LimitCode.OK,
                reason=f"已自动添加 LIMIT {self.default_limit}",
                sql=new_sql,
                applied_limit=self.default_limit,
                applied_offset=None,
                was_truncated=True,
                has_existing_limit=False,
            )

        limit_value = existing[0]
        offset_value = existing[1]

        if limit_value > self.max_limit:
            return LimitResult(
                allowed=False,
                code=LimitCode.LIMIT_EXCEEDED,
                reason=f"LIMIT {limit_value} 超过最大值 {self.max_limit}，拒绝执行",
                sql=sql,
                applied_limit=limit_value,
                applied_offset=offset_value,
                was_truncated=False,
                has_existing_limit=True,
            )

        return LimitResult(
            allowed=True,
            code=LimitCode.OK,
            reason=f"保留原有 LIMIT {limit_value}",
            sql=sql,
            applied_limit=limit_value,
            applied_offset=offset_value,
            was_truncated=False,
            has_existing_limit=True,
        )

    # ---------------- 新增：按 limit / offset 直接重建 ----------------

    def rebuild(self, sql: str, limit: int, offset: int) -> LimitResult:
        """
        直接以 limit / offset 重建 SQL：

        - 先做空 SQL / 非 SELECT 校验
        - 先做 max_limit 校验
        - 去掉原 SQL 顶层 LIMIT / OFFSET，再追加 `LIMIT limit OFFSET offset`

        用于分页场景，避免由 page_size 反算 offset。
        """
        if not sql or not sql.strip():
            return LimitResult(
                allowed=False,
                code=LimitCode.EMPTY_SQL,
                reason="SQL 为空",
                sql=sql or "",
            )

        head = self._first_word(sql)
        if head not in {"SELECT", "WITH"}:
            return LimitResult(
                allowed=False,
                code=LimitCode.NOT_SELECT,
                reason=f"仅支持对 SELECT / WITH 查询做 LIMIT 治理，当前: {head}",
                sql=sql,
            )

        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            return LimitResult(
                allowed=False,
                code=LimitCode.INVALID_PAGE,
                reason=f"limit 必须为 >=1 的整数，当前: {limit!r}",
                sql=sql,
            )

        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            return LimitResult(
                allowed=False,
                code=LimitCode.INVALID_PAGE,
                reason=f"offset 必须为 >=0 的整数，当前: {offset!r}",
                sql=sql,
            )

        if limit > self.max_limit:
            return LimitResult(
                allowed=False,
                code=LimitCode.LIMIT_EXCEEDED,
                reason=f"LIMIT {limit} 超过最大值 {self.max_limit}，拒绝执行",
                sql=sql,
                applied_limit=limit,
                applied_offset=offset,
                was_truncated=False,
                has_existing_limit=True,
            )

        stripped = self._strip_top_level_limit(sql)
        new_sql = self._append_limit_offset(stripped, limit, offset)

        return LimitResult(
            allowed=True,
            code=LimitCode.OK,
            reason=f"重建 SQL：LIMIT {limit} OFFSET {offset}",
            sql=new_sql,
            applied_limit=limit,
            applied_offset=offset,
            was_truncated=True,
            has_existing_limit=False,
        )

    # ---------------- 内部工具 ----------------

    def _apply_pagination(
        self,
        sql: str,
        page: Optional[int],
        page_size: Optional[int],
    ) -> LimitResult:
        p = page if page is not None else 1
        ps = page_size if page_size is not None else 20

        if not isinstance(p, int) or isinstance(p, bool) or p < 1:
            return LimitResult(
                allowed=False,
                code=LimitCode.INVALID_PAGE,
                reason=f"page 必须为 >=1 的整数，当前: {page!r}",
                sql=sql,
            )
        if not isinstance(ps, int) or isinstance(ps, bool) or ps < 1 or ps > self.max_limit:
            return LimitResult(
                allowed=False,
                code=LimitCode.INVALID_PAGE,
                reason=f"page_size 必须为 1~{self.max_limit} 的整数，当前: {page_size!r}",
                sql=sql,
            )

        stripped = self._strip_top_level_limit(sql)
        offset = (p - 1) * ps
        new_sql = self._append_limit_offset(stripped, ps, offset)

        return LimitResult(
            allowed=True,
            code=LimitCode.OK,
            reason=f"分页改写：page={p}, page_size={ps}, offset={offset}",
            sql=new_sql,
            applied_limit=ps,
            applied_offset=offset,
            was_truncated=True,
            has_existing_limit=False,
        )

    def _first_word(self, sql: str) -> str:
        m = re.match(r"\s*([A-Za-z_]+)", sql)
        if not m:
            return ""
        return m.group(1).upper()

    def _detect_top_level_limit(self, sql: str):
        s = sql.rstrip().rstrip(";").rstrip()
        for pattern in self._LIMIT_PATTERNS:
            m = pattern.search(s)
            if not m:
                continue
            groups = m.groups()
            if len(groups) == 1:
                return int(groups[0]), None
            if pattern.pattern.strip().startswith(r"\bLIMIT\s+(\d+)\s*,"):
                return int(groups[1]), int(groups[0])
            return int(groups[0]), int(groups[1])
        return None

    def _strip_top_level_limit(self, sql: str) -> str:
        s = sql.rstrip().rstrip(";").rstrip()
        for pattern in self._STRIP_LIMIT_PATTERNS:
            new_s = pattern.sub("", s)
            if new_s != s:
                return new_s.strip()
        return s.strip()

    def _append_limit(self, sql: str, limit: int) -> str:
        base = sql.rstrip().rstrip(";").rstrip()
        return f"{base} LIMIT {limit}"

    def _append_limit_offset(self, sql: str, limit: int, offset: int) -> str:
        base = sql.rstrip().rstrip(";").rstrip()
        return f"{base} LIMIT {limit} OFFSET {offset}"
```



## 六、验收标准

| #    | 验收项                           | 通过标准                                                     |
| :--- | :------------------------------- | :----------------------------------------------------------- |
| 1    | 文件就位                         | `sql_pagination.py`、`test_sql_pagination.py` 存在           |
| 2    | 语法编译                         | `sql_limit.py`、`graph.py`、`state.py`、`sql_pagination.py` 无输出 |
| 3    | 12.4 单测                        | `17 passed`                                                  |
| 4    | 参数标准化                       | `page=2, page_size=20` → `offset=20`，`probe_limit=21`       |
| 5    | 默认 page_size                   | `page=1, page_size=None` → `20`                              |
| 6    | 默认 page                        | `page=None, page_size=10` → `1`                              |
| 7    | 非法 page                        | `page=0` / `page="1"` → `INVALID_PAGE`                       |
| 8    | 非法 page_size                   | `page_size=0` → `INVALID_PAGE_SIZE`                          |
| 9    | 超限 page_size                   | `page_size=101` → `PAGE_SIZE_EXCEEDED`                       |
| 10   | 关闭分页                         | 不传参数 → `DISABLED`                                        |
| 11   | `build_count_sql` 基本           | `LIMIT / OFFSET` 被移除，外层包 `COUNT(*)`                   |
| 12   | `build_count_sql` CTE / UNION    | 保留完整子查询                                               |
| 13   | `build_count_sql` 空 / 非 SELECT | 返回空字符串                                                 |
| 14   | 分页 offset 正确                 | `page=2, page_size=20` → `LIMIT 21 OFFSET 20`                |
| 15   | 分页 offset 页 1                 | `page=1, page_size=50` → `LIMIT 51 OFFSET 0`                 |
| 16   | 分页替换已有 LIMIT               | `LIMIT 500` 被替换为 `LIMIT 21 OFFSET 40`（page=3, page_size=20） |
| 17   | `sql_limit_node` 非法分页        | `PAGE_SIZE_EXCEEDED`，路由 `END`                             |
| 18   | `execute` 分页截断               | 返回 `page_size` 行，`page_has_more=True`                    |
| 19   | `execute` 无更多数据             | `page_has_more=False`                                        |
| 20   | `execute` 可选 total             | `compute_total=True` 时 `page_total` 有值                    |
| 21   | 未启用 total                     | `compute_total` 未设或 `False` → `page_total=None`           |
| 22   | 12.1 回归                        | `23 passed`                                                  |
| 23   | 12.2 回归                        | `15 passed`                                                  |
| 24   | 12.3 回归                        | `11 passed`                                                  |
| 25   | 12.4 回归                        | `17 passed`                                                  |
| 26   | 组合回归                         | `66 passed`                                                  |
| 27   | 与权限链路兼容                   | 分页基于 `sql_filtered`，不基于未过滤 SQL                    |

## 七、测试步骤

### 步骤 1：文件与字段就位

```bash
cd /data/chatbi

ls -l apps/sql_guard/sql_pagination.py
ls -l tests/test_sql_pagination.py

grep -n "page_active" apps/workflow/state.py
grep -n "page_total" apps/workflow/state.py
grep -n "_sql_pagination" apps/workflow/graph.py
grep -n "_try_compute_total" apps/workflow/graph.py
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m py_compile apps/sql_guard/sql_pagination.py
venv/bin/python -m py_compile apps/sql_guard/__init__.py
venv/bin/python -m py_compile tests/test_sql_pagination.py
venv/bin/python -m py_compile apps/workflow/state.py
venv/bin/python -m py_compile apps/workflow/graph.py
```

无输出即通过。

### 步骤 3：运行 12.4 全部单元测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_pagination.py -v
```

预期：`17 passed`。

用例分布：

| 分组          | 数量 |
| :------------ | :--- |
| 参数标准化    | 9    |
| COUNT(*) 包装 | 8    |
| 合计          | 17   |

### 步骤 4：手工冒烟 SQLPagination

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.sql_guard.sql_pagination import SQLPagination, PaginationCode

pg = SQLPagination(default_page_size=20, max_page_size=100)

r = pg.normalize(page=None, page_size=None)
print("disabled:", r.code.value)
assert r.code == PaginationCode.DISABLED

r = pg.normalize(page=2, page_size=20)
print("basic:", r.page, r.page_size, r.offset, r.probe_limit)
assert r.page == 2
assert r.page_size == 20
assert r.offset == 20
assert r.probe_limit == 21

r = pg.normalize(page=1, page_size=101)
print("exceeded:", r.code.value)
assert r.code == PaginationCode.PAGE_SIZE_EXCEEDED

print(pg.build_count_sql("SELECT id FROM users LIMIT 20 OFFSET 40"))
print(pg.build_count_sql("WITH cte AS (SELECT id FROM users) SELECT id FROM cte LIMIT 20"))
print("sql_pagination smoke OK")
PY
```

预期：

```
disabled: DISABLED
basic: 2 20 20 21
exceeded: PAGE_SIZE_EXCEEDED
SELECT COUNT(*) FROM (SELECT id FROM users) AS _p
SELECT COUNT(*) FROM (WITH cte AS (SELECT id FROM users) SELECT id FROM cte) AS _p
sql_pagination smoke OK
```

### 步骤 5：sql_limit_node 分页探测冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import sql_limit_node, route_after_sql_limit

# 无分页参数：保持 12.2 行为
s = {"sql_filtered": "SELECT id FROM users"}
o = sql_limit_node(s)
print("auto:", o["sql_limited"], "page_active=", o["page_active"])
assert o["page_active"] is False
assert o["sql_limited"].lower().endswith("limit 100")

# 分页参数：探测 LIMIT = page_size + 1
s2 = {"sql_filtered": "SELECT id FROM users", "page": 2, "page_size": 20}
o2 = sql_limit_node(s2)
print("page:", o2["sql_limited"], "probe_limit=", o2["sql_limit_value"])
assert o2["page_active"] is True
assert o2["page_number"] == 2
assert o2["page_size"] == 20
assert o2["page_offset"] == 20
assert o2["sql_limit_value"] == 21
assert o2["sql_limited"].lower().endswith("limit 21 offset 20")

# 非法 page_size
s3 = {"sql_filtered": "SELECT id FROM users", "page": 1, "page_size": 999}
o3 = sql_limit_node(s3)
print("invalid:", o3["sql_limit_code"])
assert o3["sql_limit_applied"] is False
assert o3["sql_limit_code"] == "PAGE_SIZE_EXCEEDED"
assert route_after_sql_limit({**s3, **o3}) == "__end__"

print("sql_limit pagination smoke OK")
PY
```

预期：

```
  [sql_limit] 数据量治理...
  [sql_limit] 通过: 已自动添加 LIMIT 100
auto: SELECT id FROM users LIMIT 100 page_active= False
  [sql_limit] 数据量治理...
  [sql_limit] 分页探测: SELECT id FROM users LIMIT 21 OFFSET 20...
page: SELECT id FROM users LIMIT 21 OFFSET 20 probe_limit= 21
  [sql_limit] 数据量治理...
  [sql_limit] 分页参数非法: page_size 999 超过最大值 100
invalid: PAGE_SIZE_EXCEEDED
  [route] sql_limit denied -> END
sql_limit pagination smoke OK
```

### 步骤 6：分页 offset 修正验证

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import sql_limit_node, route_after_sql_limit

# 无分页参数：保持 12.2 行为
s = {"sql_filtered": "SELECT id FROM users"}
o = sql_limit_node(s)
assert o["page_active"] is False
assert o["sql_limited"].lower().endswith("limit 100")
print("auto:", o["sql_limited"])

# 分页参数：offset = (page-1)*page_size = 20，LIMIT = page_size+1 = 21
s2 = {"sql_filtered": "SELECT id FROM users", "page": 2, "page_size": 20}
o2 = sql_limit_node(s2)
print("page rewrite:", o2["sql_limited"])
print("probe_limit:", o2["sql_limit_value"], "offset:", o2["sql_limit_offset"])
assert o2["page_active"] is True
assert o2["page_number"] == 2
assert o2["page_size"] == 20
assert o2["page_offset"] == 20
assert o2["sql_limit_value"] == 21
assert o2["sql_limit_offset"] == 20
assert o2["sql_limited"].lower().endswith("limit 21 offset 20")

# 页 1：offset=0
s3 = {"sql_filtered": "SELECT id FROM users", "page": 1, "page_size": 50}
o3 = sql_limit_node(s3)
print("page1:", o3["sql_limited"])
assert o3["page_offset"] == 0
assert o3["sql_limit_value"] == 51
assert o3["sql_limited"].lower().endswith("limit 51 offset 0")

# 已有 LIMIT 被分页替换
s4 = {"sql_filtered": "SELECT id FROM users LIMIT 500", "page": 3, "page_size": 20}
o4 = sql_limit_node(s4)
print("replace:", o4["sql_limited"])
assert "limit 500" not in o4["sql_limited"].lower()
assert o4["page_offset"] == 40
assert o4["sql_limited"].lower().endswith("limit 21 offset 40")

# 非法 page_size
s5 = {"sql_filtered": "SELECT id FROM users", "page": 1, "page_size": 999}
o5 = sql_limit_node(s5)
assert o5["sql_limit_applied"] is False
assert o5["sql_limit_code"] == "PAGE_SIZE_EXCEEDED"
assert route_after_sql_limit({**s5, **o5}) == "__end__"
print("invalid:", o5["sql_limit_code"])

print("sql_limit pagination smoke OK")
PY
```

预期：

```text
  [sql_limit] 数据量治理...
  [sql_limit] 通过: 已自动添加 LIMIT 100
auto: SELECT id FROM users LIMIT 100
  [sql_limit] 数据量治理...
  [sql_limit] 分页探测: SELECT id FROM users LIMIT 21 OFFSET 20...
page rewrite: SELECT id FROM users LIMIT 21 OFFSET 20
probe_limit: 21 offset: 20
  [sql_limit] 数据量治理...
  [sql_limit] 分页探测: SELECT id FROM users LIMIT 51 OFFSET 0...
page1: SELECT id FROM users LIMIT 51 OFFSET 0
  [sql_limit] 数据量治理...
  [sql_limit] 分页探测: SELECT id FROM users LIMIT 21 OFFSET 40...
replace: SELECT id FROM users LIMIT 21 OFFSET 40
  [sql_limit] 数据量治理...
  [sql_limit] 分页参数非法: page_size 999 超过最大值 100
  [route] sql_limit denied -> END
invalid: PAGE_SIZE_EXCEEDED
sql_limit pagination smoke OK
```

### 步骤 7：execute 分页截断与 has_more 冒烟

不依赖真实数据库。

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
import apps.workflow.graph as g

class FakeCursor:
    description = [("id",), ("name",)]

class FakeMySQLService:
    def __init__(self, config, db_name=None):
        self.cursor = FakeCursor()
    def connect(self):
        return None
    def fetch_all(self, sql):
        # 模拟返回 page_size + 1 = 21 行
        return [(i, f"u{i}") for i in range(21)]
    def fetch_one(self, sql):
        return (42,)
    def kill_current_query(self):
        return True
    def close(self):
        pass

g.MySQLService = FakeMySQLService
g._sql_timeout.connect_timeout = 5
g._sql_timeout.query_timeout = 30

class DBM:
    def get_config(self, name):
        return {"host": "fake"}

class P:
    db_manager = DBM()

state = {
    "pipeline": P(),
    "execute": True,
    "sql_limited": "SELECT id, name FROM users LIMIT 21 OFFSET 20",
    "sql_limit_value": 21,
    "sql_filtered": "SELECT id, name FROM users",
    "sql_limit_was_truncated": True,
    "page_active": True,
    "page": 2,
    "page_size": 20,
    "page_offset": 20,
    "compute_total": True,
    "primary_database": "testdb",
}

out = g.execute_sql_node(state)
print("rows:", out["result_row_count"])
print("has_more:", out["page_has_more"])
print("total:", out["page_total"])
assert out["result_row_count"] == 20
assert out["page_has_more"] is True
assert out["page_total"] == 42
print("execute pagination OK")
PY
```

预期最后一行：

```
execute pagination OK
```

### 步骤 8：execute 分页无更多数据冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
import apps.workflow.graph as g

class FakeCursor:
    description = [("id",)]

class FakeMySQLService:
    def __init__(self, config, db_name=None):
        self.cursor = FakeCursor()
    def connect(self):
        return None
    def fetch_all(self, sql):
        return [(i,) for i in range(5)]  # 少于 page_size
    def fetch_one(self, sql):
        return (5,)
    def kill_current_query(self):
        return True
    def close(self):
        pass

g.MySQLService = FakeMySQLService

class DBM:
    def get_config(self, name):
        return {"host": "fake"}

class P:
    db_manager = DBM()

state = {
    "pipeline": P(),
    "execute": True,
    "sql_limited": "SELECT id FROM users LIMIT 21",
    "sql_limit_value": 21,
    "sql_filtered": "SELECT id FROM users",
    "page_active": True,
    "page": 1,
    "page_size": 20,
    "page_offset": 0,
    "compute_total": False,
    "primary_database": "testdb",
}

out = g.execute_sql_node(state)
print("rows:", out["result_row_count"])
print("has_more:", out["page_has_more"])
print("total:", out["page_total"])
assert out["result_row_count"] == 5
assert out["page_has_more"] is False
assert out["page_total"] is None
print("execute pagination no more OK")
PY
```

预期最后一行：

```
execute pagination no more OK
```

### 步骤 9：工作流节点冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import create_workflow, _sql_pagination

wf = create_workflow()
for n in ["sql_security", "sql_limit", "row_filter", "execute"]:
    assert n in wf.nodes, f"missing node: {n}"

print("default_page_size:", _sql_pagination.default_page_size)
print("max_page_size:", _sql_pagination.max_page_size)
assert _sql_pagination.default_page_size == 20
assert _sql_pagination.max_page_size == 100

print("sql_pagination node OK")
PY
```

预期最后一行：

```
sql_pagination node OK
```

### 步骤 10：回归 12.1 + 12.2 + 12.3 + 12.4

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_security.py tests/test_sql_limit.py tests/test_sql_timeout.py tests/test_sql_pagination.py -v
```

预期：

```
23 + 15 + 11 + 17 = 66 passed
```

### 步骤 11：服务启动冒烟

```bash
cd /data/chatbi
bash scripts/start_server.sh
```

另开终端：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```

预期非 500，日志不出现 `ImportError` / `ModuleNotFoundError`。确认后 `Ctrl+C` 停止。

# 阶段 12.5 完整实施文档：SQL 性能治理

基于 `EXPLAIN` 对 SQL 做性能检测——全表扫描、无索引过滤、文件排序、临时表。安全类硬阻断，性能类默认软告警，超阈值硬阻断。不接入审计日志、监控告警（属阶段 14）。

## 一、目标

1. 在 `execute` 之前，对 `sql_limited` 跑 `EXPLAIN`。
2. 检测规则：
   - 全表扫描 `type=ALL`：预估行数 ≥ 阈值 → **阻断**；< 阈值 → 告警。
   - 无索引过滤 `key=NULL` 且 `type != ALL`：**告警**。
   - 文件排序 `Extra` 含 `Using filesort`：**告警**。
   - 临时表 `Extra` 含 `Using temporary`：**告警**。
3. 阻断优先于告警：存在任一阻断项 → 节点拒绝，路由 `END`。
4. 阻断 / 告警列表写回 state，便于上层展示。
5. `EXPLAIN` 连接失败 / 执行失败 / 无 db config → 按“跳过”处理，不阻断主流程。
6. `EXPLAIN` 用 12.3 的 `_sql_timeout` 包裹，复用连接超时与查询超时。
7. 单元测试无需真实数据库：支持从 `state` 注入 `explain_rows` / `explain_columns`。

------

## 二、前置条件

- 阶段 12.1～12.4 已验收通过。
- `venv/bin/python` Python 3.10.13。
- 链路当前为：`validate → sql_security → permission_check → row_filter → sql_limit → execute`。
- `apps/sql_guard/sql_limit.py` 已含 `rebuild` 方法，分页 offset 已修正。
- `_sql_timeout`、`_build_kill_callback` 已在 `graph.py` 中可用。

------

## 三、关键任务

1. 新增 `apps/sql_guard/sql_performance.py`：EXPLAIN 解析 + 规则判定。
2. 新增 `tests/test_sql_performance.py`：性能治理单元测试。
3. 修改 `apps/sql_guard/__init__.py`：导出 `SQLPerformance`、`PerformanceResult`、`PerformanceCode`、`Severity`、`Finding`。
4. 修改 `apps/workflow/state.py`：新增 `sql_performance_*` 字段。
5. 修改 `apps/workflow/graph.py`：
   - 新增 `_sql_performance = SQLPerformance(full_scan_block_rows=10000)`；
   - 新增 `sql_performance_node`、`route_after_sql_performance`；
   - 修改 `route_after_sql_limit` 返回 `sql_performance`；
   - 链路从 `sql_limit → execute` 改为 `sql_limit → sql_performance → execute`。

------

## 四、交付物列表

### 新增文件

| 编号 | 文件                                | 功能点                                                      |
| :--- | :---------------------------------- | :---------------------------------------------------------- |
| 01   | `apps/sql_guard/sql_performance.py` | EXPLAIN 解析、全表扫描 / 无索引 / filesort / temporary 规则 |
| 02   | `tests/test_sql_performance.py`     | 性能治理单元测试                                            |

### 修改文件

| 编号 | 文件                         | 修改点                                                       |
| :--- | :--------------------------- | :----------------------------------------------------------- |
| 03   | `apps/sql_guard/__init__.py` | 新增导出                                                     |
| 04   | `apps/workflow/state.py`     | 新增 `sql_performance_*` 字段                                |
| 05   | `apps/workflow/graph.py`     | 新增 `_sql_performance`、`sql_performance_node`、`route_after_sql_performance`；修改 `route_after_sql_limit`；调整链路 |

------

## 五、新增文件全部内容

### 新增`apps/sql_guard/sql_performance.py`

```python
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, List, Optional, Sequence


class PerformanceCode(str, Enum):
    OK = "OK"
    EMPTY_SQL = "EMPTY_SQL"
    EXPLAIN_ERROR = "EXPLAIN_ERROR"
    FULL_TABLE_SCAN = "FULL_TABLE_SCAN"
    NO_INDEX = "NO_INDEX"
    FILESORT = "FILESORT"
    TEMPORARY_TABLE = "TEMPORARY_TABLE"


class Severity(str, Enum):
    BLOCK = "BLOCK"
    WARN = "WARN"


@dataclass(frozen=True)
class Finding:
    code: PerformanceCode
    severity: Severity
    message: str
    table: Optional[str] = None


@dataclass
class PerformanceResult:
    allowed: bool
    code: PerformanceCode
    reason: str
    findings: List[Finding] = field(default_factory=list)
    blockers: List[Finding] = field(default_factory=list)
    warnings: List[Finding] = field(default_factory=list)


class SQLPerformance:
    """
    基于 EXPLAIN 的 SQL 性能检测：

    - 全表扫描 type=ALL，预估行数 >= full_scan_block_rows → 阻断
    - 全表扫描 type=ALL，预估行数 <  full_scan_block_rows → 告警
    - key=NULL 且 type != ALL                            → 告警
    - Extra 含 Using filesort                            → 告警
    - Extra 含 Using temporary                           → 告警

    只读处理，不执行原 SQL。
    """

    DEFAULT_FULL_SCAN_BLOCK_ROWS = 10000

    def __init__(self, full_scan_block_rows: Optional[int] = None) -> None:
        self.full_scan_block_rows = (
            full_scan_block_rows
            if full_scan_block_rows is not None
            else self.DEFAULT_FULL_SCAN_BLOCK_ROWS
        )

    def analyze(
        self,
        explain_rows: Sequence[Sequence[Any]],
        explain_columns: Sequence[str],
        sql: Optional[str] = None,
    ) -> PerformanceResult:
        if explain_rows is None or explain_columns is None:
            return PerformanceResult(
                allowed=False,
                code=PerformanceCode.EXPLAIN_ERROR,
                reason="缺少 EXPLAIN 结果",
            )

        if not explain_columns:
            return PerformanceResult(
                allowed=False,
                code=PerformanceCode.EXPLAIN_ERROR,
                reason="EXPLAIN 列信息为空",
            )

        col_index = {str(c).lower(): i for i, c in enumerate(explain_columns)}
        findings: List[Finding] = []

        for row in explain_rows:
            table = self._get(row, col_index, "table")
            type_val = str(self._get(row, col_index, "type") or "").upper()
            key_val = self._get(row, col_index, "key")
            rows_val = self._get(row, col_index, "rows")
            extra_val = str(self._get(row, col_index, "extra") or "").lower()

            if type_val == "ALL":
                rows_int = self._to_int(rows_val)
                if rows_int is not None and rows_int >= self.full_scan_block_rows:
                    findings.append(Finding(
                        code=PerformanceCode.FULL_TABLE_SCAN,
                        severity=Severity.BLOCK,
                        message=(
                            f"表 {table} 全表扫描，预估 {rows_int} 行 "
                            f"（阈值 {self.full_scan_block_rows}）"
                        ),
                        table=table,
                    ))
                else:
                    findings.append(Finding(
                        code=PerformanceCode.FULL_TABLE_SCAN,
                        severity=Severity.WARN,
                        message=f"表 {table} 全表扫描（预估行数未超阈值）",
                        table=table,
                    ))

            if (
                key_val is None
                and type_val
                and type_val not in {"ALL", "CONST", "SYSTEM", "EQ_REF"}
            ):
                findings.append(Finding(
                    code=PerformanceCode.NO_INDEX,
                    severity=Severity.WARN,
                    message=f"表 {table} 未命中索引（type={type_val}, key=NULL）",
                    table=table,
                ))

            if "using filesort" in extra_val:
                findings.append(Finding(
                    code=PerformanceCode.FILESORT,
                    severity=Severity.WARN,
                    message=f"表 {table} 使用文件排序（Using filesort）",
                    table=table,
                ))

            if "using temporary" in extra_val:
                findings.append(Finding(
                    code=PerformanceCode.TEMPORARY_TABLE,
                    severity=Severity.WARN,
                    message=f"表 {table} 使用临时表（Using temporary）",
                    table=table,
                ))

        blockers = [f for f in findings if f.severity == Severity.BLOCK]
        warnings = [f for f in findings if f.severity == Severity.WARN]

        if blockers:
            first = blockers[0]
            return PerformanceResult(
                allowed=False,
                code=first.code,
                reason=first.message,
                findings=findings,
                blockers=blockers,
                warnings=warnings,
            )

        return PerformanceResult(
            allowed=True,
            code=PerformanceCode.OK,
            reason="性能检测通过",
            findings=findings,
            blockers=[],
            warnings=warnings,
        )

    # ---------------- 内部工具 ----------------

    def _get(self, row, col_index, name):
        idx = col_index.get(name)
        if idx is None:
            return None
        if idx >= len(row):
            return None
        return row[idx]

    def _to_int(self, value):
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
```

### 新增`tests/test_sql_performance.py`

```python
import pytest

from apps.sql_guard.sql_performance import (
    SQLPerformance,
    PerformanceCode,
    Severity,
)


EXPLAIN_COLUMNS = [
    "id", "select_type", "table", "partitions", "type",
    "possible_keys", "key", "key_len", "ref", "rows", "filtered", "Extra",
]


def _row(table="t1", type_="ref", key="idx_a", rows=10, extra=""):
    return [
        1, "SIMPLE", table, None, type_,
        None, key, None, None, rows, 100.0, extra,
    ]


@pytest.fixture
def perf():
    return SQLPerformance(full_scan_block_rows=10000)


# ---------------- 输入校验 ----------------

def test_explain_error_none(perf):
    r = perf.analyze(None, None)
    assert r.allowed is False
    assert r.code == PerformanceCode.EXPLAIN_ERROR


def test_explain_error_empty_columns(perf):
    r = perf.analyze([_row()], [])
    assert r.allowed is False
    assert r.code == PerformanceCode.EXPLAIN_ERROR


# ---------------- 通过 ----------------

def test_ok(perf):
    r = perf.analyze([_row()], EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert r.code == PerformanceCode.OK
    assert r.blockers == []
    assert r.warnings == []


# ---------------- 全表扫描 ----------------

def test_full_scan_block_when_rows_over_threshold(perf):
    rows = [_row(type_="ALL", key=None, rows=100000, extra="")]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is False
    assert r.code == PerformanceCode.FULL_TABLE_SCAN
    assert len(r.blockers) == 1
    assert r.blockers[0].severity == Severity.BLOCK


def test_full_scan_warn_when_rows_below_threshold(perf):
    rows = [_row(type_="ALL", key=None, rows=50, extra="")]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert any(f.code == PerformanceCode.FULL_TABLE_SCAN for f in r.warnings)
    assert all(f.severity == Severity.WARN for f in r.warnings)


def test_full_scan_rows_exactly_at_threshold_blocks(perf):
    rows = [_row(type_="ALL", key=None, rows=10000)]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is False
    assert r.code == PerformanceCode.FULL_TABLE_SCAN


# ---------------- 无索引 ----------------

def test_no_index_warns(perf):
    rows = [_row(type_="ref", key=None, rows=100)]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert any(f.code == PerformanceCode.NO_INDEX for f in r.warnings)


def test_const_type_no_index_does_not_warn(perf):
    rows = [_row(type_="const", key=None, rows=1)]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert not any(f.code == PerformanceCode.NO_INDEX for f in r.warnings)


# ---------------- filesort / temporary ----------------

def test_filesort_warns(perf):
    rows = [_row(type_="ref", key="idx_a", rows=100, extra="Using filesort")]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert any(f.code == PerformanceCode.FILESORT for f in r.warnings)


def test_temporary_warns(perf):
    rows = [_row(type_="ref", key="idx_a", rows=100, extra="Using temporary")]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert any(f.code == PerformanceCode.TEMPORARY_TABLE for f in r.warnings)


def test_extra_case_insensitive(perf):
    rows = [_row(type_="ref", key="idx_a", rows=100, extra="using FILESORT")]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert any(f.code == PerformanceCode.FILESORT for f in r.warnings)


# ---------------- 组合 ----------------

def test_blocked_dominates_warnings(perf):
    rows = [
        _row(table="t1", type_="ALL", key=None, rows=999999, extra="Using filesort"),
        _row(table="t2", type_="ref", key=None, rows=100, extra="Using temporary"),
    ]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is False
    assert r.code == PerformanceCode.FULL_TABLE_SCAN
    assert len(r.blockers) >= 1
    assert any(f.code == PerformanceCode.FILESORT for f in r.warnings)
    assert any(f.code == PerformanceCode.TEMPORARY_TABLE for f in r.warnings)


def test_multiple_rows_all_ok(perf):
    rows = [
        _row(table="t1", type_="ref", key="idx_a", rows=10),
        _row(table="t2", type_="eq_ref", key="PRIMARY", rows=1),
    ]
    r = perf.analyze(rows, EXPLAIN_COLUMNS)
    assert r.allowed is True
    assert r.blockers == []


def test_missing_columns_are_tolerated(perf):
    # 只给部分列，缺失的按 None 处理，不应崩
    partial_columns = ["id", "table", "type", "key", "rows", "Extra"]
    row = [1, "t1", "ref", "idx_a", 10, ""]
    r = perf.analyze([row], partial_columns)
    assert r.allowed is True
```

### 修改`apps/sql_guard/__init__.py`

```python
from .sql_security import SQLSecurity, SecurityResult, SecurityCode
from .sql_limit import SQLLimit, LimitResult, LimitCode
from .sql_timeout import SQLTimeout, TimeoutResult, TimeoutCode
from .sql_pagination import SQLPagination, PaginationResult, PaginationCode
from .sql_performance import (
    SQLPerformance,
    PerformanceResult,
    PerformanceCode,
    Severity,
    Finding,
)

__all__ = [
    "SQLSecurity",
    "SecurityResult",
    "SecurityCode",
    "SQLLimit",
    "LimitResult",
    "LimitCode",
    "SQLTimeout",
    "TimeoutResult",
    "TimeoutCode",
    "SQLPagination",
    "PaginationResult",
    "PaginationCode",
    "SQLPerformance",
    "PerformanceResult",
    "PerformanceCode",
    "Severity",
    "Finding",
]
```

### 修改`apps/workflow/state.py`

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
    is_valid: bool

    # ========== Repair ==========
    repair_enabled: bool
    max_repair_attempts: int
    repair_attempts: int
    repair_history: List[Dict[str, Any]]

    # ========== Execution ==========
    execute: bool
    execution: Optional[Dict[str, Any]]

    # ========== 查询结果 ==========
    result_columns: List[str]
    result_rows: List[List[Any]]
    result_row_count: int
    result_limit: int

    # ========== 结果分析 ==========
    analysis_enabled: bool
    analysis: Optional[Dict[str, Any]]

    # ========== 图表推荐 ==========
    chart_enabled: bool
    chart_recommendation: Optional[Dict[str, Any]]

    # ========== LLM ==========
    model: Optional[str]
    usage: Optional[Dict[str, Any]]

    # ========== Workflow ==========
    current_step: str
    error: Optional[str]
    pipeline: Any  # Text2SQLPipeline 实例

    # ========== 多轮对话 ==========
    session_id: Optional[str]
    turn_id: Optional[int]
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    rewritten_question: Optional[str]
    previous_question: Optional[str]
    previous_sql: Optional[str]
    previous_result: Optional[Dict[str, Any]]
    previous_chart: Optional[Dict[str, Any]]

    # ========== 权限校验（Phase 6） ==========
    role_name: Optional[str]
    permission_ok: bool
    permission_error: Optional[str]
    permission_details: Optional[List[Dict[str, Any]]]

    # ========== 数据脱敏（Phase 7） ==========
    mask_applied: bool
    mask_summary: Optional[List[Dict[str, Any]]]

    # ========== 行级过滤 + 用户上下文（Phase 9） ==========
    sql_filtered: Optional[str]
    row_filter_applied: bool
    user_id: Optional[int]
    dept_id: Optional[int]
    username: Optional[str]

    # ========== SQL 安全基线（Phase 12.1） ==========
    sql_security_allowed: bool
    sql_security_code: Optional[str]
    sql_security_reason: Optional[str]
    sql_security_normalized_sql: Optional[str]

    # ========== 查询数据量治理（Phase 12.2） ==========
    sql_limited: Optional[str]
    sql_limit_applied: bool
    sql_limit_value: Optional[int]
    sql_limit_offset: Optional[int]
    sql_limit_code: Optional[str]
    sql_limit_reason: Optional[str]
    sql_limit_was_truncated: bool
    sql_limit_has_existing: bool
    page: Optional[int]
    page_size: Optional[int]

    # ========== 查询超时（Phase 12.3） ==========
    sql_timeout_applied: bool
    sql_timeout_code: Optional[str]
    sql_timeout_reason: Optional[str]
    sql_timeout_connect: Optional[int]
    sql_timeout_query: Optional[int]
    sql_timeout_elapsed: Optional[float]

    # ========== 分页（Phase 12.4） ==========
    page_active: bool
    page_number: Optional[int]
    page_offset: Optional[int]
    page_has_more: bool
    page_total: Optional[int]
    compute_total: bool
    page_code: Optional[str]
    page_reason: Optional[str]

    # ========== SQL 性能治理（Phase 12.5） ==========
    sql_performance_ok: bool
    sql_performance_code: Optional[str]
    sql_performance_reason: Optional[str]
    sql_performance_blockers: Optional[List[Dict[str, Any]]]
    sql_performance_warnings: Optional[List[Dict[str, Any]]]
    sql_performance_explain_rows: Optional[List[Any]]
    sql_performance_explain_columns: Optional[List[str]]
```

### 修改`apps/workflow/graph.py`

| 位置                    | 修改内容                                                     |
| :---------------------- | :----------------------------------------------------------- |
| 顶部                    | 新增 `from apps.sql_guard.sql_performance import SQLPerformance`；新增 `_sql_performance` |
| 新增函数                | `_finding_to_dict(f)`、`sql_performance_node(state)`、`route_after_sql_performance(state)` |
| `route_after_sql_limit` | 返回 `sql_performance`，不再返回 `execute`                   |
| `create_workflow`       | 注册 `sql_performance` 节点；边改为 `sql_limit → sql_performance → execute` |

```python
# -*- coding: utf-8 -*-
"""
LangGraph Workflow 定义
START -> generate_sql -> validate
      -> (通过) sql_security -> permission_check -> (ok) row_filter -> sql_limit
              -> sql_performance -> execute -> mask_result -> analyze -> chart -> END
      -> (失败) repair -> validate

Phase 6：permission_check
Phase 7：mask_result
Phase 9：row_filter
Phase 12.1：sql_security
Phase 12.2：sql_limit（自动 LIMIT / 分页改写）
Phase 12.3：execute（连接 5s 超时、查询 30s 超时、超时 kill query）
Phase 12.4：分页（page / page_size 标准化、has_more 探测、可选 total）
Phase 12.5：sql_performance（EXPLAIN 性能检测；安全类硬阻断，性能类软告警）
"""

import sys
import time
from typing import Dict, Any, Literal

from langgraph.graph import StateGraph, END

from .state import ChatBIState

# 统一路径配置
from config.paths import APPS_DIR
sys.path.insert(0, str(APPS_DIR))

from apps.service.mysql_service import MySQLService
from apps.agent.result_analysis_agent import ResultAnalysisAgent
from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.sql_guard.sql_security import SQLSecurity
from apps.sql_guard.sql_limit import SQLLimit
from apps.sql_guard.sql_timeout import SQLTimeout
from apps.sql_guard.sql_pagination import SQLPagination
from apps.sql_guard.sql_performance import SQLPerformance


_sql_security = SQLSecurity(
    enable_select_star_check=True,
    allow_comments=False,
)

_sql_limit = SQLLimit(default_limit=100, max_limit=1000)

_sql_timeout = SQLTimeout(
    connect_timeout=5,
    query_timeout=30,
)

_sql_pagination = SQLPagination(
    default_page_size=20,
    max_page_size=100,
)

_sql_performance = SQLPerformance(
    full_scan_block_rows=10000,
)


def _build_kill_callback(mysql_service):
    """
    返回一个 kill query 回调。
    """
    def _kill():
        try:
            if hasattr(mysql_service, "kill_current_query"):
                mysql_service.kill_current_query()
                print("  [sql_timeout] kill query via kill_current_query")
                return
            conn = getattr(mysql_service, "connection", None)
            if conn is not None and hasattr(conn, "thread_id"):
                tid = conn.thread_id()
                print(f"  [sql_timeout] kill query requested for thread_id={tid} (no executor)")
        except Exception as exc:  # noqa: BLE001
            print(f"  [sql_timeout] kill query 失败: {exc}")

    return _kill


def _finding_to_dict(f):
    return {
        "code": f.code.value,
        "severity": f.severity.value,
        "message": f.message,
        "table": f.table,
    }


def generate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 1: 生成 SQL
    """
    print("  [generate_sql] 生成 SQL...")

    pipeline = state["pipeline"]
    role_name = state.get("role_name") or "guest"

    result = pipeline.agent.generate_sql(
        question=state["question"],
        top_k=state.get("top_k", 5),
        previous_sql=state.get("previous_sql"),
        intent=state.get("current_intent"),
        role_name=role_name,
    )

    print(f"  [generate_sql] 生成的 SQL: {result.get('sql', '')[:100]}...")

    return {
        "sql": result.get("sql"),
        "sql_raw": result.get("sql_raw"),
        "tables": result.get("tables", []),
        "databases": result.get("databases", []),
        "primary_database": (
            result.get("databases", [None])[0]
            if result.get("databases")
            else None
        ),
        "schema_context": result.get("schema_context", ""),
        "model": result.get("model"),
        "usage": result.get("usage"),
        "current_step": "generate_sql"
    }


def validate_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2: 验证 SQL
    """
    print("  [validate] 验证 SQL...")

    pipeline = state["pipeline"]

    sql = state.get("sql", "")
    if not sql:
        return {
            "validation": {"valid": False, "errors": ["SQL 为空"]},
            "is_valid": False,
            "current_step": "validate_failed"
        }

    db_name = state.get("primary_database")

    validation = pipeline.agent.validator.validate(
        sql,
        execute=state.get("execute", False),
        db_config_name=state.get("db_config_name"),
        db_name=db_name
    )

    is_valid = validation.get("valid", False)

    return {
        "validation": validation,
        "is_valid": is_valid,
        "current_step": "validate"
    }


def sql_security_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 2.5: SQL 安全基线校验（验证后、权限校验前）。
    """
    print("  [sql_security] SQL 安全校验...")

    sql = state.get("sql") or ""
    result = _sql_security.check(sql)

    if not result.allowed:
        print(f"  [sql_security] 拒绝: {result.reason}")
        return {
            "sql_security_allowed": False,
            "sql_security_code": result.code.value,
            "sql_security_reason": result.reason,
            "sql_security_normalized_sql": None,
            "error": f"SQL安全校验未通过: {result.reason}",
            "current_step": "sql_security_denied",
        }

    print("  [sql_security] 通过")
    return {
        "sql_security_allowed": True,
        "sql_security_code": result.code.value,
        "sql_security_reason": "",
        "sql_security_normalized_sql": result.normalized_sql or sql,
        "sql": result.normalized_sql or sql,
        "current_step": "sql_security",
    }


def route_after_validation(state: ChatBIState) -> Literal["sql_security", "repair", "__end__"]:
    is_valid = state.get("is_valid", False)
    repair_attempts = state.get("repair_attempts", 0)
    max_repair_attempts = state.get("max_repair_attempts", 3)
    repair_enabled = state.get("repair_enabled", True)

    print(f"  [route] is_valid={is_valid}, repair_attempts={repair_attempts}/{max_repair_attempts}")

    if is_valid:
        return "sql_security"

    if repair_enabled and repair_attempts < max_repair_attempts:
        return "repair"

    return END


def route_after_sql_security(state: ChatBIState) -> Literal["permission_check", "__end__"]:
    allowed = state.get("sql_security_allowed", False)
    if allowed:
        return "permission_check"
    return END


def repair_sql_node(state: ChatBIState) -> Dict[str, Any]:
    print(f"  [repair] 修复 SQL (尝试 {state.get('repair_attempts', 0) + 1})...")

    pipeline = state["pipeline"]

    validation = state.get("validation") or {}
    errors = validation.get("errors", [])
    error = errors[0] if errors else "SQL 验证失败"

    schema_context = state.get("schema_context")

    repair_result = pipeline.repair_agent.repair_sql(
        sql=state.get("sql", ""),
        error=error,
        db_name=state.get("primary_database"),
        db_config_name=state.get("db_config_name"),
        schema_context=schema_context
    )

    fixed_sql = repair_result.get("fixed_sql")

    return {
        "sql": fixed_sql,
        "validation": repair_result.get("validation"),
        "is_valid": repair_result.get("is_valid", False),
        "repair_attempts": state.get("repair_attempts", 0) + 1,
        "repair_history": (
            state.get("repair_history", []) + [repair_result]
        ),
        "current_step": "repair"
    }


def permission_check_node(state: ChatBIState) -> Dict[str, Any]:
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    primary_db = state.get("primary_database")

    print(f"  [permission_check] role={role_name} db={primary_db}")

    if not sql:
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_skipped",
        }

    if role_name == "admin":
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_admin",
        }

    try:
        from apps.auth.sql_checker import check as check_sql
        result = check_sql(role_name=role_name, sql=sql, default_db=primary_db)
    except Exception as e:  # noqa: BLE001
        print(f"  [permission_check] 校验异常，放行: {e}")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_error_skip",
        }

    if result.allowed:
        print("  [permission_check] 通过")
        return {
            "permission_ok": True,
            "permission_error": None,
            "permission_details": None,
            "current_step": "permission_check",
        }

    message = result.first_message() or "您没有权限访问该 SQL 涉及的数据"
    print(f"  [permission_check] 拒绝: {message}")
    return {
        "permission_ok": False,
        "permission_error": message,
        "permission_details": [
            {"code": e.code, "message": e.message} for e in result.errors
        ],
        "current_step": "permission_denied",
    }


def row_filter_node(state: ChatBIState) -> Dict[str, Any]:
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    tables = state.get("tables") or []
    primary_db = state.get("primary_database")
    user_id = state.get("user_id")
    dept_id = state.get("dept_id")
    username = state.get("username")

    print(f"  [row_filter] role={role_name} db={primary_db}")

    if not sql:
        return {
            "sql_filtered": None,
            "row_filter_applied": False,
            "current_step": "row_filter_skipped",
        }

    if role_name == "admin":
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_admin",
        }

    user_ctx = {
        "user_id": user_id,
        "dept_id": dept_id,
        "username": username,
    }

    pairs = []
    for t in tables:
        if isinstance(t, dict):
            db = t.get("database") or primary_db
            tbl = t.get("table")
            if tbl:
                pairs.append((db, tbl))

    if not pairs and sql:
        try:
            from apps.auth.sql_parser import parse as parse_sql
            parsed = parse_sql(sql, default_db=primary_db)
            for t in parsed.tables:
                pairs.append((t.db, t.name))
        except Exception:  # noqa: BLE001
            pass

    try:
        from apps.auth.permission_manager import apply_row_filter
        filtered_sql = apply_row_filter(
            role_name=role_name,
            user_ctx=user_ctx,
            sql=sql,
            tables=pairs,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [row_filter] 注入异常，放行: {e}")
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_error_skip",
        }

    if filtered_sql == sql:
        return {
            "sql_filtered": sql,
            "row_filter_applied": False,
            "current_step": "row_filter_none",
        }

    return {
        "sql_filtered": filtered_sql,
        "row_filter_applied": True,
        "current_step": "row_filter",
    }


def route_after_permission_check(state: ChatBIState) -> Literal["row_filter", "__end__"]:
    ok = state.get("permission_ok", True)
    if ok:
        return "row_filter"
    return END


def sql_limit_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.9: 数据量治理（行级过滤后、执行前）。

    - 无分页参数：保持 12.2 行为（自动 LIMIT / 超限拒绝）
    - 有分页参数：用 SQLPagination 标准化，用 SQLLimit.rebuild 精确重建 offset
    """
    print("  [sql_limit] 数据量治理...")

    sql = state.get("sql_filtered") or state.get("sql") or ""
    page = state.get("page")
    page_size = state.get("page_size")

    # ---------------- 分页场景 ----------------
    if page is not None or page_size is not None:
        norm = _sql_pagination.normalize(page, page_size)
        if not norm.valid:
            print(f"  [sql_limit] 分页参数非法: {norm.reason}")
            return {
                "sql_limit_applied": False,
                "sql_limit_code": norm.code.value,
                "sql_limit_reason": norm.reason,
                "sql_limit_value": None,
                "sql_limit_offset": None,
                "sql_limit_was_truncated": False,
                "sql_limit_has_existing": False,
                "sql_limited": None,
                "page_active": False,
                "page_code": norm.code.value,
                "page_reason": norm.reason,
                "error": f"分页参数非法: {norm.reason}",
                "current_step": "sql_limit_page_invalid",
            }

        effective_page = norm.page
        effective_page_size = norm.page_size
        probe_limit = norm.probe_limit

        if probe_limit > _sql_limit.max_limit:
            probe_limit = _sql_limit.max_limit

        result = _sql_limit.rebuild(
            sql,
            limit=probe_limit,
            offset=norm.offset,
        )

        if not result.allowed:
            print(f"  [sql_limit] 分页改写失败: {result.reason}")
            return {
                "sql_limit_applied": False,
                "sql_limit_code": result.code.value,
                "sql_limit_reason": result.reason,
                "sql_limit_value": result.applied_limit,
                "sql_limit_offset": result.applied_offset,
                "sql_limit_was_truncated": False,
                "sql_limit_has_existing": result.has_existing_limit,
                "sql_limited": None,
                "page_active": False,
                "page_code": result.code.value,
                "page_reason": result.reason,
                "error": f"分页改写失败: {result.reason}",
                "current_step": "sql_limit_denied",
            }

        print(f"  [sql_limit] 分页探测: {result.sql[:140]}...")
        return {
            "sql_limited": result.sql,
            "sql_limit_applied": True,
            "sql_limit_code": result.code.value,
            "sql_limit_reason": norm.reason,
            "sql_limit_value": probe_limit,
            "sql_limit_offset": norm.offset,
            "sql_limit_was_truncated": result.was_truncated,
            "sql_limit_has_existing": result.has_existing_limit,
            "page_active": True,
            "page_number": effective_page,
            "page_size": effective_page_size,
            "page_offset": norm.offset,
            "page_code": norm.code.value,
            "page_reason": norm.reason,
            "current_step": "sql_limit",
        }

    # ---------------- 非分页场景 ----------------
    result = _sql_limit.enforce(sql, page=None, page_size=None)

    if not result.allowed:
        print(f"  [sql_limit] 拒绝: {result.reason}")
        return {
            "sql_limit_applied": False,
            "sql_limit_code": result.code.value,
            "sql_limit_reason": result.reason,
            "sql_limit_value": result.applied_limit,
            "sql_limit_offset": result.applied_offset,
            "sql_limit_was_truncated": False,
            "sql_limit_has_existing": result.has_existing_limit,
            "sql_limited": None,
            "page_active": False,
            "error": f"数据量治理未通过: {result.reason}",
            "current_step": "sql_limit_denied",
        }

    print(f"  [sql_limit] 通过: {result.reason}")

    return {
        "sql_limited": result.sql,
        "sql_limit_applied": True,
        "sql_limit_code": result.code.value,
        "sql_limit_reason": result.reason,
        "sql_limit_value": result.applied_limit,
        "sql_limit_offset": result.applied_offset,
        "sql_limit_was_truncated": result.was_truncated,
        "sql_limit_has_existing": result.has_existing_limit,
        "page_active": False,
        "current_step": "sql_limit",
    }


def route_after_sql_limit(state: ChatBIState) -> Literal["sql_performance", "__end__"]:
    """Router: sql_limit_applied → sql_performance；否则 → END"""
    ok = state.get("sql_limit_applied", False)
    if ok:
        print("  [route] sql_limit ok -> sql_performance")
        return "sql_performance"
    print("  [route] sql_limit denied -> END")
    return END


def sql_performance_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 3.95: SQL 性能检测（LIMIT 治理后、执行前）。

    - 默认对 sql_limited 跑 EXPLAIN
    - 支持 state 注入 explain_rows / explain_columns（单元测试用）
    - 存在阻断项 → sql_performance_ok=False + 路由 END
    - 只有告警 → sql_performance_ok=True
    - EXPLAIN 连接 / 执行失败 / 无 db config → 按跳过处理，不阻断主流程
    """
    print("  [sql_performance] SQL 性能检测...")

    sql = state.get("sql_limited") or state.get("sql_filtered") or state.get("sql") or ""
    if not sql:
        return {
            "sql_performance_ok": True,
            "sql_performance_code": "SKIPPED",
            "sql_performance_reason": "SQL 为空，跳过性能检测",
            "sql_performance_blockers": None,
            "sql_performance_warnings": None,
            "current_step": "sql_performance_skipped",
        }

    explain_rows = state.get("sql_performance_explain_rows")
    explain_columns = state.get("sql_performance_explain_columns")

    # 未注入 explain 结果时，连库执行 EXPLAIN
    if explain_rows is None or explain_columns is None:
        pipeline = state["pipeline"]
        config = pipeline.db_manager.get_config(state.get("db_config_name"))
        if not config:
            print("  [sql_performance] 无 db config，跳过性能检测")
            return {
                "sql_performance_ok": True,
                "sql_performance_code": "SKIPPED",
                "sql_performance_reason": "数据库配置未找到，跳过性能检测",
                "sql_performance_blockers": None,
                "sql_performance_warnings": None,
                "current_step": "sql_performance_skipped",
            }

        mysql_service = MySQLService(config, state.get("primary_database"))
        kill_cb = _build_kill_callback(mysql_service)

        connect_result = _sql_timeout.run_connect(
            mysql_service.connect,
            on_timeout=kill_cb,
        )
        if not connect_result.success:
            try:
                mysql_service.close()
            except Exception:  # noqa: BLE001
                pass
            print(f"  [sql_performance] EXPLAIN 连接失败: {connect_result.reason}")
            return {
                "sql_performance_ok": True,
                "sql_performance_code": "SKIPPED",
                "sql_performance_reason": f"EXPLAIN 连接失败: {connect_result.reason}",
                "sql_performance_blockers": None,
                "sql_performance_warnings": None,
                "current_step": "sql_performance_skipped",
            }

        explain_sql = f"EXPLAIN {sql.rstrip(';')}"
        query_result = _sql_timeout.run_query(
            mysql_service.fetch_all,
            explain_sql,
            on_timeout=kill_cb,
        )

        try:
            if query_result.success:
                explain_rows = list(query_result.value or [])
                explain_columns = []
                if explain_rows and mysql_service.cursor:
                    explain_columns = [d[0] for d in mysql_service.cursor.description]
            else:
                explain_rows = None
                explain_columns = None
        finally:
            try:
                mysql_service.close()
            except Exception:  # noqa: BLE001
                pass

        if explain_rows is None or explain_columns is None:
            print("  [sql_performance] EXPLAIN 执行失败，跳过")
            return {
                "sql_performance_ok": True,
                "sql_performance_code": "SKIPPED",
                "sql_performance_reason": "EXPLAIN 执行失败，跳过性能检测",
                "sql_performance_blockers": None,
                "sql_performance_warnings": None,
                "current_step": "sql_performance_skipped",
            }

    explain_columns = explain_columns or []
    result = _sql_performance.analyze(explain_rows, explain_columns, sql=sql)

    blockers = [_finding_to_dict(f) for f in result.blockers]
    warnings = [_finding_to_dict(f) for f in result.warnings]

    if not result.allowed:
        print(f"  [sql_performance] 阻断: {result.reason}")
        return {
            "sql_performance_ok": False,
            "sql_performance_code": result.code.value,
            "sql_performance_reason": result.reason,
            "sql_performance_blockers": blockers,
            "sql_performance_warnings": warnings,
            "error": f"性能检测未通过: {result.reason}",
            "current_step": "sql_performance_denied",
        }

    if warnings:
        print(f"  [sql_performance] 告警 {len(warnings)} 条，放行")
    else:
        print("  [sql_performance] 通过")

    return {
        "sql_performance_ok": True,
        "sql_performance_code": result.code.value,
        "sql_performance_reason": result.reason,
        "sql_performance_blockers": None,
        "sql_performance_warnings": warnings or None,
        "current_step": "sql_performance",
    }


def route_after_sql_performance(state: ChatBIState) -> Literal["execute", "__end__"]:
    """Router: sql_performance_ok → execute；否则 → END"""
    ok = state.get("sql_performance_ok", True)
    if ok:
        print("  [route] sql_performance ok -> execute")
        return "execute"
    print("  [route] sql_performance blocked -> END")
    return END


def execute_sql_node(state: ChatBIState) -> Dict[str, Any]:
    """
    Node 4: 执行 SQL 并返回统一格式的数据集
    """
    if not state.get("execute", False):
        print("  [execute] 跳过执行 (execute=False)")
        return {
            "execution": {"success": True, "skipped": True, "message": "执行已禁用"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_skipped"
        }

    print("  [execute] 执行 SQL...")

    pipeline = state["pipeline"]
    sql = (
        state.get("sql_limited")
        or state.get("sql_filtered")
        or state.get("sql")
        or ""
    )

    if not sql:
        return {
            "execution": {"success": False, "error": "SQL 为空"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    config = pipeline.db_manager.get_config(state.get("db_config_name"))
    if not config:
        return {
            "execution": {"success": False, "error": "数据库配置未找到"},
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "current_step": "execute_failed"
        }

    result_limit = state.get("sql_limit_value") or state.get("result_limit", 100)
    mysql_service = MySQLService(config, state.get("primary_database"))

    connect_timeout = _sql_timeout.connect_timeout
    query_timeout = _sql_timeout.query_timeout
    kill_cb = _build_kill_callback(mysql_service)

    connect_result = _sql_timeout.run_connect(
        mysql_service.connect,
        on_timeout=kill_cb,
    )
    if not connect_result.success:
        print(f"  [execute] 连接失败: {connect_result.reason}")
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass
        return {
            "execution": {
                "success": False,
                "error": connect_result.reason,
                "timeout_code": connect_result.code.value,
            },
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "sql_timeout_applied": True,
            "sql_timeout_code": connect_result.code.value,
            "sql_timeout_reason": connect_result.reason,
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": connect_result.elapsed,
            "current_step": "execute_connect_failed",
        }

    query_result = _sql_timeout.run_query(
        mysql_service.fetch_all,
        sql,
        on_timeout=kill_cb,
    )

    if not query_result.success:
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass

        code = query_result.code.value
        reason = query_result.reason
        print(f"  [execute] 查询失败: {reason}")

        return {
            "execution": {
                "success": False,
                "error": reason,
                "timeout_code": code,
            },
            "result_columns": [],
            "result_rows": [],
            "result_row_count": 0,
            "sql_timeout_applied": True,
            "sql_timeout_code": code,
            "sql_timeout_reason": reason,
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": query_result.elapsed,
            "current_step": "execute_query_failed",
        }

    rows = list(query_result.value or [])
    elapsed = query_result.elapsed

    try:
        columns = []
        if rows and mysql_service.cursor:
            columns = [desc[0] for desc in mysql_service.cursor.description]

        page_active = state.get("page_active", False)
        page_size = state.get("page_size") or 0
        page_has_more = False

        if page_active and page_size > 0:
            page_has_more = len(rows) > page_size
            rows = rows[:page_size]

        result_rows = []
        for row in rows:
            if columns:
                result_rows.append(list(row))
            else:
                result_rows.append(row)

        row_count = len(rows)

        print(
            f"  [execute] 执行成功，返回 {row_count} 行，"
            f"limit={result_limit}，耗时 {elapsed:.3f}s，"
            f"page_active={page_active}, has_more={page_has_more}"
        )

        page_total = None
        compute_total = state.get("compute_total", False)
        if page_active and compute_total:
            base_sql = state.get("sql_filtered") or state.get("sql") or ""
            count_sql = _sql_pagination.build_count_sql(base_sql)
            if count_sql:
                page_total = _try_compute_total(
                    config=config,
                    primary_database=state.get("primary_database"),
                    count_sql=count_sql,
                )
                print(f"  [execute] total={page_total}")

        return {
            "execution": {
                "success": True,
                "row_count": row_count,
                "limit": result_limit,
                "has_more": page_has_more if page_active else state.get("sql_limit_was_truncated", False),
                "elapsed": elapsed,
            },
            "result_columns": columns,
            "result_rows": result_rows,
            "result_row_count": row_count,
            "result_limit": result_limit,
            "page_has_more": page_has_more,
            "page_total": page_total,
            "sql_timeout_applied": False,
            "sql_timeout_code": "OK",
            "sql_timeout_reason": "",
            "sql_timeout_connect": connect_timeout,
            "sql_timeout_query": query_timeout,
            "sql_timeout_elapsed": elapsed,
            "current_step": "execute"
        }
    finally:
        try:
            mysql_service.close()
        except Exception:  # noqa: BLE001
            pass


def _try_compute_total(config, primary_database, count_sql: str):
    """
    用独立连接执行 COUNT(*)，失败返回 None，不抛出。
    """
    count_service = None
    try:
        count_service = MySQLService(config, primary_database)
        count_service.connect()
        row = count_service.fetch_one(count_sql)
        if row:
            return int(row[0])
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"  [execute] COUNT(*) 失败: {e}")
        return None
    finally:
        if count_service is not None:
            try:
                count_service.close()
            except Exception:  # noqa: BLE001
                pass


def mask_result_node(state: ChatBIState) -> Dict[str, Any]:
    role_name = state.get("role_name") or "guest"
    sql = state.get("sql") or ""
    db_name = state.get("primary_database")
    columns = state.get("result_columns") or []
    rows = state.get("result_rows") or []

    print(f"  [mask_result] role={role_name} cols={len(columns)} rows={len(rows)}")

    if not sql or not columns or not rows:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_skipped",
        }

    if role_name == "admin":
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_admin",
        }

    try:
        from apps.auth.data_masker import mask_result_rows
        masked_rows, summary = mask_result_rows(
            role_name=role_name,
            sql=sql,
            db_name=db_name,
            columns=columns,
            rows=rows,
        )
    except Exception as e:  # noqa: BLE001
        print(f"  [mask_result] 脱敏异常，放行: {e}")
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_error_skip",
        }

    if not summary:
        return {
            "mask_applied": False,
            "mask_summary": None,
            "current_step": "mask_none",
        }

    return {
        "result_rows": masked_rows,
        "mask_applied": True,
        "mask_summary": summary,
        "current_step": "mask",
    }


def analyze_result_node(state: ChatBIState) -> Dict[str, Any]:
    analysis_enabled = state.get("analysis_enabled", True)

    if not analysis_enabled:
        return {
            "analysis": None,
            "current_step": "analyze_skipped"
        }

    print("  [analyze_result] 分析查询结果...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    if not result_rows or result_row_count == 0:
        return {
            "analysis": {
                "summary": "查询执行成功，但未返回数据。可能原因：没有符合条件的数据，或查询条件需要调整。",
                "insights": ["查询返回 0 行数据"],
                "full_response": "查询成功，返回 0 行数据。"
            },
            "current_step": "analyze_empty"
        }

    try:
        analysis_agent = ResultAnalysisAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        analysis = analysis_agent.analyze(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count,
            limit=state.get("page_size") or state.get("result_limit", 100),
        )

        return {
            "analysis": analysis,
            "current_step": "analyze"
        }
    except Exception as e:
        print(f"  [analyze_result] 分析失败: {e}")
        try:
            analysis_agent = ResultAnalysisAgent()
            quick_analysis = analysis_agent.analyze_quick(
                question=state.get("question", ""),
                columns=result_columns,
                rows=result_rows,
                row_count=result_row_count,
                limit=state.get("page_size") or state.get("result_limit", 100),
            )
            return {
                "analysis": quick_analysis,
                "current_step": "analyze_quick"
            }
        except Exception as e2:
            return {
                "analysis": {
                    "summary": f"数据已返回（{result_row_count} 行），但分析生成失败。",
                    "insights": [],
                    "full_response": "分析失败。"
                },
                "current_step": "analyze_failed"
            }


def chart_recommendation_node(state: ChatBIState) -> Dict[str, Any]:
    chart_enabled = state.get("chart_enabled", True)

    if not chart_enabled:
        return {
            "chart_recommendation": None,
            "current_step": "chart_skipped"
        }

    print("  [chart_recommendation] 推荐图表...")

    pipeline = state["pipeline"]

    result_rows = state.get("result_rows", [])
    result_columns = state.get("result_columns", [])
    result_row_count = state.get("result_row_count", 0)

    if not result_rows or result_row_count == 0:
        return {
            "chart_recommendation": {
                "chart": {
                    "chart_type": "none",
                    "title": "暂无数据",
                    "x": None,
                    "y": None
                }
            },
            "current_step": "chart_empty"
        }

    try:
        chart_agent = ChartRecommendationAgent(
            llm_provider="deepseek",
            api_key=pipeline.agent.llm.api_key
        )

        chart_result = chart_agent.recommend(
            question=state.get("question", ""),
            sql=state.get("sql", ""),
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )

        return {
            "chart_recommendation": chart_result,
            "current_step": "chart"
        }
    except Exception as e:
        print(f"  [chart_recommendation] 推荐失败: {e}")
        chart_agent = ChartRecommendationAgent()
        quick_result = chart_agent.recommend_quick(
            columns=result_columns,
            rows=result_rows,
            row_count=result_row_count
        )
        return {
            "chart_recommendation": quick_result,
            "current_step": "chart_quick"
        }


def create_workflow() -> StateGraph:
    """
    创建 LangGraph 工作流

    流程:
    START -> generate_sql -> validate
          -> (通过) sql_security
                  -> (ok) permission_check
                          -> (ok) row_filter -> sql_limit -> sql_performance -> execute
                                  -> mask_result -> analyze -> chart -> END
                          -> (deny) END
                  -> (deny) END
          -> (失败) repair -> validate
    """

    workflow = StateGraph(ChatBIState)

    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("sql_security", sql_security_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("permission_check", permission_check_node)
    workflow.add_node("row_filter", row_filter_node)
    workflow.add_node("sql_limit", sql_limit_node)
    workflow.add_node("sql_performance", sql_performance_node)
    workflow.add_node("execute", execute_sql_node)
    workflow.add_node("mask_result", mask_result_node)
    workflow.add_node("analyze", analyze_result_node)
    workflow.add_node("chart", chart_recommendation_node)

    workflow.set_entry_point("generate_sql")

    workflow.add_edge("generate_sql", "validate")

    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {
            "sql_security": "sql_security",
            "repair": "repair",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "sql_security",
        route_after_sql_security,
        {
            "permission_check": "permission_check",
            END: END
        }
    )

    workflow.add_edge("repair", "validate")

    workflow.add_conditional_edges(
        "permission_check",
        route_after_permission_check,
        {
            "row_filter": "row_filter",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "row_filter",
        lambda s: "sql_limit",
        {
            "sql_limit": "sql_limit",
        }
    )

    workflow.add_conditional_edges(
        "sql_limit",
        route_after_sql_limit,
        {
            "sql_performance": "sql_performance",
            END: END
        }
    )

    workflow.add_conditional_edges(
        "sql_performance",
        route_after_sql_performance,
        {
            "execute": "execute",
            END: END
        }
    )

    workflow.add_edge("execute", "mask_result")
    workflow.add_edge("mask_result", "analyze")
    workflow.add_edge("analyze", "chart")
    workflow.add_edge("chart", END)

    return workflow
```



## 六、验收标准

| #    | 验收项           | 通过标准                                                     |
| :--- | :--------------- | :----------------------------------------------------------- |
| 1    | 文件就位         | `sql_performance.py`、`test_sql_performance.py` 存在         |
| 2    | 语法编译         | 5 个文件 `py_compile` 无输出                                 |
| 3    | 12.5 单测        | `14 passed`                                                  |
| 4    | 输入校验         | `explain_rows=None` / 空列 → `EXPLAIN_ERROR`                 |
| 5    | 全表扫描阻断     | `type=ALL` 且 rows ≥ 10000 → `FULL_TABLE_SCAN`，`allowed=False` |
| 6    | 全表扫描告警     | `type=ALL` 且 rows < 10000 → 告警，`allowed=True`            |
| 7    | 无索引告警       | `key=NULL` 且 `type ∉ {ALL, const, system, eq_ref}` → 告警   |
| 8    | filesort 告警    | `Extra` 含 `Using filesort` → 告警                           |
| 9    | temporary 告警   | `Extra` 含 `Using temporary` → 告警                          |
| 10   | 大小写不敏感     | `Extra` 匹配忽略大小写                                       |
| 11   | 阻断优先告警     | 存在阻断项 → `allowed=False`，告警仍写回                     |
| 12   | 缺失列容错       | 部分列缺失不崩                                               |
| 13   | 节点通过         | 无阻断 → `sql_performance_ok=True`，路由 `execute`           |
| 14   | 节点阻断         | 有阻断 → `sql_performance_ok=False`，路由 `END`              |
| 15   | 节点跳过         | 无 db config 且未注入 explain → `SKIPPED`，路由 `execute`    |
| 16   | 工作流节点       | `sql_performance` 在 `sql_limit` 与 `execute` 之间           |
| 17   | 12.1 回归        | `23 passed`                                                  |
| 18   | 12.2 回归        | `15 passed`                                                  |
| 19   | 12.3 回归        | `11 passed`                                                  |
| 20   | 12.4 回归        | `17 passed`                                                  |
| 21   | 组合回归         | `23 + 15 + 11 + 17 + 14 = 80 passed`                         |
| 22   | 与权限链路兼容   | EXPLAIN 基于 `sql_limited`（含 `row_filter` 结果）           |
| 23   | 阈值可配置       | `SQLPerformance(full_scan_block_rows=...)` 生效              |
| 24   | 阶段 12 范围约束 | 不接入审计日志 / 监控告警；不做管理员豁免 UI                 |

## 七、测试步骤

### 步骤 1：文件与字段就位

```bash
cd /data/chatbi

ls -l apps/sql_guard/sql_performance.py
ls -l tests/test_sql_performance.py

grep -n "sql_performance_ok" apps/workflow/state.py
grep -n "_sql_performance" apps/workflow/graph.py
grep -n "sql_performance_node" apps/workflow/graph.py
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m py_compile apps/sql_guard/sql_performance.py
venv/bin/python -m py_compile apps/sql_guard/__init__.py
venv/bin/python -m py_compile tests/test_sql_performance.py
venv/bin/python -m py_compile apps/workflow/state.py
venv/bin/python -m py_compile apps/workflow/graph.py
```

无输出即通过。

### 步骤 3：运行 12.5 全部单元测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_performance.py -v
```

预期：**`14 passed`**。

用例分布：

| 分组                 | 数量 |
| :------------------- | :--- |
| 输入校验             | 2    |
| 通过                 | 1    |
| 全表扫描             | 3    |
| 无索引               | 2    |
| filesort / temporary | 3    |
| 组合                 | 3    |
| 合计                 | 14   |

### 步骤 4：SQLPerformance 手工冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.sql_guard.sql_performance import SQLPerformance, PerformanceCode, Severity

perf = SQLPerformance(full_scan_block_rows=10000)

cols = ["id", "select_type", "table", "partitions", "type",
        "possible_keys", "key", "key_len", "ref", "rows", "filtered", "Extra"]

def row(table="t1", type_="ref", key="idx_a", rows=10, extra=""):
    return [1, "SIMPLE", table, None, type_, None, key, None, None, rows, 100.0, extra]

# 1. 正常
r = perf.analyze([row()], cols)
print("ok:", r.allowed, r.code.value)
assert r.allowed is True
assert r.code == PerformanceCode.OK

# 2. 全表扫描阻断
r = perf.analyze([row(type_="ALL", key=None, rows=100000)], cols)
print("block:", r.allowed, r.code.value)
assert r.allowed is False
assert r.code == PerformanceCode.FULL_TABLE_SCAN
assert r.blockers[0].severity == Severity.BLOCK

# 3. 全表扫描告警
r = perf.analyze([row(type_="ALL", key=None, rows=50)], cols)
print("warn:", r.allowed, r.code.value, "warnings=", len(r.warnings))
assert r.allowed is True
assert any(f.code == PerformanceCode.FULL_TABLE_SCAN for f in r.warnings)

# 4. filesort / temporary
r = perf.analyze([row(extra="Using filesort; Using temporary")], cols)
assert any(f.code == PerformanceCode.FILESORT for f in r.warnings)
assert any(f.code == PerformanceCode.TEMPORARY_TABLE for f in r.warnings)

# 5. 无索引
r = perf.analyze([row(type_="ref", key=None, rows=100)], cols)
assert any(f.code == PerformanceCode.NO_INDEX for f in r.warnings)

print("sql_performance smoke OK")
PY
```

预期最后一行：`sql_performance smoke OK`

### 步骤 5：`sql_performance_node` 通过冒烟（无需真实 DB）

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import sql_performance_node, route_after_sql_performance

cols = ["id", "select_type", "table", "partitions", "type",
        "possible_keys", "key", "key_len", "ref", "rows", "filtered", "Extra"]

# 正常 SQL
state = {
    "sql_limited": "SELECT id FROM users LIMIT 100",
    "sql_performance_explain_rows": [[1, "SIMPLE", "users", None, "ref", None, "idx_id", None, None, 10, 100.0, ""]],
    "sql_performance_explain_columns": cols,
}
out = sql_performance_node(state)
print("ok:", out["sql_performance_ok"], out["sql_performance_code"])
assert out["sql_performance_ok"] is True
assert out["sql_performance_code"] == "OK"
assert route_after_sql_performance({**state, **out}) == "execute"

print("sql_performance node OK")
PY
```

预期最后一行：`sql_performance node OK`

### 步骤 6：`sql_performance_node` 阻断冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import sql_performance_node, route_after_sql_performance

cols = ["id", "select_type", "table", "partitions", "type",
        "possible_keys", "key", "key_len", "ref", "rows", "filtered", "Extra"]

state = {
    "sql_limited": "SELECT id FROM users LIMIT 100",
    "sql_performance_explain_rows": [[1, "SIMPLE", "users", None, "ALL", None, None, None, None, 999999, 100.0, ""]],
    "sql_performance_explain_columns": cols,
}
out = sql_performance_node(state)
print("blocked:", out["sql_performance_ok"], out["sql_performance_code"], out["sql_performance_reason"])
assert out["sql_performance_ok"] is False
assert out["sql_performance_code"] == "FULL_TABLE_SCAN"
assert route_after_sql_performance({**state, **out}) == "__end__"
assert out["sql_performance_blockers"] is not None
assert len(out["sql_performance_blockers"]) >= 1

print("sql_performance blocked OK")
PY
```

预期最后一行：`sql_performance blocked OK`

```bash
  [sql_performance] SQL 性能检测...
  [sql_performance] 阻断: 表 users 全表扫描，预估 999999 行 （阈值 10000）
blocked: False FULL_TABLE_SCAN 表 users 全表扫描，预估 999999 行 （阈值 10000）
  [route] sql_performance blocked -> END
sql_performance blocked OK
```

### 步骤 7：`sql_performance_node` 跳过冒烟（无 db config）

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import sql_performance_node, route_after_sql_performance

class DBM:
    def get_config(self, name):
        return None

class P:
    db_manager = DBM()

state = {
    "pipeline": P(),
    "sql_limited": "SELECT id FROM users LIMIT 100",
    # 不注入 explain，靠 pipeline 走，db config 为空 → 跳过
}
out = sql_performance_node(state)
print("skipped:", out["sql_performance_ok"], out["sql_performance_code"])
assert out["sql_performance_ok"] is True
assert out["sql_performance_code"] == "SKIPPED"
assert route_after_sql_performance({**state, **out}) == "execute"

print("sql_performance skipped OK")
PY
```

预期最后一行：`sql_performance skipped OK`

### 步骤 8：工作流节点接入冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import create_workflow, _sql_performance

wf = create_workflow()
nodes = sorted(wf.nodes.keys())
print("nodes:", nodes)
for n in ["sql_security", "sql_limit", "sql_performance", "row_filter", "execute"]:
    assert n in wf.nodes, f"missing node: {n}"

print("full_scan_block_rows:", _sql_performance.full_scan_block_rows)
assert _sql_performance.full_scan_block_rows == 10000

print("sql_performance node OK")
PY
```

预期最后一行：`sql_performance node OK`

### 步骤 9：回归 12.1 + 12.2 + 12.3 + 12.4 + 12.5

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m pytest \
  tests/test_sql_security.py \
  tests/test_sql_limit.py \
  tests/test_sql_timeout.py \
  tests/test_sql_pagination.py \
  tests/test_sql_performance.py -v
```

预期：

```
23 + 15 + 11 + 17 + 14 = 80 passed
```

### 步骤 10：服务启动冒烟

```bash
cd /data/chatbi
bash scripts/start_server.sh
```

另开终端：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```

预期非 500，日志不出现 `ImportError` / `ModuleNotFoundError`。确认后 `Ctrl+C` 停止。

# 阶段 12.6 完整实施文档：Workflow 集成

## 一、目标

1. 固化阶段 12 正式链路图，明确每个节点的输入、输出、下一步。
2. 固化路由函数清单：函数名、返回字面量、`END` 常量、对应节点。
3. 固化错误传递规则：每类拒绝 / 阻断 / 失败由哪个节点写入、写入哪个字段、是否终止链路。
4. 固化节点契约表：每个节点读写哪些 state 字段，前后依赖。
5. 新增 `tests/test_sql_guard_integration.py`：端到端集成测试，不依赖真实数据库。
6. 不修改 12.1～12.5 已验收的核心逻辑；如发现链路冗余，本阶段只记录，不重构。

## 二、前置条件

- 阶段 12.1～12.5 已验收通过：
  - `tests/test_sql_security.py` 23 passed
  - `tests/test_sql_limit.py` 15 passed
  - `tests/test_sql_timeout.py` 11 passed
  - `tests/test_sql_pagination.py` 17 passed
  - `tests/test_sql_performance.py` 14 passed
  - 合计 80 passed
- `apps/workflow/graph.py` 已含 `sql_security`、`sql_limit`、`sql_performance` 节点。
- `apps/workflow/state.py` 已含 `sql_security_*`、`sql_limit_*`、`sql_timeout_*`、`page_*`、`sql_performance_*` 字段。
- `venv/bin/python` Python 3.10.13。

------

## 三、关键任务

1. 固化链路图（见第五部分）。
2. 固化路由函数清单（见第六部分）。
3. 固化错误传递规则（见第七部分）。
4. 固化节点契约表（见第八部分）。
5. 新增 `tests/test_sql_guard_integration.py`，覆盖节点顺序、路由、错误字段。
6. 运行集成测试并验收。

------

## 四、交付物列表

### 新增文件

| 编号     | 文件                                  | 功能点                     |
| :------- | :------------------------------------ | :------------------------- |
| D12.6-01 | `tests/test_sql_guard_integration.py` | 阶段 12 链路端到端集成测试 |



## 五、阶段 12 正式链路图

```plain
START
  │
  ▼
generate_sql
  │
  ▼
validate ───────(失败)──────► repair ──────► validate
  │
  │(通过)
  ▼
sql_security ───(拒绝)──────► END
  │
  │(通过)
  ▼
permission_check ──(拒绝)──► END
  │
  │(通过)
  ▼
row_filter
  │
  ▼
sql_limit ──────(拒绝)──────► END
  │
  │(通过)
  ▼
sql_performance ─(阻断)────► END
  │
  │(通过 / 告警 / 跳过)
  ▼
execute ────────(连接失败)──► END
  │              (查询失败)──► END
  │
  │(成功)
  ▼
mask_result
  │
  ▼
analyze
  │
  ▼
chart
  │
  ▼
END
```

### 链路顺序文字版

```
validate → sql_security → permission_check → row_filter → sql_limit → sql_performance → execute → mask_result → analyze → chart → END
```

阶段 11 原有链路：

```
validate → permission_check → row_filter → execute → mask_result → analyze → chart → END
```



阶段 12 相比阶段 11 新增节点：

| 节点               | 阶段        | 位置                                   |
| :----------------- | :---------- | :------------------------------------- |
| `sql_security`     | 12.1        | `validate` 与 `permission_check` 之间  |
| `sql_limit`        | 12.2 / 12.4 | `row_filter` 与 `sql_performance` 之间 |
| `sql_performance`  | 12.5        | `sql_limit` 与 `execute` 之间          |
| `sql_timeout` 逻辑 | 12.3        | `execute` 节点内部，不是独立节点       |

------

## 六、路由函数清单

| 路由函数                       | 输入判定                     | 返回字面量           | 下一步             | `END` 常量 |
| :----------------------------- | :--------------------------- | :------------------- | :----------------- | :--------- |
| `route_after_validation`       | `is_valid=True`              | `"sql_security"`     | `sql_security`     | `END`      |
|                                | `is_valid=False` 且可修复    | `"repair"`           | `repair`           | —          |
|                                | `is_valid=False` 且不可修复  | `END`                | 终止               | `END`      |
| `route_after_sql_security`     | `sql_security_allowed=True`  | `"permission_check"` | `permission_check` | `END`      |
|                                | `sql_security_allowed=False` | `END`                | 终止               | `END`      |
| `route_after_permission_check` | `permission_ok=True`         | `"row_filter"`       | `row_filter`       | `END`      |
|                                | `permission_ok=False`        | `END`                | 终止               | `END`      |
| `row_filter` 后继边            | `lambda s: "sql_limit"`      | `"sql_limit"`        | `sql_limit`        | —          |
| `route_after_sql_limit`        | `sql_limit_applied=True`     | `"sql_performance"`  | `sql_performance`  | `END`      |
|                                | `sql_limit_applied=False`    | `END`                | 终止               | `END`      |
| `route_after_sql_performance`  | `sql_performance_ok=True`    | `"execute"`          | `execute`          | `END`      |
|                                | `sql_performance_ok=False`   | `END`                | 终止               | `END`      |

### 节点注册表

| 节点名             | 节点函数                    | 阶段        |
| :----------------- | :-------------------------- | :---------- |
| `generate_sql`     | `generate_sql_node`         | 4           |
| `validate`         | `validate_sql_node`         | 5           |
| `sql_security`     | `sql_security_node`         | 12.1        |
| `repair`           | `repair_sql_node`           | 5           |
| `permission_check` | `permission_check_node`     | 6           |
| `row_filter`       | `row_filter_node`           | 9           |
| `sql_limit`        | `sql_limit_node`            | 12.2 / 12.4 |
| `sql_performance`  | `sql_performance_node`      | 12.5        |
| `execute`          | `execute_sql_node`          | 4 / 12.3    |
| `mask_result`      | `mask_result_node`          | 7           |
| `analyze`          | `analyze_result_node`       | 7           |
| `chart`            | `chart_recommendation_node` | 8           |

### 边清单

| 起点               | 类型                    | 终点 / 路由函数                                              |
| :----------------- | :---------------------- | :----------------------------------------------------------- |
| `generate_sql`     | `add_edge`              | `validate`                                                   |
| `validate`         | `add_conditional_edges` | `route_after_validation` → `sql_security` / `repair` / `END` |
| `sql_security`     | `add_conditional_edges` | `route_after_sql_security` → `permission_check` / `END`      |
| `repair`           | `add_edge`              | `validate`                                                   |
| `permission_check` | `add_conditional_edges` | `route_after_permission_check` → `row_filter` / `END`        |
| `row_filter`       | `add_conditional_edges` | `lambda s: "sql_limit"` → `sql_limit`                        |
| `sql_limit`        | `add_conditional_edges` | `route_after_sql_limit` → `sql_performance` / `END`          |
| `sql_performance`  | `add_conditional_edges` | `route_after_sql_performance` → `execute` / `END`            |
| `execute`          | `add_edge`              | `mask_result`                                                |
| `mask_result`      | `add_edge`              | `analyze`                                                    |
| `analyze`          | `add_edge`              | `chart`                                                      |
| `chart`            | `add_edge`              | `END`                                                        |

## 七、错误传递规则清单

### 7.1 拒绝 / 阻断 / 失败来源与字段

| 来源节点                    | 触发条件                       | 写入字段                                                     | 是否终止 | `error` 前缀         |
| :-------------------------- | :----------------------------- | :----------------------------------------------------------- | :------- | :------------------- |
| `sql_security`              | SQL 安全检查未通过             | `sql_security_allowed=False`、`sql_security_code`、`sql_security_reason`、`error` | 是       | `SQL安全校验未通过:` |
| `sql_limit`（分页参数非法） | `SQLPagination.normalize` 失败 | `sql_limit_applied=False`、`sql_limit_code`、`sql_limit_reason`、`page_active=False`、`page_code`、`page_reason`、`error` | 是       | `分页参数非法:`      |
| `sql_limit`（分页改写失败） | `SQLLimit.rebuild` 失败        | `sql_limit_applied=False`、`sql_limit_code`、`sql_limit_reason`、`page_active=False`、`page_code`、`page_reason`、`error` | 是       | `分页改写失败:`      |
| `sql_limit`（非分页超限）   | `SQLLimit.enforce` 返回不允许  | `sql_limit_applied=False`、`sql_limit_code`、`sql_limit_reason`、`page_active=False`、`error` | 是       | `数据量治理未通过:`  |
| `sql_performance`           | EXPLAIN 检测出阻断项           | `sql_performance_ok=False`、`sql_performance_code`、`sql_performance_reason`、`sql_performance_blockers`、`error` | 是       | `性能检测未通过:`    |
| `execute`（连接失败）       | 连接超时 / 错误                | `execution.success=False`、`execution.error`、`execution.timeout_code`、`sql_timeout_applied=True`、`sql_timeout_code`、`sql_timeout_reason`、`sql_timeout_elapsed` | 是       | —                    |
| `execute`（查询失败）       | 查询超时 / 错误                | `execution.success=False`、`execution.error`、`execution.timeout_code`、`sql_timeout_applied=True`、`sql_timeout_code`、`sql_timeout_reason`、`sql_timeout_elapsed` | 是       | —                    |

### 7.2 软告警来源

| 来源节点          | 触发条件                    | 写入字段                                                     | 是否终止 |
| :---------------- | :-------------------------- | :----------------------------------------------------------- | :------- |
| `sql_performance` | EXPLAIN 仅检测出告警项      | `sql_performance_ok=True`、`sql_performance_code="OK"`、`sql_performance_warnings` | 否       |
| `sql_performance` | 无 db config / EXPLAIN 失败 | `sql_performance_ok=True`、`sql_performance_code="SKIPPED"`  | 否       |

### 7.3 `error` 字段语义

| 场景              | `error` 字段写入方                               |
| :---------------- | :----------------------------------------------- |
| SQL 安全拒绝      | `sql_security_node`                              |
| 分页参数非法      | `sql_limit_node`                                 |
| 分页改写失败      | `sql_limit_node`                                 |
| 非分页 LIMIT 超限 | `sql_limit_node`                                 |
| 性能阻断          | `sql_performance_node`                           |
| 连接 / 查询失败   | 不写 `error`，写 `execution.error`，由上层格式化 |

约定：`error` 字段用于**流程级中断原因**；`execution.error` 用于**执行层错误**。两者不混用。

## 八、节点契约表

| 节点               | 读取 state                                                   | 写入 state                                                   | 下游                              |
| :----------------- | :----------------------------------------------------------- | :----------------------------------------------------------- | :-------------------------------- |
| `generate_sql`     | `question`、`top_k`、`previous_sql`、`current_intent`、`role_name` | `sql`、`sql_raw`、`tables`、`databases`、`primary_database`、`schema_context`、`model`、`usage`、`current_step` | `validate`                        |
| `validate`         | `sql`、`primary_database`、`execute`、`db_config_name`       | `validation`、`is_valid`、`current_step`                     | `sql_security` / `repair` / `END` |
| `sql_security`     | `sql`                                                        | `sql_security_allowed`、`sql_security_code`、`sql_security_reason`、`sql_security_normalized_sql`、`sql`、`error`、`current_step` | `permission_check` / `END`        |
| `repair`           | `sql`、`validation`、`primary_database`、`db_config_name`、`schema_context` | `sql`、`validation`、`is_valid`、`repair_attempts`、`repair_history`、`current_step` | `validate`                        |
| `permission_check` | `role_name`、`sql`、`primary_database`                       | `permission_ok`、`permission_error`、`permission_details`、`current_step` | `row_filter` / `END`              |
| `row_filter`       | `role_name`、`sql`、`tables`、`primary_database`、`user_id`、`dept_id`、`username` | `sql_filtered`、`row_filter_applied`、`current_step`         | `sql_limit`                       |
| `sql_limit`        | `sql_filtered`、`sql`、`page`、`page_size`                   | `sql_limited`、`sql_limit_applied`、`sql_limit_code`、`sql_limit_reason`、`sql_limit_value`、`sql_limit_offset`、`sql_limit_was_truncated`、`sql_limit_has_existing`、`page_active`、`page_number`、`page_size`、`page_offset`、`page_code`、`page_reason`、`error`、`current_step` | `sql_performance` / `END`         |
| `sql_performance`  | `sql_limited`、`sql_filtered`、`sql`、`pipeline`、`db_config_name`、`primary_database`、`sql_performance_explain_rows`、`sql_performance_explain_columns` | `sql_performance_ok`、`sql_performance_code`、`sql_performance_reason`、`sql_performance_blockers`、`sql_performance_warnings`、`error`、`current_step` | `execute` / `END`                 |
| `execute`          | `execute`、`sql_limited`、`sql_filtered`、`sql`、`pipeline`、`db_config_name`、`primary_database`、`sql_limit_value`、`result_limit`、`page_active`、`page_size`、`compute_total`、`sql_limit_was_truncated` | `execution`、`result_columns`、`result_rows`、`result_row_count`、`result_limit`、`page_has_more`、`page_total`、`sql_timeout_*`、`current_step` | `mask_result`                     |
| `mask_result`      | `role_name`、`sql`、`primary_database`、`result_columns`、`result_rows` | `result_rows`、`mask_applied`、`mask_summary`、`current_step` | `analyze`                         |
| `analyze`          | `analysis_enabled`、`pipeline`、`question`、`sql`、`result_columns`、`result_rows`、`result_row_count`、`page_size`、`result_limit` | `analysis`、`current_step`                                   | `chart`                           |
| `chart`            | `chart_enabled`、`pipeline`、`question`、`sql`、`result_columns`、`result_rows`、`result_row_count` | `chart_recommendation`、`current_step`                       | `END`                             |



## 九、新增文件全部内容

### 新增`tests/test_sql_guard_integration.py`

```python
"""
阶段 12 链路端到端集成测试。

不依赖真实数据库：
- 已通过 sql_performance 支持注入 explain_rows / explain_columns
- execute 使用 Fake MySQLService

覆盖范围：
- 节点注册与顺序
- 路由函数返回值
- 拒绝 / 阻断 / 失败是否终止链路
- error 字段是否按契约写入
"""

import time

import pytest

from apps.workflow.graph import (
    create_workflow,
    route_after_validation,
    route_after_sql_security,
    route_after_permission_check,
    route_after_sql_limit,
    route_after_sql_performance,
    sql_security_node,
    sql_limit_node,
    sql_performance_node,
    execute_sql_node,
)


EXPLAIN_COLUMNS = [
    "id", "select_type", "table", "partitions", "type",
    "possible_keys", "key", "key_len", "ref", "rows", "filtered", "Extra",
]


def _explain_row(table="users", type_="ref", key="idx_id", rows=10, extra=""):
    return [
        1, "SIMPLE", table, None, type_,
        None, key, None, None, rows, 100.0, extra,
    ]


class _FakeCursor:
    description = [("id",), ("name",)]


class _FakeMySQLService:
    def __init__(self, config, db_name=None):
        self.cursor = _FakeCursor()
        self._rows = [(i, f"u{i}") for i in range(3)]

    def connect(self):
        return None

    def fetch_all(self, sql):
        return list(self._rows)

    def fetch_one(self, sql):
        return (3,)

    def kill_current_query(self):
        return True

    def close(self):
        return None


class _FakeDBManager:
    def get_config(self, name):
        return {"host": "fake"}


class _FakePipeline:
    db_manager = _FakeDBManager()


# ---------------- 节点注册与顺序 ----------------

def test_workflow_nodes_registered():
    wf = create_workflow()
    for n in [
        "generate_sql", "validate", "sql_security",
        "repair", "permission_check", "row_filter",
        "sql_limit", "sql_performance", "execute",
        "mask_result", "analyze", "chart",
    ]:
        assert n in wf.nodes, f"missing node: {n}"


# ---------------- 路由函数 ----------------

def test_route_after_validation_pass():
    assert route_after_validation({"is_valid": True}) == "sql_security"


def test_route_after_validation_repair():
    state = {"is_valid": False, "repair_enabled": True, "repair_attempts": 0, "max_repair_attempts": 3}
    assert route_after_validation(state) == "repair"


def test_route_after_validation_end():
    state = {"is_valid": False, "repair_enabled": False}
    assert route_after_validation(state) == "__end__"


def test_route_after_sql_security_pass():
    assert route_after_sql_security({"sql_security_allowed": True}) == "permission_check"


def test_route_after_sql_security_deny():
    assert route_after_sql_security({"sql_security_allowed": False}) == "__end__"


def test_route_after_permission_check_pass():
    assert route_after_permission_check({"permission_ok": True}) == "row_filter"


def test_route_after_permission_check_deny():
    assert route_after_permission_check({"permission_ok": False}) == "__end__"


def test_route_after_sql_limit_pass():
    assert route_after_sql_limit({"sql_limit_applied": True}) == "sql_performance"


def test_route_after_sql_limit_deny():
    assert route_after_sql_limit({"sql_limit_applied": False}) == "__end__"


def test_route_after_sql_performance_pass():
    assert route_after_sql_performance({"sql_performance_ok": True}) == "execute"


def test_route_after_sql_performance_block():
    assert route_after_sql_performance({"sql_performance_ok": False}) == "__end__"


# ---------------- 拒绝传递：sql_security ----------------

def test_sql_security_deny_stops_chain():
    out = sql_security_node({"sql": "DROP TABLE users"})
    assert out["sql_security_allowed"] is False
    assert out["sql_security_code"] == "NOT_SELECT"
    assert out["error"].startswith("SQL安全校验未通过: ")
    assert route_after_sql_security({**out}) == "__end__"


def test_sql_security_pass_allows_chain():
    out = sql_security_node({"sql": "SELECT id FROM users LIMIT 10"})
    assert out["sql_security_allowed"] is True
    assert route_after_sql_security({**out}) == "permission_check"


# ---------------- 拒绝传递：sql_limit ----------------

def test_sql_limit_non_pagination_exceeded_stops_chain():
    out = sql_limit_node({"sql_filtered": "SELECT id FROM users LIMIT 99999"})
    assert out["sql_limit_applied"] is False
    assert out["sql_limit_code"] == "LIMIT_EXCEEDED"
    assert out["error"].startswith("数据量治理未通过: ")
    assert route_after_sql_limit({**out}) == "__end__"


def test_sql_limit_pagination_invalid_stops_chain():
    out = sql_limit_node({
        "sql_filtered": "SELECT id FROM users",
        "page": 1,
        "page_size": 99999,
    })
    assert out["sql_limit_applied"] is False
    assert out["sql_limit_code"] == "PAGE_SIZE_EXCEEDED"
    assert out["page_active"] is False
    assert out["error"].startswith("分页参数非法: ")
    assert route_after_sql_limit({**out}) == "__end__"


def test_sql_limit_pagination_pass_rewrites_sql():
    out = sql_limit_node({
        "sql_filtered": "SELECT id FROM users",
        "page": 2,
        "page_size": 20,
    })
    assert out["sql_limit_applied"] is True
    assert out["page_active"] is True
    assert out["page_offset"] == 20
    assert out["sql_limit_value"] == 21
    assert out["sql_limited"].lower().endswith("limit 21 offset 20")
    assert route_after_sql_limit({**out}) == "sql_performance"


def test_sql_limit_auto_limit_pass():
    out = sql_limit_node({"sql_filtered": "SELECT id FROM users"})
    assert out["sql_limit_applied"] is True
    assert out["page_active"] is False
    assert out["sql_limited"].lower().endswith("limit 100")
    assert route_after_sql_limit({**out}) == "sql_performance"


# ---------------- 阻断传递：sql_performance ----------------

def test_sql_performance_block_stops_chain():
    state = {
        "sql_limited": "SELECT id FROM users LIMIT 100",
        "sql_performance_explain_rows": [
            _explain_row(type_="ALL", key=None, rows=999999)
        ],
        "sql_performance_explain_columns": EXPLAIN_COLUMNS,
    }
    out = sql_performance_node(state)
    assert out["sql_performance_ok"] is False
    assert out["sql_performance_code"] == "FULL_TABLE_SCAN"
    assert out["sql_performance_blockers"]
    assert out["error"].startswith("性能检测未通过: ")
    assert route_after_sql_performance({**out}) == "__end__"


def test_sql_performance_warn_allows_chain():
    state = {
        "sql_limited": "SELECT id FROM users LIMIT 100",
        "sql_performance_explain_rows": [
            _explain_row(type_="ALL", key=None, rows=50, extra="Using filesort")
        ],
        "sql_performance_explain_columns": EXPLAIN_COLUMNS,
    }
    out = sql_performance_node(state)
    assert out["sql_performance_ok"] is True
    assert out["sql_performance_warnings"]
    assert route_after_sql_performance({**out}) == "execute"


def test_sql_performance_skip_allows_chain():
    """
    无 db config → 走“跳过性能检测”分支，允许继续到 execute。

    注意：这里必须用一个真的返回 None 的 db_manager，
    不能用 _FakeDBManager（它返回 {"host": "fake"}，会走到真实 MySQLService 构造）。
    """

    class _NoConfigDBManager:
        def get_config(self, name):
            return None

    class _NoConfigPipeline:
        db_manager = _NoConfigDBManager()

    state = {
        "pipeline": _NoConfigPipeline(),
        "sql_limited": "SELECT id FROM users LIMIT 100",
    }
    out = sql_performance_node(state)
    assert out["sql_performance_ok"] is True
    assert out["sql_performance_code"] == "SKIPPED"
    assert route_after_sql_performance({**out}) == "execute"


# ---------------- execute 成功与失败 ----------------

def test_execute_success_with_fake_mysql(monkeypatch):
    import apps.workflow.graph as g
    monkeypatch.setattr(g, "MySQLService", _FakeMySQLService)

    out = execute_sql_node({
        "pipeline": _FakePipeline(),
        "execute": True,
        "sql_limited": "SELECT id, name FROM users LIMIT 100",
        "sql_limit_value": 100,
        "sql_limit_was_truncated": False,
        "primary_database": "testdb",
    })
    assert out["execution"]["success"] is True
    assert out["result_row_count"] == 3
    assert out["sql_timeout_code"] == "OK"
    assert out["current_step"] == "execute"


def test_execute_query_timeout(monkeypatch):
    import apps.workflow.graph as g

    class SlowMySQLService(_FakeMySQLService):
        def fetch_all(self, sql):
            time.sleep(2.0)
            return []

    monkeypatch.setattr(g, "MySQLService", SlowMySQLService)
    old_query_timeout = g._sql_timeout.query_timeout
    g._sql_timeout.query_timeout = 1
    try:
        out = execute_sql_node({
            "pipeline": _FakePipeline(),
            "execute": True,
            "sql_limited": "SELECT id FROM users LIMIT 100",
            "sql_limit_value": 100,
            "primary_database": "testdb",
        })
        assert out["execution"]["success"] is False
        assert out["sql_timeout_code"] == "QUERY_TIMEOUT"
        assert out["current_step"] == "execute_query_failed"
    finally:
        g._sql_timeout.query_timeout = old_query_timeout


# ---------------- 全链路通过（节点串联，不走图执行） ----------------

def test_full_chain_pass_with_injected_explain(monkeypatch):
    """
    手动串联 sql_security → sql_limit → sql_performance → execute 节点，
    验证全链路在“通过”路径上能顺利走完，且错误字段保持空 / OK。
    """
    import apps.workflow.graph as g
    monkeypatch.setattr(g, "MySQLService", _FakeMySQLService)

    # 1. sql_security
    s1 = sql_security_node({"sql": "SELECT id, name FROM users"})
    assert s1["sql_security_allowed"] is True
    assert route_after_sql_security({**s1}) == "permission_check"

    # 2. row_filter 假设不改写（admin 或无条件）
    sql_filtered = s1["sql"]

    # 3. sql_limit
    s2 = sql_limit_node({"sql_filtered": sql_filtered})
    assert s2["sql_limit_applied"] is True
    assert route_after_sql_limit({**s2}) == "sql_performance"

    # 4. sql_performance：注入良性 explain
    s3 = sql_performance_node({
        "sql_limited": s2["sql_limited"],
        "sql_performance_explain_rows": [_explain_row()],
        "sql_performance_explain_columns": EXPLAIN_COLUMNS,
    })
    assert s3["sql_performance_ok"] is True
    assert route_after_sql_performance({**s3}) == "execute"

    # 5. execute
    s4 = execute_sql_node({
        "pipeline": _FakePipeline(),
        "execute": True,
        "sql_limited": s2["sql_limited"],
        "sql_limit_value": s2["sql_limit_value"],
        "sql_limit_was_truncated": s2["sql_limit_was_truncated"],
        "primary_database": "testdb",
    })
    assert s4["execution"]["success"] is True
    assert s4["sql_timeout_code"] == "OK"


# ---------------- 全链路拒绝（节点串联） ----------------

def test_full_chain_stops_at_sql_security():
    s1 = sql_security_node({"sql": "DELETE FROM users"})
    assert s1["sql_security_allowed"] is False
    assert route_after_sql_security({**s1}) == "__end__"


def test_full_chain_stops_at_sql_limit():
    s1 = sql_security_node({"sql": "SELECT id FROM users LIMIT 99999"})
    assert s1["sql_security_allowed"] is True

    s2 = sql_limit_node({"sql_filtered": s1["sql"]})
    assert s2["sql_limit_applied"] is False
    assert s2["sql_limit_code"] == "LIMIT_EXCEEDED"
    assert route_after_sql_limit({**s2}) == "__end__"


def test_full_chain_stops_at_sql_performance():
    s1 = sql_security_node({"sql": "SELECT id FROM users"})
    s2 = sql_limit_node({"sql_filtered": s1["sql"]})
    s3 = sql_performance_node({
        "sql_limited": s2["sql_limited"],
        "sql_performance_explain_rows": [
            _explain_row(type_="ALL", key=None, rows=999999)
        ],
        "sql_performance_explain_columns": EXPLAIN_COLUMNS,
    })
    assert s3["sql_performance_ok"] is False
    assert route_after_sql_performance({**s3}) == "__end__"
```



## 十、验收标准

| #    | 验收项                         | 通过标准                                                     |
| :--- | :----------------------------- | :----------------------------------------------------------- |
| 1    | 文件就位                       | `tests/test_sql_guard_integration.py` 存在                   |
| 2    | 语法编译                       | `py_compile` 无输出                                          |
| 3    | 12.6 集成测试                  | 收集并全部通过（预期 27 条，以实际为准）                     |
| 4    | 节点注册                       | 12 个节点全部存在                                            |
| 5    | `route_after_validation`       | `True` → `sql_security`；失败且可修复 → `repair`；否则 `END` |
| 6    | `route_after_sql_security`     | `True` → `permission_check`；`False` → `END`                 |
| 7    | `route_after_permission_check` | `True` → `row_filter`；`False` → `END`                       |
| 8    | `route_after_sql_limit`        | `True` → `sql_performance`；`False` → `END`                  |
| 9    | `route_after_sql_performance`  | `True` → `execute`；`False` → `END`                          |
| 10   | sql_security 拒绝              | `error` 前缀 `SQL安全校验未通过:`                            |
| 11   | sql_limit 非分页超限           | `error` 前缀 `数据量治理未通过:`                             |
| 12   | sql_limit 分页非法             | `error` 前缀 `分页参数非法:`，`page_active=False`            |
| 13   | sql_performance 阻断           | `error` 前缀 `性能检测未通过:`，`blockers` 非空              |
| 14   | sql_performance 告警           | `sql_performance_ok=True`，`warnings` 非空                   |
| 15   | sql_performance 跳过           | `sql_performance_ok=True`，`code=SKIPPED`                    |
| 16   | execute 成功                   | `execution.success=True`，`sql_timeout_code=OK`              |
| 17   | execute 查询超时               | `execution.success=False`，`sql_timeout_code=QUERY_TIMEOUT`  |
| 18   | 全链路通过                     | security → limit → performance → execute 串联全部通过        |
| 19   | 全链路拒绝                     | 在 security / limit / performance 任一节点终止               |
| 20   | 12.1 回归                      | `23 passed`                                                  |
| 21   | 12.2 回归                      | `15 passed`                                                  |
| 22   | 12.3 回归                      | `11 passed`                                                  |
| 23   | 12.4 回归                      | `17 passed`                                                  |
| 24   | 12.5 回归                      | `14 passed`                                                  |
| 25   | 阶段 12 全量回归               | `80 + 12.6 测试数` 全部通过                                  |
| 26   | 链路结构                       | 12 节点全部注册，节点顺序与第五部分链路图一致                |
| 27   | 阶段 12 范围                   | 不引入审计日志、监控告警、缓存、Redis                        |



## 十一、测试步骤

### 步骤 1：文件就位

```bash
cd /data/chatbi
ls -l tests/test_sql_guard_integration.py
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m py_compile tests/test_sql_guard_integration.py
```

无输出即通过。

### 步骤 3：运行 12.6 集成测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_guard_integration.py -v
```

预期：`27 passed`。

用例分布：

| 分组                               | 数量 |
| :--------------------------------- | :--- |
| 节点注册                           | 1    |
| 路由函数                           | 11   |
| sql_security 拒绝 / 通过           | 2    |
| sql_limit 拒绝 / 通过              | 4    |
| sql_performance 阻断 / 告警 / 跳过 | 3    |
| execute 成功 / 超时                | 2    |
| 全链路通过                         | 1    |
| 全链路拒绝                         | 3    |
| 合计                               | 27   |

若实际收集数量与上表不同，以实际输出为准，不要改动测试内容。

### 步骤 4：回归 12.1～12.5

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest \
  tests/test_sql_security.py \
  tests/test_sql_limit.py \
  tests/test_sql_timeout.py \
  tests/test_sql_pagination.py \
  tests/test_sql_performance.py -v
```

预期：`23 + 15 + 11 + 17 + 14 = 80 passed`。

### 步骤 5：阶段 12 全量回归

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest \
  tests/test_sql_security.py \
  tests/test_sql_limit.py \
  tests/test_sql_timeout.py \
  tests/test_sql_pagination.py \
  tests/test_sql_performance.py \
  tests/test_sql_guard_integration.py -v
```

预期：`80 + 27 = 107 passed`。

### 步骤 6：链路结构冒烟

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python - <<'PY'
from apps.workflow.graph import create_workflow

wf = create_workflow()
expected = [
    "generate_sql", "validate", "sql_security",
    "repair", "permission_check", "row_filter",
    "sql_limit", "sql_performance", "execute",
    "mask_result", "analyze", "chart",
]
for n in expected:
    assert n in wf.nodes, f"missing: {n}"

print("all nodes present:", len(expected))
print("workflow structure OK")
PY
```

预期最后一行：`workflow structure OK`。

### 步骤 7：服务启动冒烟

```bash
cd /data/chatbi
bash scripts/start_server.sh
```

另开终端：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```

预期非 500，日志不出现 `ImportError` / `ModuleNotFoundError`。确认后 `Ctrl+C` 停止。



## 十二、阶段 12 收官说明

### 已交付子阶段

| 子阶段 | 主题           | 主要交付                                                     |
| :----- | :------------- | :----------------------------------------------------------- |
| 12.1   | SQL 安全基线   | `apps/sql_guard/sql_security.py`                             |
| 12.2   | 查询数据量治理 | `apps/sql_guard/sql_limit.py`                                |
| 12.3   | 查询超时       | `apps/sql_guard/sql_timeout.py` + `mysql_service.py` 超时配置 + `kill_current_query` |
| 12.4   | 分页           | `apps/sql_guard/sql_pagination.py` + `sql_limit.rebuild`     |
| 12.5   | SQL 性能治理   | `apps/sql_guard/sql_performance.py`                          |
| 12.6   | Workflow 集成  | `tests/test_sql_guard_integration.py` + 链路图 + 路由 / 错误 / 契约清单 |

### 阶段 12 未做

| #    | 未做项                        | 归属    |
| :--- | :---------------------------- | :------ |
| 1    | 审计日志                      | 阶段 14 |
| 2    | 监控告警                      | 阶段 14 |
| 3    | 缓存 / Redis                  | 阶段 15 |
| 4    | 管理员豁免 UI                 | 阶段 13 |
| 5    | 前端分页 UI                   | 阶段 13 |
| 6    | 角色管理 / 权限配置 UI        | 阶段 13 |
| 7    | 生产部署 / Nginx / Supervisor | 阶段 15 |

# 阶段 12.7 完整实施文档：全链路测试

## 一、目标

补齐 12.6 集成测试未覆盖的 8 项需求：

| #    | 缺口项                                                       | 归属                           |
| :--- | :----------------------------------------------------------- | :----------------------------- |
| 1    | 超大结果集不拉全量                                           | 新增专项                       |
| 2    | 分页 total 全链路                                            | 新增专项                       |
| 3    | 多轮对话下上下文改写后的 SQL 仍经过安全治理                  | 新增专项                       |
| 4    | 与阶段 11 权限组合：无权限表 / 列 / 行过滤后，LIMIT 和分页仍正确 | 新增专项                       |
| 5    | 流式权限拒绝：HTTP 200 + SSE `error` + 终止                  | 新增契约测试                   |
| 6    | 同步 `/chat` 中途禁用：节点间 status 校验后中断              | 新增契约测试                   |
| 7    | 角色降级历史结果：按当前权限重新脱敏                         | 新增契约测试                   |
| 8    | 回归覆盖：安全 SQL / 危险 SQL / 多语句 / 注释绕过 / 危险函数 / 无 LIMIT 加 LIMIT / 超 LIMIT 拒绝 / 查询超时 | 由 12.1～12.6 回归保证，不重复 |

12.7 完成后，阶段 12 的全部需求都有对应测试。

------

## 二、前置条件

- 阶段 12.1～12.6 已验收通过：
  - `tests/test_sql_security.py` 23 passed
  - `tests/test_sql_limit.py` 15 passed
  - `tests/test_sql_timeout.py` 11 passed
  - `tests/test_sql_pagination.py` 17 passed
  - `tests/test_sql_performance.py` 14 passed
  - `tests/test_sql_guard_integration.py` 27 passed
  - 合计 107 passed
- `venv/bin/python` Python 3.10.13。
- `apps/sql_guard/` 下 5 个模块就位。
- `apps/workflow/graph.py` 含 `sql_security`、`sql_limit`、`sql_performance` 节点。
- `apps/auth/data_masker.py` 存在 `mask_result_rows`。

------

## 三、关键任务

1. 新增 `tests/test_sql_guard_e2e.py`，覆盖 8 项缺口。
2. 不修改 12.1～12.6 已验收的生产代码。
3. 不重复 12.1～12.6 已覆盖的用例。
4. 运行 12.7 单文件测试。
5. 运行阶段 12 全量回归。

------

## 四、交付物列表

### 新增文件

| 编号     | 文件                          | 功能点                                 |
| :------- | :---------------------------- | :------------------------------------- |
| D12.7-01 | `tests/test_sql_guard_e2e.py` | 阶段 12 端到端缺口测试（8 组 / 17 条） |

## 五、新增文件全部内容

### 新增`tests/test_sql_guard_e2e.py`

```python
```



## 六、测试步骤

### 步骤 1：文件就位

```bash
cd /data/chatbi
ls -l tests/test_sql_guard_e2e.py
```

### 步骤 2：语法编译

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m py_compile tests/test_sql_guard_e2e.py
```

无输出即通过。

### 步骤 3：运行 12.7 单文件测试

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi
venv/bin/python -m pytest tests/test_sql_guard_e2e.py -v
```

预期：`17 passed`。

用例分布：

| 分组                        | 用例                                                         | 数量 |
| :-------------------------- | :----------------------------------------------------------- | :--- |
| A. 超大结果集不拉全量       | `test_large_result_set_pagination_truncates`、`test_large_result_set_sql_layer_limits_before_python` | 2    |
| B. 分页 total 全链路        | `test_pagination_with_total_enabled`、`test_pagination_with_total_disabled`、`test_pagination_total_based_on_filtered_sql` | 3    |
| C. 多轮对话 + 安全治理      | `test_multiturn_first_turn_safe_sql_passes`、`test_multiturn_second_turn_rewrite_still_checked`、`test_multiturn_dangerous_rewrite_denied`、`test_multiturn_rewrite_with_comment_bypass_denied` | 4    |
| D. 阶段 11 权限组合         | `test_row_filtered_sql_then_auto_limit`、`test_row_filtered_sql_then_pagination`、`test_denied_permission_never_reaches_sql_limit` | 3    |
| E. 流式权限拒绝             | `test_streaming_denial_produces_error_contract`、`test_streaming_denial_stops_chain` | 2    |
| F. 同步 /chat 中途禁用      | `test_mid_disable_status_check_contract`、`test_mid_disable_stops_further_execution` | 2    |
| G. 角色降级历史结果重新脱敏 | `test_history_masking_with_different_roles`、`test_history_masking_does_not_crash_unknown_role`、`test_history_masking_reapplied_after_downgrade_contract` | 3    |
| 合计                        |                                                              | 19   |

### 步骤 4：阶段 12 全量回归

```bash
cd /data/chatbi
export PYTHONPATH=/data/chatbi

venv/bin/python -m pytest \
  tests/test_sql_security.py \
  tests/test_sql_limit.py \
  tests/test_sql_timeout.py \
  tests/test_sql_pagination.py \
  tests/test_sql_performance.py \
  tests/test_sql_guard_integration.py \
  tests/test_sql_guard_e2e.py -v
```

预期：

```
23 + 15 + 11 + 17 + 14 + 27 + 19 = 126 passed
```

### 步骤 5：服务启动冒烟

```bash
cd /data/chatbi
bash scripts/start_server.sh
```

另开终端：

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/
```

预期非 500，日志不出现 `ImportError` / `ModuleNotFoundError`。确认后 `Ctrl+C` 停止。

## 七、验收标准

| #    | 验收项                  | 通过标准                                                     |
| :--- | :---------------------- | :----------------------------------------------------------- |
| 1    | 文件就位                | `tests/test_sql_guard_e2e.py` 存在                           |
| 2    | 语法编译                | `py_compile` 无输出                                          |
| 3    | 12.7 单文件             | 收集并全部通过（预期 19 条，以实际为准）                     |
| 4    | 超大结果集-分页截断     | 伪造 100000 行 → 只保留 20 行，`page_has_more=True`          |
| 5    | 超大结果集-SQL 层 LIMIT | `sql_limited` 带 `LIMIT 100`，execute 直接执行该 SQL         |
| 6    | 分页 total 启用         | `compute_total=True` → `page_total=137`                      |
| 7    | 分页 total 关闭         | `compute_total` 未设 → `page_total=None`，不执行 COUNT       |
| 8    | 分页 total 基于过滤 SQL | `COUNT(*)` 内层 SQL 带 `dept_id = 1`，外层为 `SELECT COUNT(*) FROM (...)` |
| 9    | 多轮-第一轮通过         | 安全 SQL 通过                                                |
| 10   | 多轮-第二轮独立检查     | 上下文改写 SQL 仍过 `sql_security`                           |
| 11   | 多轮-危险改写拒绝       | 多语句 → `MULTI_STATEMENT`                                   |
| 12   | 多轮-注释绕过拒绝       | 注释 → `COMMENT_BYPASS`                                      |
| 13   | 权限组合-自动 LIMIT     | 过滤 SQL 保留 WHERE，追加 `LIMIT 100`                        |
| 14   | 权限组合-分页           | 过滤 SQL 保留 WHERE，追加 `LIMIT 21 OFFSET 40`               |
| 15   | 权限组合-拒绝短路       | `permission_ok=False` → 路由 `END`                           |
| 16   | 流式拒绝-error 结构     | `error` 前缀 `SQL安全校验未通过:`，无下游数据字段            |
| 17   | 流式拒绝-终止           | 路由返回 `END`                                               |
| 18   | 同步中途禁用-状态检查   | status=disabled → 中断信号                                   |
| 19   | 同步中途禁用-不继续执行 | `should_continue=False`                                      |
| 20   | 角色降级-不同角色       | admin 不脱敏，结构正确                                       |
| 21   | 角色降级-未知角色       | 不崩，结果结构正确                                           |
| 22   | 角色降级-重新脱敏       | 按当前角色加载，不报错，结构正确                             |
| 23   | 12.1 回归               | 23 passed                                                    |
| 24   | 12.2 回归               | 15 passed                                                    |
| 25   | 12.3 回归               | 11 passed                                                    |
| 26   | 12.4 回归               | 17 passed                                                    |
| 27   | 12.5 回归               | 14 passed                                                    |
| 28   | 12.6 回归               | 27 passed                                                    |
| 29   | 12.7 单文件             | 19 passed                                                    |
| 30   | 阶段 12 全量            | 126 passed                                                   |
| 31   | 阶段 12 范围            | 不引入审计日志、监控告警、缓存、Redis、前端 UI               |

## 八、阶段 12 收官说明

### 子阶段交付清单

| 子阶段 | 主题           | 交付物                                                       |
| :----- | :------------- | :----------------------------------------------------------- |
| 12.1   | SQL 安全基线   | `sql_security.py` + 23 单测                                  |
| 12.2   | 查询数据量治理 | `sql_limit.py` + 15 单测                                     |
| 12.3   | 查询超时       | `sql_timeout.py` + `mysql_service.py` 超时配置 + `kill_current_query` + 11 单测 |
| 12.4   | 分页           | `sql_pagination.py` + `sql_limit.rebuild` + 17 单测          |
| 12.5   | SQL 性能治理   | `sql_performance.py` + 14 单测                               |
| 12.6   | Workflow 集成  | `test_sql_guard_integration.py` + 27 集成测试                |
| 12.7   | 全链路测试     | `test_sql_guard_e2e.py` + 19 端到端测试                      |

### 阶段 12 正式链路

```
validate → sql_security → permission_check → row_filter
         → sql_limit → sql_performance → execute
         → mask_result → analyze → chart → END
```



### 阶段 12 需求覆盖对照

| 需求                     | 覆盖位置           |
| :----------------------- | :----------------- |
| 安全 SQL 通过            | 12.1 + 12.7        |
| 危险 SQL 拒绝            | 12.1 + 12.7        |
| 多语句拒绝               | 12.1 + 12.7        |
| 注释绕过拒绝             | 12.1 + 12.7        |
| 危险函数拒绝             | 12.1 + 12.7        |
| 无 LIMIT 自动加 LIMIT    | 12.2 + 12.6 + 12.7 |
| 超 LIMIT 拒绝            | 12.2 + 12.6 + 12.7 |
| 超大结果集不拉全量       | 12.7               |
| 查询超时                 | 12.3 + 12.6        |
| 分页 page / page_size    | 12.4 + 12.6        |
| 分页 total               | 12.7               |
| 分页 has_more            | 12.4 + 12.7        |
| 多轮对话 + 安全治理      | 12.7               |
| 权限组合 + LIMIT / 分页  | 12.7               |
| 流式权限拒绝契约         | 12.7               |
| 同步 /chat 中途禁用契约  | 12.7               |
| 角色降级历史结果重新脱敏 | 12.7               |

### 阶段 12 未做

| 项                            | 归属    |
| :---------------------------- | :------ |
| 审计日志                      | 阶段 14 |
| 监控告警                      | 阶段 14 |
| 缓存 / Redis                  | 阶段 15 |
| 前端分页 UI                   | 阶段 13 |
| 角色管理 / 权限配置 UI        | 阶段 13 |
| 管理员豁免 UI                 | 阶段 13 |
| 生产部署 / Nginx / Supervisor | 阶段 15 |

































```python
```



```python
```









































