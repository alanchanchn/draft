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

from apps.service.result_normalizer import normalize_value

from ..dependencies import get_graph_runner_instance
from ..models import ChatRequest

logger = logging.getLogger("chatbi.api.stream")

router = APIRouter()


def _sse_event(event_name: str, data) -> str:
    """
    生成标准 SSE 消息。

    先通过公共 normalize_value() 递归转换特殊类型，
    再生成严格 JSON，避免 bytes 和 NaN/Infinity 破坏事件数据。
    """

    payload = json.dumps(normalize_value(data), ensure_ascii=False, allow_nan=False)

    return f"event: {event_name}\ndata: {payload}\n\n"


@router.post("/api/v1/chat/workflow/stream")
async def chat_workflow_stream(
    request: ChatRequest, runner=Depends(get_graph_runner_instance)
):
    """
    LangGraph 节点级流式接口。

    与第五章 /api/v1/chat/stream 文本流接口相互独立。
    """

    logger.info("收到 LangGraph 流式请求: %s", request.question)

    async def generate():
        try:
            # 1. 开始事件

            yield _sse_event(
                "start", {"message": "开始处理", "question": request.question}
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
                max_tokens=request.max_tokens,
                result_limit=request.result_limit,
                analysis_enabled=request.analysis_enabled,
                chart_enabled=request.chart_enabled,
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
                            "state": public_state,
                        },
                    )

                    # SQL 生成或修复节点产生 SQL 时发送 SQL 事件。

                    if node_data.get("sql"):
                        yield _sse_event(
                            "sql",
                            {"node": event.get("node"), "sql": node_data.get("sql")},
                        )
                    # 校验节点产生结果时发送校验事件。

                    if "validation" in node_data:
                        validation = node_data.get("validation") or {}
                        yield _sse_event(
                            "validation",
                            {
                                "valid": validation.get("valid"),
                                "errors": validation.get("errors", []),
                                "is_valid": node_data.get("is_valid"),
                            },
                        )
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
                                    "error": last_repair.get("error"),
                                },
                            )
                    # 执行节点产生 execution 时发送执行结果。

                    if "execution" in node_data:
                        execution = node_data.get("execution") or {}
                        yield _sse_event(
                            "result",
                            {
                                "success": execution.get("success"),
                                "columns": execution.get("columns", []),
                                "row_count": execution.get("row_count"),
                                "data": execution.get("rows", []),
                                "error": execution.get("error"),
                            },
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
                            "validation_status": final_result.get("validation_status"),
                            "repair_attempts": final_result.get("repair_attempts", 0),
                            "execution": final_result.get("execution"),
                            "result_dataset": final_result.get("result_dataset"),
                            "analysis": final_result.get("analysis"),
                            "analysis_status": final_result.get("analysis_status"),
                            "analysis_error": final_result.get("analysis_error"),
                            "chart_recommendation": final_result.get(
                                "chart_recommendation"
                            ),
                            "chart_status": final_result.get("chart_status"),
                            "chart_error": final_result.get("chart_error"),
                            "error": final_result.get("error"),
                            # 保留第七篇 complete 事件中的完整 result 对象。
                            "result": final_result,
                        },
                    )
            # 3. 异步迭代正常结束后发送 done。

            yield "event: done\ndata: [DONE]\n\n"
        except Exception:
            logger.exception("LangGraph 节点级流式执行失败")
            yield _sse_event(
                "error",
                {
                    "code": "WORKFLOW_ERROR",
                    "message": "工作流执行失败",
                },
            )
            # done 只表示 SSE 数据流结束，不表示业务成功。

            yield "event: done\ndata: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )