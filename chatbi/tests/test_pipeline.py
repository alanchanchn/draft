
# -*- coding: utf-8 -*-

"""
Text2SQLPipeline 单元测试。

测试范围：
1. Pipeline 运行参数校验；
2. 工作流初始状态构建；
3. Pipeline 向 LangGraph 传递参数；
4. LangGraph 工作流调用；
5. Pipeline 根据工作流最终状态计算 success；
6. Pipeline 返回结果结构。

测试原则：
- 不初始化真实 LLM；
- 不连接真实数据库；
- 不执行真实 SQL；
- 不依赖 LLM 生成的 SQL 内容；
- 使用 Mock 模拟 LangGraph 工作流返回状态；
- 只验证 Pipeline 自身确定性的职责。
"""

import pytest

from unittest.mock import Mock

from apps.workflow.pipeline import Text2SQLPipeline


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def pipeline():
    """
    构造不依赖真实 LLM、数据库和检索服务的 Pipeline 测试对象。

    使用 __new__ 避免执行真实 __init__ 中的 Agent、
    数据库配置管理器和 LangGraph 初始化过程。
    """

    instance = Text2SQLPipeline.__new__(Text2SQLPipeline)

    # Pipeline 初始化配置
    instance.top_k = 5
    instance.auto_repair = True
    instance.max_repair_attempts = 3
    instance.default_db_config = "test_default"

    # 模拟 LangGraph 编译后的应用
    instance.app = Mock()

    return instance


def make_final_state(**overrides):
    """
    构造确定性的 LangGraph 最终状态。

    这里的 SQL、校验结果和执行结果均为测试桩数据，
    不来自真实 LLM 或数据库。
    """

    state = {
        "sql": "SELECT 1",
        "sql_raw": "SELECT 1",

        "is_valid": True,
        "validation": {"success": True},

        "databases": [],
        "primary_database": None,
        "tables": [],

        "execution": None,

        "result_dataset": None,

        "analysis": None,
        "analysis_status": "skipped",
        "analysis_error": None,

        "chart_recommendation": None,
        "chart_status": "skipped",
        "chart_error": None,

        "repair_attempts": 0,
        "repair_history": [],

        "model": None,
        "usage": None,

        "current_step": "complete",
        "error": None,
    }

    state.update(overrides)

    return state


# ============================================================
# 1. 参数传递测试
# ============================================================

def test_pipeline_parameter_passing(pipeline):
    """验证 run() 将调用参数正确写入工作流初始状态。"""

    pipeline.app.invoke.return_value = make_final_state()

    result = pipeline.run(
        question="测试问题",
        top_k=8,
        temperature=0.5,
        max_tokens=1500,
        validate=True,
        execute=False,
        auto_repair=False,
        db_config_name="test_db",
        db_name="test_database",
        result_limit=200,
        analysis_enabled=False,
        chart_enabled=False,
    )

    pipeline.app.invoke.assert_called_once()

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["question"] == "测试问题"
    assert initial_state["pipeline"] is pipeline

    assert initial_state["top_k"] == 8
    assert initial_state["temperature"] == 0.5
    assert initial_state["max_tokens"] == 1500

    assert initial_state["db_config_name"] == "test_db"
    assert initial_state["db_name"] == "test_database"

    assert initial_state["do_validate"] is True
    assert initial_state["execute"] is False

    assert initial_state["repair_enabled"] is False
    assert initial_state["max_repair_attempts"] == 3

    assert initial_state["result_limit"] == 200

    assert initial_state["analysis_enabled"] is False
    assert initial_state["analysis"] is None
    assert initial_state["analysis_status"] == "skipped"

    assert initial_state["chart_enabled"] is False
    assert initial_state["chart_recommendation"] is None
    assert initial_state["chart_status"] == "skipped"

    assert initial_state["repair_attempts"] == 0
    assert initial_state["repair_history"] == []
    assert initial_state["repair_terminated"] is False

    assert initial_state["current_step"] == "start"
    assert initial_state["error"] is None

    assert result["question"] == "测试问题"


