# -*- coding: utf-8 -*-
"""
ChatBI 真实 LLM 意图分类与边界测试。

测试范围：
1. 无历史上下文时的规则分类基准；
2. 9.5.3 真实 LLM 意图分类测试；
3. 9.5.4 相近意图边界测试；
4. 9.4.3 真实 LLM 追问问题改写测试。

执行方式：

    # 执行全部测试
    RUN_LIVE_LLM_TESTS=1 pytest -v -s tests/test_conversation_intent_live.py

    # 只执行真实 LLM 意图分类测试
    RUN_LIVE_LLM_TESTS=1 pytest -v -s tests/test_conversation_intent_live.py -k live_intent_classification

    # 只执行相近意图边界测试
    RUN_LIVE_LLM_TESTS=1 pytest -v -s tests/test_conversation_intent_live.py -k boundary

    # 只执行真实 LLM 追问问题改写测试
    RUN_LIVE_LLM_TESTS=1 pytest -v -s tests/test_conversation_intent_live.py -k live_followup_question_rewrite

说明：
- 从项目现有 GraphRunner 中获取已经初始化的 LLM 实例。
- 不单独创建 LLM 客户端。
- 无历史上下文时，ConversationAgent 按当前实现直接使用规则分类。
- 存在历史上下文时，进入结合历史信息的意图分类流程；
  是否实际调用 LLM，取决于当前问题是否命中规则优先分支。
- 当前测试不单独记录 LLM 调用次数及调用成功状态，
  因此测试通过不代表每个用例均由 LLM 成功完成分类。
- 本文件验证意图分类和追问问题改写，不验证 SQL 执行和数据库查询结果。
- 追问问题改写测试固定传入 intent，不验证意图分类结果。
"""

import os
from typing import Any, Dict, Iterable, Union

import pytest

from config.environment import load_environment
from config.paths import ENV_FILE


# 必须先加载项目环境变量，再导入可能依赖环境变量的业务模块。
# .env 文件路径由 config.paths.ENV_FILE 统一管理。
load_environment()

from apps.agent.conversation_agent import ConversationAgent
from apps.api.dependencies import get_graph_runner_instance


# ============================================================
# 1. 测试配置
# ============================================================

ALLOWED_INTENTS = {
    "QUERY",
    "FILTER",
    "SORT",
    "DRILL_DOWN",
    "COMPARE",
    "CHART_CHANGE",
    "EXPLAIN",
    "FOLLOW_UP",
    "UNKNOWN",
}

RUN_LIVE_LLM = (
    os.getenv("RUN_LIVE_LLM_TESTS", "").strip() == "1"
)


# ============================================================
# 2. 历史上下文构造
# ============================================================

def make_context(*turns: Dict[str, Any]) -> Dict[str, Any]:
    """
    构造 ConversationAgent 使用的历史上下文。

    注意：
    这里构造的是意图分类所需的 compact_context 测试数据，
    不代表创建了真实 SessionManager 会话。

    每条历史轮次包含：
    - question：原始问题；
    - rewritten_question：改写后的问题；
    - intent：历史意图；
    - sql：历史 SQL；
    - columns：查询结果列；
    - rows：查询结果行；
    - analysis：历史分析内容。
    """

    normalized_turns = []

    for index, turn in enumerate(turns, start=1):
        normalized_turns.append({
            "turn_id": index,
            "question": turn.get("question", ""),
            "rewritten_question": turn.get(
                "rewritten_question",
                turn.get("question", "")
            ),
            "intent": turn.get("intent", "QUERY"),
            "sql": turn.get("sql", ""),
            "sql_valid": turn.get("sql_valid"),
            "columns": turn.get("columns", []),
            "rows": turn.get("rows", []),
            "chart": turn.get("chart"),
            "analysis": turn.get("analysis", ""),
        })

    if not normalized_turns:
        return {
            "has_history": False,
            "turn_count": 0,
            "turns": [],
            "last_question": None,
            "last_rewritten_question": None,
            "last_intent": None,
            "last_sql": None,
            "last_columns": [],
            "last_rows": [],
            "last_chart": None,
        }

    last = normalized_turns[-1]

    return {
        "has_history": True,
        "turn_count": len(normalized_turns),
        "turns": normalized_turns,
        "last_question": last["question"],
        "last_rewritten_question": last["rewritten_question"],
        "last_intent": last["intent"],
        "last_sql": last["sql"],
        "last_columns": last["columns"],
        "last_rows": last["rows"],
        "last_chart": last["chart"],
    }


