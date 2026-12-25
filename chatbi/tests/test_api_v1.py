
# -*- coding: utf-8 -*-

"""标准业务 API v1 路由测试。

使用 Mock GraphRunner 和 Mock Pipeline，
不连接真实 LLM、RAG、Embedding 或数据库。
"""

import pytest
from copy import deepcopy
from types import SimpleNamespace
from fastapi.testclient import TestClient

from apps.api.dependencies import (
    get_graph_runner_instance,
    get_pipeline,
)
from apps.api.main import app
from apps.api.routes import api_v1
from apps.conversation.session_manager import session_manager


class FakeRunner:
    """模拟 ChatBIGraphRunner。"""

    def __init__(self):
        self.call_kwargs = None
        self.run_calls = 0
        # 与当前 API 路由访问的真实 GraphRunner 结构保持一致。
        self.pipeline = SimpleNamespace(
            agent=SimpleNamespace(llm=None)
        )

    def run(self, **kwargs):
        self.call_kwargs = kwargs
        self.run_calls += 1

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

    def __init__(self):
        # API 路由在调用 run() 前也会访问 runner.pipeline.agent.llm。
        self.pipeline = SimpleNamespace(
            agent=SimpleNamespace(llm=None)
        )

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
        ("/api/v1/chat/conversation/stream", "POST"),

        ("/api/v1/sessions", "POST"),
        ("/api/v1/sessions", "GET"),
        ("/api/v1/sessions/{session_id}", "GET"),
        ("/api/v1/sessions/{session_id}", "DELETE"),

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

    # 验证请求参数完整传递给 Runner，包括多轮对话上下文参数。
    expected_kwargs = {
        # 原有查询参数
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

        # 多轮对话上下文参数
        "session_id": data["session_id"],
        "conversation_history": [],
        "current_intent": "QUERY",
        "rewritten_question": "查询测试值",
        "previous_question": None,
        "previous_sql": None,
        "previous_result": {
            "columns": [],
            "rows": [],
        },
        "conversation_context": "",
    }

    assert runner.call_kwargs == expected_kwargs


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


# ============================================================
# 多轮特殊意图分支：图表切换与结果解释
# ============================================================


def _create_completed_query(client, runner, question="查询测试值"):
    """通过公开 API 创建一轮可复用的成功查询，并返回会话 ID。"""

    app.dependency_overrides[get_graph_runner_instance] = lambda: runner
    response = client.post(
        "/api/v1/chat",
        json={"question": question},
    )
    assert response.status_code == 200
    assert response.json()["success"] is True
    return response.json()["session_id"]


def test_extract_query_payload_skips_explicit_failure_and_invalid_shapes():
    response = {
        "execution": {
            "success": False,
            "columns": ["bad"],
            "rows": [[1]],
        },
        "result": {
            "columns": ["value", 1],
            "rows": [[1]],
        },
        "result_dataset": {
            "success": True,
            "columns": ["value"],
            "rows": [[1]],
        },
    }

    assert api_v1._extract_query_payload(response) == response["result_dataset"]
    assert api_v1._extract_query_payload({
        "execution": {"success": False, "columns": ["value"], "rows": [[1]]}
    }) is None


def test_chart_only_does_not_call_runner_and_uses_last_chart_type(client):
    runner = FakeRunner()
    session_id = _create_completed_query(client, runner)
    previous_turn = session_manager.get(session_id).last_turn
    previous_response = deepcopy(previous_turn.response)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "柱状图改成折线图",
            "session_id": session_id,
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert runner.run_calls == 1
    assert data["chart_recommendation"]["chart"]["chart_type"] == "line"
    assert data["chart_recommendation"]["model"] is None
    assert data["chart_recommendation"]["usage"] is None
    assert data["chart_recommendation"]["error"] is None
    assert data["chart_status"] == "success"
    assert data["chart_error"] is None

    # 特殊意图只能生成新响应，不能改写上一轮响应中的嵌套对象。
    assert previous_turn.response == previous_response
    assert session_manager.get(session_id).turns[0].response == previous_response


def test_explain_only_sets_analysis_status_without_calling_runner(client):
    class ExplainLLM:
        def chat(self, **kwargs):
            class Response:
                content = "根据查询结果，测试值为 1。"
                model = "explain-model"
                usage = {"total_tokens": 12}

            return Response()

    runner = FakeRunner()
    session_id = _create_completed_query(client, runner)
    runner.pipeline.agent.llm = ExplainLLM()

    previous_turn = session_manager.get(session_id).last_turn
    previous_response = deepcopy(previous_turn.response)
    previous_chart_status = previous_response.get("chart_status")

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "解释一下这个结果",
            "session_id": session_id,
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert runner.run_calls == 1
    assert data["analysis_status"] == "success"
    assert data["analysis_error"] is None
    assert data["analysis"]["content"] == "根据查询结果，测试值为 1。"
    assert data["analysis"]["model"] == "explain-model"
    assert data["analysis"]["usage"] == {"total_tokens": 12}

    # EXPLAIN 不应改变上一轮的图表配置和响应对象。
    assert previous_turn.response == previous_response
    assert session_manager.get(session_id).turns[0].response == previous_response
    assert data["chart_status"] == previous_chart_status


def test_chart_only_rejects_query_payload_with_success_false():
    previous_response = {
        "execution": {
            "success": False,
            "columns": ["value"],
            "rows": [[1]],
        }
    }

    with pytest.raises(ValueError, match="完整查询结果"):
        api_v1._run_chart_only(previous_response, "换成折线图")


def test_chart_only_deep_copies_nested_response_objects():
    previous_response = {
        "success": True,
        "question": "原问题",
        "execution": {
            "success": True,
            "columns": ["value"],
            "rows": [[1]],
        },
        "chart_recommendation": {
            "success": True,
            "model": "old-model",
            "usage": {"tokens": 10},
            "error": "old-error",
            "chart": {"chart_type": "bar", "options": {"legend": True}},
        },
    }
    original = deepcopy(previous_response)

    result = api_v1._run_chart_only(previous_response, "柱状图改成折线图")

    assert result["chart_recommendation"]["chart"]["chart_type"] == "line"
    assert result["chart_recommendation"]["model"] is None
    assert result["chart_recommendation"]["usage"] is None
    assert result["chart_recommendation"]["error"] is None
    assert result["chart_status"] == "success"
    assert result["chart_error"] is None
    assert previous_response == original


def test_explain_only_deep_copies_nested_response_objects():
    class ExplainLLM:
        def chat(self, **kwargs):
            return SimpleNamespace(
                content="解释结果",
                model="explain-model",
                usage={"tokens": 5},
            )

    previous_response = {
        "success": True,
        "question": "原问题",
        "sql": "SELECT 1",
        "execution": {
            "success": True,
            "columns": ["value"],
            "rows": [[1]],
        },
        "chart_recommendation": {
            "chart": {"chart_type": "bar", "options": {"legend": True}},
        },
        "chart_status": "success",
    }
    original = deepcopy(previous_response)

    result = api_v1._run_explain_only(
        previous_response,
        "解释一下",
        ExplainLLM(),
    )

    assert result["analysis_status"] == "success"
    assert result["analysis_error"] is None
    assert result["analysis"]["content"] == "解释结果"
    assert result["chart_recommendation"] == original["chart_recommendation"]
    assert result["chart_status"] == "success"
    assert previous_response == original
