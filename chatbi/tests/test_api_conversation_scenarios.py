# -*- coding: utf-8 -*-
"""ChatBI 多轮对话 API 场景测试。

测试范围对应第十二篇第 9.6 节中能够通过 pytest + FastAPI TestClient
稳定自动化验证的项目：
- 会话生命周期；
- 同步 Chat；
- 多轮 SSE 事件；
- 特殊意图前置条件；
- 查询载荷兼容；
- 图表变更与解释分支；
- 会话锁及并发隔离。

所有测试均使用 FakeRunner，不连接真实 LLM、RAG、Embedding 或数据库。
"""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from apps.agent.conversation_agent import ConversationAgent
from apps.api.dependencies import get_graph_runner_instance
from apps.api.models import ChatRequest
from apps.api.main import app
from apps.api.routes.api_v1 import (
    _extract_query_payload,
    _has_reusable_query_result,
    conversation_chat_stream,
)
from apps.conversation.session_manager import session_manager


BASE = "/api/v1"
CHAT_URL = f"{BASE}/chat"
SSE_URL = f"{BASE}/chat/conversation/stream"


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


def make_result(question="测试查询"):
    """构造符合当前 ChatResponse 映射要求的 GraphRunner 结果。"""
    payload = {
        "columns": ["name", "total"],
        "rows": [["张三", 10], ["李四", 6]],
        "row_count": 2,
        "limit": 100,
        "success": True,
        "error": None,
    }
    return {
        "success": True,
        "question": question,
        "sql": "SELECT name, COUNT(*) AS total FROM demo GROUP BY name",
        "sql_display": "SELECT name, COUNT(*) AS total FROM demo GROUP BY name",
        "sql_raw": None,
        "is_valid": True,
        "validation": {
            "valid": True,
            "is_select": True,
            "is_safe": True,
            "validation_level": "syntax_only",
            "errors": [],
            "sql_parsed": "SELECT name, COUNT(*) AS total FROM demo GROUP BY name",
            "explain": None,
            "execution": None,
        },
        "databases": ["demo_db"],
        "primary_database": "demo_db",
        "tables": [],
        "repair_attempts": 0,
        "repair_history": [],
        "execution": dict(payload),
        "result_dataset": dict(payload),
        "analysis": {
            "success": True,
            "skipped": False,
            "content": "张三的数量最高。",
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
                "title": "测试结果",
                "x": "name",
                "y": "total",
                "reason": "测试图表",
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


class FakeLLM:
    def chat(self, messages, temperature=0.1):
        return SimpleNamespace(content="根据查询结果，张三的数量最高。", model="fake-llm")


class FakeRunner:
    """模拟同步和异步 GraphRunner。"""

    def __init__(self, *, raise_sync=False, raise_stream=False, events=None):
        self.raise_sync = raise_sync
        self.raise_stream = raise_stream
        self.events = events
        self.run_calls = []
        self.stream_calls = []
        self.pipeline = SimpleNamespace(
            agent=SimpleNamespace(llm=FakeLLM())
        )

    def run(self, **kwargs):
        self.run_calls.append(kwargs)
        if self.raise_sync:
            raise RuntimeError("FakeRunner 同步执行异常")
        return make_result(kwargs.get("question", "测试查询"))

    async def astream_with_metadata(self, **kwargs):
        self.stream_calls.append(kwargs)
        if self.raise_stream:
            raise RuntimeError("FakeRunner SSE 执行异常")
        if self.events is not None:
            for event in self.events:
                yield event
            return
        yield {
            "type": "node",
            "node": "sql_generation",
            "step": "SQL 生成",
            "data": {"sql": "SELECT 1"},
        }
        yield {"type": "complete", "result": make_result(kwargs.get("question", "测试查询"))}


@pytest.fixture

def runner():
    return FakeRunner()


@pytest.fixture

def client():
    original_overrides = app.dependency_overrides.copy()
    with TestClient(app) as test_client:
        try:
            yield test_client
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(original_overrides)


@pytest.fixture(autouse=True)
def clean_sessions():
    """每个测试前后清理模块级 SessionManager 单例中的会话。"""
    with session_manager._lock:
        ids = list(session_manager._sessions)
    for sid in ids:
        try:
            with session_manager.session_lock(sid):
                session_manager.clear(sid)
        except (KeyError, TimeoutError):
            pass
    yield
    with session_manager._lock:
        ids = list(session_manager._sessions)
    for sid in ids:
        try:
            with session_manager.session_lock(sid):
                session_manager.clear(sid)
        except (KeyError, TimeoutError):
            pass


def install_runner(runner):
    app.dependency_overrides[get_graph_runner_instance] = lambda: runner


def force_intent(monkeypatch, intent):
    """按当前 ConversationAgent.classify_intent 的真实签名固定意图。"""
    monkeypatch.setattr(
        ConversationAgent,
        "classify_intent",
        lambda self, question, compact_context: {
            "intent": intent,
            "reason": "pytest forced intent",
        },
    )
    monkeypatch.setattr(
        ConversationAgent,
        "rewrite_question",
        lambda self, question, compact_context, current_intent: question.strip(),
    )


def seed_previous_turn(state, response_override="__default__"):
    """构造指定历史状态，返回 session_id。"""
    conv = session_manager.create_session()
    turn = session_manager.reserve_turn(conv.session_id, "上一轮测试查询")

    if state == "failed":
        session_manager.update_turn(
            conv.session_id, turn.turn_id,
            status="failed", error="上一轮模拟失败", response=None,
        )
    elif state == "completed_no_response":
        session_manager.update_turn(
            conv.session_id, turn.turn_id,
            status="completed", response=None,
        )
    elif state == "completed_incomplete":
        bad_response = {
            "execution": {"columns": ["name"]},
            "result": {"rows": [["张三"]]},
            "result_dataset": {"columns": [], "rows": []},
        }
        session_manager.update_turn(
            conv.session_id, turn.turn_id,
            status="completed", response=bad_response,
        )
    elif state == "completed_valid":
        response = make_result("上一轮测试查询")
        if response_override != "__default__":
            response = response_override
        session_manager.update_turn(
            conv.session_id, turn.turn_id,
            status="completed", response=response,
            sql=response.get("sql"), result_columns=["name", "total"],
            result_data=[["张三", 10], ["李四", 6]],
        )
    elif state != "empty":
        raise ValueError(f"未知历史状态: {state}")
    return conv.session_id


def parse_sse_events(text):
    """解析本项目 data: JSON / data: [DONE] 格式的 SSE 文本。"""
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        data_lines = [line[6:] for line in block.splitlines() if line.startswith("data: ")]
        if not data_lines:
            continue
        data = "\n".join(data_lines)
        if data == "[DONE]":
            events.append("[DONE]")
        else:
            try:
                events.append(json.loads(data))
            except json.JSONDecodeError:
                events.append(data)
    return events


# ---------------------------------------------------------------------------
# API-01 ~ API-07：会话生命周期
# ---------------------------------------------------------------------------


def test_api_01_create_session(client):
    response = client.post(f"{BASE}/sessions")
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"]
    assert data["title"] == "新会话"
    assert data["created_at"] is not None


def test_api_02_first_chat_creates_session(client, runner):
    install_runner(runner)
    response = client.post(CHAT_URL, json={"question": "统计测试数据"})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["session_id"]
    assert data["turn_id"] == 1
    assert data["intent"] == "QUERY"


def test_api_03_two_chats_reuse_same_session(client, runner):
    install_runner(runner)
    first = client.post(CHAT_URL, json={"question": "统计测试数据"}).json()
    second = client.post(CHAT_URL, json={
        "question": "再按人员排序",
        "session_id": first["session_id"],
    }).json()
    assert second["session_id"] == first["session_id"]
    assert second["turn_id"] == first["turn_id"] + 1


def test_api_04_list_sessions_contains_created_session(client):
    created = client.post(f"{BASE}/sessions").json()
    response = client.get(f"{BASE}/sessions")
    assert response.status_code == 200
    assert any(item["session_id"] == created["session_id"] for item in response.json()["items"])


def test_api_05_get_session_detail_and_turn_order(client, runner):
    install_runner(runner)
    first = client.post(CHAT_URL, json={"question": "第一轮查询"}).json()
    client.post(CHAT_URL, json={"question": "第二轮查询", "session_id": first["session_id"]})
    detail = client.get(f"{BASE}/sessions/{first['session_id']}")
    assert detail.status_code == 200
    turns = detail.json()["turns"]
    assert [turn["turn_id"] for turn in turns] == [1, 2]
    assert [turn["question"] for turn in turns] == ["第一轮查询", "第二轮查询"]


def test_api_06_delete_session(client):
    created = client.post(f"{BASE}/sessions").json()
    sid = created["session_id"]
    response = client.delete(f"{BASE}/sessions/{sid}")
    assert response.status_code == 200
    assert response.json() == {"success": True, "session_id": sid}
    assert client.get(f"{BASE}/sessions/{sid}").status_code == 404


def test_api_07_deleted_or_unknown_session_id_is_not_recreated(client, runner):
    install_runner(runner)
    sid = "session_does_not_exist"
    response = client.post(CHAT_URL, json={"question": "查询", "session_id": sid})
    assert response.status_code == 404
    assert "会话不存在或已过期" in response.json()["detail"]
    assert session_manager.get(sid) is None


# ---------------------------------------------------------------------------
# API-08 ~ API-13：同步 Chat
# ---------------------------------------------------------------------------


def test_api_08_sync_chat_returns_first_turn_metadata(client, runner):
    install_runner(runner)
    response = client.post(CHAT_URL, json={"question": "统计测试数据"})
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"]
    assert data["turn_id"] == 1
    assert data["intent"] == "QUERY"
    assert data["rewritten_question"] == "统计测试数据"
    assert data["result"]["columns"] == ["name", "total"]


def test_api_09_sync_followup_passes_history_to_runner(client, runner, monkeypatch):
    install_runner(runner)
    first = client.post(CHAT_URL, json={"question": "统计各人员项目数量"}).json()
    monkeypatch.setattr(
        ConversationAgent,
        "classify_intent",
        lambda self, question, compact_context: {"intent": "FOLLOW_UP", "reason": "test"},
    )
    monkeypatch.setattr(
        ConversationAgent,
        "rewrite_question",
        lambda self, question, compact_context, intent: "统计各人员项目数量，并按数量降序排列",
    )
    response = client.post(CHAT_URL, json={
        "question": "按数量降序排列",
        "session_id": first["session_id"],
    })
    assert response.status_code == 200
    assert response.json()["intent"] == "FOLLOW_UP"
    assert response.json()["rewritten_question"] == "统计各人员项目数量，并按数量降序排列"
    assert runner.run_calls[-1]["conversation_history"]


def test_api_10_normal_chat_response_fields_and_types(client, runner):
    install_runner(runner)
    data = client.post(CHAT_URL, json={"question": "普通查询"}).json()
    for key in ("success", "question", "session_id", "turn_id", "intent", "rewritten_question", "result"):
        assert key in data
    assert isinstance(data["success"], bool)
    assert isinstance(data["turn_id"], int)
    assert isinstance(data["result"], dict)

    # 普通查询应将本轮分析结果保存到 Turn.analysis。
    turn = session_manager.get(data["session_id"]).last_turn
    assert turn.analysis == make_result()["analysis"]


@pytest.mark.parametrize(
    ("intent", "question"),
    [("CHART_CHANGE", "换成柱状图"), ("EXPLAIN", "为什么张三最高")],
)
def test_api_11_special_branch_response_fields(client, runner, monkeypatch, intent, question):
    install_runner(runner)
    sid = seed_previous_turn("completed_valid")
    force_intent(monkeypatch, intent)
    response = client.post(CHAT_URL, json={"question": question, "session_id": sid})
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"] == sid
    assert data["turn_id"] == 2
    assert data["intent"] == intent
    assert data["rewritten_question"] == question
    assert data["success"] is True


def test_chat_session_lock_timeout(client, runner, monkeypatch):
    """API-12：持有同一会话锁时，同步 Chat 超时且不预留 Turn。"""
    install_runner(runner)
    monkeypatch.setattr(session_manager, "lock_timeout_seconds", 0.1)
    conv = session_manager.create_session()
    with session_manager.session_lock(conv.session_id):
        response = client.post(CHAT_URL, json={
            "question": "锁超时测试",
            "session_id": conv.session_id,
        })
    assert response.status_code == 409
    assert response.json()["detail"] == "等待会话锁超时，请稍后重试"
    assert len(session_manager.get(conv.session_id).turns) == 0


@pytest.mark.parametrize("intent", ["CHART_CHANGE", "EXPLAIN"])
def test_sync_special_intent_without_reusable_result(client, runner, monkeypatch, intent):
    """API-13：没有可复用上一轮结果时，同步接口 409 且不新增 Turn。"""
    install_runner(runner)
    sid = seed_previous_turn("empty")
    force_intent(monkeypatch, intent)
    before = len(session_manager.get(sid).turns)
    response = client.post(CHAT_URL, json={
        "question": "换成柱状图" if intent == "CHART_CHANGE" else "解释一下",
        "session_id": sid,
    })
    assert response.status_code == 409
    assert intent in response.json()["detail"]
    assert len(session_manager.get(sid).turns) == before


# ---------------------------------------------------------------------------
# API-14 ~ API-20：多轮 SSE
# ---------------------------------------------------------------------------


def test_api_14_sse_session_event_contains_session_and_turn(client, runner):
    install_runner(runner)
    response = client.post(SSE_URL, json={"question": "SSE 首轮查询"})
    assert response.status_code == 200
    events = parse_sse_events(response.text)
    session_event = next(event for event in events if isinstance(event, dict) and event.get("type") == "session")
    assert session_event["session_id"]
    assert session_event["turn_id"] == 1


def test_api_15_sse_emits_status_event_when_runner_emits_node(client):
    runner = FakeRunner(events=[
        {"type": "node", "node": "sql_generation", "step": "SQL 生成", "data": {}},
        {"type": "complete", "result": make_result()},
    ])
    install_runner(runner)
    response = client.post(SSE_URL, json={"question": "SSE 状态测试"})
    events = parse_sse_events(response.text)
    assert any(isinstance(event, dict) and event.get("type") == "status" for event in events)


def test_api_16_sse_normal_completion_and_done_marker(client, runner):
    install_runner(runner)
    response = client.post(SSE_URL, json={"question": "SSE 正常完成"})
    events = parse_sse_events(response.text)
    types = [event.get("type") for event in events if isinstance(event, dict)]
    assert "complete" in types
    assert events[-1] == "[DONE]"
    sid = next(event["session_id"] for event in events if isinstance(event, dict) and event.get("type") == "session")
    turn = session_manager.get(sid).last_turn
    assert turn.status == "completed"
    # SSE 普通查询同样应保存本轮分析结果。
    assert turn.analysis == make_result()["analysis"]


@pytest.mark.parametrize(
    ("intent", "question"),
    [("CHART_CHANGE", "换成柱状图"), ("EXPLAIN", "为什么张三最高")],
)
def test_api_17_sse_special_intent_success(client, runner, monkeypatch, intent, question):
    install_runner(runner)
    sid = seed_previous_turn("completed_valid")
    force_intent(monkeypatch, intent)
    response = client.post(SSE_URL, json={"question": question, "session_id": sid})
    events = parse_sse_events(response.text)
    types = [event.get("type") for event in events if isinstance(event, dict)]
    assert types[:2] == ["session", "complete"]
    assert events[-1] == "[DONE]"

    turns = session_manager.get(sid).turns
    assert len(turns) == 2
    assert turns[-1].status == "completed"
    if intent == "CHART_CHANGE":
        # 图表变更不保存当前 Turn 的分析字段。
        assert turns[-1].analysis is None
    elif intent == "EXPLAIN":
        # 解释分支保存本轮新生成的分析结果。
        assert turns[-1].analysis is not None
        assert turns[-1].analysis["content"] == "根据查询结果，张三的数量最高。"


@pytest.mark.parametrize("intent", ["CHART_CHANGE", "EXPLAIN"])
def test_api_18_sse_special_intent_failure(client, runner, monkeypatch, intent):
    install_runner(runner)
    sid = seed_previous_turn("empty")
    force_intent(monkeypatch, intent)
    response = client.post(SSE_URL, json={
        "question": "换成柱状图" if intent == "CHART_CHANGE" else "解释一下",
        "session_id": sid,
    })
    events = parse_sse_events(response.text)
    types = [event.get("type") for event in events if isinstance(event, dict)]
    assert types == ["session", "error"]
    turns = session_manager.get(sid).turns
    assert len(turns) == 2
    assert turns[-1].status == "failed"
    assert turns[-1].intent == intent
    assert events[-1] != "[DONE]"  # 当前失败分支没有发送 [DONE]


def test_api_19_sse_runner_exception_marks_turn_failed(client):
    install_runner(FakeRunner(raise_stream=True))
    response = client.post(SSE_URL, json={"question": "触发 SSE 异常"})
    events = parse_sse_events(response.text)
    error_event = next(event for event in events if isinstance(event, dict) and event.get("type") == "error")
    assert "FakeRunner SSE 执行异常" in error_event["message"]
    sid = next(event["session_id"] for event in events if isinstance(event, dict) and event.get("type") == "session")
    assert session_manager.get(sid).last_turn.status == "failed"


def test_api_20_sse_complete_is_emitted_once_and_turn_stays_completed(client, runner):
    install_runner(runner)
    response = client.post(SSE_URL, json={"question": "检查 SSE 是否重复结束"})
    events = parse_sse_events(response.text)
    complete_count = sum(
        1 for event in events
        if isinstance(event, dict) and event.get("type") == "complete"
    )
    assert complete_count == 1
    assert events.count("[DONE]") == 1
    sid = next(event["session_id"] for event in events if isinstance(event, dict) and event.get("type") == "session")
    assert session_manager.get(sid).last_turn.status == "completed"


# ---------------------------------------------------------------------------
# SP-01 ~ SP-04：特殊意图前置条件矩阵
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["empty", "failed", "completed_no_response", "completed_incomplete"])
@pytest.mark.parametrize("intent", ["CHART_CHANGE", "EXPLAIN"])
def test_sync_special_intent_rejects_all_invalid_history_states(
    client, runner, monkeypatch, state, intent
):
    install_runner(runner)
    sid = seed_previous_turn(state)
    force_intent(monkeypatch, intent)
    before = len(session_manager.get(sid).turns)
    response = client.post(CHAT_URL, json={
        "question": "换成柱状图" if intent == "CHART_CHANGE" else "解释一下",
        "session_id": sid,
    })
    assert response.status_code == 409
    assert len(session_manager.get(sid).turns) == before


@pytest.mark.parametrize("state", ["empty", "failed", "completed_no_response", "completed_incomplete"])
@pytest.mark.parametrize("intent", ["CHART_CHANGE", "EXPLAIN"])
def test_sse_special_intent_rejects_all_invalid_history_states(
    client, runner, monkeypatch, state, intent
):
    install_runner(runner)
    sid = seed_previous_turn(state)
    force_intent(monkeypatch, intent)
    before = len(session_manager.get(sid).turns)
    response = client.post(SSE_URL, json={
        "question": "换成柱状图" if intent == "CHART_CHANGE" else "解释一下",
        "session_id": sid,
    })
    events = parse_sse_events(response.text)
    types = [event.get("type") for event in events if isinstance(event, dict)]
    assert types == ["session", "error"]
    turns = session_manager.get(sid).turns
    assert len(turns) == before + 1
    assert turns[-1].status == "failed"
    assert turns[-1].intent == intent


# ---------------------------------------------------------------------------
# DATA-01 ~ DATA-07：查询载荷兼容
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "expected_columns", "expected_rows"),
    [
        ({"execution": {"columns": ["a"], "rows": [[1]]}}, ["a"], [[1]]),
        ({"result": {"columns": ["b"], "rows": [[2]]}}, ["b"], [[2]]),
        ({"result_dataset": {"columns": ["c"], "rows": [[3]]}}, ["c"], [[3]]),
        ({"execution": {"columns": ["bad"]}, "result": {"columns": ["d"], "rows": [[4]]}}, ["d"], [[4]]),
        ({"execution": {"rows": [[5]]}, "result_dataset": {"columns": ["e"], "rows": [[5]]}}, ["e"], [[5]]),
    ],
)
def test_data_payload_extracts_first_complete_compatible_field(response, expected_columns, expected_rows):
    payload = _extract_query_payload(response)
    assert payload["columns"] == expected_columns
    assert payload["rows"] == expected_rows
    assert _has_reusable_query_result(response) is True


@pytest.mark.parametrize(
    "response",
    [
        {
            "execution": {"columns": ["a"]},
            "result": {"rows": [[1]]},
            "result_dataset": {"columns": [], "rows": []},
        },
        {},
    ],
)
def test_data_payload_rejects_incomplete_or_missing_fields(response):
    assert _extract_query_payload(response) is None
    assert _has_reusable_query_result(response) is False


def test_data_payload_accepts_empty_rows_when_columns_are_defined():
    response = {"execution": {"columns": ["a"], "rows": []}}
    assert _extract_query_payload(response) == response["execution"]


# ---------------------------------------------------------------------------
# SP-05 ~ SP-08：图表变更与解释分支
# ---------------------------------------------------------------------------


def test_sp_05_chart_change_reuses_previous_result_without_runner_run(client, runner, monkeypatch):
    install_runner(runner)
    sid = seed_previous_turn("completed_valid")
    previous_analysis = session_manager.get(sid).last_turn.analysis
    force_intent(monkeypatch, "CHART_CHANGE")
    response = client.post(CHAT_URL, json={"question": "换成柱状图", "session_id": sid})
    assert response.status_code == 200
    assert response.json()["chart_recommendation"]["chart"]["chart_type"] == "bar"
    assert runner.run_calls == []

    turns = session_manager.get(sid).turns
    assert len(turns) == 2
    assert turns[-1].analysis is None
    # 图表变更不能清除上一轮 Turn 的分析结果。
    assert turns[0].analysis == previous_analysis


def test_sp_06_explain_uses_previous_query_and_llm(client, runner, monkeypatch):
    install_runner(runner)
    sid = seed_previous_turn("completed_valid")
    force_intent(monkeypatch, "EXPLAIN")
    response = client.post(CHAT_URL, json={"question": "为什么张三最高", "session_id": sid})
    assert response.status_code == 200
    assert response.json()["analysis"]["content"] == "根据查询结果，张三的数量最高。"
    assert runner.run_calls == []

    turns = session_manager.get(sid).turns
    assert len(turns) == 2
    # EXPLAIN 保存的是本轮由 FakeLLM 生成的分析结果。
    assert turns[-1].analysis is not None
    assert turns[-1].analysis["content"] == "根据查询结果，张三的数量最高。"


def test_sp_07_chart_change_without_complete_data_is_rejected_before_chart_branch(client, runner, monkeypatch):
    install_runner(runner)
    sid = seed_previous_turn("completed_incomplete")
    force_intent(monkeypatch, "CHART_CHANGE")
    response = client.post(CHAT_URL, json={"question": "换成柱状图", "session_id": sid})
    assert response.status_code == 409
    assert runner.run_calls == []


def test_sp_08_explain_without_complete_data_is_rejected(client, runner, monkeypatch):
    install_runner(runner)
    sid = seed_previous_turn("completed_incomplete")
    force_intent(monkeypatch, "EXPLAIN")
    response = client.post(CHAT_URL, json={"question": "解释一下", "session_id": sid})
    assert response.status_code == 409
    assert runner.run_calls == []


# ---------------------------------------------------------------------------
# CON-01 ~ CON-06：锁与并发基础行为
# ---------------------------------------------------------------------------


def test_con_01_same_session_lock_serializes_threads():
    conv = session_manager.create_session()
    order = []
    entered = threading.Event()

    def first_worker():
        with session_manager.session_lock(conv.session_id):
            order.append("first-enter")
            entered.set()
            time.sleep(0.12)
            order.append("first-exit")

    def second_worker():
        entered.wait(timeout=1)
        with session_manager.session_lock(conv.session_id):
            order.append("second-enter")

    first = threading.Thread(target=first_worker)
    second = threading.Thread(target=second_worker)
    first.start(); second.start()
    first.join(timeout=2); second.join(timeout=2)
    assert not first.is_alive() and not second.is_alive()
    assert order == ["first-enter", "first-exit", "second-enter"]


def test_con_02_async_session_lock_waits_for_existing_sync_lock():
    conv = session_manager.create_session()
    acquired = []

    async def waiter():
        async with session_manager.async_session_lock(conv.session_id):
            acquired.append(True)

    with session_manager.session_lock(conv.session_id):
        thread = threading.Thread(target=lambda: asyncio.run(waiter()))
        thread.start()
        time.sleep(0.05)
        assert acquired == []
    thread.join(timeout=2)
    assert acquired == [True]


