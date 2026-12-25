# -*- coding: utf-8 -*-


"""统一构建 ECharts 与表格使用的数据结构。"""

import math
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional


MAX_CHART_POINTS = 50
ALLOWED_CHART_TYPES = {"bar", "line", "pie", "table", "none"}


def _to_number(value: Any) -> Optional[float]:
    """将输入值转换为有限浮点数，无法转换时返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, Decimal):
            number = float(value)
        elif isinstance(value, (int, float)):
            number = float(value)
        elif isinstance(value, str) and value.strip():
            number = float(Decimal(value.strip()))
        else:
            return None
    except (ValueError, InvalidOperation, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _get_dataset(result: Dict[str, Any]) -> Dict[str, Any]:
    """从工作流结果中提取结构合法的查询结果集。"""
    dataset = result.get("result_dataset")

    if not isinstance(dataset, dict):
        return {}
    columns, rows = dataset.get("columns"), dataset.get("rows")

    if not isinstance(columns, list) or not isinstance(rows, list):
        return {}
    if not all(isinstance(c, str) for c in columns):
        return {}
    return dataset


def build_chart_data(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """仅消费 result_dataset；推荐缺失或无效时安全退回表格。"""
    if not isinstance(result, dict):
        return None
    dataset = _get_dataset(result)
    columns: List[str] = dataset.get("columns", [])
    rows = dataset.get("rows", [])

    if not columns or not rows:
        return None
    # 重复列名可能导致字段定位出现歧义，直接回退表格。

    if len(set(columns)) != len(columns):
        return {
            "chart_type": "table",
            "title": "查询结果",
            "columns": columns,
            "rows": [
                list(r) if isinstance(r, (list, tuple)) else [r]
                for r in rows[:MAX_CHART_POINTS]
            ],
            "truncated": len(rows) > MAX_CHART_POINTS,
            "reason": "查询结果存在重复列名，已回退表格",
        }
    # 提取图表推荐配置。

    rec = result.get("chart_recommendation")
    config = rec.get("chart") if isinstance(rec, dict) else None

    if not isinstance(config, dict):
        config = {}
    chart_type = config.get("chart_type")

    if chart_type not in ALLOWED_CHART_TYPES:
        chart_type = "table"
    title = config.get("title") if isinstance(config.get("title"), str) else "查询结果"

    if chart_type == "none":
        return None
    # 表格类型不需要进行 X、Y 字段映射。

    if chart_type == "table":
        return {
            "chart_type": "table",
            "title": title,
            "columns": columns,
            "rows": [
                list(r) if isinstance(r, (list, tuple)) else [r]
                for r in rows[:MAX_CHART_POINTS]
            ],
            "truncated": len(rows) > MAX_CHART_POINTS,
        }
    # 检查推荐的 X、Y 字段是否有效。

    x_name, y_name = config.get("x"), config.get("y")

    if (
        not isinstance(x_name, str)
        or not isinstance(y_name, str)
        or x_name not in columns
        or y_name not in columns
        or x_name == y_name
    ):
        return {
            "chart_type": "table",
            "title": title,
            "columns": columns,
            "rows": [
                list(r) if isinstance(r, (list, tuple)) else [r]
                for r in rows[:MAX_CHART_POINTS]
            ],
            "truncated": len(rows) > MAX_CHART_POINTS,
            "reason": "推荐字段无效，已回退表格",
        }
    xi, yi = columns.index(x_name), columns.index(y_name)

    x_data = []
    y_data = []
    series_data = []

    # 记录本次图表数据处理过程中被跳过的行数。

    skipped_rows = 0

    # 饼图需要按照分类聚合。

    pie_totals = {}

    # 记录饼图原始数据中是否存在负数。

    has_negative_pie_value = False

    # 饼图聚合结果是否发生数值溢出。

    has_invalid_pie_total = False

    for row in rows[:MAX_CHART_POINTS]:
        if not isinstance(row, (list, tuple)) or len(row) <= max(xi, yi):
            skipped_rows += 1
            continue
        number = _to_number(row[yi])

        if number is None:
            skipped_rows += 1
            continue
        label = "" if row[xi] is None else str(row[xi])

        if chart_type == "pie":
            if number < 0:
                has_negative_pie_value = True
            total = pie_totals.get(label, 0.0) + number

            if not math.isfinite(total):
                has_invalid_pie_total = True
            pie_totals[label] = total
        else:
            x_data.append(label)
            y_data.append(number)
    # 饼图按分类汇总数值。

    if chart_type == "pie":
        x_data = list(pie_totals.keys())
        y_data = list(pie_totals.values())

        series_data = [
            {"name": label, "value": value} for label, value in pie_totals.items()
        ]
    else:
        series_data = [
            {"name": label, "value": value} for label, value in zip(x_data, y_data)
        ]
    # 数据为空或饼图不满足展示条件时回退表格。

    if not y_data or (
        chart_type == "pie"
        and (
            has_negative_pie_value
            or has_invalid_pie_total
            or any(not math.isfinite(v) for v in y_data)
            or not any(v > 0 for v in y_data)
            or len(set(x_data)) > 8
        )
    ):
        return {
            "chart_type": "table",
            "title": title,
            "columns": columns,
            "rows": [
                list(r) if isinstance(r, (list, tuple)) else [r]
                for r in rows[:MAX_CHART_POINTS]
            ],
            "truncated": len(rows) > MAX_CHART_POINTS,
            "reason": "图表数值无效，已回退表格",
        }
    return {
        "chart_type": chart_type,
        "title": title,
        "x_axis": x_name,
        "y_axis": y_name,
        "x_data": x_data,
        "y_data": y_data,
        "series_data": series_data,
        "reason": config.get("reason") or "",
        "truncated": len(rows) > MAX_CHART_POINTS,
        "skipped_rows": skipped_rows,
    }


def build_analysis_data(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """从工作流结果中提取分析数据。"""
    analysis = result.get("analysis") if isinstance(result, dict) else None

    if not isinstance(analysis, dict):
        return None
    return {
        "success": analysis.get("success", False),
        "skipped": analysis.get("skipped", False),
        "content": analysis.get("content"),
        "error": analysis.get("error"),
    }