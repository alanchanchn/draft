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

from typing import Any, Dict, Literal

from langgraph.graph import END, StateGraph

from .state import ChatBIState
from apps.service.result_normalizer import normalize_value
from apps.validator.sql_validator import SQLValidator


# ============================================================
# 1. SQL 生成节点
# ============================================================


def generate_sql_node(state: ChatBIState) -> dict:
    """调用 Text2SQLAgent 生成 SQL。"""

    pipeline = state["pipeline"]

    question = state["question"]
    top_k = state.get("top_k", 5)
    temperature = state.get("temperature", 0.3)
    max_tokens = state.get("max_tokens", 2000)

    result = pipeline.agent.generate_sql(
        question,
        top_k=top_k,
        temperature=temperature,
        max_tokens=max_tokens,
        conversation_context=state.get("conversation_context"),
        previous_sql=state.get("previous_sql"),
    )

    databases = result.get("databases") or []
    primary_database = pipeline._pick_primary_db(
        databases=databases, explicit_db=state.get("db_name")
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
        "repair_terminated": False,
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

    db_config_name = state.get("db_config_name") or pipeline.default_db_config
    db_name = state.get("primary_database") or state.get("db_name")
    validator = SQLValidator(db_config_name)

    validation = validator.validate(
        sql=state.get("sql") or "",
        db_name=db_name,
        db_config_name=db_config_name,
        execute=False,
    )

    is_valid = bool(validation.get("valid", False))
    errors = validation.get("errors") or []

    if isinstance(errors, str):
        error_message = errors
    elif isinstance(errors, (list, tuple)):
        error_message = "; ".join(str(item) for item in errors)
    else:
        error_message = str(errors) if errors else ""

    # 如果当前校验是某一轮 SQL 修复后的校验，
    # 将数据库校验结果回填到最近一条修复历史。
    repair_history = list(state.get("repair_history") or [])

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
        "error": None if is_valid else (error_message or "SQL 数据库校验失败"),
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
        error_message = "; ".join(str(item) for item in errors)
    else:
        error_message = str(errors) if errors else ""

    if not error_message:
        error_message = state.get("error") or "SQL 数据库校验失败，请检查 SQL"

    sql = state.get("sql") or ""
    schema_context = state.get("schema_context") or ""
    db_name = state.get("primary_database") or state.get("db_name")
    db_config_name = state.get("db_config_name") or pipeline.default_db_config

    # 调用 SQLRepairAgent：只执行单次修复
    repair_result = pipeline.repair_agent.repair_sql(
        sql=sql,
        error=error_message,
        schema_context=schema_context,
        db_name=db_name,
        db_config_name=db_config_name,
        temperature=0.2,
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

    syntax_validation = repair_result.get("syntax_validation") or {}
    syntax_valid = bool(repair_result.get("syntax_valid", False))

    # 记录本轮修复历史
    repair_history = list(state.get("repair_history") or [])

    repair_history.append(
        {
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
            "full_response": repair_result.get("full_response"),
        }
    )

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
        "error": ("SQLRepairAgent 未返回修复后的 SQL" if repair_terminated else None),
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
        return {"execution": None, "current_step": "execute_skipped"}

    sql = state.get("sql") or ""
    primary_db = state.get("primary_database") or state.get("db_name")
    db_config_name = state.get("db_config_name") or pipeline.default_db_config

    if not primary_db:
        raise ValueError("无法确定 SQL 执行数据库，primary_database 和 db_name 均为空")

    result_limit = state.get("result_limit", 100)
    execution = pipeline._execute_with_limit(
        sql=sql, db_name=primary_db, db_config_name=db_config_name, limit=result_limit
    )

    update = {"execution": execution, "current_step": "execute"}

    if not execution.get("success", False):
        update.update(
            {
                "analysis": None,
                "analysis_status": "skipped",
                "analysis_error": None,
                "chart_recommendation": None,
                "chart_status": "skipped",
                "chart_error": None,
            }
        )
    return update


# ============================================================
# 5. 查询结果标准化与分析节点
# ============================================================


def normalize_result_node(state: ChatBIState) -> Dict[str, Any]:
    """将 execute 节点的原始结果转换为统一数据集结构。"""

    execution = state.get("execution") or {}

    if not execution.get("success", False):
        return {"result_dataset": None, "current_step": "normalize_result_skipped"}

    columns = execution.get("columns") or []
    raw_rows = execution.get("rows") or []
    normalized_rows = []

    for row in raw_rows:
        if isinstance(row, dict):
            values = [row.get(column) for column in columns]
        elif isinstance(row, (list, tuple)):
            values = list(row)
        else:
            values = [row]
        normalized_rows.append([normalize_value(value) for value in values])

    result_dataset = {
        "columns": [str(column) for column in columns],
        "rows": normalized_rows,
        "row_count": len(normalized_rows),
        "limit": state.get("result_limit", 100),
    }

    return {"result_dataset": result_dataset, "current_step": "normalize_result"}


def analyze_result_node(state: ChatBIState) -> Dict[str, Any]:
    """
    调用 ResultAnalysisAgent 分析标准化数据集。

    分析失败时只更新分析字段，不覆盖 SQL execution 或 result_dataset。
    """

    if not state.get("analysis_enabled", True):
        return {
            "analysis": {
                "success": True,
                "skipped": True,
                "content": None,
                "model": None,
                "usage": None,
                "error": None,
            },
            "analysis_status": "skipped",
            "analysis_error": None,
            "current_step": "analyze_result_skipped",
        }

    execution = state.get("execution") or {}

    if not execution.get("success", False):
        return {
            "analysis": None,
            "analysis_status": "skipped",
            "analysis_error": None,
            "current_step": "analyze_result_skipped",
        }

    dataset = state.get("result_dataset") or {}
    columns = dataset.get("columns") or []
    rows = dataset.get("rows") or []
    row_count = dataset.get("row_count", 0)

    if row_count == 0:
        empty_analysis = {
            "success": True,
            "skipped": True,
            "content": "SQL 查询执行成功，但当前结果集为空，没有返回符合条件的记录。",
            "model": None,
            "usage": None,
            "error": None,
        }
        return {
            "analysis": empty_analysis,
            "analysis_status": "empty",
            "analysis_error": None,
            "current_step": "analyze_result_empty",
        }

    pipeline = state["pipeline"]

    try:
        analysis = pipeline.result_analysis_agent.analyze(
            question=state.get("question", ""),
            sql=state.get("sql") or "",
            columns=columns,
            rows=rows,
            row_count=row_count,
        )
        return {
            "analysis": analysis,
            "analysis_status": "success",
            "analysis_error": None,
            "current_step": "analyze_result",
        }
    except Exception as exc:
        error_message = str(exc)
        failed_analysis = {
            "success": False,
            "skipped": False,
            "content": None,
            "model": None,
            "usage": None,
            "error": error_message,
        }
        return {
            "analysis": failed_analysis,
            "analysis_status": "failed",
            "analysis_error": error_message,
            "current_step": "analyze_result_failed",
        }


def recommend_chart_node(state: ChatBIState) -> Dict[str, Any]:
    """对标准化结果集执行图表推荐；不修改查询结果和主流程 success。"""

    if not state.get("chart_enabled", True):
        return {
            "chart_recommendation": None,
            "chart_status": "skipped",
            "chart_error": None,
            "current_step": "recommend_chart_skipped",
        }

    execution = state.get("execution") or {}
    dataset = state.get("result_dataset") or {}

    if not execution.get("success", False) or not isinstance(dataset, dict):
        return {
            "chart_recommendation": None,
            "chart_status": "skipped",
            "chart_error": None,
            "current_step": "recommend_chart_skipped",
        }

    columns = dataset.get("columns") or []
    rows = dataset.get("rows") or []
    row_count = dataset.get("row_count", len(rows))
    agent = state["pipeline"].chart_recommendation_agent

    if not rows or row_count == 0:
        recommendation = agent.recommend_quick(columns, rows, row_count)
        return {
            "chart_recommendation": recommendation,
            "chart_status": "empty",
            "chart_error": None,
            "current_step": "recommend_chart_empty",
        }

    try:
        recommendation = agent.recommend(
            question=state.get("question", ""),
            sql=state.get("sql") or "",
            columns=columns,
            rows=rows,
            row_count=row_count,
            temperature=0.2,
        )
        return {
            "chart_recommendation": recommendation,
            "chart_status": "success",
            "chart_error": None,
            "current_step": "recommend_chart",
        }
    except Exception as exc:
        llm_error = str(exc)
        try:
            recommendation = agent.recommend_quick(columns, rows, row_count)
            return {
                "chart_recommendation": recommendation,
                "chart_status": "fallback",
                "chart_error": llm_error,
                "current_step": "recommend_chart_fallback",
            }
        except Exception as fallback_exc:
            return {
                "chart_recommendation": None,
                "chart_status": "failed",
                "chart_error": f"图表推荐失败：{llm_error}；规则降级失败：{fallback_exc}",
                "current_step": "recommend_chart_failed",
            }


# ============================================================
# 6. 路由函数
# ============================================================


def route_after_generate(state: ChatBIState) -> Literal["validate", "__end__"]:
    """
    SQL 生成后的路由。

    do_validate=False：跳过校验和执行，直接结束。
    do_validate=True：进入数据库校验节点。
    """

    if not state.get("do_validate", True):
        return END
    return "validate"


def route_after_validation(
    state: ChatBIState,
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
    max_repair_attempts = state.get("max_repair_attempts", 2)

    if repair_attempts >= max_repair_attempts:
        return END
    return "repair"


def route_after_repair(state: ChatBIState) -> Literal["validate", "__end__"]:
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
# 7. 创建工作流
# ============================================================


def create_workflow():
    """
    创建 ChatBI SQL 生成、校验、修复和执行工作流。

    返回未编译的 StateGraph。
    由 Pipeline 统一调用 compile()。
    """

    workflow = StateGraph(ChatBIState)

    # 注册业务节点
    workflow.add_node("generate_sql", generate_sql_node)
    workflow.add_node("validate", validate_sql_node)
    workflow.add_node("repair", repair_sql_node)
    workflow.add_node("execute", execute_sql_node)
    workflow.add_node("normalize_result", normalize_result_node)
    workflow.add_node("analyze_result", analyze_result_node)
    workflow.add_node("recommend_chart", recommend_chart_node)

    # 设置入口
    workflow.set_entry_point("generate_sql")

    # SQL 生成后的条件路由
    workflow.add_conditional_edges(
        "generate_sql", route_after_generate, {"validate": "validate", END: END}
    )

    # SQL 校验后的条件路由
    workflow.add_conditional_edges(
        "validate",
        route_after_validation,
        {"execute": "execute", "repair": "repair", END: END},
    )

    # SQL 修复后重新校验
    workflow.add_conditional_edges(
        "repair", route_after_repair, {"validate": "validate", END: END}
    )

    # SQL 执行成功后标准化结果，再执行结果分析。
    def route_after_execute(state: ChatBIState):
        execution = state.get("execution") or {}
        if execution.get("success", False):
            return "normalize_result"
        return END

    workflow.add_conditional_edges(
        "execute",
        route_after_execute,
        {"normalize_result": "normalize_result", END: END},
    )

    workflow.add_edge("normalize_result", "analyze_result")
    workflow.add_edge("analyze_result", "recommend_chart")
    workflow.add_edge("recommend_chart", END)

    return workflow