def test_con_03_sync_and_async_locks_share_same_mutex():
    conv = session_manager.create_session()
    entered = threading.Event()
    finished = threading.Event()

    def async_worker():
        async def run():
            async with session_manager.async_session_lock(conv.session_id):
                entered.set()
        asyncio.run(run())
        finished.set()

    with session_manager.session_lock(conv.session_id):
        thread = threading.Thread(target=async_worker)
        thread.start()
        time.sleep(0.05)
        assert not entered.is_set()
    thread.join(timeout=2)
    assert entered.is_set() and finished.is_set()


def test_con_04_different_sessions_do_not_block_each_other():
    first = session_manager.create_session()
    second = session_manager.create_session()
    entered = threading.Event()
    with session_manager.session_lock(first.session_id):
        def worker():
            with session_manager.session_lock(second.session_id):
                entered.set()
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=1)
        assert entered.is_set()


def test_con_05_async_lock_timeout_does_not_reserve_turn(client, runner, monkeypatch):
    install_runner(runner)
    monkeypatch.setattr(session_manager, "lock_timeout_seconds", 0.1)
    conv = session_manager.create_session()
    with session_manager.session_lock(conv.session_id):
        response = client.post(SSE_URL, json={
            "question": "SSE 锁超时",
            "session_id": conv.session_id,
        })
    assert response.status_code == 200
    events = parse_sse_events(response.text)
    assert any(isinstance(event, dict) and event.get("type") == "error" for event in events)
    assert len(session_manager.get(conv.session_id).turns) == 0


