# -*- coding: utf-8 -*-


"""
ChatBI API 数据模型
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """ChatBI 请求模型"""

    question: str = Field(
        ..., min_length=1, max_length=2000, description="用户自然语言问题"
    )
    session_id: Optional[str] = Field(None, max_length=128, description="会话标识")
    top_k: Optional[int] = Field(
        default=None, ge=1, le=20, description="Schema 检索数量；不传则使用服务端配置"
    )
    execute: bool = Field(default=False, description="是否执行通过校验的 SQL")
    do_validate: bool = Field(default=True, description="是否执行 SQL 校验")
    auto_repair: Optional[bool] = Field(
        default=None, description="是否自动修复；不传则使用服务端配置"
    )
    db_config_name: Optional[str] = Field(
        default=None, description="数据库连接配置名称"
    )
    db_name: Optional[str] = Field(
        default=None, description="具体数据库名称；不指定时由工作流识别"
    )
    temperature: float = Field(default=0.3, ge=0.0, le=1.0, description="LLM 温度参数")
    max_tokens: int = Field(
        default=2000, ge=100, le=8000, description="LLM 最大输出 Token 数"
    )
    result_limit: int = Field(
        default=100, ge=1, le=1000, description="SQL 查询结果最大返回行数"
    )
    analysis_enabled: bool = Field(default=True, description="是否启用查询结果智能分析")
    chart_enabled: bool = Field(
        default=True, description="是否启用查询结果图表推荐；仅 execute=True 时执行"
    )


class ValidationResult(BaseModel):
    """SQL 校验结果"""

    valid: bool = Field(..., description="SQL 是否通过校验")
    is_select: bool = Field(False, description="是否为 SELECT 查询")
    is_safe: bool = Field(False, description="SQL 是否安全")
    validation_level: Optional[str] = Field(None, description="验证级别")
    errors: List[str] = Field(default_factory=list, description="错误列表")
    sql_parsed: Optional[str] = Field(None, description="解析后的 SQL")
    explain: Optional[Dict[str, Any]] = Field(None, description="EXPLAIN 结果")
    execution: Optional[Dict[str, Any]] = Field(
        None, description="验证阶段执行结果；当前工作流通常为 None"
    )


class TableInfo(BaseModel):
    """Schema 检索表信息"""

    database: str = Field(..., description="数据库名称")
    table: str = Field(..., description="表名")
    table_comment: str = Field("", description="表注释")
    score: Optional[float] = Field(None, description="检索相似度分数")
    columns: Optional[List[Dict[str, Any]]] = Field(None, description="字段列表")


class AnalysisResult(BaseModel):
    """查询结果分析响应。"""

    success: bool = Field(..., description="结果分析是否成功")
    skipped: bool = Field(False, description="是否跳过结果分析")
    content: Optional[str] = Field(None, description="自然语言分析内容")
    model: Optional[str] = Field(None, description="使用的 LLM 模型")
    usage: Optional[Dict[str, Any]] = Field(None, description="Token 使用情况")
    error: Optional[str] = Field(None, description="分析失败原因")


class ChartConfig(BaseModel):
    """图表推荐配置。"""

    chart_type: str = Field(
        ...,
        description="图表类型：bar、line、pie、table 或 none",
    )
    title: str = Field(
        "查询结果可视化",
        description="图表标题",
    )
    x: Optional[str] = Field(
        None,
        description="X 轴或分类字段名",
    )
    y: Optional[str] = Field(
        None,
        description="Y 轴或数值字段名",
    )
    reason: Optional[str] = Field(
        None,
        description="图表推荐理由",
    )


class ChartRecommendationResult(BaseModel):
    """图表推荐 Agent 的统一返回结构。"""

    success: bool = Field(
        ...,
        description="推荐处理是否完成",
    )
    source: Optional[str] = Field(
        None,
        description="推荐来源：llm 或 rule",
    )
    chart: Optional[ChartConfig] = Field(
        None,
        description="图表类型、标题及字段配置",
    )
    model: Optional[str] = Field(
        None,
        description="执行图表推荐时使用的 LLM 模型",
    )
    usage: Optional[Dict[str, Any]] = Field(
        None,
        description="LLM Token 使用情况",
    )
    error: Optional[str] = Field(
        None,
        description="图表推荐失败或降级时的异常信息",
    )


class ChatResponse(BaseModel):
    """ChatBI 响应模型"""

    success: bool = Field(..., description="工作流业务结果是否成功")
    question: str = Field(..., description="用户问题")
    sql: Optional[str] = Field(None, description="最终 SQL")
    sql_display: Optional[str] = Field(None, description="格式化显示的 SQL")
    sql_raw: Optional[str] = Field(
        None, description="LLM 原始响应；当前 Pipeline 结果未提供时为 None"
    )
    is_valid: Optional[bool] = Field(
        None, description="SQL 是否有效；未执行校验时为 None"
    )
    validation: Optional[ValidationResult] = Field(
        None, description="SQL 校验结果；跳过校验时为 None"
    )
    databases: List[str] = Field(default_factory=list, description="涉及的数据库")
    primary_database: Optional[str] = Field(None, description="主数据库")
    tables: List[TableInfo] = Field(default_factory=list, description="Schema 检索结果")
    repair: Optional[Dict[str, Any]] = Field(None, description="SQL 自动修复摘要")
    fixed_count: int = Field(0, description="SQL 修复尝试次数")
    result: Optional[Dict[str, Any]] = Field(
        None,
        description="SQL 执行结果对象，保留 success、columns、rows、row_count、error 等字段结构；特殊值在 API 响应前转换为 JSON 兼容类型",
    )
    result_dataset: Optional[Dict[str, Any]] = Field(
        None, description="标准化后的查询数据集，包含 columns、rows、row_count 和 limit"
    )
    analysis: Optional[AnalysisResult] = Field(None, description="查询结果自然语言分析")
    analysis_status: Optional[str] = Field(
        None,
        description="最终分析状态：success、empty、skipped 或 failed；not_run 仅用于工作流内部状态",
    )
    analysis_error: Optional[str] = Field(None, description="结果分析异常信息")
    chart_recommendation: Optional[ChartRecommendationResult] = Field(
        None, description="图表推荐配置，不影响主查询状态"
    )
    chart_status: Optional[str] = Field(
        None,
        description="最终图表推荐状态：success、empty、skipped、fallback 或 failed；not_run 仅用于工作流内部状态",
    )
    chart_error: Optional[str] = Field(
        None, description="图表推荐异常信息，不代表 SQL 查询失败"
    )
    model: Optional[str] = Field(None, description="使用的 LLM 模型")
    usage: Optional[Dict[str, Any]] = Field(
        None, description="Token 使用情况，允许嵌套对象"
    )
    error: Optional[str] = Field(None, description="错误信息")
    elapsed: Optional[float] = Field(None, description="请求耗时，单位秒")
    session_id: Optional[str] = Field(None, description="会话标识")
    turn_id: Optional[int] = Field(None, description="当前会话轮次")
    intent: Optional[str] = Field(None, description="当前轮次意图")
    rewritten_question: Optional[str] = Field(None, description="上下文改写后的完整问题")


class HealthResponse(BaseModel):
    """健康检查响应"""

    status: str = Field(..., description="服务状态")
    service: str = Field(..., description="服务名称")
    version: str = Field(..., description="服务版本")