# -*- coding: utf-8 -*-
"""
测试 FastAPI 同步接口的 SQL 修复结果映射。

测试范围：
1. SQL 修复成功后，API 是否正确返回修复信息。
2. 没有触发 SQL 修复时，API 是否正确返回空修复信息。
3. SQL 修复后仍然校验失败时，API 是否正确返回失败状态和修复历史。
4. 多轮 SQL 修复后，API 是否完整返回修复记录。

说明：
1. 使用 Mock Runner，不调用真实 LLM 和数据库。
2. 不修改正式 graph.py、state.py。
3. 只验证 API 层的数据传递和响应映射。
"""

import pytest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from apps.api.main import app
from apps.api.dependencies import get_graph_runner_instance


# ============================================================
# 1. 模拟 GraphRunner
# ============================================================

class MockGraphRunner:
    """
    模拟 ChatBIGraphRunner。

    run() 返回预先构造的 Pipeline 结果，
    用于验证 API 层的响应映射。
    """

    def __init__(self, result):
        self.result = result
        self.call_kwargs = None

        # 与真实 ChatBIGraphRunner 的最小依赖结构保持一致。
        # 当前测试不验证 LLM 调用，因此 llm 使用 None。
        self.pipeline = SimpleNamespace(
            agent=SimpleNamespace(llm=None)
        )

    def run(self, **kwargs):
        self.call_kwargs = kwargs
        return self.result


# ============================================================
# 2. 测试数据构造
# ============================================================

def build_validation(valid):
    """
    构造 Pipeline 返回的 validation 数据。
    """

    if valid:
        return {
            "valid": True,
            "is_select": True,
            "is_safe": True,
            "validation_level": "full",
            "errors": [],
            "sql_parsed": (
                "SELECT id, name FROM users LIMIT 1000"
            ),
            "explain": None,
            "execution": None
        }

    return {
        "valid": False,
        "is_select": True,
        "is_safe": False,
        "validation_level": "full",
        "errors": [
            "SQL 中存在无效字段"
        ],
        "sql_parsed": None,
        "explain": None,
        "execution": None
    }


def build_api_result(
    success,
    sql,
    is_valid,
    repair_attempts=0,
    repair_history=None
):
    """
    构造 Text2SQLPipeline.run() 返回的数据。

    字段结构按照当前同步 API 的响应映射构造。
    """

    return {
        "success": success,

        "sql": sql,
        "sql_display": sql,
        "sql_raw": None,

        "is_valid": is_valid,
        "validation": (
            build_validation(is_valid)
            if is_valid is not None
            else None
        ),

        "databases": ["test_db"],
        "primary_database": "test_db",
        "tables": [],

        "repair_attempts": repair_attempts,
        "repair_history": repair_history or [],

        "execution": None,

        "model": "mock-model",
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150
        },

        "error": None,
        "current_step": "end"
    }


# ============================================================
# 3. TestClient Fixture
# ============================================================

@pytest.fixture
def client():
    """
    创建测试客户端。

    每个测试通过依赖覆盖注入自己的 Mock Runner，
    测试结束后恢复依赖配置，避免影响其他测试。
    """

    original_overrides = app.dependency_overrides.copy()

    try:
        with TestClient(app) as test_client:
            yield test_client

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(
            original_overrides
        )


def install_mock_runner(result):
    """
    注入 Mock Runner。

    返回 Mock 实例，便于检查 API 是否正确传递参数。
    """

    runner = MockGraphRunner(result)

    app.dependency_overrides[
        get_graph_runner_instance
    ] = lambda: runner

    return runner


# ============================================================
# 4. 测试：SQL 修复成功
# ============================================================

