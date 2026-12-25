# -*- coding: utf-8 -*-
"""第一阶段语义解析：指标、维度、术语与时间。"""
from __future__ import annotations

import copy
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from .contracts import (
    SemanticDiagnostic,
    SemanticHintResult,
    SemanticResolutionContext,
)
from .entity_resolver import get_entity_value_provider
from .loader import SemanticStore, semantic_store
from .time_resolver import RelativeTimeResolver

logger = logging.getLogger(__name__)
_YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)")


def _semantic_enabled() -> bool:
    value = os.getenv("SEMANTIC_ENABLED", "true").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _extract_years(question: str) -> List[int]:
    return sorted({int(item) for item in _YEAR_RE.findall(question or "")})


def _sql_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        return text
    return "'" + text.replace("'", "''") + "'"


class SemanticResolver:
    """将第一阶段知识转换为语义提示；不生成或执行 SQL。"""

    def __init__(
        self,
        store: Optional[SemanticStore] = None,
        entity_provider: Any = None,
    ) -> None:
        self.store = store or semantic_store
        self.entity_provider = entity_provider or get_entity_value_provider()

    def resolve(
        self,
        question: str,
        db_name: Optional[str] = None,
    ) -> SemanticHintResult:
        return self.build_semantic_result(question, db_name=db_name)

    def build_semantic_result(
        self,
        question: str,
        db_name: Optional[str] = None,
    ) -> SemanticHintResult:
        result = SemanticHintResult(question=question or "")
        context = SemanticResolutionContext(
            question=question or "",
            db_name=db_name,
        )

        if not _semantic_enabled():
            result.diagnostics.append(SemanticDiagnostic(
                "SEMANTIC_DISABLED", "info", "语义层通过 SEMANTIC_ENABLED 配置关闭"
            ))
            return result
        if not question or not question.strip():
            result.diagnostics.append(SemanticDiagnostic(
                "EMPTY_QUESTION", "info", "问题为空"
            ))
            return result

        try:
            with self.store.lock:
                context.snapshot_version = str(
                    getattr(self.store, "_snapshot_version", "initial")
                )
                context.normalized_question = self.store.normalize_terms(question)
                context.metrics = copy.deepcopy(
                    self.store.find_metrics(context.normalized_question)
                )
                context.dimensions = copy.deepcopy(
                    self.store.find_dimensions(context.normalized_question)
                )
                context.dimensions = self._filter_dimensions_by_domain(
                    context.dimensions, context.metrics
                )
                context.alias_hits = list(self.store.find_aliases_in(question))
                relative_terms = copy.deepcopy(
                    getattr(self.store, "relative_time_terms", [])
                )
                time_terms = copy.deepcopy(self.store.terms)

                result.metrics = [str(item.get("name")) for item in context.metrics]
                result.dimensions = [str(item.get("name")) for item in context.dimensions]

                parts: List[str] = []
                if context.metrics:
                    parts.append(self._build_metric_hint(context.metrics))
                    time_hint, time_diagnostics = self._build_time_hint(
                        context.metrics,
                        question,
                        time_terms=time_terms,
                        relative_terms=relative_terms,
                    )
                    if time_hint:
                        parts.append(time_hint)
                    result.diagnostics.extend(time_diagnostics)

                if context.dimensions:
                    parts.append(self._build_dimension_hint(context.dimensions))

                result.prompt = "\n\n".join(part for part in parts if part)

            # 数据库实体值查询放在 Store 锁外执行，避免阻塞知识快照切换。
            # 对配置 entity_resolution=true 的维度，允许在指标域内按数据库实体名识别，
            # 例如“研发部项目数量”不含“部门”二字，但仍应解析为项目域部门过滤。
            entity_dimensions = list(context.dimensions)
            known_dimension_names = {item.get("name") for item in entity_dimensions}
            metric_domains = {
                str(item.get("domain") or "").strip()
                for item in context.metrics if item.get("domain")
            }
            with self.store.lock:
                for candidate in self.store.dimensions.values():
                    candidate_name = candidate.get("name")
                    candidate_domain = str(candidate.get("domain") or "").strip()
                    if (
                        candidate.get("entity_resolution") is True
                        and candidate_name not in known_dimension_names
                        and (not metric_domains or candidate_domain in metric_domains)
                    ):
                        entity_dimensions.append(copy.deepcopy(candidate))
                        known_dimension_names.add(candidate_name)

            context.entity_filters = self.resolve_entities(
                question,
                db_name=db_name,
                dimensions=entity_dimensions,
                alias_hits=context.alias_hits,
            )
            result.entity_filters = context.entity_filters
            if result.entity_filters:
                # 只有确实解析出数据库实体值时，才把隐式命中的维度纳入结果。
                resolved_dimension_names = {
                    item.get("dimension") for item in result.entity_filters
                }
                for dimension in entity_dimensions:
                    name = dimension.get("name")
                    if name in resolved_dimension_names and name not in result.dimensions:
                        context.dimensions.append(dimension)
                        result.dimensions.append(name)
                        result.prompt = "\n\n".join(
                            part for part in (
                                result.prompt, self._build_dimension_hint([dimension])
                            ) if part
                        )
                entity_hint = self._build_entity_hint(result.entity_filters)
                result.prompt = "\n\n".join(
                    part for part in (result.prompt, entity_hint) if part
                )

            # time_filters 是提示文本中的可审计证据，不是 SQL AST。
            for match in re.finditer(
                r"([^\n]+?)\s*(>=|<)\s*'?((?:\d{4}-\d{2}-\d{2}))'?",
                result.prompt,
            ):
                result.time_filters.append({
                    "expression": match.group(0).strip(),
                    "operator": match.group(2),
                    "date": match.group(3),
                })

            if not result.metrics and not result.dimensions:
                result.diagnostics.append(SemanticDiagnostic(
                    "NO_SEMANTIC_MATCH", "info", "未命中指标或维度"
                ))
            context.diagnostics = result.diagnostics
            return result
        except Exception as exc:  # noqa: BLE001
            logger.exception("[semantic] 第一阶段语义解析失败")
            result.diagnostics.append(SemanticDiagnostic(
                "RESOLUTION_FAILED", "warning", "语义解析失败，已降级", type(exc).__name__
            ))
            return result

    @staticmethod
    def _filter_dimensions_by_domain(
        dimensions: List[Dict[str, Any]],
        metrics: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """按已命中的指标业务域过滤维度，防止跨域同名概念误匹配。

        例如：department 是项目域维度，不能因问题出现“用户部门”
        就被套用到 user_count；role 是用户域维度，不能替代项目岗位。
        未声明 domain 的旧配置保持兼容，不在此处擅自过滤。
        """
        domains = {
            str(metric.get("domain")).strip()
            for metric in metrics
            if metric.get("domain")
        }
        if not domains:
            return dimensions

        filtered = []
        for dimension in dimensions:
            domain = str(dimension.get("domain") or "").strip()
            if not domain or domain in domains:
                filtered.append(dimension)
        return filtered

    def build_semantic_hint(
        self,
        question: str,
        db_name: Optional[str] = None,
    ) -> str:
        """兼容字符串调用方。"""
        return self.resolve(question, db_name=db_name).prompt

    @staticmethod
    def _build_metric_hint(metrics: List[Dict[str, Any]]) -> str:
        lines: List[str] = []
        for metric in metrics:
            expression = str(metric.get("sql_template") or "").strip()
            if metric.get("id_field"):
                expression = expression.replace(
                    "{id_field}", str(metric["id_field"])
                )
            table = str(metric.get("from") or "")
            alias = str(metric.get("table_alias") or "")
            table_text = table + ("（别名 " + alias + "）" if alias else "")
            filters = metric.get("default_where") or []
            where = " WHERE " + " AND ".join(map(str, filters)) if filters else ""
            lines.append(
                "- 「" + str(metric.get("label") or metric.get("name"))
                + "」= " + expression + " FROM " + table_text + where
            )
            if metric.get("description"):
                lines.append("  说明：" + str(metric["description"]))
        return "【指标定义】\n" + "\n".join(lines)

    def _build_time_hint(
        self,
        metrics: List[Dict[str, Any]],
        question: str,
        *,
        time_terms: List[Dict[str, Any]],
        relative_terms: List[Dict[str, Any]],
    ) -> Tuple[str, List[SemanticDiagnostic]]:
        if not metrics:
            return "", []

        diagnostics: List[SemanticDiagnostic] = []
        years = _extract_years(question)
        relative, relative_ambiguous = RelativeTimeResolver(
            relative_terms
        ).resolve(question)

        if years and (relative or relative_ambiguous):
            diagnostics.append(SemanticDiagnostic(
                "TIME_EXPRESSION_CONFLICT",
                "warning",
                "明确年份与相对时间表达同时出现，未自动合并时间范围",
            ))
            relative = None
            years = []
        elif relative_ambiguous:
            diagnostics.append(SemanticDiagnostic(
                "AMBIGUOUS_RELATIVE_TIME",
                "warning",
                "命中多个不同的相对时间范围，未自动选择",
            ))
            relative = None

        lines: List[str] = []
        for metric in metrics:
            time_fields = metric.get("time_fields") or {}
            if not isinstance(time_fields, dict) or not time_fields:
                continue

            table_alias = str(metric.get("table_alias") or "")
            default_key = metric.get("default_time_field")
            matched = self._match_time_field(
                time_fields, question, time_terms
            )

            if matched:
                key, time_field = matched
                label = time_field.get("label") or key
                field = str(time_field.get("field") or "")
                default_mark = " <- 默认" if key == default_key else ""
                column = (table_alias + "." if table_alias else "") + field
                lines.append(
                    "- 「" + str(label) + "」→ " + column + default_mark
                )
                if time_field.get("event_semantics"):
                    lines.append("  事件口径：" + str(time_field["event_semantics"]))
                if time_field.get("presence_condition"):
                    condition = str(time_field["presence_condition"]).replace(
                        "{alias}", table_alias
                    )
                    lines.append("  事件条件：" + condition)
                for forbidden in time_field.get("forbidden_conditions") or []:
                    lines.append("  禁止条件：" + str(forbidden))
            elif (years or relative) and default_key and default_key in time_fields:
                # 只有用户明确提出年份或相对时间范围时，才回退到默认业务时间字段。
                # 普通的全量统计/分组统计不能因为配置了 default_time_field 就隐含时间口径。
                time_field = time_fields[default_key]
                label = time_field.get("label") or default_key
                field = str(time_field.get("field") or "")
                column = (table_alias + "." if table_alias else "") + field
                lines.append(
                    "- 未指定业务时间事件，时间范围使用默认「"
                    + str(label) + "」→ " + column
                )
            else:
                # 没有时间意图时，不向 LLM 暗示默认时间字段。
                continue

            if years:
                year_min, year_max = min(years), max(years)
                lines.append(
                    "  建议时间条件：" + column
                    + " >= '" + str(year_min) + "-01-01' AND "
                    + column + " < '" + str(year_max + 1) + "-01-01'"
                )
            elif relative:
                lines.append(
                    "  建议时间条件（左闭右开）：" + column
                    + " >= '" + relative["start"] + "' AND "
                    + column + " < '" + relative["end_exclusive"] + "'"
                )

        if not lines:
            return "", diagnostics
        return "【时间字段】\n" + "\n".join(lines), diagnostics

    @staticmethod
    def _match_time_field(
        time_fields: Dict[str, Dict[str, Any]],
        question: str,
        time_terms: List[Dict[str, Any]],
    ) -> Optional[Tuple[str, Dict[str, Any]]]:
        best: Optional[Tuple[int, str, Dict[str, Any]]] = None

        # 独立时间术语的 maps_to 优先参与匹配；物理字段只由指标 time_fields 提供。
        for term in time_terms:
            target = str(term.get("maps_to") or "")
            if not target or target not in time_fields:
                continue
            phrases = [term.get("name")] + list(term.get("aliases") or [])
            for phrase in phrases:
                phrase = str(phrase or "").strip()
                if phrase and phrase in question:
                    if best is None or len(phrase) > best[0]:
                        best = (len(phrase), target, time_fields[target])

        # 兼容指标内部 core_words、label、aliases。
        for key, time_field in time_fields.items():
            if not isinstance(time_field, dict):
                continue
            candidates = list(time_field.get("core_words") or [])
            if time_field.get("label"):
                candidates.append(time_field["label"])
            candidates.extend(time_field.get("aliases") or [])
            for candidate in candidates:
                candidate = str(candidate or "").strip()
                if candidate and candidate in question:
                    if best is None or len(candidate) > best[0]:
                        best = (len(candidate), str(key), time_field)

        return (best[1], best[2]) if best else None

    @staticmethod
    def _build_dimension_hint(
        dimensions: List[Dict[str, Any]],
    ) -> str:
        lines: List[str] = []
        for dimension in dimensions:
            label = dimension.get("label") or dimension.get("name")
            description = str(dimension.get("description") or "").strip()
            lines.append(
                "- 「" + str(label) + "」" + ("：" + description if description else "")
            )

            field = dimension.get("field") or ""
            table = dimension.get("table") or ""
            alias = dimension.get("table_alias") or ""
            if field:
                column = (str(alias) + "." if alias else "") + str(field)
                lines.append("  字段：" + column + "（表 " + str(table) + "）")

            relationship = dimension.get("relationship") or {}
            if relationship:
                left_alias = str(relationship.get("left_alias") or "")
                right_alias = str(relationship.get("right_alias") or "")
                left_field = str(relationship.get("left_field") or "")
                right_field = str(relationship.get("right_field") or "")
                left_table = str(relationship.get("left_table") or "")
                right_table = str(relationship.get("right_table") or "")
                join_type = str(relationship.get("join_type") or "JOIN")
                if all((left_alias, right_alias, left_field, right_field, left_table, right_table)):
                    lines.append(
                        "  关联关系：" + left_table + " " + left_alias + " "
                        + join_type + " " + right_table + " " + right_alias
                        + " ON " + left_alias + "." + left_field
                        + " = " + right_alias + "." + right_field
                    )

            display = dimension.get("display") or {}
            if display:
                display_alias = str(display.get("table_alias") or "")
                display_field = str(display.get("field") or "")
                display_table = str(display.get("table") or "")
                lines.append(
                    "  显示名：" + display_alias + "." + display_field
                    + "（表 " + display_table + "）"
                )
                if display.get("join_on"):
                    join_on = str(display["join_on"]).replace("{alias}", str(alias))
                    lines.append("  显示 JOIN：" + join_on)

            value_source = dimension.get("value_source") or {}
            if value_source.get("table"):
                lines.append(
                    "  值来源：" + str(value_source.get("table")) + "."
                    + str(value_source.get("id_field") or "")
                    + "（显示 " + str(value_source.get("name_field") or "") + "）"
                )

            value_map = dimension.get("value_map") or {}
            if value_map:
                lines.append(
                    "  字段取值：" + "、".join(
                        str(key) + "=" + str(value)
                        for key, value in value_map.items()
                    )
                )
            value_aliases = dimension.get("value_aliases") or {}
            if value_aliases:
                grouped: Dict[Any, List[str]] = {}
                for word, value in value_aliases.items():
                    grouped.setdefault(value, []).append(str(word))
                lines.append(
                    "  口语映射：" + "；".join(
                        str(value) + " <- " + "/".join(words)
                        for value, words in grouped.items()
                    )
                )
        return "【维度定义】\n" + "\n".join(lines)

    def resolve_entities(
        self,
        question: str,
        db_name: Optional[str] = None,
        *,
        dimensions: Optional[List[Dict[str, Any]]] = None,
        alias_hits: Optional[List[Tuple[int, str, str, str]]] = None,
    ) -> List[Dict[str, Any]]:
        """解析已命中维度的枚举值和数据库实体值；不猜测歧义 ID。"""
        if dimensions is None or alias_hits is None:
            with self.store.lock:
                if dimensions is None:
                    normalized = self.store.normalize_terms(question)
                    dimensions = copy.deepcopy(
                        self.store.find_dimensions(normalized)
                    )
                if alias_hits is None:
                    alias_hits = list(self.store.find_aliases_in(question))

        dimensions = dimensions or []
        dimension_by_name = {item["name"]: item for item in dimensions}
        allowed = set(dimension_by_name)
        results: List[Dict[str, Any]] = []
        seen = set()

        # 只接受已命中的维度值别名；长别名优先的索引可避免“测试经理”被拆成“测试”。
        for _, alias, kind, dimension_name in alias_hits or []:
            if kind != "dimension_value" or dimension_name not in allowed:
                continue
            dimension = dimension_by_name[dimension_name]
            value_aliases = dimension.get("value_aliases") or {}
            if alias not in value_aliases:
                continue
            value = value_aliases[alias]
            key = (dimension_name, str(value))
            if key in seen:
                continue
            seen.add(key)
            field = str(dimension.get("field") or "")
            table_alias = str(dimension.get("table_alias") or "")
            column = (table_alias + "." if table_alias else "") + field
            display = (dimension.get("value_map") or {}).get(value)
            human = column + " = " + str(value)
            if display is not None:
                human += "（" + str(display) + "）"
            results.append({
                "dimension": dimension_name,
                "value_text": alias,
                "value": value,
                "field": column,
                "human": human,
                "source": "enum",
            })

        # 数据库实体值只针对本轮已命中的维度查询，调用发生在 Store 锁外。
        for dimension in dimensions:
            source = dimension.get("value_source") or {}
            table = source.get("table")
            id_field = source.get("id_field") or dimension.get("field")
            name_field = source.get("name_field")
            if not table or not id_field or not name_field:
                continue
            try:
                candidates = self.entity_provider.fetch(
                    table=str(table),
                    id_field=str(id_field),
                    name_field=str(name_field),
                    where=source.get("where"),
                    database=source.get("database"),
                    db_config_name=db_name,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[semantic] 实体值查询失败，已跳过维度 %s：%s",
                    dimension.get("name"), exc,
                )
                continue

            name_to_ids: Dict[str, Dict[str, Any]] = {}
            for row in candidates or []:
                if not isinstance(row, (list, tuple)) or len(row) < 2:
                    continue
                raw_id, raw_name = row[0], row[1]
                if raw_id is None or raw_name is None:
                    continue
                name = str(raw_name).strip()
                if len(name) >= 2:
                    name_to_ids.setdefault(name, {}).setdefault(str(raw_id), raw_id)

            used = [False] * len(question)
            for name in sorted(name_to_ids, key=lambda item: (-len(item), item)):
                start = 0
                while True:
                    index = question.find(name, start)
                    if index < 0:
                        break
                    end = index + len(name)
                    if any(used[index:end]):
                        start = index + 1
                        continue
                    for position in range(index, end):
                        used[position] = True
                    ids = name_to_ids[name]
                    if len(ids) == 1:
                        raw_id = next(iter(ids.values()))
                        key = (dimension["name"], str(raw_id))
                        if key not in seen:
                            seen.add(key)
                            field = str(dimension.get("field") or id_field)
                            alias = str(dimension.get("table_alias") or "")
                            column = (alias + "." if alias else "") + field
                            results.append({
                                "dimension": dimension["name"],
                                "value_text": name,
                                "value": raw_id,
                                "field": column,
                                "human": column + " = " + _sql_literal(raw_id)
                                + "（" + name + "）",
                                "source": "database",
                            })
                    else:
                        logger.warning(
                            "[semantic] 实体名称“%s”在 %s.%s 中对应多个 ID，已跳过",
                            name, table, name_field,
                        )
                    start = end
        return results

    @staticmethod
    def _build_entity_hint(entities: List[Dict[str, Any]]) -> str:
        lines = [
            "- 「" + str(item["value_text"]) + "」→ " + str(item["human"])
            for item in entities
        ]
        return "【实体解析】\n" + "\n".join(lines)


_resolver: Optional[SemanticResolver] = None


def get_semantic_resolver() -> SemanticResolver:
    global _resolver
    if _resolver is None:
        _resolver = SemanticResolver()
    return _resolver


__all__ = ["SemanticResolver", "get_semantic_resolver"]