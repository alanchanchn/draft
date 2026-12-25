from types import SimpleNamespace

from apps.workflow.graph_runner import ChatBIGraphRunner
from apps.workflow.pipeline import Text2SQLPipeline


class CapturingApp:
    def __init__(self):
        self.initial_state = None

    def invoke(self, initial_state):
        self.initial_state = initial_state
        return {}


def test_pipeline_run_defaults_previous_result_to_empty_dict():
    pipeline = object.__new__(Text2SQLPipeline)
    pipeline.top_k = 5
    pipeline.auto_repair = False
    pipeline.default_db_config = "default"
    pipeline.max_repair_attempts = 3
    pipeline.app = CapturingApp()

    pipeline.run(
        question="统计项目数量",
        validate=False,
        execute=False,
        analysis_enabled=False,
        chart_enabled=False,
    )

    assert pipeline.app.initial_state["previous_result"] == {}
    assert pipeline.app.initial_state["original_question"] == "统计项目数量"
    assert pipeline.app.initial_state["question"] == "统计项目数量"


def test_graph_runner_stream_state_defaults_previous_result_to_empty_dict():
    runner = object.__new__(ChatBIGraphRunner)
    runner.top_k = 5
    runner.auto_repair = False
    runner.db_config_name = None
    runner.pipeline = SimpleNamespace(
        default_db_config="default",
        max_repair_attempts=3,
    )

    initial_state = runner._build_stream_initial_state(
        question="统计项目数量",
        analysis_enabled=False,
        chart_enabled=False,
    )

    assert initial_state["previous_result"] == {}