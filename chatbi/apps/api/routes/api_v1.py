# -*- coding: utf-8 -*-

"""ChatBI 标准业务 API v1 路由。

负责：
\1. 同步 Chat API；
\2. 第五篇已有的 Pipeline 文本流式 API；
\3. 多轮对话的 LangGraph 节点级 SSE；
\4. 多轮对话 Session 的创建、列表、详情和删除。

不负责创建 Pipeline 或编译 LangGraph。
"""

import asyncio
import json
import logging
import time
from copy import deepcopy

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from apps.service.result_normalizer import normalize_value
from apps.conversation.session_manager import session_manager
from apps.conversation.context_manager import ContextManager
from apps.agent.conversation_agent import ConversationAgent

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


# ============================================================
# 通用辅助函数
# ============================================================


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


def _resolve_session(session_id: str = None):
    """获取已有会话或创建新会话。

    规则：
    \1. 未传 session_id：创建新会话；
    \2. 传入 session_id：必须读取已有会话；
    \3. 指定的会话不存在或已过期：返回 HTTP 404；
    \4. 不允许因 session_id 无效而静默创建新会话。
    """

    if session_id:
        conv = session_manager.get(session_id)

        if conv is None:
            raise HTTPException(
                status_code=404,
                detail="会话不存在或已过期，请创建新会话",
            )

        return conv

    return session_manager.create_session()


def _extract_query_payload(response: dict):
    """按统一优先级提取结构完整且具有列定义的查询数据。

    优先级：
    \1. execution
    \2. result
    \3. result_dataset

    明确标记 success=False 的数据不允许复用。
    columns 必须是非空字符串列表，rows 必须是列表。
    rows 允许为空，表示查询成功但没有匹配记录。
    """

    if not isinstance(response, dict):
        return None

    for key in ("execution", "result", "result_dataset"):
        value = response.get(key)

        if not isinstance(value, dict):
            continue

        # 明确失败的查询结果不能作为有效查询数据复用。
        if value.get("success") is False:
            continue

        columns = value.get("columns")
        rows = value.get("rows")

        # 列定义必须是非空字符串列表。
        if (
            not isinstance(columns, list)
            or not columns
            or not all(
                isinstance(column, str) and column.strip()
                for column in columns
            )
        ):
            continue

        # rows 允许为空，但必须是列表。
        if not isinstance(rows, list):
            continue

        return value

    return None


def _has_reusable_query_result(response: dict) -> bool:
    """判断响应中是否存在可复用的完整查询结果。"""

    return _extract_query_payload(response) is not None


def _limit_prompt_value(value, max_string_chars=200, max_items=50):
    """递归限制解释 Prompt 中的字符串、集合长度和嵌套数据。"""

    if isinstance(value, str):
        return value[:max_string_chars]

    if isinstance(value, dict):
        return {
            str(key)[:100]: _limit_prompt_value(
                item,
                max_string_chars,
                max_items,
            )
            for key, item in list(value.items())[:max_items]
        }

    if isinstance(value, (list, tuple)):
        return [
            _limit_prompt_value(
                item,
                max_string_chars,
                max_items,
            )
            for item in value[:max_items]
        ]

    if value is None or isinstance(value, (bool, int, float)):
        return value

    return str(value)[:max_string_chars]


# ============================================================
# 多轮特殊意图处理
# ============================================================


def _run_chart_only(previous_response: dict, question: str) -> dict:
    """仅更新图表配置，复用上一轮查询数据，不触发 SQL 工作流。

    使用深拷贝，避免修改本轮响应时影响上一轮保存的响应对象。
    """

    query_payload = _extract_query_payload(previous_response)
    if query_payload is None:
        raise ValueError("上一轮没有可用于修改图表的完整查询结果")

    result = deepcopy(previous_response)
    result["execution"] = deepcopy(query_payload)

    chart = deepcopy(result.get("chart_recommendation") or {})
    config = deepcopy(chart.get("chart") or {})
    q = str(question).lower()

    # 以最后出现的图表类型为准，例如“柱状图改成折线图”应识别为 line。
    chart_tokens = (
        ("bar", "柱状"),
        ("line", "折线"),
        ("pie", "饼"),
        ("table", "表格"),
    )
    matched_types = [
        (q.rfind(token), kind)
        for kind, token in chart_tokens
        if token in q
    ]
    if matched_types:
        _, chart_type = max(matched_types, key=lambda item: item[0])
        config["chart_type"] = chart_type

    chart.update({
        "success": True,
        "source": "conversation",
        "model": None,
        "usage": None,
        "error": None,
        "chart": config,
    })
    result["chart_recommendation"] = chart
    result.update({
        "success": True,
        "question": question,
        "chart_status": "success",
        "chart_error": None,
    })
    return result