def test_con_06_delete_waits_for_session_lock_and_then_removes_session(client):
    conv = session_manager.create_session()
    delete_response = []
    started = threading.Event()

    def delete_worker():
        started.set()
        delete_response.append(client.delete(f"{BASE}/sessions/{conv.session_id}"))

    with session_manager.session_lock(conv.session_id):
        thread = threading.Thread(target=delete_worker)
        thread.start()
        started.wait(timeout=1)
        time.sleep(0.05)
        assert session_manager.get(conv.session_id) is not None
    thread.join(timeout=2)
    assert delete_response[0].status_code == 200
    assert session_manager.get(conv.session_id) is None


# ---------------------------------------------------------------------------
# CON-07 ~ CON-10：SSE 客户端断开及 Turn 状态
# ---------------------------------------------------------------------------


class BlockingRunner(FakeRunner):
    """在工作流节点事件后等待，用于可控模拟客户端取消。"""

    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.cleaned = False

    async def astream_with_metadata(self, **kwargs):
        self.started.set()
        try:
            yield {
                "type": "node",
                "node": "sql_generation",
                "step": "SQL 生成",
                "data": {},
            }
            await asyncio.Event().wait()
        finally:
            self.cleaned = True


def test_con_07_pending_turn_becomes_failed_when_sse_iterator_is_cancelled():
    """CON-07：Turn 仍 pending 时取消 SSE 生成器，最终保存为 failed。"""
    async def scenario():
        runner = BlockingRunner()
        conv = session_manager.create_session()
        response = await conversation_chat_stream(
            ChatRequest(question="模拟客户端中断", session_id=conv.session_id),
            runner=runner,
        )
        iterator = response.body_iterator

        first = await iterator.__anext__()
        assert '"type": "session"' in first or '"type":"session"' in first
        second = await iterator.__anext__()
        assert '"type": "status"' in second or '"type":"status"' in second

        pending_next = asyncio.create_task(iterator.__anext__())
        await runner.started.wait()
        await asyncio.sleep(0.02)
        pending_next.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending_next

        saved = session_manager.get(conv.session_id).last_turn
        assert saved.status == "failed"
        assert saved.error == "客户端已断开流式连接"
        assert runner.cleaned is True

    asyncio.run(scenario())


def test_con_08_closing_after_complete_keeps_turn_completed():
    """CON-08：complete 已保存后关闭迭代器，不得将 completed 覆盖为 failed。"""
    async def scenario():
        runner = FakeRunner()
        conv = session_manager.create_session()
        response = await conversation_chat_stream(
            ChatRequest(question="完成后关闭连接", session_id=conv.session_id),
            runner=runner,
        )
        iterator = response.body_iterator
        chunks = []
        async for chunk in iterator:
            chunks.append(chunk)

        saved = session_manager.get(conv.session_id).last_turn
        assert saved.status == "completed"
        assert any('"type": "complete"' in item or '"type":"complete"' in item for item in chunks)
        assert any("[DONE]" in item for item in chunks)
        await iterator.aclose()
        assert session_manager.get(conv.session_id).last_turn.status == "completed"

    asyncio.run(scenario())


