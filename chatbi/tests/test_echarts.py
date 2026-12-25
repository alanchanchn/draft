from pathlib import Path

from fastapi.testclient import TestClient

from apps.api.dependencies import get_graph_runner_instance
from apps.api.main import app


class FakeRunner:
    def run(self, **kwargs):
        return {
            "success": True,
            "question": kwargs["question"],
            "sql": "SELECT category,total FROM demo",
            "result_dataset": {
                "columns": ["category", "total"],
                "rows": [["A", 3], ["B", 5]],
                "row_count": 2,
                "limit": kwargs.get("result_limit", 100),
            },
            "chart_recommendation": {
                "success": True,
                "source": "rule",
                "chart": {
                    "chart_type": "bar",
                    "title": "分类对比",
                    "x": "category",
                    "y": "total",
                    "reason": "fake",
                },
            },
            "chart_status": "success",
            "chart_error": None,
            "analysis": {
                "success": True,
                "skipped": False,
                "content": "测试分析",
                "error": None,
            },
            "error": None,
        }

    async def astream_with_metadata(self, **kwargs):
        yield {
            "type": "node",
            "node": "recommend_chart",
            "step": "recommend_chart",
            "data": {"chart_status": "success"},
            "state": {},
        }
        yield {"type": "complete", "result": self.run(**kwargs)}


def test_chart_routes_and_static_resources():
    fake = FakeRunner()
    app.dependency_overrides[get_graph_runner_instance] = lambda: fake
    try:
        with TestClient(app) as client:
            data = client.get("/chart/data", params={"question": "统计分类数量"})
            assert data.status_code == 200
            assert data.json()["chart"]["y_data"] == [3.0, 5.0]
            page = client.get("/chart")
            assert page.status_code == 200
            # 当前图表页面通过 conversation.js 使用 fetch + SSE，
            # 不再要求 HTML 中包含旧实现的 EventSource 字符串。
            assert "/static/js/conversation.js" in page.text
            assert "/static/js/chart-common.js" in page.text
            static_js = client.get("/static/js/chart-common.js")
            assert static_js.status_code == 200 and "ChatBIChart" in static_js.text
            rendered = client.get("/chart/render", params={"question": "统计分类数量"})
            assert rendered.status_code == 200
            assert (
                "chartContainer" in rendered.text and "chart-common.js" in rendered.text
            )
            stream = client.get("/chart/stream", params={"question": "统计分类数量"})
            assert stream.status_code == 200
            assert (
                "event: status" in stream.text
                and "event: complete" in stream.text
                and "event: done" in stream.text
            )
    finally:
        app.dependency_overrides.pop(get_graph_runner_instance, None)