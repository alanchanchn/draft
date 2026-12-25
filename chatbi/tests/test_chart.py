from types import SimpleNamespace

import pytest

from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.service.chart_utils import build_chart_data
from apps.workflow.graph import recommend_chart_node


class BrokenLLM:
    """模拟 LLM 调用异常。"""

    def chat(self, messages, temperature=0.2, max_tokens=600):
        raise RuntimeError("模拟 LLM 调用失败")


class FakeChartPipeline:
    """
    只模拟 recommend_chart_node 所需的最小 Pipeline 接口。

    当前节点只需要访问 chart_recommendation_agent，
    因此不需要模拟真实 Pipeline 中的其他属性。
    """

    def __init__(self):
        self.chart_recommendation_agent = ChartRecommendationAgent(BrokenLLM())


class FakeLLM:
    def __init__(self, content):
        self.content = content

    def chat(self, messages, temperature=0.2, max_tokens=600):
        return SimpleNamespace(content=self.content, model="fake", usage={})


def test_recommend_valid_json():
    agent = ChartRecommendationAgent(
        FakeLLM('{"chart_type":"bar","title":"数量","x":"category","y":"total"}')
    )
    r = agent.recommend("q", "select", ["category", "total"], [["A", 2]], 1)
    assert r["chart"]["chart_type"] == "bar"


def test_reject_invalid_column():
    agent = ChartRecommendationAgent(
        FakeLLM('{"chart_type":"bar","x":"bad","y":"total"}')
    )
    with pytest.raises(ValueError):
        agent.recommend("q", "sql", ["category", "total"], [["A", 1]], 1)


def test_quick_fallback():
    pipeline = FakeChartPipeline()

    original_dataset = {
        "columns": ["category", "total"],
        "rows": [["A", 2]],
        "row_count": 1,
        "limit": 10,
    }

    state = {
        "chart_enabled": True,
        "execution": {
            "success": True,
        },
        "result_dataset": original_dataset,
        "question": "统计分类数量",
        "sql": "SELECT category, total FROM demo",
        "pipeline": pipeline,
    }

    result = recommend_chart_node(state)

    assert result["chart_status"] == "fallback"
    assert result["chart_recommendation"]["source"] == "rule"
    assert result["chart_recommendation"]["chart"]["chart_type"] == "bar"
    assert result["chart_error"] is not None
    assert state["result_dataset"] == original_dataset


def test_build_bar_data():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [["A", "2"], ["B", 3]],
            "row_count": 2,
            "limit": 10,
        },
        "chart_recommendation": {
            "chart": {"chart_type": "bar", "x": "category", "y": "total"}
        },
    }
    assert build_chart_data(result)["y_data"] == [2.0, 3.0]


def test_invalid_numbers_fallback_table():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [["A", "x"]],
            "row_count": 1,
        },
        "chart_recommendation": {
            "chart": {"chart_type": "bar", "x": "category", "y": "total"}
        },
    }
    assert build_chart_data(result)["chart_type"] == "table"


def test_pie_negative_fallback_table():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [["A", -1]],
            "row_count": 1,
        },
        "chart_recommendation": {
            "chart": {"chart_type": "pie", "x": "category", "y": "total"}
        },
    }
    assert build_chart_data(result)["chart_type"] == "table"


def test_pie_duplicate_categories_are_aggregated():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [
                ["A", 2],
                ["A", 3],
                ["B", 5],
            ],
            "row_count": 3,
            "limit": 10,
        },
        "chart_recommendation": {
            "chart": {
                "chart_type": "pie",
                "x": "category",
                "y": "total",
            }
        },
    }

    chart = build_chart_data(result)

    assert chart["chart_type"] == "pie"
    assert chart["x_data"] == ["A", "B"]
    assert chart["y_data"] == [5.0, 5.0]
    assert chart["series_data"] == [
        {"name": "A", "value": 5.0},
        {"name": "B", "value": 5.0},
    ]


def test_invalid_rows_are_counted():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [
                ["A", 2],
                ["B", "invalid"],
                ["C", None],
                ["D", 5],
            ],
            "row_count": 4,
            "limit": 10,
        },
        "chart_recommendation": {
            "chart": {
                "chart_type": "bar",
                "x": "category",
                "y": "total",
            }
        },
    }

    chart = build_chart_data(result)

    assert chart["chart_type"] == "bar"
    assert chart["x_data"] == ["A", "D"]
    assert chart["y_data"] == [2.0, 5.0]
    assert chart["skipped_rows"] == 2


def test_pie_negative_values_are_checked_before_aggregation():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [
                ["A", 10],
                ["A", -2],
                ["B", 5],
            ],
            "row_count": 3,
            "limit": 10,
        },
        "chart_recommendation": {
            "chart": {
                "chart_type": "pie",
                "x": "category",
                "y": "total",
            }
        },
    }

    chart = build_chart_data(result)

    assert chart["chart_type"] == "table"
    assert chart["reason"] == "图表数值无效，已回退表格"


def test_pie_aggregate_overflow_fallback_table():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [
                ["A", 1e308],
                ["A", 1e308],
                ["B", 5],
            ],
            "row_count": 3,
            "limit": 10,
        },
        "chart_recommendation": {
            "chart": {
                "chart_type": "pie",
                "x": "category",
                "y": "total",
            }
        },
    }

    chart = build_chart_data(result)

    assert chart["chart_type"] == "table"


def test_pie_all_zero_values_fallback_table():
    result = {
        "result_dataset": {
            "columns": ["category", "total"],
            "rows": [
                ["A", 0],
                ["B", 0],
                ["C", 0],
            ],
            "row_count": 3,
            "limit": 10,
        },
        "chart_recommendation": {
            "chart": {
                "chart_type": "pie",
                "x": "category",
                "y": "total",
            }
        },
    }

    chart = build_chart_data(result)

    assert chart["chart_type"] == "table"


def test_max_preview_rows_controls_prompt_sample():
    class CaptureLLM:
        def __init__(self):
            self.messages = None

        def chat(self, messages, temperature=0.2, max_tokens=600):
            self.messages = messages
            return SimpleNamespace(
                content=(
                    '{"chart_type":"bar",'
                    '"title":"数量",'
                    '"x":"category",'
                    '"y":"total"}'
                ),
                model="fake",
                usage={},
            )

    rows = [[f"C{i}", i + 1] for i in range(25)]

    # 验证 max_preview_rows=20

    llm_20 = CaptureLLM()
    agent_20 = ChartRecommendationAgent(
        llm_20,
        max_preview_rows=20,
    )

    agent_20.recommend(
        question="统计分类数量",
        sql="SELECT category, total FROM demo",
        columns=["category", "total"],
        rows=rows,
        row_count=25,
    )

    assert llm_20.messages is not None

    prompt_20 = str(llm_20.messages)
    assert "C19" in prompt_20
    assert "C20" not in prompt_20

    # 验证 max_preview_rows=5

    llm_5 = CaptureLLM()
    agent_5 = ChartRecommendationAgent(
        llm_5,
        max_preview_rows=5,
    )

    agent_5.recommend(
        question="统计分类数量",
        sql="SELECT category, total FROM demo",
        columns=["category", "total"],
        rows=rows,
        row_count=25,
    )

    assert llm_5.messages is not None

    prompt_5 = str(llm_5.messages)
    assert "C4" in prompt_5
    assert "C5" not in prompt_5