# ============================================================
# 3. 历史测试数据
# ============================================================

def project_summary_context():
    """已有项目经理项目数量统计结果。"""

    return make_context({
        "question": "统计各项目经理负责的项目数量",
        "rewritten_question": "统计各项目经理负责的项目数量",
        "intent": "QUERY",
        "sql": "SELECT manager, COUNT(*) FROM project GROUP BY manager",
        "columns": ["项目经理", "项目数量"],
        "rows": [
            ["张三", 10],
            ["李四", 8],
        ],
        "analysis": "张三负责的项目数量最多。",
    })


def project_summary_2026_context():
    """已有2026年各项目经理项目数量统计结果。"""

    return make_context({
        "question": "统计2026年各项目经理负责的项目数量",
        "rewritten_question": "统计2026年各项目经理负责的项目数量",
        "intent": "QUERY",
        "sql": "SELECT manager, COUNT(*) FROM project WHERE year = 2026 GROUP BY manager",
        "columns": ["项目经理", "项目数量"],
        "rows": [
            ["张三", 10],
            ["李四", 8],
        ],
        "analysis": "张三负责的项目数量最多。",
    })


def two_person_context():
    """已有张三和李四的统计结果。"""

    return make_context({
        "question": "统计张三和李四各自负责的项目数量",
        "rewritten_question": "统计张三和李四各自负责的项目数量",
        "intent": "QUERY",
        "sql": "SELECT manager, COUNT(*) FROM project GROUP BY manager",
        "columns": ["项目经理", "项目数量"],
        "rows": [
            ["张三", 10],
            ["李四", 8],
        ],
        "analysis": "张三负责10个项目，李四负责8个项目。",
    })


def zhang_san_context():
    """已有张三的项目数量统计结果。"""

    return make_context({
        "question": "统计张三负责的项目数量",
        "rewritten_question": "统计张三负责的项目数量",
        "intent": "FILTER",
        "sql": "SELECT COUNT(*) FROM project WHERE manager = '张三'",
        "columns": ["项目数量"],
        "rows": [[10]],
    })


def no_result_context():
    """
    存在历史轮次，但没有可复用查询结果。

    用于区分：
    - 有历史上下文；
    - 有可复用查询结果。

    两者不是同一个概念。
    """

    return make_context({
        "question": "统计各项目经理负责的项目数量",
        "rewritten_question": "统计各项目经理负责的项目数量",
        "intent": "QUERY",
        "sql": "",
        "columns": [],
        "rows": [],
    })


# ============================================================
# 4. 真实 LLM 初始化
# ============================================================

@pytest.fixture(scope="session")
def live_agent():
    """
    获取项目当前使用的真实 LLM。

    获取路径：

        GraphRunner
            -> Pipeline
                -> Text2SQLAgent
                    -> llm

    通过项目依赖模块获取 GraphRunner，避免在测试中
    重新创建模型客户端。

    如果没有启用真实 LLM 测试，则跳过相关用例。
    """

    if not RUN_LIVE_LLM:
        pytest.skip(
            "真实 LLM 测试未启用。"
            "请设置 RUN_LIVE_LLM_TESTS=1 后执行。"
        )

    if not os.getenv("DEEPSEEK_API_KEY"):
        pytest.skip(
            "未检测到 DEEPSEEK_API_KEY，"
            f"请检查项目环境配置文件：{ENV_FILE}"
        )

    runner = get_graph_runner_instance()

    pipeline = getattr(runner, "pipeline", None)

    if pipeline is None:
        pytest.fail(
            "当前 GraphRunner 不存在 pipeline，"
            "无法获取项目共享 LLM。"
        )

    text2sql_agent = getattr(pipeline, "agent", None)

    if text2sql_agent is None:
        pytest.fail(
            "当前 Pipeline 不存在 agent，"
            "无法获取 Text2SQLAgent。"
        )

    llm = getattr(text2sql_agent, "llm", None)

    if llm is None:
        pytest.fail(
            "当前 Text2SQLAgent 未初始化 llm。"
        )

    return ConversationAgent(llm_service=llm)


# ============================================================
# 5. 通用分类检查
# ============================================================

ExpectedIntent = Union[str, Iterable[str]]