def _run_explain_only(previous_response: dict, question: str, llm) -> dict:
    """基于上一轮查询结果解释；限制输入规模，不截断序列化后的 JSON。

    使用深拷贝，避免本轮解释结果影响上一轮保存的响应对象。
    """

    result = deepcopy(previous_response)
    query_payload = _extract_query_payload(previous_response)
    if query_payload is None:
        raise ValueError("上一轮没有可用于解释的完整查询结果")

    result["execution"] = deepcopy(query_payload)

    raw_columns = query_payload.get("columns", [])[:20]
    columns = _limit_prompt_value(raw_columns, 80)
    rows = []

    for row in query_payload.get("rows", [])[:8]:
        if isinstance(row, dict):
            row_values = [row.get(name) for name in raw_columns]
        elif isinstance(row, (list, tuple)):
            row_values = list(row[:len(raw_columns)])
        else:
            row_values = [row]
        rows.append(_limit_prompt_value(row_values, 100))

    analysis_value = previous_response.get("analysis") or ""
    if isinstance(analysis_value, dict):
        analysis_value = (
            analysis_value.get("summary")
            or analysis_value.get("content")
            or analysis_value.get("full_response")
            or analysis_value.get("message")
            or analysis_value
        )

    payload = {
        "question": str(question)[:800],
        "previous_question": str(previous_response.get("question") or "")[:800],
        "sql": str(previous_response.get("sql") or "")[:1500],
        "result": {
            "columns": columns,
            "rows": rows,
            "row_count": query_payload.get(
                "row_count", len(query_payload.get("rows", []))
            ),
            "limit": query_payload.get("limit"),
        },
        "analysis": _limit_prompt_value(analysis_value, 1200),
    }

    prompt_data = json.dumps(payload, ensure_ascii=False, default=str)

    # 优先减少结果样本行数，保持 JSON 结构完整；不对 JSON 文本直接切片。
    while len(prompt_data) > 10000 and payload["result"]["rows"]:
        payload["result"]["rows"].pop()
        prompt_data = json.dumps(payload, ensure_ascii=False, default=str)

    if len(prompt_data) > 10000:
        payload["analysis"] = str(payload["analysis"])[:500]
        payload["sql"] = str(payload["sql"])[:1000]
        payload["question"] = str(payload["question"])[:500]
        payload["previous_question"] = str(payload["previous_question"])[:500]
        payload["result"]["columns"] = payload["result"]["columns"][:10]
        payload["result"]["rows"] = [
            row[:10] for row in payload["result"]["rows"]
        ]
        prompt_data = json.dumps(payload, ensure_ascii=False, default=str)

    response = llm.chat(
        messages=[{
            "role": "user",
            "content": (
                "请仅根据以下 BI 查询上下文回答用户问题；"
                "不得编造数据。\n" + prompt_data
            ),
        }],
        temperature=0.2,
    )

    content = response.content if hasattr(response, "content") else str(response)
    result["analysis"] = {
        "success": True,
        "skipped": False,
        "content": content,
        "model": getattr(response, "model", None),
        "usage": normalize_value(getattr(response, "usage", None)),
        "error": None,
    }
    result.update({
        "success": True,
        "question": question,
        "analysis_status": "success",
        "analysis_error": None,
    })
    return result

# ============================================================
# 同步 Chat API
# ============================================================


