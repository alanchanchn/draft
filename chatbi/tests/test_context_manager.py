"""ContextManager 的历史整理、预算和结果样本测试。"""

from apps.conversation.session_manager import SessionManager
from apps.conversation.context_manager import ContextManager


def test_context_is_bounded_and_compact():
    sm = SessionManager()
    sid = sm.create_session().session_id
    t = sm.reserve_turn(sid, "question")
    sm.update_turn(
        sid,
        t.turn_id,
        sql="SELECT 1",
        result_columns=["n"],
        result_data=[[1]],
        status="completed",
    )

    cm = ContextManager(max_history_turns=2, max_rows_per_turn=1)
    ctx = cm.build_compact_context(sm.get(sid))

    assert ctx["has_history"]
    assert ctx["last_sql"] == "SELECT 1"
    assert ctx["last_rows"] == [[1]]

    # max_chars 由 build_prompt_context() 执行，
    # 而不是 build_compact_context()。
    bounded = ContextManager(
        max_history_turns=2,
        max_rows_per_turn=1,
        max_chars=1000,
    )
    long_context = {
        "has_history": True,
        "turns": [{"question": "问题" * 2000}],
    }
    prompt_context = bounded.build_prompt_context(long_context)
    assert len(prompt_context) <= 1000


def test_context_manager_normalizes_and_limits_result_rows():
    cm = ContextManager()
    columns = ["name", "total"]
    rows = [
        {"total": 10, "name": "张三"},
        ["李四", 8],
        "异常行",
    ]

    normalized = cm.normalize_result_rows(
        columns,
        rows,
        max_rows=2,
    )

    assert normalized == [
        ["张三", 10],
        ["李四", 8],
    ]

    many_rows = [
        [index, index * 10]
        for index in range(101)
    ]
    assert len(cm.normalize_result_rows(columns, many_rows)) == 100


def test_context_manager_extracts_analysis_summary():
    manager = SessionManager()
    conv = manager.create_session()
    turn = manager.reserve_turn(conv.session_id, "查询")

    manager.update_turn(
        conv.session_id,
        turn.turn_id,
        analysis={
            "summary": "这是摘要",
            "content": "详细内容",
        },
    )

    compact = ContextManager().build_compact_context(
        manager.get(conv.session_id)
    )

    assert compact["turns"][0]["analysis"] == "这是摘要"


def test_prompt_context_keeps_or_drops_whole_turns():
    cm = ContextManager(max_chars=1000)

    compact = {
        "has_history": True,
        "turns": [
            {
                "turn_id": 1,
                "question": "第一轮问题",
                "rows": [[1]],
            },
            {
                "turn_id": 2,
                "question": "第二轮问题",
                "rows": [[2]],
            },
        ],
    }

    text = cm.build_prompt_context(compact)

    assert "轮次：1" in text
    assert "轮次：2" in text
    assert "第一轮问题" in text
    assert "第二轮问题" in text
    assert len(text) <= 1000

    # 最近轮次超过预算时停止回溯，
    # 不应跳过它而保留更早轮次。
    compact_with_oversized_latest_turn = {
        "has_history": True,
        "turns": [
            {
                "turn_id": 1,
                "question": "较早轮次",
                "rows": [[1]],
            },
            {
                "turn_id": 2,
                "question": "最近轮次" + ("很长" * 1000),
                "rows": [[2]],
            },
        ],
    }

    bounded_text = cm.build_prompt_context(
        compact_with_oversized_latest_turn
    )

    assert bounded_text == ""
    assert "轮次：1" not in bounded_text
    assert "轮次：2" not in bounded_text


def test_chart_configuration_is_reduced_to_chart_type():
    manager = SessionManager()
    conv = manager.create_session()
    turn = manager.reserve_turn(conv.session_id, "查询")

    manager.update_turn(
        conv.session_id,
        turn.turn_id,
        chart={
            "chart_type": "bar",
            "title": "标题" * 5000,
            "reason": "原因" * 5000,
        },
    )

    compact = ContextManager().build_compact_context(
        manager.get(conv.session_id)
    )

    assert compact["turns"][0]["chart"] == {
        "chart_type": "bar",
    }


def test_non_string_analysis_is_json_serialized():
    manager = SessionManager()
    conv = manager.create_session()
    turn = manager.reserve_turn(conv.session_id, "查询")

    manager.update_turn(
        conv.session_id,
        turn.turn_id,
        analysis=["指标", {"value": 1}],
    )

    compact = ContextManager().build_compact_context(
        manager.get(conv.session_id)
    )

    assert compact["turns"][0]["analysis"] == (
        '["指标", {"value": 1}]'
    )


def test_failed_latest_turn_does_not_replace_last_completed_query_context():
    manager = SessionManager()
    conv = manager.create_session()

    # 第一轮查询成功，形成可复用的历史查询上下文。
    completed = manager.reserve_turn(
        conv.session_id,
        "统计销售额",
    )

    manager.update_turn(
        conv.session_id,
        completed.turn_id,
        sql="SELECT SUM(amount) FROM sales",
        result_columns=["total"],
        result_data=[[100]],
        status="completed",
    )

    # 第二轮查询失败。
    failed = manager.reserve_turn(
        conv.session_id,
        "只看不存在的地区",
    )

    manager.update_turn(
        conv.session_id,
        failed.turn_id,
        sql="SELECT * FROM sales WHERE region = '不存在'",
        result_columns=[],
        result_data=[],
        status="failed",
        error="SQL 执行失败",
    )

    compact = ContextManager().build_compact_context(
        manager.get(conv.session_id)
    )

    # 失败轮次仍保留在历史记录中。
    assert compact["turns"][-1]["status"] == "failed"
    assert compact["turns"][-1]["error"] == "SQL 执行失败"

    # 失败轮次不能覆盖最近一次成功查询的可复用信息。
    assert compact["last_sql"] == "SELECT SUM(amount) FROM sales"
    assert compact["last_columns"] == ["total"]
    assert compact["last_rows"] == [[100]]
    assert compact["last_completed_turn_id"] == completed.turn_id


def test_pending_turn_does_not_become_reusable_query_context():
    manager = SessionManager()
    conv = manager.create_session()

    # 第一轮查询成功。
    completed = manager.reserve_turn(
        conv.session_id,
        "第一次查询",
    )

    manager.update_turn(
        conv.session_id,
        completed.turn_id,
        sql="SELECT 1",
        result_columns=["n"],
        result_data=[[1]],
        status="completed",
    )

    # 第二轮已经创建，但尚未执行完成。
    manager.reserve_turn(
        conv.session_id,
        "第二次查询尚未完成",
    )

    compact = ContextManager().build_compact_context(
        manager.get(conv.session_id)
    )

    # pending 轮次不能替代最近一次 completed 轮次。
    assert compact["last_sql"] == "SELECT 1"
    assert compact["last_rows"] == [[1]]
    assert compact["turns"][-1]["status"] == "pending"