def classify_and_assert(
    agent: ConversationAgent,
    case_id: str,
    question: str,
    context: Dict[str, Any],
    expected: ExpectedIntent,
) -> Dict[str, str]:
    """
    执行意图分类并验证结果。

    expected：
        字符串：要求分类结果必须等于指定意图；
        集合：允许分类结果属于集合中的任意一种意图。

    9.5.4 边界测试使用严格字符串预期，
    不允许通过扩大预期意图集合来掩盖分类错误。
    """

    result = agent.classify_intent(question, context)

    assert isinstance(result, dict), (
        f"{case_id}: classify_intent() 应返回字典，"
        f"实际返回类型为 {type(result)}"
    )

    actual_intent = result.get("intent")
    reason = result.get("reason", "")

    assert actual_intent in ALLOWED_INTENTS, (
        f"{case_id}: 返回非法意图 {actual_intent!r}，"
        f"合法意图为 {sorted(ALLOWED_INTENTS)}"
    )

    if isinstance(expected, str):
        expected_set = {expected}
    else:
        expected_set = set(expected)

    print("\n" + "=" * 72)
    print(f"测试编号：{case_id}")
    print(f"当前问题：{question}")
    print(f"是否存在历史：{context.get('has_history')}")
    print(f"历史轮数：{context.get('turn_count', 0)}")
    print(f"预期意图：{sorted(expected_set)}")
    print(f"实际意图：{actual_intent}")
    print(f"分类理由：{reason}")
    print("=" * 72)

    assert actual_intent in expected_set, (
        f"{case_id}: 分类结果不符合预期。"
        f"expected={sorted(expected_set)}, "
        f"actual={actual_intent}, "
        f"reason={reason}"
    )

    return result


# ============================================================
# 6. 无历史上下文规则分类基准
# ============================================================

def test_base_01_query_without_history():
    """
    BASE-01：

    无历史上下文时，普通查询应识别为 QUERY。

    当前 ConversationAgent 实现中，无历史时直接使用规则分类，
    不会调用真实 LLM。
    """

    agent = ConversationAgent()

    result = agent.classify_intent(
        "统计销售额",
        make_context(),
    )

    assert result["intent"] == "QUERY"
    assert result["reason"] == "heuristic"


# ============================================================
# 7. 9.5.3 真实 LLM 意图分类测试
# ============================================================

@pytest.mark.parametrize(
    "case_id,question,context,expected",
    [
        (
            "INT-02",
            "只看张三",
            project_summary_context(),
            "FILTER",
        ),
        (
            "INT-03",
            "按数量从高到低排序",
            project_summary_context(),
            "SORT",
        ),
        (
            "INT-04",
            "展开到项目明细",
            project_summary_context(),
            "DRILL_DOWN",
        ),
        (
            "INT-05",
            "张三和李四差多少",
            two_person_context(),
            "COMPARE",
        ),
        (
            "INT-06",
            "换成柱状图",
            project_summary_context(),
            "CHART_CHANGE",
        ),
        (
            "INT-07",
            "为什么张三最高",
            project_summary_context(),
            "EXPLAIN",
        ),
        (
            "INT-08",
            "那李四呢",
            zhang_san_context(),
            "FOLLOW_UP",
        ),
        (
            "INT-09",
            "那之前的呢",
            project_summary_context(),
            {"UNKNOWN", "FOLLOW_UP"},
        ),
    ],
)
def test_live_intent_classification(
    live_agent,
    case_id,
    question,
    context,
    expected,
):
    """
    INT-02 ~ INT-09：

    使用项目 GraphRunner 中已经初始化的真实 LLM 实例，
    验证存在历史上下文时的最终意图分类结果。

    注意：
    本测试不单独记录 LLM 实际调用次数及调用成功状态。
    因此，测试通过表示最终分类结果符合预期，
    不代表本次分类一定由 LLM 成功完成。

    如果 LLM 调用失败并触发规则降级，
    仍可能出现最终分类结果符合预期的情况。
    """

    classify_and_assert(
        agent=live_agent,
        case_id=case_id,
        question=question,
        context=context,
        expected=expected,
    )


# ============================================================
# 8. 9.5.4 相近意图边界测试
# ============================================================