@router.post("/chat", response_model=ChatResponse)
def chat(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance),
) -> ChatResponse:
    """同步 ChatBI 接口。"""

    start_time = time.time()

    logger.info(
        "收到 ChatBI 请求: %s",
        request.question,
    )

    try:
        # 指定 session_id 时必须使用已有会话；
        # 未指定 session_id 时才创建新会话。
        conv = _resolve_session(request.session_id)

        sid = conv.session_id

        # 同一会话的请求串行处理。
        # SessionManager 的会话锁默认超时为 30 秒。
        with session_manager.session_lock(sid):
            # 锁内重新读取会话，确保上下文为最新状态。
            conv = session_manager.get(sid)

            if conv is None:
                raise HTTPException(
                    status_code=404,
                    detail="会话不存在或已过期，请创建新会话",
                )

            context_manager = ContextManager()

            previous_turn = conv.last_turn
            compact = context_manager.build_compact_context(conv)

            conversation_agent = ConversationAgent(
                runner.pipeline.agent.llm
            )

            intent_info = conversation_agent.classify_intent(
                request.question,
                compact,
            )

            intent = intent_info["intent"]

            rewritten = conversation_agent.rewrite_question(
                request.question,
                compact,
                intent,
            )

            # 特殊意图必须依赖上一轮已完成且包含完整查询数据的结果。
            # 前置条件不满足时，不创建本轮 Turn。
            if intent in {"CHART_CHANGE", "EXPLAIN"} and not (
                previous_turn
                and previous_turn.status == "completed"
                and _has_reusable_query_result(previous_turn.response)
            ):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"{intent} 需要上一轮已完成且包含查询结果的记录，"
                        "请先完成一次查询。"
                    ),
                )

            # 前置条件检查通过后才预留本轮 Turn。
            turn = session_manager.reserve_turn(
                sid,
                request.question,
            )

            if intent == "CHART_CHANGE":
                result = _run_chart_only(
                    previous_turn.response,
                    request.question,
                )

            elif intent == "EXPLAIN":
                result = _run_explain_only(
                    previous_turn.response,
                    request.question,
                    runner.pipeline.agent.llm,
                )

            else:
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
                    session_id=sid,
                    conversation_history=compact.get("turns", []),
                    current_intent=intent,
                    rewritten_question=rewritten,
                    previous_question=compact.get("last_question"),
                    previous_sql=compact.get("last_sql"),
                    previous_result={
                        "columns": compact.get("last_columns"),
                        "rows": compact.get("last_rows"),
                    },
                    conversation_context=(
                        context_manager.build_prompt_context(compact)
                    ),
                )

            # 所有处理分支统一补齐本轮元数据。
            result.update({
                "session_id": sid,
                "turn_id": turn.turn_id,
                "intent": intent,
                "rewritten_question": rewritten,
            })

            elapsed = time.time() - start_time

            logger.info(
                "ChatBI 请求完成, elapsed=%.3fs, success=%s, current_step=%s",
                elapsed,
                result.get("success"),
                result.get("current_step"),
            )

            # ------------------------------------------------
            # Validation 映射
            # ------------------------------------------------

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
                    execution=validation_data.get("execution"),
                )

            # ------------------------------------------------
            # Schema 表信息映射
            # ------------------------------------------------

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

            # ------------------------------------------------
            # 修复历史映射
            # ------------------------------------------------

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
                    "attempts": (
                        result.get("repair_attempts")
                        or len(repair_history)
                    ),
                    "is_valid": result.get("is_valid"),
                    "repair_history": repair_history,
                }

            # ------------------------------------------------
            # Result Analysis 映射
            # ------------------------------------------------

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

            # ------------------------------------------------
            # Chart Recommendation 映射
            # ------------------------------------------------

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

            # ------------------------------------------------
            # ChatResponse 统一响应
            # ------------------------------------------------

            response = ChatResponse(
                success=result.get("success", False),
                question=request.question,
                sql=result.get("sql"),
                sql_display=result.get("sql_display"),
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
                usage=normalize_value(result.get("usage")),
                error=result.get("error"),
                elapsed=elapsed,
                session_id=sid,
                turn_id=turn.turn_id,
                intent=intent,
                rewritten_question=rewritten,
            )

            response_dict = response.model_dump()

            # ------------------------------------------------
            # 保存本轮 Turn
            # ------------------------------------------------

            query_payload = _extract_query_payload(result) or {}

            rows = query_payload.get("rows") or []
            columns = query_payload.get("columns") or []

            session_manager.update_turn(
                sid,
                turn.turn_id,
                rewritten_question=rewritten,
                intent=intent,
                sql=result.get("sql"),
                sql_valid=result.get("is_valid"),
                result_columns=list(columns),
                result_data=context_manager.normalize_result_rows(
                    columns,
                    rows,
                    max_rows=100,
                ),
                chart=(
                    result.get("chart_recommendation") or {}
                ).get("chart"),
                analysis=(
                    None
                    if intent == "CHART_CHANGE"
                    else result.get("analysis")
                ),
                response=response_dict,
                status=(
                    "completed"
                    if result.get("success")
                    else "failed"
                ),
                error=result.get("error"),
            )

            return response

    except HTTPException:
        raise

    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        )

    except TimeoutError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        )

    except Exception as exc:
        logger.exception("ChatBI 请求失败")

        if "sid" in locals() and "turn" in locals():
            try:
                session_manager.update_turn(
                    sid,
                    turn.turn_id,
                    status="failed",
                    error=str(exc),
                )
            except Exception:
                logger.exception(
                    "更新失败轮次状态时发生异常"
                )

        return ChatResponse(
            success=False,
            question=request.question,
            session_id=locals().get("sid"),
            turn_id=getattr(
                locals().get("turn"),
                "turn_id",
                None,
            ),
            error=str(exc),
            elapsed=time.time() - start_time,
        )


