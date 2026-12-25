# -*- coding: utf-8 -*-
"""将有限轮次的会话记录转换为提示词上下文。"""

import json
from typing import Any, Dict, List, Optional

from .session_manager import Conversation


class ContextManager:
    def __init__(
        self,
        max_history_turns: int = 5,
        max_rows_per_turn: int = 5,
        max_chars: int = 12000,
    ):
        self.max_history_turns = max(1, int(max_history_turns))
        self.max_rows_per_turn = max(0, int(max_rows_per_turn))
        self.max_chars = max(1000, int(max_chars))

    def build_compact_context(
        self,
        conv: Optional[Conversation],
    ) -> Dict[str, Any]:
        if not conv or not conv.turns:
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
                "last_completed_turn_id": None,
            }

        recent_turns = conv.turns[-self.max_history_turns:]
        compact_turns: List[Dict[str, Any]] = []

        for turn in recent_turns:
            completed = turn.status == "completed"

            # 历史记录保留已有分析内容。
            # 是否允许进入提示词上下文，在 _render_prompt_turn 中控制。
            analysis = turn.analysis

            if isinstance(analysis, dict):
                analysis = (
                    analysis.get("summary")
                    or analysis.get("content")
                    or analysis.get("full_response")
                    or analysis.get("fullResponse")
                    or analysis.get("message")
                    or json.dumps(
                        analysis,
                        ensure_ascii=False,
                        default=str,
                    )
                )
            elif analysis is None:
                analysis = ""
            elif not isinstance(analysis, str):
                analysis = json.dumps(
                    analysis,
                    ensure_ascii=False,
                    default=str,
                )

            # 历史记录保留精简后的图表配置。
            # 未完成轮次的图表配置不会进入提示词上下文。
            chart = (
                turn.chart
                if isinstance(turn.chart, dict)
                else {}
            )

            compact_chart = (
                {"chart_type": str(chart.get("chart_type", ""))[:40]}
                if chart.get("chart_type") is not None
                else None
            )

            # pending/failed 轮次保留问题、意图、状态、错误、
            # 已有分析和图表摘要，但不提供 SQL 和查询结果。
            compact_turns.append({
                "turn_id": turn.turn_id,
                "question": (turn.question or "")[:2000],
                "rewritten_question": (
                    (turn.rewritten_question or "")[:2000]
                    if completed else ""
                ),
                "intent": turn.intent,
                "status": turn.status,
                "error": (turn.error or "")[:500],
                "sql": (turn.sql or "")[:4000] if completed else "",
                "sql_valid": turn.sql_valid if completed else None,
                "columns": (
                    (turn.result_columns or [])[:100]
                    if completed else []
                ),
                "rows": (
                    (turn.result_data or [])[:self.max_rows_per_turn]
                    if completed else []
                ),
                "chart": compact_chart,
                "analysis": analysis[:1000],
            })

        # `last_sql`、`last_columns`、`last_rows` 等最近成功查询上下文，
        # 只从最近 `max_history_turns` 个轮次窗口内的 `completed` 轮次中提取。
        # 窗口内没有 `completed` 轮次时，这些字段为空，不会向更早的历史轮次继续回溯。
        completed_turns = [
            item for item in compact_turns
            if item["status"] == "completed"
        ]

        last_completed = (
            completed_turns[-1]
            if completed_turns
            else None
        )

        return {
            "has_history": True,
            "turn_count": len(conv.turns),
            "turns": compact_turns,
            "last_question": (
                last_completed["question"] if last_completed else None
            ),
            "last_rewritten_question": (
                last_completed["rewritten_question"]
                if last_completed else None
            ),
            "last_intent": (
                last_completed["intent"] if last_completed else None
            ),
            "last_sql": (
                last_completed["sql"] if last_completed else None
            ),
            "last_columns": (
                last_completed["columns"] if last_completed else []
            ),
            "last_rows": (
                last_completed["rows"] if last_completed else []
            ),
            "last_chart": (
                last_completed["chart"] if last_completed else None
            ),
            "last_completed_turn_id": (
                last_completed["turn_id"]
                if last_completed else None
            ),
        }

    @staticmethod
    def normalize_result_rows(columns, rows, max_rows=100):
        """将查询结果统一为有序二维数组，并限制历史样本行数。"""
        column_names = (
            list(columns)
            if isinstance(columns, (list, tuple))
            else []
        )

        source_rows = (
            rows if isinstance(rows, (list, tuple))
            else []
        )

        normalized = []

        for row in source_rows[:max(0, int(max_rows))]:
            if isinstance(row, dict):
                if column_names:
                    normalized.append([
                        row.get(name) for name in column_names
                    ])
                else:
                    normalized.append(list(row.values()))
            elif isinstance(row, (list, tuple)):
                normalized.append(list(row))
            else:
                normalized.append([row])

        return normalized

    @staticmethod
    def _prompt_value(value: Any) -> str:
        """将上下文值转成可读文本；不使用对象 repr 泄漏无关内容。"""
        try:
            return json.dumps(
                value,
                ensure_ascii=False,
                default=lambda obj: (
                    f"<unsupported:{type(obj).__name__}>"
                ),
            )
        except (TypeError, ValueError):
            return f"<unsupported:{type(value).__name__}>"

    def _render_prompt_turn(self, turn: Dict[str, Any]) -> str:
        # 只有 completed 轮次的分析、图表和查询结果
        # 才能作为后续问题的参考上下文。
        completed = turn.get("status") == "completed"

        lines = [
            f"轮次：{turn.get('turn_id', '')}",
            f"状态：{turn.get('status', '')}",
            f"用户问题：{turn.get('question', '')}",
            f"改写问题：{turn.get('rewritten_question', '')}",
            f"意图：{turn.get('intent', '')}",
            f"历史 SQL：{turn.get('sql', '') if completed else ''}",
            f"SQL 校验：{turn.get('sql_valid', '') if completed else ''}",
            (
                f"结果列：{self._prompt_value(turn.get('columns', []))}"
                if completed
                else "结果列：[]"
            ),
            (
                f"结果样本：{self._prompt_value(turn.get('rows', []))}"
                if completed
                else "结果样本：[]"
            ),
            (
                f"图表配置：{self._prompt_value(turn.get('chart'))}"
                if completed
                else "图表配置：null"
            ),
            (
                f"分析摘要：{turn.get('analysis', '')}"
                if completed
                else "分析摘要："
            ),
            f"失败信息：{turn.get('error', '')}",
        ]

        return "\n".join(lines)

    def build_prompt_context(self, compact: Dict[str, Any]) -> str:
        if not compact.get("has_history"):
            return ""

        selected = []
        used_chars = 0

        for turn in reversed(compact.get("turns", [])):
            block = self._render_prompt_turn(turn)
            additional = len(block) + (2 if selected else 0)

            if used_chars + additional > self.max_chars:
                break

            selected.append(block)
            used_chars += additional

        selected.reverse()

        if not selected:
            return ""

        return "\n\n".join(selected)