@pytest.mark.parametrize(
    "case_id,question,context,expected",
    [
        (
            "BOUNDARY-10",
            "只看张三",
            project_summary_context(),
            "FILTER",
        ),
        (
            "BOUNDARY-11",
            "张三和李四分别是多少",
            project_summary_context(),
            "FOLLOW_UP",
        ),
        (
            "BOUNDARY-12",
            "这两个人差多少",
            two_person_context(),
            "COMPARE",
        ),
        (
            "BOUNDARY-13",
            "展开到项目明细",
            project_summary_context(),
            "DRILL_DOWN",
        ),
        (
            "BOUNDARY-14",
            "换成柱状图",
            no_result_context(),
            "CHART_CHANGE",
        ),
        (
            "BOUNDARY-15",
            "为什么这个项目经理最高",
            project_summary_context(),
            "EXPLAIN",
        ),
    ],
)
def test_live_intent_boundary_classification(
    live_agent,
    case_id,
    question,
    context,
    expected,
):
    """
    BOUNDARY-10 ~ BOUNDARY-15：

    使用项目现有 LLM 实例验证相近意图的分类边界。

    本组测试采用严格预期：
    - 不允许将多个不同意图同时列为可接受结果；
    - 实际意图与预期意图不一致时，测试应失败；
    - 特别是 BOUNDARY-12，必须识别为 COMPARE，
      不能将 FOLLOW_UP 当作符合预期的结果。

    注意：
    本组测试只验证意图分类，不验证特殊意图的执行前置条件。
    """

    classify_and_assert(
        agent=live_agent,
        case_id=case_id,
        question=question,
        context=context,
        expected=expected,
    )


# ============================================================
# 9. 9.4.3 真实 LLM 追问问题改写测试
# ============================================================

@pytest.mark.parametrize(
    "case_id,question,context,intent,required_terms,forbidden_terms",
    [
        (
            "QF-01",
            "只看张三，按数量从高到低排序",
            project_summary_2026_context(),
            "FILTER",
            ["2026", "张三", "项目"],
            [],
        ),
        (
            "QF-02",
            "那李四呢，按相同口径统计",
            zhang_san_context(),
            "FOLLOW_UP",
            ["李四", "项目"],
            [],
        ),
        (
            "QF-03",
            "改成2025年",
            project_summary_2026_context(),
            "FILTER",
            ["2025", "项目经理", "项目"],
            [],
        ),
        (
            "QF-04",
            "不看张三了",
            zhang_san_context(),
            "FILTER",
            ["项目"],
            [],
        ),
        (
            "QF-05",
            "展开到项目明细",
            project_summary_context(),
            "DRILL_DOWN",
            ["项目经理", "项目"],
            [],
        ),
    ],
)
def test_live_followup_question_rewrite(
    live_agent,
    case_id,
    question,
    context,
    intent,
    required_terms,
    forbidden_terms,
):
    """
    QF-01 ~ QF-05：验证真实 LLM 对追问问题的上下文改写能力。

    本测试直接调用 rewrite_question()，intent 使用测试参数固定传入，
    因此只验证问题改写，不验证 classify_intent() 的分类结果。

    测试不执行 SQL，也不验证数据库查询结果。改写文本中的关键词
    只能作为基本检查。QF-02 需要确认筛选对象已从张三替换为李四；
    QF-04 需要确认已取消张三筛选。两者都必须结合完整语义判断，
    不能仅凭某个姓名是否出现在改写结果中判定。
    """

    rewritten = live_agent.rewrite_question(
        question=question,
        compact_context=context,
        intent=intent,
    )

    assert isinstance(rewritten, str), (
        f"{case_id}: rewrite_question() 应返回字符串，"
        f"实际返回类型为 {type(rewritten)}"
    )
    assert rewritten.strip(), f"{case_id}: 改写结果不能为空"

    normalized = rewritten.replace(" ", "")

    missing_terms = [
        term for term in required_terms
        if term.replace(" ", "") not in normalized
    ]
    assert not missing_terms, (
        f"{case_id}: 改写结果缺少必要信息 {missing_terms}；"
        f"实际结果：{rewritten}"
    )

    present_forbidden_terms = [
        term for term in forbidden_terms
        if term.replace(" ", "") in normalized
    ]
    assert not present_forbidden_terms, (
        f"{case_id}: 改写结果包含不应出现的信息 "
        f"{present_forbidden_terms}；实际结果：{rewritten}"
    )

    if case_id == "QF-01":
        assert (
            "降序" in rewritten or "从高到低" in rewritten
        ), (
            f"{case_id}: 改写结果未体现数量降序要求；"
            f"实际结果：{rewritten}"
        )

    print("\n" + "=" * 72)
    print(f"测试编号：{case_id}")
    print(f"历史问题：{context.get('last_question')}")
    print(f"当前追问：{question}")
    print(f"传入意图：{intent}")
    print(f"改写结果：{rewritten}")
    print("=" * 72)