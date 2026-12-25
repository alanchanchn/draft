# -*- coding: utf-8 -*-
"""
ResultAnalysisAgent

根据用户问题、最终 SQL 和标准化查询结果，
调用已经初始化的 LLM 服务生成自然语言分析。
"""

import json
from typing import Any, Dict, List, Tuple

from apps.service.prompt_templates import PromptTemplates


class ResultAnalysisAgent:
    """查询结果分析 Agent。"""

    def __init__(
        self,
        llm,
        max_rows: int = 100,
        max_chars: int = 20000,
        max_value_chars: int = 2000,
    ):
        if llm is None:
            raise ValueError("llm 不能为空")
        if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows <= 0:
            raise ValueError("max_rows 必须是正整数")
        if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 256:
            raise ValueError("max_chars 必须是大于或等于 256 的整数")
        if not isinstance(max_value_chars, int) or isinstance(max_value_chars, bool) or max_value_chars <= 0:
            raise ValueError("max_value_chars 必须是正整数")

        self.llm = llm
        self.max_rows = max_rows
        self.max_chars = max_chars
        self.max_value_chars = max_value_chars

    def _clip_value(self, value: Any) -> Tuple[Any, bool]:
        """仅限制发给 LLM 的单个字符串值，不修改 API 数据集。"""
        if isinstance(value, str) and len(value) > self.max_value_chars:
            marker = "...[字段值已截断]"
            keep = max(0, self.max_value_chars - len(marker))
            return value[:keep] + marker, True
        return value, False

    def _build_dataset_payload(
        self,
        columns: List[str],
        rows: List[List[Any]],
        row_count: int,
    ) -> Dict[str, Any]:
        """
        构建有字符数和行数上限的 LLM 输入数据。

        max_chars 只限制序列化后的数据集 JSON，不包含 system/user Prompt、
        用户问题和 SQL 的字符数。
        """
        if not isinstance(columns, list):
            raise TypeError("columns 必须是 list")
        if not isinstance(rows, list):
            raise TypeError("rows 必须是 list")
        if not isinstance(row_count, int) or row_count < 0:
            raise ValueError("row_count 必须是非负整数")

        clipped_rows = []
        row_truncation_flags = []

        for row in rows[:self.max_rows]:
            if not isinstance(row, (list, tuple)):
                row = [row]

            clipped_row = []
            row_was_truncated = False
            for value in row:
                clipped_value, was_truncated = self._clip_value(value)
                clipped_row.append(clipped_value)
                row_was_truncated = row_was_truncated or was_truncated

            clipped_rows.append(clipped_row)
            row_truncation_flags.append(row_was_truncated)

        payload = {
            "columns": [str(column) for column in columns],
            "rows": clipped_rows,
            "returned_row_count": row_count,
            "analysis_row_count": len(clipped_rows),
            "sample_truncated": len(clipped_rows) < row_count,
            "value_truncated": any(row_truncation_flags),
        }

        def serialized_size() -> int:
            return len(json.dumps(payload, ensure_ascii=False, default=str))

        # 超过数据集字符数限制时，逐行缩减分析样本。
        while payload["rows"] and serialized_size() > self.max_chars:
            payload["rows"].pop()
            row_truncation_flags.pop()
            payload["analysis_row_count"] = len(payload["rows"])
            payload["sample_truncated"] = True
            payload["value_truncated"] = any(row_truncation_flags)

        # 列元数据本身也可能过长。此时明确失败，不静默超出 max_chars。
        if serialized_size() > self.max_chars:
            raise ValueError(
                "查询结果列元数据超过 max_chars，无法在当前限制内构建分析输入"
            )

        return payload

    def analyze(
        self,
        question: str,
        sql: str,
        columns: List[str],
        rows: List[List[Any]],
        row_count: int,
    ) -> Dict[str, Any]:
        """分析查询结果并返回统一结构。"""
        if not isinstance(question, str) or not question.strip():
            raise ValueError("question 不能为空")

        dataset = self._build_dataset_payload(
            columns=columns,
            rows=rows,
            row_count=row_count,
        )

        messages = PromptTemplates.result_analysis_messages(
            question=question,
            sql=sql or "",
            dataset=dataset,
        )

        response = self.llm.chat(
            messages=messages,
            temperature=0.2,
            max_tokens=1200,
        )

        content = (getattr(response, "content", None) or "").strip()
        if not content:
            raise RuntimeError("LLM 未返回有效的结果分析内容")

        return {
            "success": True,
            "skipped": False,
            "content": content,
            "model": getattr(response, "model", None),
            "usage": getattr(response, "usage", None),
            "error": None,
        }