def test_api_repair_success(client):
    """
    场景：

    1. 初始 SQL 校验失败。
    2. 工作流执行一次 SQL 修复。
    3. 修复后的 SQL 重新校验通过。
    4. API 将修复结果正确返回客户端。
    """

    original_sql = (
        "SELECT id, user_name FROM users"
    )

    fixed_sql = (
        "SELECT id, name FROM users LIMIT 1000"
    )

    repair_history = [
        {
            "attempt": 1,
            "original_sql": original_sql,
            "fixed_sql": fixed_sql,
            "success": True,
            "error": None
        }
    ]

    pipeline_result = build_api_result(
        success=True,
        sql=fixed_sql,
        is_valid=True,
        repair_attempts=1,
        repair_history=repair_history
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    # --------------------------------------------------------
    # 4.1 工作流最终状态
    # --------------------------------------------------------

    assert data["success"] is True
    assert data["sql"] == fixed_sql
    assert data["is_valid"] is True

    # --------------------------------------------------------
    # 4.2 修复次数
    # --------------------------------------------------------

    assert data["fixed_count"] == 1

    # --------------------------------------------------------
    # 4.3 修复摘要
    # --------------------------------------------------------

    repair = data["repair"]

    assert repair is not None

    assert repair["original_sql"] == original_sql
    assert repair["fixed_sql"] == fixed_sql
    assert repair["attempts"] == 1
    assert repair["is_valid"] is True

    # --------------------------------------------------------
    # 4.4 完整修复历史
    # --------------------------------------------------------

    assert len(repair["repair_history"]) == 1

    history_item = repair["repair_history"][0]

    assert history_item["attempt"] == 1
    assert history_item["original_sql"] == original_sql
    assert history_item["fixed_sql"] == fixed_sql

    # --------------------------------------------------------
    # 4.5 最终校验详情
    # --------------------------------------------------------

    assert data["validation"] is not None
    assert data["validation"]["valid"] is True
    assert data["validation"]["errors"] == []

    print("\n[PASS] API 修复成功结果传递测试通过")


# ============================================================
# 5. 测试：没有触发 SQL 修复
# ============================================================

def test_api_without_repair(client):
    """
    场景：

    1. 初始 SQL 校验直接通过。
    2. 工作流没有进入 repair 节点。
    3. Pipeline 返回 repair_attempts=0。
    4. API 正确返回 fixed_count=0、repair=None。
    """

    sql = (
        "SELECT id, name FROM users LIMIT 1000"
    )

    pipeline_result = build_api_result(
        success=True,
        sql=sql,
        is_valid=True,
        repair_attempts=0,
        repair_history=[]
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    assert data["success"] is True
    assert data["sql"] == sql
    assert data["is_valid"] is True

    assert data["fixed_count"] == 0
    assert data["repair"] is None

    assert data["validation"]["valid"] is True

    print("\n[PASS] API 未触发修复结果测试通过")


# ============================================================
# 6. 测试：修复后仍然校验失败
# ============================================================

def test_api_repair_failed(client):
    """
    场景：

    1. 初始 SQL 校验失败。
    2. 工作流执行一次修复。
    3. 修复后的 SQL 仍未通过校验。
    4. 工作流终止。
    5. API 仍然返回修复历史和最终失败状态。
    """

    original_sql = (
        "SELECT id, user_name FROM users"
    )

    fixed_sql = (
        "SELECT id, invalid_column FROM users"
    )

    repair_history = [
        {
            "attempt": 1,
            "original_sql": original_sql,
            "fixed_sql": fixed_sql,
            "success": True,
            "error": None
        }
    ]

    pipeline_result = build_api_result(
        success=False,
        sql=fixed_sql,
        is_valid=False,
        repair_attempts=1,
        repair_history=repair_history
    )

    pipeline_result["error"] = (
        "SQL 修复后仍未通过校验"
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    # --------------------------------------------------------
    # 6.1 最终状态应为失败
    # --------------------------------------------------------

    assert data["success"] is False
    assert data["is_valid"] is False

    # --------------------------------------------------------
    # 6.2 修复信息不能丢失
    # --------------------------------------------------------

    assert data["fixed_count"] == 1
    assert data["repair"] is not None

    assert data["repair"]["attempts"] == 1

    assert (
        data["repair"]["original_sql"]
        == original_sql
    )

    assert (
        data["repair"]["fixed_sql"]
        == fixed_sql
    )

    # --------------------------------------------------------
    # 6.3 最终校验详情应体现失败
    # --------------------------------------------------------

    assert data["validation"] is not None
    assert data["validation"]["valid"] is False

    assert (
        "SQL 中存在无效字段"
        in data["validation"]["errors"]
    )

    # --------------------------------------------------------
    # 6.4 错误信息应正确返回
    # --------------------------------------------------------

    assert data["error"] == (
        "SQL 修复后仍未通过校验"
    )

    print("\n[PASS] API 修复失败结果传递测试通过")


# ============================================================
# 7. 测试：多轮修复后成功
# ============================================================

def test_api_multiple_repairs_success(client):
    """
    场景：

    1. SQL 第一次修复后仍然不符合要求。
    2. 工作流进入第二轮修复。
    3. 第二轮修复后重新校验通过。
    4. API 返回完整的两轮修复历史。
    """

    original_sql = (
        "SELECT id, user_name FROM users"
    )

    first_fixed_sql = (
        "SELECT id, username FROM users"
    )

    final_fixed_sql = (
        "SELECT id, name FROM users LIMIT 1000"
    )

    repair_history = [
        {
            "attempt": 1,
            "original_sql": original_sql,
            "fixed_sql": first_fixed_sql,
            "success": True,
            "error": None
        },
        {
            "attempt": 2,
            "original_sql": first_fixed_sql,
            "fixed_sql": final_fixed_sql,
            "success": True,
            "error": None
        }
    ]

    pipeline_result = build_api_result(
        success=True,
        sql=final_fixed_sql,
        is_valid=True,
        repair_attempts=2,
        repair_history=repair_history
    )

    install_mock_runner(pipeline_result)

    response = client.post(
        "/api/v1/chat",
        json={
            "question": "查询用户信息"
        }
    )

    assert response.status_code == 200

    data = response.json()

    # --------------------------------------------------------
    # 7.1 修复次数
    # --------------------------------------------------------

    assert data["success"] is True
    assert data["is_valid"] is True

    assert data["fixed_count"] == 2

    # --------------------------------------------------------
    # 7.2 修复摘要
    # --------------------------------------------------------

    repair = data["repair"]

    assert repair is not None

    assert repair["attempts"] == 2

    assert repair["original_sql"] == original_sql
    assert repair["fixed_sql"] == final_fixed_sql

    # --------------------------------------------------------
    # 7.3 完整修复历史
    # --------------------------------------------------------

    history = repair["repair_history"]

    assert len(history) == 2

    assert history[0]["attempt"] == 1
    assert history[0]["original_sql"] == original_sql
    assert history[0]["fixed_sql"] == first_fixed_sql

    assert history[1]["attempt"] == 2
    assert history[1]["original_sql"] == first_fixed_sql
    assert history[1]["fixed_sql"] == final_fixed_sql

    # --------------------------------------------------------
    # 7.4 最终 SQL 和校验状态
    # --------------------------------------------------------

    assert data["sql"] == final_fixed_sql
    assert data["validation"]["valid"] is True

    print("\n[PASS] API 多轮修复结果传递测试通过")


# ============================================================
# 8. 测试入口
# ============================================================

if __name__ == "__main__":

    pytest.main([
        __file__,
        "-v",
        "-s"
    ])