def test_con_09_cancellation_during_workflow_runs_runner_cleanup():
    """CON-09：工作流执行期间取消连接，执行器 finally 清理逻辑得到运行。"""
    async def scenario():
        runner = BlockingRunner()
        conv = session_manager.create_session()
        response = await conversation_chat_stream(
            ChatRequest(question="工作流执行期间断开", session_id=conv.session_id),
            runner=runner,
        )
        iterator = response.body_iterator
        await iterator.__anext__()  # session
        await iterator.__anext__()  # status
        task = asyncio.create_task(iterator.__anext__())
        await runner.started.wait()
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert runner.cleaned is True
        assert session_manager.get(conv.session_id).last_turn.status == "failed"

    asyncio.run(scenario())


def test_con_10_error_saved_as_failed_is_not_overwritten_on_close():
    """CON-10：SSE error 已保存后关闭迭代器，Turn 保持 failed。"""
    async def scenario():
        runner = FakeRunner(raise_stream=True)
        conv = session_manager.create_session()
        response = await conversation_chat_stream(
            ChatRequest(question="异常后关闭连接", session_id=conv.session_id),
            runner=runner,
        )
        iterator = response.body_iterator
        chunks = []
        async for chunk in iterator:
            chunks.append(chunk)
        assert any('"type": "error"' in item or '"type":"error"' in item for item in chunks)
        assert session_manager.get(conv.session_id).last_turn.status == "failed"
        await iterator.aclose()
        assert session_manager.get(conv.session_id).last_turn.status == "failed"

    asyncio.run(scenario())

# ---------------------------------------------------------------------------
# CON-11 ~ CON-14：真实 HTTP 请求级并发与删除后访问
# ---------------------------------------------------------------------------


def test_con_11_same_session_sync_http_requests_are_serialized(client, monkeypatch):
    """两个真实 TestClient Chat 请求使用同一 session 时，Runner 不得并行进入。"""
    entered_first = threading.Event()
    release_first = threading.Event()
    entered_second = threading.Event()
    call_lock = threading.Lock()
    calls = []

    class BlockingSyncRunner(FakeRunner):
        def run(self, **kwargs):
            with call_lock:
                calls.append(kwargs["question"])
                index = len(calls)
            if index == 1:
                entered_first.set()
                assert release_first.wait(timeout=3)
            elif index == 2:
                entered_second.set()
            return make_result(kwargs["question"])

    test_runner = BlockingSyncRunner()
    install_runner(test_runner)
    sid = session_manager.create_session().session_id
    responses = {}

    first = threading.Thread(target=lambda: responses.setdefault(
        "first", client.post(CHAT_URL, json={"question": "第一请求", "session_id": sid})
    ))
    second = threading.Thread(target=lambda: responses.setdefault(
        "second", client.post(CHAT_URL, json={"question": "第二请求", "session_id": sid})
    ))

    first.start()
    assert entered_first.wait(timeout=2)
    second.start()
    # 确认第二个请求已登记为锁使用者，但不能进入 Runner。
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with session_manager._lock:
            users = session_manager._lock_users.get(sid, 0)
        if users >= 2:
            break
        time.sleep(0.005)
    assert users >= 2
    assert not entered_second.is_set()

    release_first.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert not first.is_alive() and not second.is_alive()
    assert responses["first"].status_code == 200
    assert responses["second"].status_code == 200
    assert entered_second.is_set()
    assert [t.turn_id for t in session_manager.get(sid).turns] == [1, 2]


def test_con_12_different_session_sync_http_requests_can_run_concurrently(client):
    """两个不同 session 的真实 Chat 请求不应被同一把全局会话锁串行化。"""
    first_entered = threading.Event()
    second_entered = threading.Event()
    release = threading.Event()

    class MultiSessionRunner(FakeRunner):
        def run(self, **kwargs):
            if kwargs["question"] == "会话甲":
                first_entered.set()
                assert release.wait(timeout=3)
            elif kwargs["question"] == "会话乙":
                second_entered.set()
            return make_result(kwargs["question"])

    install_runner(MultiSessionRunner())
    sid_a = session_manager.create_session().session_id
    sid_b = session_manager.create_session().session_id
    result = {}

    first = threading.Thread(target=lambda: result.setdefault(
        "a", client.post(CHAT_URL, json={"question": "会话甲", "session_id": sid_a})
    ))
    second = threading.Thread(target=lambda: result.setdefault(
        "b", client.post(CHAT_URL, json={"question": "会话乙", "session_id": sid_b})
    ))
    first.start()
    assert first_entered.wait(timeout=2)
    second.start()
    assert second_entered.wait(timeout=2), "不同会话的第二个请求被意外阻塞"
    release.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert result["a"].status_code == 200
    assert result["b"].status_code == 200


