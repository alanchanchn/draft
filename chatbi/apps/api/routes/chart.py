# -*- coding: utf-8 -*-


"""查询结果图表 API：同步 JSON/SSR 与 LangGraph 节点级 SSE。"""

import asyncio
import json
import logging
from config.paths import APP_TEMPLATE_DIR, STATIC_DIR

from typing import Any, Dict

from fastapi import APIRouter, Depends, Query
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates

from apps.api.dependencies import get_graph_runner_instance
from apps.service.chart_utils import build_analysis_data, build_chart_data
from apps.service.result_normalizer import normalize_value

logger = logging.getLogger("chatbi.api.chart")
router = APIRouter(prefix="/chart", tags=["chart"])
TEMPLATE_DIR = APP_TEMPLATE_DIR
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))

def _sse_event(name: str, payload: Any) -> str:
    data = json.dumps(normalize_value(payload), ensure_ascii=False, allow_nan=False)
    return f"event: {name}\ndata: {data}\n\n"


def _render_template(
    question: str, chart_data=None, analysis_data=None, sql: str = "", error: str = ""
) -> HTMLResponse:
    html = templates.env.get_template("chart_template.html").render(
        question=question,
        chart_data=normalize_value(chart_data),
        analysis_data=normalize_value(analysis_data),
        sql=sql,
        error=error,
    )
    return HTMLResponse(content=html)


@router.get("", response_class=FileResponse)
async def chart_ui():
    page = STATIC_DIR / "chart.html"
    return FileResponse(str(page), media_type="text/html; charset=utf-8")


@router.get("/data")
async def get_chart_data(
    question: str = Query(..., min_length=1, max_length=2000),
    top_k: int = Query(5, ge=1, le=20),
    result_limit: int = Query(100, ge=1, le=1000),
    auto_repair: bool = True,
    analysis_enabled: bool = True,
    runner=Depends(get_graph_runner_instance),
):
    try:
        result = await asyncio.to_thread(
            runner.run,
            question=question,
            top_k=top_k,
            execute=True,
            do_validate=True,
            auto_repair=auto_repair,
            result_limit=result_limit,
            analysis_enabled=analysis_enabled,
            chart_enabled=True,
        )
        payload: Dict[str, Any] = {
            "success": result.get("success", False),
            "question": question,
            "sql": result.get("sql"),
            "result_dataset": result.get("result_dataset"),
            "chart": build_chart_data(result),
            "chart_recommendation": result.get("chart_recommendation"),
            "chart_status": result.get("chart_status"),
            "chart_error": result.get("chart_error"),
            "analysis": build_analysis_data(result),
            "error": result.get("error"),
        }
        return JSONResponse(content=normalize_value(payload))
    except Exception as exc:
        logger.exception("获取图表 JSON 数据失败")
        return JSONResponse(
            status_code=500, content={"success": False, "error": str(exc)}
        )


@router.get("/render", response_class=HTMLResponse)
async def render_chart(
    question: str = Query(..., min_length=1, max_length=2000),
    top_k: int = Query(5, ge=1, le=20),
    result_limit: int = Query(100, ge=1, le=1000),
    auto_repair: bool = True,
    analysis_enabled: bool = True,
    runner=Depends(get_graph_runner_instance),
):
    try:
        result = await asyncio.to_thread(
            runner.run,
            question=question,
            top_k=top_k,
            execute=True,
            do_validate=True,
            auto_repair=auto_repair,
            result_limit=result_limit,
            analysis_enabled=analysis_enabled,
            chart_enabled=True,
        )
        if not result.get("success", False):
            return _render_template(question, error=result.get("error") or "查询未成功")
        chart = build_chart_data(result)
        return _render_template(
            question=question,
            chart_data=chart,
            analysis_data=build_analysis_data(result),
            sql=result.get("sql") or "",
            error=(result.get("chart_error") or "") if chart is None else "",
        )
    except Exception as exc:
        logger.exception("服务端图表渲染失败")
        return _render_template(question, error=str(exc))


@router.get("/stream")
async def stream_chart(
    question: str = Query(..., min_length=1, max_length=2000),
    top_k: int = Query(5, ge=1, le=20),
    result_limit: int = Query(100, ge=1, le=1000),
    auto_repair: bool = True,
    analysis_enabled: bool = True,
    runner=Depends(get_graph_runner_instance),
):
    async def events():
        try:
            yield _sse_event(
                "start",
                {"question": question, "message": "开始处理"},
            )

            async for event in runner.astream_with_metadata(
                question=question,
                top_k=top_k,
                execute=True,
                do_validate=True,
                auto_repair=auto_repair,
                result_limit=result_limit,
                analysis_enabled=analysis_enabled,
                chart_enabled=True,
            ):
                if event.get("type") == "node":
                    yield _sse_event(
                        "status",
                        {
                            "node": event.get("node"),
                            "step": event.get("step"),
                            "data": event.get("data") or {},
                        },
                    )
                elif event.get("type") == "complete":
                    final = event.get("result") or {}

                    yield _sse_event(
                        "complete",
                        {
                            "success": final.get("success", False),
                            "sql": final.get("sql"),
                            "chart": build_chart_data(final),
                            "chart_recommendation": final.get("chart_recommendation"),
                            "chart_status": final.get("chart_status"),
                            "chart_error": final.get("chart_error"),
                            "analysis": build_analysis_data(final),
                            "result_dataset": final.get("result_dataset"),
                            "error": final.get("error"),
                        },
                    )
            yield _sse_event("done", {"finished": True})
        except asyncio.CancelledError:
            logger.info("客户端断开图表 SSE 连接")
            raise
        except Exception as exc:
            logger.exception("图表 SSE 执行失败")
            yield _sse_event("error", {"message": str(exc)})
            yield _sse_event("done", {"finished": True})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )