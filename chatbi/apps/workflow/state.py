
"""
LangGraph Workflow 状态定义
"""

from typing import Any, Dict, List, Optional, TypedDict


class ChatBIState(TypedDict, total=False):
    """ChatBI 工作流状态"""

    # ========== 用户请求 ==========
    question: str
    # 原始用户问题；question 在工作流内部保存改写后的问题。
    original_question: str

    # 以下字段当前主要用于跨 API、Runner、Pipeline 的兼容透传或元数据记录，
    # 不是 SQL Graph 节点直接消费的必需字段。
    session_id: Optional[str]
    conversation_history: List[Dict[str, Any]]
    current_intent: Optional[str]
    rewritten_question: Optional[str]
    previous_question: Optional[str]
    previous_result: Optional[Dict[str, Any]]

    # 以下两个字段由 generate_sql_node 传递给 Text2SQLAgent，实际用于 SQL Prompt。
    previous_sql: Optional[str]
    conversation_context: Optional[str]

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

    # ========== 查询结果 ==========
    result_limit: int
    result_dataset: Optional[Dict[str, Any]]

    # ========== Result Analysis ==========
    analysis_enabled: bool
    analysis: Optional[Dict[str, Any]]
    analysis_status: Optional[str]
    analysis_error: Optional[str]

    # ========== 图表推荐 ==========
    chart_enabled: bool
    chart_recommendation: Optional[Dict[str, Any]]
    chart_status: Optional[str]
    chart_error: Optional[str]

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
