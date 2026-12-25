# -*- coding: utf-8 -*-
"""受控相对时间表达解析；统一返回左闭右开日期区间。"""
from __future__ import annotations

import logging
import os
from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)


def business_today() -> date:
    """按 SEMANTIC_TIMEZONE 获取业务日期。"""
    timezone_name = os.getenv("SEMANTIC_TIMEZONE", "").strip()
    if not timezone_name:
        return date.today()
    try:
        return datetime.now(ZoneInfo(timezone_name)).date()
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning(
            "[semantic] 无效的 SEMANTIC_TIMEZONE=%s，回退到系统本地日期",
            timezone_name,
        )
        return date.today()


def _add_months(value: date, months: int) -> date:
    month_index = value.year * 12 + value.month - 1 + months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)


def _quarter_start(value: date) -> date:
    return date(value.year, ((value.month - 1) // 3) * 3 + 1, 1)


def calculate_period(
    period: str,
    value: Optional[int] = None,
    today: Optional[date] = None,
) -> Optional[Tuple[date, date]]:
    """计算 [start, end)，end 不包含在范围内。"""
    today = today or business_today()

    if period == "current_month":
        start = date(today.year, today.month, 1)
        return start, _add_months(start, 1)
    if period == "rolling_months":
        count = int(value or 0)
        if not 1 <= count <= 120:
            return None
        return _add_months(today, -count), today + timedelta(days=1)
    if period == "rolling_days":
        count = int(value or 0)
        if not 1 <= count <= 3660:
            return None
        return today - timedelta(days=count - 1), today + timedelta(days=1)
    if period == "current_quarter":
        start = _quarter_start(today)
        return start, _add_months(start, 3)
    if period == "previous_quarter":
        end = _quarter_start(today)
        return _add_months(end, -3), end
    if period == "current_year":
        return date(today.year, 1, 1), date(today.year + 1, 1, 1)
    if period == "previous_year":
        return date(today.year - 1, 1, 1), date(today.year, 1, 1)
    if period == "year_to_date":
        return date(today.year, 1, 1), today + timedelta(days=1)
    return None


class RelativeTimeResolver:
    """按最长表达匹配；多个不同周期同时命中时返回歧义。"""

    def __init__(self, terms: Optional[List[Dict[str, Any]]] = None):
        self.terms = terms or []

    def match(self, question: str) -> Tuple[Optional[Dict[str, Any]], bool]:
        hits = []
        for item in self.terms:
            if not isinstance(item, dict):
                continue
            phrases = [item.get("label"), item.get("name")]
            aliases = item.get("aliases") or []
            if isinstance(aliases, str):
                aliases = [aliases]
            phrases.extend(aliases)
            for phrase in phrases:
                phrase = str(phrase or "").strip()
                if phrase and phrase in question:
                    hits.append((len(phrase), item))

        if not hits:
            return None, False

        identities = {
            (item.get("period"), item.get("value"))
            for _, item in hits
        }
        if len(identities) > 1:
            return None, True

        hits.sort(key=lambda pair: pair[0], reverse=True)
        return dict(hits[0][1]), False

    def resolve(
        self,
        question: str,
        today: Optional[date] = None,
    ) -> Tuple[Optional[Dict[str, Any]], bool]:
        matched, ambiguous = self.match(question)
        if ambiguous or not matched:
            return None, ambiguous

        try:
            bounds = calculate_period(
                str(matched.get("period") or ""),
                matched.get("value"),
                today=today,
            )
        except (TypeError, ValueError, OverflowError):
            logger.warning("[semantic] 相对时间配置无效: %r", matched)
            return None, False

        if not bounds:
            return None, False

        start, end = bounds
        return {
            "name": matched.get("name"),
            "label": matched.get("label") or matched.get("name"),
            "start": start.isoformat(),
            "end_exclusive": end.isoformat(),
        }, False


__all__ = ["business_today", "calculate_period", "RelativeTimeResolver"]