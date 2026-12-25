
# -*- coding: utf-8 -*-

"""根据标准化查询结果推荐图表类型与字段。"""

import json
import math
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from apps.service.prompt_templates import PromptTemplates


class ChartRecommendationAgent:
    """使用 Pipeline 注入的 LLM，不创建独立模型客户端。"""

    ALLOWED_TYPES = {"bar", "line", "pie", "table", "none"}

    def __init__(self, llm, max_preview_rows: int = 10):
        # 该参数通过 recommend() 以 max_rows 参数传递给
        # chart_recommendation_messages()，由后者按 max_rows 截断。
        if llm is None:
            raise ValueError("llm 不能为空")

        if (
            not isinstance(max_preview_rows, int)
            or isinstance(max_preview_rows, bool)
            or max_preview_rows < 1
        ):
            raise ValueError("max_preview_rows 必须是正整数")

        self.llm = llm
        self.max_preview_rows = max_preview_rows

    @staticmethod
    def _is_number(value: Any) -> bool:
        if value is None or isinstance(value, bool):
            return False

        if isinstance(value, (int, float)):
            try:
                return math.isfinite(float(value))
            except OverflowError:
                return False

        if isinstance(value, Decimal):
            return value.is_finite()

        if isinstance(value, str):
            try:
                number = Decimal(value.strip())
                return bool(value.strip()) and number.is_finite()
            except (InvalidOperation, ValueError):
                return False

        return False

    @staticmethod
    def _extract_json(content: str) -> Dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM 图表推荐响应为空")

        decoder = json.JSONDecoder()

        for index, char in enumerate(content):
            if char == "{":
                try:
                    value, _ = decoder.raw_decode(content[index:])
                except json.JSONDecodeError:
                    continue

                if isinstance(value, dict):
                    return value

        raise ValueError("LLM 响应中未找到有效 JSON 对象")

    def _validate_config(
        self,
        config: Dict[str, Any],
        columns: List[str],
        rows: List[List[Any]],
    ) -> Dict[str, Any]:
        chart_type = config.get("chart_type")

        if chart_type not in self.ALLOWED_TYPES:
            raise ValueError(f"不支持的图表类型: {chart_type}")

        title = config.get("title")
        title = title.strip()[:100] if isinstance(title, str) else ""
        title = title or "查询结果可视化"

        reason = config.get("reason")
        reason = reason.strip()[:300] if isinstance(reason, str) else ""

        if chart_type in {"table", "none"}:
            return {
                "chart_type": chart_type,
                "title": title,
                "x": None,
                "y": None,
                "reason": reason,
            }

        x, y = config.get("x"), config.get("y")

        if (
            not isinstance(x, str)
            or not isinstance(y, str)
            or x not in columns
            or y not in columns
        ):
            raise ValueError("推荐的 x/y 字段必须与查询结果列名完全一致")

        if x == y:
            raise ValueError("图表的 x/y 字段不能相同")

        yi = columns.index(y)
        sample = rows[: self.max_preview_rows]

        valid_values = [
            row[yi]
            for row in sample
            if isinstance(row, (list, tuple))
            and len(row) > yi
            and self._is_number(row[yi])
        ]

        if not valid_values:
            raise ValueError(f"Y 轴字段 {y!r} 不包含可用数值")

        if chart_type == "pie":
            if any(Decimal(str(v)) < 0 for v in valid_values):
                raise ValueError("饼图数值不能包含负数")

            xi = columns.index(x)

            categories = {
                str(row[xi])
                for row in rows[: self.max_preview_rows]
                if isinstance(row, (list, tuple)) and len(row) > xi
            }

            if len(categories) > 8:
                raise ValueError("饼图类别超过 8 个，不适合展示构成比例")

        return {
            "chart_type": chart_type,
            "title": title,
            "x": x,
            "y": y,
            "reason": reason,
        }

    def recommend(
        self,
        question: str,
        sql: str,
        columns: List[str],
        rows: List[List[Any]],
        row_count: int,
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        if not rows or row_count <= 0:
            return {
                "success": True,
                "source": "rule",
                "chart": {
                    "chart_type": "none",
                    "title": "暂无可视化数据",
                    "x": None,
                    "y": None,
                    "reason": "查询结果为空",
                },
                "model": None,
                "usage": None,
                "error": None,
            }

        messages = PromptTemplates.chart_recommendation_messages(
            question=question,
            sql=sql or "",
            columns=columns,
            rows=rows,
            row_count=row_count,
            max_rows=self.max_preview_rows,
        )

        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=600,
        )

        content = getattr(response, "content", None) or ""
        chart = self._validate_config(
            self._extract_json(content),
            columns,
            rows,
        )

        return {
            "success": True,
            "source": "llm",
            "chart": chart,
            "model": getattr(response, "model", None),
            "usage": getattr(response, "usage", None),
            "error": None,
        }

    def recommend_quick(
        self,
        columns: List[str],
        rows: List[List[Any]],
        row_count: int,
    ) -> Dict[str, Any]:
        """不调用 LLM 的确定性降级策略。"""

        if not columns or not rows or row_count <= 0:
            chart = {
                "chart_type": "none",
                "title": "暂无可视化数据",
                "x": None,
                "y": None,
                "reason": "查询结果为空",
            }
        else:
            sample = rows[: self.max_preview_rows]
            numeric = []

            for idx in range(len(columns)):
                vals = [
                    r[idx]
                    for r in sample
                    if isinstance(r, (list, tuple))
                    and len(r) > idx
                    and r[idx] is not None
                ]

                if vals and sum(self._is_number(v) for v in vals) >= max(
                    1,
                    (len(vals) + 1) // 2,
                ):
                    numeric.append(idx)

            if not numeric:
                chart = {
                    "chart_type": "table",
                    "title": "查询结果明细",
                    "x": None,
                    "y": None,
                    "reason": "没有可识别的数值列",
                }
            else:
                # 优先选择非数值字段作为分类维度 X。
                categorical = [
                    i for i in range(len(columns)) if i not in numeric
                ]

                if categorical:
                    # 存在非数值字段时，优先使用第一个非数值字段。
                    xi = categorical[0]
                    yi = numeric[0]
                else:
                    # 没有非数值字段时，尝试从数值字段中识别时间维度。
                    time_candidates = [
                        i
                        for i in numeric
                        if any(
                            keyword in columns[i].lower()
                            for keyword in (
                                "date",
                                "time",
                                "month",
                                "year",
                                "day",
                                "日期",
                                "时间",
                                "月份",
                                "年份",
                            )
                        )
                    ]

                    if time_candidates:
                        xi = time_candidates[0]
                        yi = next(
                            (i for i in numeric if i != xi),
                            None,
                        )
                    else:
                        xi = None
                        yi = None

                if xi is None or yi is None:
                    chart = {
                        "chart_type": "table",
                        "title": "查询结果明细",
                        "x": None,
                        "y": None,
                        "reason": "无法可靠识别分类维度和数值指标",
                    }
                else:
                    chart = {
                        "chart_type": "bar",
                        "title": "分类数据对比",
                        "x": columns[xi],
                        "y": columns[yi],
                        "reason": (
                            "LLM 推荐不可用，按字段名称和样本类型降级；"
                            "规则降级无法确认查询结果的时间排序，"
                            "因此不直接推荐折线图"
                        ),
                    }

        return {
            "success": True,
            "source": "rule",
            "chart": chart,
            "model": None,
            "usage": None,
            "error": None,
        }