# ============================================================
# 2. 默认参数测试
# ============================================================

def test_pipeline_default_parameters(pipeline):
    """验证未指定可选参数时使用 Pipeline 默认配置。"""

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题"
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["top_k"] == 5
    assert initial_state["temperature"] == 0.3
    assert initial_state["max_tokens"] == 2000

    assert initial_state["db_config_name"] == "test_default"
    assert initial_state["db_name"] is None

    assert initial_state["do_validate"] is True
    assert initial_state["execute"] is False

    assert initial_state["repair_enabled"] is True
    assert initial_state["max_repair_attempts"] == 3

    assert initial_state["result_limit"] == 100

    assert initial_state["analysis_enabled"] is True
    assert initial_state["analysis_status"] == "not_run"

    # 默认 execute=False，因此图表推荐初始状态为 skipped
    assert initial_state["chart_enabled"] is True
    assert initial_state["chart_status"] == "skipped"


def test_pipeline_top_k_zero_is_preserved(pipeline):
    """
    当前实现使用：
        top_k if top_k is not None else self.top_k

    因此 top_k=0 应保留为 0，而不是回退到默认值。
    """

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题",
        top_k=0,
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["top_k"] == 0


def test_pipeline_auto_repair_override(pipeline):
    """验证 auto_repair 显式传入 False 时不会回退到默认值 True。"""

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题",
        auto_repair=False,
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["repair_enabled"] is False


def test_pipeline_db_config_fallback(pipeline):
    """验证空数据库配置名称回退到 default_db_config。"""

    pipeline.app.invoke.return_value = make_final_state()

    pipeline.run(
        question="测试问题",
        db_config_name="",
    )

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert initial_state["db_config_name"] == "test_default"


# ============================================================
# 3. 工作流调用测试
# ============================================================

def test_pipeline_workflow_invocation(pipeline):
    """验证 Pipeline 将初始状态传递给 LangGraph，且只调用一次。"""

    final_state = make_final_state()

    pipeline.app.invoke.return_value = final_state

    result = pipeline.run(
        question="测试问题"
    )

    pipeline.app.invoke.assert_called_once()

    initial_state = pipeline.app.invoke.call_args.args[0]

    assert isinstance(initial_state, dict)
    assert initial_state["question"] == "测试问题"

    assert result["question"] == "测试问题"


# ============================================================
# 4. success 状态计算测试
# ============================================================

@pytest.mark.parametrize(
    "validate,execute,is_valid,execution,expected_success,expected_status",
    [
        # 校验通过，不执行 SQL
        (True, False, True, None, True, "passed"),

        # 校验失败
        (True, False, False, None, False, "failed"),

        # 校验通过，执行成功
        (
            True,
            True,
            True,
            {"success": True},
            True,
            "passed",
        ),

        # 校验通过，但执行失败
        (
            True,
            True,
            True,
            {"success": False},
            False,
            "passed",
        ),

        # 不校验，工作流返回 SQL
        (False, False, False, None, True, "skipped"),

        # 不校验，工作流没有返回 SQL
        (False, False, False, None, False, "skipped"),
    ],
)
def test_pipeline_success_state(
    pipeline,
    validate,
    execute,
    is_valid,
    execution,
    expected_success,
    expected_status,
):
    """
    验证 Pipeline 根据最终状态计算 success。

    不验证 SQL 的生成正确性，只验证 Pipeline 的状态计算逻辑。
    """

    sql = "SELECT 1" if expected_success or validate else None

    # 对“不校验且无 SQL”的场景单独构造空 SQL。
    if not validate and not expected_success:
        sql = None

    pipeline.app.invoke.return_value = make_final_state(
        sql=sql,
        is_valid=is_valid,
        execution=execution,
    )

    result = pipeline.run(
        question="测试问题",
        validate=validate,
        execute=execute,
    )

    assert result["success"] is expected_success
    assert result["validation_status"] == expected_status

    if validate:
        assert result["is_valid"] is is_valid
    else:
        assert result["is_valid"] is None


