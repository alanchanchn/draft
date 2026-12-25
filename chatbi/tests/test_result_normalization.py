# -*- coding: utf-8 -*-

from datetime import date, datetime, time
from decimal import Decimal
import math

from apps.service.result_normalizer import normalize_value
from apps.workflow.graph import normalize_result_node


def test_normalize_value_common_types():
    assert normalize_value(None) is None
    assert normalize_value(True) is True
    assert normalize_value(100) == 100
    assert normalize_value(1.5) == 1.5
    assert normalize_value(float("nan")) is None
    assert normalize_value(float("inf")) is None
    assert normalize_value(float("-inf")) is None
    assert normalize_value(Decimal("12.3400")) == "12.3400"
    assert normalize_value(date(2026, 11, 20)) == "2026-11-20"
    assert normalize_value(datetime(2026, 11, 20, 10, 30)) == "2026-11-20T10:30:00"
    assert normalize_value(time(10, 30)) == "10:30:00"
    assert normalize_value(b"chatbi") == "636861746269"
    assert normalize_value((1, Decimal("2.0"))) == [1, "2.0"]
    assert normalize_value({"x": Decimal("1.2")}) == {"x": "1.2"}


def test_normalize_nested_values_and_json_serialization():
    import json

    value = {
        "items": [
            Decimal("12.30"),
            {
                "created_at": datetime(2026, 11, 20, 10, 30),
                "content": b"\xff\x00",
                "ratio": float("nan"),
            },
        ]
    }
    normalized = normalize_value(value)
    assert normalized == {
        "items": [
            "12.30",
            {
                "created_at": "2026-11-20T10:30:00",
                "content": "ff00",
                "ratio": None,
            },
        ]
    }
    # allow_nan=False 可确保标准 JSON 不包含 NaN/Infinity。
    json.dumps(normalized, ensure_ascii=False, allow_nan=False)


def test_normalize_result_node():
    state = {
        "execution": {
            "success": True,
            "columns": ["pm_id", "project_count"],
            "rows": [(1, 46), (2, 61)],
            "row_count": 2,
            "error": None,
        },
        "result_limit": 100,
    }
    result = normalize_result_node(state)
    assert result["result_dataset"] == {
        "columns": ["pm_id", "project_count"],
        "rows": [[1, 46], [2, 61]],
        "row_count": 2,
        "limit": 100,
    }


def test_normalize_empty_result():
    state = {
        "execution": {
            "success": True,
            "columns": ["id"],
            "rows": [],
            "row_count": 0,
            "error": None,
        },
        "result_limit": 100,
    }
    result = normalize_result_node(state)
    assert result["result_dataset"]["rows"] == []
    assert result["result_dataset"]["row_count"] == 0


def test_normalize_failed_execution():
    result = normalize_result_node({
        "execution": {
            "success": False,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "error": "database error",
        },
        "result_limit": 100,
    })
    assert result["result_dataset"] is None
    assert result["current_step"] == "normalize_result_skipped"