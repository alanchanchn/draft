
# -*- coding: utf-8 -*-

import pytest
from types import SimpleNamespace

from apps.agent.result_analysis_agent import ResultAnalysisAgent


class FakeLLM:
    def __init__(self):
        self.last_messages = None

    def chat(self, messages, temperature=0.2, max_tokens=1200, **kwargs):
        self.last_messages = messages
        return SimpleNamespace(
            content="总体结论：当前查询返回 2 条记录。",
            model="fake-model",
            usage={"total_tokens": 150},
        )


def test_result_analysis_agent():
    llm = FakeLLM()
    agent = ResultAnalysisAgent(llm=llm)

    result = agent.analyze(
        question="统计每人负责的项目数量",
        sql="SELECT pm_id, COUNT(*) FROM project GROUP BY pm_id",
        columns=["pm_id", "project_count"],
        rows=[[1, 46], [2, 61]],
        row_count=2,
    )

    assert result["success"] is True
    assert result["skipped"] is False
    assert result["model"] == "fake-model"
    assert result["usage"]["total_tokens"] == 150
    assert llm.last_messages[0]["role"] == "system"
    assert "sample_truncated" in llm.last_messages[1]["content"]
    assert "不能证明数据库查询结果是否完整" in llm.last_messages[0]["content"]


def test_result_analysis_input_row_limit():
    agent = ResultAnalysisAgent(
        llm=FakeLLM(),
        max_rows=2,
        max_chars=20000,
    )

    payload = agent._build_dataset_payload(
        columns=["id"],
        rows=[[1], [2], [3], [4]],
        row_count=4,
    )

    assert len(payload["rows"]) == 2
    assert payload["returned_row_count"] == 4
    assert payload["analysis_row_count"] == 2
    assert payload["sample_truncated"] is True


def test_result_analysis_rejects_oversized_column_metadata():
    agent = ResultAnalysisAgent(
        llm=FakeLLM(),
        max_chars=256,
    )

    columns = ["x" * 500]
    rows = []

    with pytest.raises(
        ValueError,
        match="列元数据超过 max_chars",
    ):
        agent._build_dataset_payload(
            columns=columns,
            rows=rows,
            row_count=0,
        )


def test_result_analysis_value_truncation_is_marked():
    agent = ResultAnalysisAgent(
        llm=FakeLLM(),
        max_value_chars=12,
    )

    payload = agent._build_dataset_payload(
        columns=["description"],
        rows=[["abcdefghijklmnop"]],
        row_count=1,
    )

    assert payload["value_truncated"] is True
    assert "字段值已截断" in payload["rows"][0][0]


def test_result_analysis_rejects_invalid_limits():
    with pytest.raises(ValueError):
        ResultAnalysisAgent(
            llm=FakeLLM(),
            max_chars=100,
        )
