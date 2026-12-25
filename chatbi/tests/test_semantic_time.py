# -*- coding: utf-8 -*-
from datetime import date

from apps.semantic.loader import SemanticStore
from apps.semantic.resolver import SemanticResolver
from apps.semantic.time_resolver import calculate_period


class EmptyEntityProvider:
    def fetch(self, **kwargs):
        return []


def _write_yaml(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _build_store(tmp_path):
    _write_yaml(
        tmp_path / "metric" / "project.yaml",
        """
metrics:
  - name: project_count
    label: 项目数量
    aliases: [项目数, 项目个数, 多少项目]
    sql_template: COUNT(*)
    from: dms_techserviceform_t
    table_alias: t
    default_time_field: issued
    time_fields:
      issued:
        field: issuedate
        label: 投产上线时间
        core_words: [上线, 投产]
        aliases: [上线时间, 上线日期]
      testing_start:
        field: testingstartdate
        label: 系统测试开始时间
        core_words: [进入测试, 测试开始]
        aliases: [测试开始时间]
""",
    )
    _write_yaml(
        tmp_path / "dimension" / "project_phase.yaml",
        """
dimensions:
  - name: project_phase
    label: 项目阶段
    aliases: [阶段, 当前阶段]
    field: pphase
    table: dms_techserviceform_t
    table_alias: t
    value_map: {4: 系统测试}
    value_aliases: {测试: 4, 系统测试: 4}
""",
    )
    _write_yaml(
        tmp_path / "term" / "common_terms.yaml",
        """
terms:
  - term: 数量
    synonyms: [个数, 数目, 总数]
""",
    )
    _write_yaml(
        tmp_path / "term" / "time_terms.yaml",
        """
terms:
  - term: 上线
    synonyms: [投产, 上线日期, 上线时间]
    maps_to: issued
  - term: 进入测试
    synonyms: [测试开始, 系统测试开始]
    maps_to: testing_start
relative_time_terms:
  - name: last_3_months
    label: 最近三个月
    aliases: [近三个月, 最近3个月]
    period: rolling_months
    value: 3
  - name: previous_quarter
    label: 上季度
    aliases: [上一季度]
    period: previous_quarter
""",
    )
    return SemanticStore(knowledge_root=tmp_path)


def test_calculate_rolling_three_months_uses_half_open_interval():
    start, end = calculate_period(
        "rolling_months", 3, today=date(2026, 12, 21)
    )
    assert start == date(2026, 9, 21)
    assert end == date(2026, 12, 22)


def test_explicit_year_maps_business_event_to_physical_field(tmp_path):
    resolver = SemanticResolver(
        store=_build_store(tmp_path),
        entity_provider=EmptyEntityProvider(),
    )
    result = resolver.resolve("统计2026年上线的项目数量")
    assert "project_count" in result.metrics
    assert "issuedate" in result.prompt
    assert "t.issuedate >= '2026-01-01'" in result.prompt
    assert "t.issuedate < '2027-01-01'" in result.prompt


def test_business_time_term_maps_to_testing_start_field(tmp_path):
    resolver = SemanticResolver(
        store=_build_store(tmp_path),
        entity_provider=EmptyEntityProvider(),
    )
    result = resolver.resolve("统计2026年进入测试的项目数量")
    assert "t.testingstartdate" in result.prompt
    assert "t.testingstartdate >= '2026-01-01'" in result.prompt


def test_relative_time_and_explicit_year_conflict_is_not_merged(tmp_path, monkeypatch):
    from apps.semantic import time_resolver

    monkeypatch.setattr(
        time_resolver, "business_today", lambda: date(2026, 12, 21)
    )
    resolver = SemanticResolver(
        store=_build_store(tmp_path),
        entity_provider=EmptyEntityProvider(),
    )
    result = resolver.resolve("统计2026年最近三个月上线的项目数量")
    assert any(
        item.code == "TIME_EXPRESSION_CONFLICT"
        for item in result.diagnostics
    )
    assert "t.issuedate >= '2026-01-01'" not in result.prompt
    assert "t.issuedate >= '2026-09-21'" not in result.prompt


def test_multiple_relative_periods_are_reported_as_ambiguous(tmp_path):
    resolver = SemanticResolver(
        store=_build_store(tmp_path),
        entity_provider=EmptyEntityProvider(),
    )
    result = resolver.resolve("统计最近三个月和上季度上线的项目数量")
    assert any(
        item.code == "AMBIGUOUS_RELATIVE_TIME"
        for item in result.diagnostics
    )
    assert "t.issuedate >= '" not in result.prompt


def test_dimension_enum_value_is_resolved_without_database(tmp_path):
    resolver = SemanticResolver(
        store=_build_store(tmp_path),
        entity_provider=EmptyEntityProvider(),
    )
    result = resolver.resolve("统计系统测试阶段的项目数量")
    assert "project_phase" in result.dimensions
    assert any(
        item.get("source") == "enum" and item.get("value") == 4
        for item in result.entity_filters
    )

def test_recent_month_received_projects_uses_received_date(tmp_path, monkeypatch):
    from apps.semantic import time_resolver

    monkeypatch.setattr(
        time_resolver, "business_today", lambda: date(2026, 12, 23)
    )
    resolver = SemanticResolver(
        store=_build_store(tmp_path),
        entity_provider=EmptyEntityProvider(),
    )
    # The isolated fixture is extended with the received field and term below.
    metric_path = tmp_path / "metric" / "project.yaml"
    content = metric_path.read_text(encoding="utf-8")
    content = content.replace(
        "      testing_start:\n",
        "      received:\n        field: recesfdate\n        label: 接收时间\n        core_words: [接收]\n        aliases: [接收时间]\n      testing_start:\n",
    )
    metric_path.write_text(content, encoding="utf-8")
    term_path = tmp_path / "term" / "time_terms.yaml"
    term_content = term_path.read_text(encoding="utf-8")
    term_content = term_content.replace(
        "  - term: 上线\n",
        "  - term: 接收\n    synonyms: [接收项目, 项目接收]\n    maps_to: received\n  - term: 上线\n",
    )
    term_content = term_content.replace(
        "relative_time_terms:\n",
        "relative_time_terms:\n  - name: last_month\n    label: 最近一个月\n    aliases: [近一个月]\n    period: rolling_months\n    value: 1\n",
    )
    term_path.write_text(term_content, encoding="utf-8")
    resolver.store.reload()
    result = resolver.resolve("最近一个月接收了多少项目")
    assert "t.recesfdate" in result.prompt
    assert "t.recesfdate >= '2026-11-23'" in result.prompt
    assert "t.recesfdate < '2026-12-24'" in result.prompt


def test_current_month_creation_uses_idate(tmp_path, monkeypatch):
    from apps.semantic import time_resolver

    monkeypatch.setattr(
        time_resolver, "business_today", lambda: date(2026, 12, 23)
    )
    store = _build_store(tmp_path)
    metric_path = tmp_path / "metric" / "project.yaml"
    content = metric_path.read_text(encoding="utf-8")
    content = content.replace(
        "      issued:\n",
        "      created:\n        field: idate\n        label: 项目记录创建时间\n        core_words: [创建]\n        aliases: [创建时间]\n      issued:\n",
    )
    metric_path.write_text(content, encoding="utf-8")
    term_path = tmp_path / "term" / "time_terms.yaml"
    term_content = term_path.read_text(encoding="utf-8")
    term_content = term_content.replace(
        "  - term: 上线\n",
        "  - term: 项目创建\n    synonyms: [创建]\n    maps_to: created\n  - term: 上线\n",
    )
    term_content = term_content.replace(
        "relative_time_terms:\n",
        "relative_time_terms:\n  - name: current_month\n    label: 本月\n    aliases: [这个月]\n    period: current_month\n",
    )
    term_path.write_text(term_content, encoding="utf-8")
    store.reload()
    resolver = SemanticResolver(
        store=store,
        entity_provider=EmptyEntityProvider(),
    )
    result = resolver.resolve("本月创建了多少项目")
    assert "t.idate" in result.prompt
    assert "t.idate >= '2026-12-01'" in result.prompt
    assert "t.idate < '2027-01-01'" in result.prompt