# ============================================================
# 多轮对话 LangGraph 节点级 SSE
# ============================================================


@router.post("/chat/conversation/stream")
async def conversation_chat_stream(
    request: ChatRequest,
    runner=Depends(get_graph_runner_instance),
):
    """多轮会话的 LangGraph 节点级 SSE。

    与第五篇 Pipeline 文本流接口保持独立。
    """

    async def generate():
        conv = None
        turn = None

        try:
            # 指定 session_id 时必须读取已有会话；
            # 未指定 session_id 时才创建新会话。
            conv = _resolve_session(request.session_id)

            sid = conv.session_id

            # 与同步 Chat 使用 SessionManager 的同一会话锁机制。
            async with session_manager.async_session_lock(sid):
                conv = session_manager.get(sid)

                if conv is None:
                    raise HTTPException(
                        status_code=404,
                        detail="会话不存在或已过期，请创建新会话",
                    )

                previous_turn = conv.last_turn

                cm = ContextManager()
                compact = cm.build_compact_context(conv)

                agent = ConversationAgent(
                    runner.pipeline.agent.llm
                )

                # ConversationAgent 使用同步 LLM 接口；
                # 在异步 SSE 中必须移出事件循环。
                intent_info = await asyncio.to_thread(
                    agent.classify_intent,
                    request.question,
                    compact,
                )

                intent = intent_info["intent"]

                rewritten = await asyncio.to_thread(
                    agent.rewrite_question,
                    request.question,
                    compact,
                    intent,
                )

                # 先预留 Turn，再发送 session 事件。
                turn = session_manager.reserve_turn(
                    sid,
                    request.question,
                )

                yield (
                    "data: "
                    + json.dumps(
                        {
                            "type": "session",
                            "session_id": sid,
                            "turn_id": turn.turn_id,
                        },
                        ensure_ascii=False,
                    )
                    + "\n\n"
                )

                # 特殊意图前置条件检查。
                # SSE 必须先发送 session，再发送 error；
                # 失败的 Turn 必须明确保存为 failed。
                if intent in {"CHART_CHANGE", "EXPLAIN"} and not (
                    previous_turn
                    and previous_turn.status == "completed"
                    and _has_reusable_query_result(
                        previous_turn.response
                    )
                ):
                    message = (
                        f"{intent} 需要上一轮已完成且包含查询结果的记录，"
                        "请先完成一次成功查询。"
                    )

                    session_manager.update_turn(
                        sid,
                        turn.turn_id,
                        rewritten_question=rewritten,
                        intent=intent,
                        status="failed",
                        error=message,
                    )

                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "type": "error",
                                "message": message,
                            },
                            ensure_ascii=False,
                        )
                        + "\n\n"
                    )

                    return

                # ------------------------------------------------
                # CHART_CHANGE：仅修改图表配置
                # ------------------------------------------------

                if (
                    intent == "CHART_CHANGE"
                    and previous_turn
                    and previous_turn.response
                ):
                    result = _run_chart_only(
                        previous_turn.response,
                        request.question,
                    )

                    result.update({
                        "session_id": sid,
                        "turn_id": turn.turn_id,
                        "intent": intent,
                        "rewritten_question": rewritten,
                    })

                    execution = _extract_query_payload(result) or {}

                    session_manager.update_turn(
                        sid,
                        turn.turn_id,
                        rewritten_question=rewritten,
                        intent=intent,
                        sql=result.get("sql"),
                        sql_valid=result.get("is_valid"),
                        result_columns=execution.get("columns", []),
                        result_data=cm.normalize_result_rows(
                            execution.get("columns", []),
                            execution.get("rows", []),
                            max_rows=100,
                        ),
                        chart=(
                            result.get("chart_recommendation") or {}
                        ).get("chart"),
                        response=result,
                        status="completed",
                    )

                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "type": "complete",
                                "data": normalize_value(result),
                            },
                            ensure_ascii=False,
                            default=str,
                        )
                        + "\n\n"
                    )

                    yield "data: [DONE]\n\n"

                    return

                # ------------------------------------------------
                # EXPLAIN：仅解释上一轮查询结果
                # ------------------------------------------------

                if (
                    intent == "EXPLAIN"
                    and previous_turn
                    and previous_turn.response
                ):
                    # llm.chat() 是同步调用，
                    # 避免在 SSE 事件循环中执行网络等待。
                    result = await asyncio.to_thread(
                        _run_explain_only,
                        previous_turn.response,
                        request.question,
                        runner.pipeline.agent.llm,
                    )

                    result.update({
                        "session_id": sid,
                        "turn_id": turn.turn_id,
                        "intent": intent,
                        "rewritten_question": rewritten,
                    })

                    query_payload = _extract_query_payload(result) or {}

                    columns = query_payload.get("columns", [])
                    rows = query_payload.get("rows", [])

                    session_manager.update_turn(
                        sid,
                        turn.turn_id,
                        rewritten_question=rewritten,
                        intent=intent,
                        sql=result.get("sql"),
                        sql_valid=result.get("is_valid"),
                        result_columns=columns,
                        result_data=cm.normalize_result_rows(
                            columns,
                            rows,
                            max_rows=100,
                        ),
                        chart=(
                            result.get("chart_recommendation") or {}
                        ).get("chart"),
                        analysis=result.get("analysis"),
                        response=result,
                        status="completed",
                    )

                    yield (
                        "data: "
                        + json.dumps(
                            {
                                "type": "complete",
                                "data": normalize_value(result),
                            },
                            ensure_ascii=False,
                            default=str,
                        )
                        + "\n\n"
                    )

                    yield "data: [DONE]\n\n"

                    return

                # ------------------------------------------------
                # 普通查询：执行 LangGraph 工作流
                # ------------------------------------------------

                final_result = None

                async for event in runner.astream_with_metadata(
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
                    session_id=sid,
                    conversation_history=compact.get("turns", []),
                    current_intent=intent,
                    rewritten_question=rewritten,
                    previous_question=compact.get("last_question"),
                    previous_sql=compact.get("last_sql"),
                    previous_result={
                        "columns": compact.get("last_columns"),
                        "rows": compact.get("last_rows"),
                    },
                    conversation_context=cm.build_prompt_context(
                        compact
                    ),
                ):
                    if event.get("type") == "node":
                        yield (
                            "data: "
                            + json.dumps(
                                {
                                    "type": "status",
                                    "node": event.get("node"),
                                    "message": (
                                        f"{event.get('step') or event.get('node')} 完成"
                                    ),
                                    "data": normalize_value(
                                        event.get("data") or {}
                                    ),
                                },
                                ensure_ascii=False,
                                default=str,
                            )
                            + "\n\n"
                        )

                    elif event.get("type") == "complete":
                        final_result = event.get("result") or {}

                if final_result is None:
                    raise RuntimeError(
                        "工作流未返回最终结果"
                    )

                final_result.update({
                    "session_id": sid,
                    "turn_id": turn.turn_id,
                    "intent": intent,
                    "rewritten_question": rewritten,
                })

                # 与同步 Chat 使用相同的字段优先级，
                # 避免漏存 result_dataset 等兼容载荷。
                query_payload = (
                    _extract_query_payload(final_result) or {}
                )

                columns = query_payload.get("columns") or []
                rows = query_payload.get("rows") or []

                session_manager.update_turn(
                    sid,
                    turn.turn_id,
                    rewritten_question=rewritten,
                    intent=intent,
                    sql=final_result.get("sql"),
                    sql_valid=final_result.get("is_valid"),
                    result_columns=columns,
                    result_data=cm.normalize_result_rows(
                        columns,
                        rows,
                        max_rows=100,
                    ),
                    chart=(
                        final_result.get("chart_recommendation") or {}
                    ).get("chart"),
                    analysis=final_result.get("analysis"),
                    response=final_result,
                    status=(
                        "completed"
                        if final_result.get("success")
                        else "failed"
                    ),
                    error=final_result.get("error"),
                )

                yield (
                    "data: "
                    + json.dumps(
                        {
                            "type": "complete",
                            "data": normalize_value(final_result),
                        },
                        ensure_ascii=False,
                        default=str,
                    )
                    + "\n\n"
                )

                yield "data: [DONE]\n\n"

        except asyncio.CancelledError:
            # 仅将仍处于 pending 的 Turn 标记为 failed。
            # 若 complete 已保存成功，客户端随后断开不能反向覆盖 completed 状态。
            if conv and turn and turn.status == "pending":
                try:
                    session_manager.update_turn(
                        conv.session_id,
                        turn.turn_id,
                        status="failed",
                        error="客户端已断开流式连接",
                    )
                except Exception:
                    logger.exception(
                        "客户端断开后更新 Turn 状态失败"
                    )

            raise

        except Exception as exc:
            logger.exception(
                "多轮会话流式请求失败"
            )

            if conv and turn and turn.status == "pending":
                try:
                    session_manager.update_turn(
                        conv.session_id,
                        turn.turn_id,
                        status="failed",
                        error=str(exc),
                    )
                except Exception:
                    logger.exception(
                        "多轮会话流式请求失败后更新 Turn 状态失败"
                    )

            yield (
                "data: "
                + json.dumps(
                    {
                        "type": "error",
                        "message": str(exc),
                    },
                    ensure_ascii=False,
                )
                + "\n\n"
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


# ============================================================
# Session 会话管理 API
# ============================================================


@router.post("/sessions")
def create_session():
    """创建新的对话会话。"""

    conv = session_manager.create_session()

    return {
        "session_id": conv.session_id,
        "title": conv.title,
        "created_at": conv.created_at,
    }


@router.get("/sessions")
def list_sessions():
    """返回当前进程内的会话列表。"""

    return {
        "items": session_manager.list_sessions(),
    }


@router.get("/sessions/{session_id}")
def get_session(session_id: str):
    """读取会话及历史轮次。"""

    try:
        # 在会话锁内生成快照，
        # 避免详情序列化与当前轮次更新交错。
        with session_manager.session_lock(session_id):
            conv = session_manager.get(session_id)

            if conv is None:
                raise HTTPException(
                    status_code=404,
                    detail="会话不存在或已过期",
                )

            return conv.to_dict()

    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="会话不存在或已过期",
        )

    except TimeoutError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        )


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str):
    """等待当前轮次结束后删除会话，避免删除与会话处理并发交错。"""

    try:
        with session_manager.session_lock(session_id):
            if not session_manager.clear(session_id):
                raise HTTPException(
                    status_code=404,
                    detail="会话不存在或已过期",
                )

    except KeyError:
        raise HTTPException(
            status_code=404,
            detail="会话不存在或已过期",
        )

    except TimeoutError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        )

    return {
        "success": True,
        "session_id": session_id,
    }


# ============================================================
# 第五篇已有的 Pipeline 文本流式 API
# ============================================================


@router.post("/chat/stream")
async def chat_stream(
    request: ChatRequest,
    pipeline=Depends(get_pipeline),
):
    """第五篇已有的文本流式接口。

    该接口仍然使用 Pipeline.stream_run()，
    输出 SQL 生成阶段的模型文本。

    它不是 LangGraph 工作流节点级 SSE。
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
            logger.exception(
                "文本流式请求失败"
            )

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