# -*- coding: utf-8 -*-
"""数据库查询结果的递归标准化工具。"""

import math
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any


def normalize_value(value: Any) -> Any:
    """将常见数据库返回值递归转换为 JSON 兼容值。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, dict):
        return {str(key): normalize_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_value(item) for item in value]
    if isinstance(value, str):
        return value
    return str(value)