def test_con_13_sync_chat_and_sse_http_requests_share_session_lock(client):
    """同一 session 的同步 Chat 与 SSE 请求必须共用互斥锁。"""
    sync_entered = threading.Event()
    release_sync = threading.Event()
    sse_runner_entered = threading.Event()

    class MixedRunner(FakeRunner):
        def run(self, **kwargs):
            sync_entered.set()
            assert release_sync.wait(timeout=3)
            return make_result(kwargs["question"])

        async def astream_with_metadata(self, **kwargs):
            sse_runner_entered.set()
            yield {"type": "complete", "result": make_result(kwargs["question"])}

    install_runner(MixedRunner())
    sid = session_manager.create_session().session_id
    responses = {}
    sync_thread = threading.Thread(target=lambda: responses.setdefault(
        "sync", client.post(CHAT_URL, json={"question": "同步请求", "session_id": sid})
    ))
    sse_thread = threading.Thread(target=lambda: responses.setdefault(
        "sse", client.post(SSE_URL, json={"question": "流式请求", "session_id": sid})
    ))

    sync_thread.start()
    assert sync_entered.wait(timeout=2)
    sse_thread.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with session_manager._lock:
            users = session_manager._lock_users.get(sid, 0)
        if users >= 2:
            break
        time.sleep(0.005)
    assert users >= 2
    assert not sse_runner_entered.is_set()

    release_sync.set()
    sync_thread.join(timeout=3)
    sse_thread.join(timeout=3)
    assert responses["sync"].status_code == 200
    assert responses["sse"].status_code == 200
    assert sse_runner_entered.is_set()
    assert [t.turn_id for t in session_manager.get(sid).turns] == [1, 2]


def test_con_14_delete_waits_for_active_chat_then_old_session_rejects_new_chat(client, runner):
    """删除等待当前锁释放；删除完成后旧 session_id 不能再写入 Turn。"""
    install_runner(runner)
    sid = session_manager.create_session().session_id
    delete_response = {}
    started = threading.Event()

    def delete_request():
        started.set()
        delete_response["response"] = client.delete(f"{BASE}/sessions/{sid}")

    with session_manager.session_lock(sid):
        worker = threading.Thread(target=delete_request)
        worker.start()
        assert started.wait(timeout=1)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with session_manager._lock:
                users = session_manager._lock_users.get(sid, 0)
            if users >= 2:
                break
            time.sleep(0.005)
        assert users >= 2
        assert session_manager.get(sid) is not None

    worker.join(timeout=3)
    assert not worker.is_alive()
    assert delete_response["response"].status_code == 200
    assert session_manager.get(sid) is None

    rejected = client.post(CHAT_URL, json={"question": "删除后写入", "session_id": sid})
    assert rejected.status_code == 404
    assert session_manager.get(sid) is None


def test_con_15_cancelled_async_lock_waiter_unregisters_without_reserving_turn():
    """异步请求在等待锁期间取消，应注销等待者且不创建 Turn。"""
    async def scenario():
        conv = session_manager.create_session()
        sid = conv.session_id
        with session_manager.session_lock(sid):
            task = asyncio.create_task(_wait_for_session_lock(session_manager, sid))
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                with session_manager._lock:
                    users = session_manager._lock_users.get(sid, 0)
                if users >= 2:
                    break
                await asyncio.sleep(0.005)
            assert users >= 2
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with session_manager._lock:
                assert session_manager._lock_users.get(sid, 0) == 1
        assert session_manager._lock_users.get(sid, 0) == 0
        assert session_manager.get(sid).turns == []

    asyncio.run(scenario())


async def _wait_for_session_lock(manager, session_id):
    async with manager.async_session_lock(session_id):
        return


def test_con_16_same_session_two_sse_http_requests_are_serialized(client):
    """同一 session 的两个 SSE HTTP 请求必须串行进入异步 Runner。"""
    first_entered = threading.Event()
    second_entered = threading.Event()
    release_first = threading.Event()

    class BlockingSseRunner(FakeRunner):
        async def astream_with_metadata(self, **kwargs):
            if kwargs["question"] == "SSE 第一请求":
                first_entered.set()
                await asyncio.to_thread(release_first.wait, 3)
            elif kwargs["question"] == "SSE 第二请求":
                second_entered.set()
            yield {"type": "complete", "result": make_result(kwargs["question"])}

    install_runner(BlockingSseRunner())
    sid = session_manager.create_session().session_id
    responses = {}
    first = threading.Thread(target=lambda: responses.setdefault(
        "first", client.post(SSE_URL, json={"question": "SSE 第一请求", "session_id": sid})
    ))
    second = threading.Thread(target=lambda: responses.setdefault(
        "second", client.post(SSE_URL, json={"question": "SSE 第二请求", "session_id": sid})
    ))

    first.start()
    assert first_entered.wait(timeout=2)
    second.start()
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with session_manager._lock:
            users = session_manager._lock_users.get(sid, 0)
        if users >= 2:
            break
        time.sleep(0.005)
    assert users >= 2
    assert not second_entered.is_set()

    release_first.set()
    first.join(timeout=4)
    second.join(timeout=4)
    assert not first.is_alive() and not second.is_alive()
    assert responses["first"].status_code == 200
    assert responses["second"].status_code == 200
    assert second_entered.is_set()
    assert [turn.turn_id for turn in session_manager.get(sid).turns] == [1, 2]