# ============================================================
# 5. 结果结构测试
# ============================================================

def test_pipeline_result_structure(pipeline):
    """验证 Pipeline 返回结果包含约定的对外字段。"""

    pipeline.app.invoke.return_value = make_final_state()

    result = pipeline.run(
        question="测试问题"
    )

    expected_keys = {
        "question",
        "success",
        "sql",
        "sql_display",
        "sql_raw",
        "validation",
        "validation_status",
        "is_valid",
        "databases",
        "primary_database",
        "tables",
        "execution",
        "result_dataset",
        "analysis",
        "analysis_status",
        "analysis_error",
        "chart_recommendation",
        "chart_status",
        "chart_error",
        "repair_attempts",
        "repair_history",
        "model",
        "usage",
        "current_step",
        "error",
    }

    assert expected_keys.issubset(result.keys())

    assert result["question"] == "测试问题"
    assert result["sql"] == "SELECT 1"
    assert result["sql_display"] == "SELECT 1"

    assert result["success"] is True
    assert result["validation_status"] == "passed"

    assert result["analysis_status"] == "skipped"
    assert result["chart_status"] == "skipped"

    assert result["repair_attempts"] == 0
    assert result["repair_history"] == []


def test_pipeline_not_run_status_becomes_skipped(pipeline):
    """
    验证 Pipeline 对外返回结果时，
    将工作流最终状态中的 not_run 转换为 skipped。
    """

    pipeline.app.invoke.return_value = make_final_state(
        analysis_status="not_run",
        chart_status="not_run",
    )

    result = pipeline.run(
        question="测试问题"
    )

    assert result["analysis_status"] == "skipped"
    assert result["chart_status"] == "skipped"


# ============================================================
# 6. 参数校验测试
# ============================================================

def test_pipeline_execute_requires_validation(pipeline):
    """execute=True 时必须同时启用 validate。"""

    with pytest.raises(
        ValueError,
        match="execute=True 时必须同时设置 validate=True",
    ):
        pipeline.run(
            question="测试问题",
            execute=True,
            validate=False,
        )

    pipeline.app.invoke.assert_not_called()


@pytest.mark.parametrize(
    "result_limit",
    [
        0,
        -1,
        1001,
        1.5,
        "100",
        None,
        True,
        False,
    ],
)
def test_pipeline_invalid_result_limit(pipeline, result_limit):
    """验证 result_limit 必须是 1～1000 的非 bool 整数。"""

    with pytest.raises(
        ValueError,
        match="result_limit 必须是 1 到 1000 之间的整数",
    ):
        pipeline.run(
            question="测试问题",
            result_limit=result_limit,
        )

    pipeline.app.invoke.assert_not_called()


@pytest.mark.parametrize(
    "analysis_enabled",
    [
        0,
        1,
        "true",
        None,
        [],
    ],
)
def test_pipeline_invalid_analysis_enabled(pipeline, analysis_enabled):
    """analysis_enabled 必须是 bool。"""

    with pytest.raises(
        TypeError,
        match="analysis_enabled 必须是 bool",
    ):
        pipeline.run(
            question="测试问题",
            analysis_enabled=analysis_enabled,
        )

    pipeline.app.invoke.assert_not_called()


@pytest.mark.parametrize(
    "chart_enabled",
    [
        0,
        1,
        "true",
        None,
        [],
    ],
)
def test_pipeline_invalid_chart_enabled(pipeline, chart_enabled):
    """chart_enabled 必须是 bool。"""

    with pytest.raises(
        TypeError,
        match="chart_enabled 必须是 bool",
    ):
        pipeline.run(
            question="测试问题",
            chart_enabled=chart_enabled,
        )

    pipeline.app.invoke.assert_not_called()