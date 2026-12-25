# -*- coding: utf-8 -*-
"""第一阶段真实知识目录业务场景验收。"""

from config.paths import KNOWLEDGE_DIR

from apps.semantic.loader import SemanticStore
from apps.semantic.resolver import SemanticResolver


class EmptyEntityProvider:
    """空实体值 Provider，不连接真实业务数据库。"""

    def fetch(self, **kwargs):
        return []


class FixedEntityProvider:
    """固定候选值 Provider，用于验证唯一命中和重名歧义。"""

    def __init__(self, rows):
        self.rows = rows

    def fetch(self, **kwargs):
        return list(self.rows)


def build_resolver(entity_provider=None):
    """使用项目实际知识目录创建 Resolver。"""

    store = SemanticStore(
        knowledge_root=KNOWLEDGE_DIR
    )

    return SemanticResolver(
        store=store,
        entity_provider=(
            entity_provider
            if entity_provider is not None
            else EmptyEntityProvider()
        ),
    )


def test_user_count_keeps_active_user_filter():
    """有效用户数量：验证指标、去重表达式和默认过滤条件。"""

    resolver = build_resolver()

    result = resolver.resolve("当前有效用户数是多少")

    assert "user_count" in result.metrics

    assert "COUNT(DISTINCT user_id)" in result.prompt

    assert "u.del_flag = '0'" in result.prompt


def test_project_count_uses_issued_date_for_2026():
    """2026 年上线项目：验证上线时间字段及年度边界。"""

    resolver = build_resolver()

    result = resolver.resolve("统计2026年上线的项目数量")

    assert "project_count" in result.metrics

    assert "t.issuedate" in result.prompt

    assert "t.issuedate >= '2026-01-01'" in result.prompt

    assert "t.issuedate < '2027-01-01'" in result.prompt


def test_project_testing_event_uses_testing_start_date():
    """进入测试：验证时间事件映射，不误用阶段枚举字段。"""

    resolver = build_resolver()

    result = resolver.resolve("统计2026年进入测试的项目数量")

    assert "project_count" in result.metrics

    assert "t.testingstartdate" in result.prompt

    assert "t.testingstartdate >= '2026-01-01'" in result.prompt

    assert "t.testingstartdate < '2027-01-01'" in result.prompt

    assert "t.pphase = 4" not in result.prompt


def test_project_phase_dimension_and_enum_value_are_resolved():
    """项目阶段：验证维度识别及枚举值映射。"""

    resolver = build_resolver()

    result = resolver.resolve("统计系统测试阶段的项目数量")

    assert "project_count" in result.metrics

    assert "project_phase" in result.dimensions

    assert any(
        item.get("dimension") == "project_phase"
        and item.get("value") == 4
        and item.get("source") == "enum"
        for item in result.entity_filters
    )


def test_project_role_dimension_is_recognized():
    """项目经理：验证项目角色维度识别。"""

    resolver = build_resolver()

    result = resolver.resolve("统计项目经理负责的项目数量")

    assert "project_count" in result.metrics

    assert "project_manager" in result.dimensions


def test_user_role_dimension_is_recognized_without_join_claim():
    """用户角色：只验证指标和维度识别，不验证跨表关联。"""

    resolver = build_resolver()

    result = resolver.resolve("统计不同用户角色的有效用户数")

    assert "user_count" in result.metrics

    assert "role" in result.dimensions

    # 第一阶段只验证基础语义识别，不应输出组合规则和领域图谱解析结果。
    assert result.combination == ""
    assert result.graph_entities == []
    assert result.graph_paths == []


def test_unique_database_entity_value_is_resolved():
    """唯一实体名称：验证部门名称能够解析为确定 ID。"""

    resolver = build_resolver(
        FixedEntityProvider([(17, "研发部")])
    )

    result = resolver.resolve("统计研发部部门的项目数量")

    assert "project_count" in result.metrics

    assert "department" in result.dimensions

    assert any(
        item.get("dimension") == "department"
        and item.get("value") == 17
        and item.get("source") == "database"
        for item in result.entity_filters
    )


def test_ambiguous_database_entity_value_is_not_guessed():
    """重名实体：验证存在多个 ID 时不生成数据库实体过滤。"""

    resolver = build_resolver(
        FixedEntityProvider(
            [
                (17, "研发部"),
                (29, "研发部"),
            ]
        )
    )

    result = resolver.resolve("统计研发部部门的项目数量")

    assert "department" in result.dimensions

    assert not any(
        item.get("dimension") == "department"
        and item.get("source") == "database"
        for item in result.entity_filters
    )

def test_user_count_recognizes_natural_question_word_order():
    """有多少用户：覆盖自然语言常见语序。"""
    resolver = build_resolver()
    result = resolver.resolve("当前有多少用户")
    assert "user_count" in result.metrics
    assert "COUNT(DISTINCT user_id)" in result.prompt


def test_project_department_is_not_applied_to_user_domain():
    """项目域 department 不得被 user_count 复用。"""
    resolver = build_resolver()
    result = resolver.resolve("按用户部门统计用户数量")
    assert "user_count" in result.metrics
    assert "department" not in result.dimensions


def test_project_department_remains_available_in_project_domain():
    """department 仍然是项目域维度。"""
    resolver = build_resolver()
    result = resolver.resolve("按项目部门统计项目数量")
    assert "project_count" in result.metrics
    assert "department" in result.dimensions


def test_project_role_phrase_does_not_match_user_role():
    """项目角色短语映射到项目岗位，不误命中系统用户角色。"""
    resolver = build_resolver()
    result = resolver.resolve("按五种项目角色统计项目数量")
    assert "project_count" in result.metrics
    assert "role" not in result.dimensions
    assert {
        "project_manager", "product_manager", "test_manager",
        "ui_manager", "requirement_analyst",
    }.issubset(set(result.dimensions))


def test_actual_project_count_question_wording_resolves_metric_and_phase():
    """覆盖界面实际提问的“项目有多少”语序，避免只测试“项目数量”写法。"""
    resolver = build_resolver()
    result = resolver.resolve("目前处于系统测试阶段的项目有多少？")
    assert "project_count" in result.metrics
    assert "project_phase" in result.dimensions
    assert any(
        item.get("dimension") == "project_phase" and item.get("value") == 4
        for item in result.entity_filters
    )


def test_actual_enter_testing_question_resolves_testing_start_field():
    """实际界面问法“进入测试的项目有多少”应命中项目指标和测试开始时间。"""
    resolver = build_resolver()
    result = resolver.resolve("进入测试的项目有多少？")
    assert "project_count" in result.metrics
    assert "t.testingstartdate" in result.prompt
    assert "t.pphase = 4" not in result.prompt


def test_project_department_entity_can_resolve_without_department_word():
    """“研发部项目数量”通过项目域实体值解析，不要求重复出现“部门”二字。"""
    resolver = build_resolver(FixedEntityProvider([(17, "研发部")]))
    result = resolver.resolve("研发部项目数量是多少？")
    assert "project_count" in result.metrics
    assert "department" in result.dimensions
    assert any(
        item.get("dimension") == "department"
        and item.get("value") == 17
        and item.get("source") == "database"
        for item in result.entity_filters
    )
    assert "d.department_id = 17" in result.prompt


def test_project_department_relationship_is_explicit_in_hint():
    """项目部门维度必须说明需求部门字段与部门主键的关联方向。"""
    resolver = build_resolver()
    result = resolver.resolve("不同部门的项目数量分别是多少？")
    assert "department" in result.dimensions
    assert "t.applydept_id = d.department_id" in result.prompt
    assert "人员与部门为多对多关系" not in result.prompt


def test_default_time_field_is_not_injected_into_non_time_question():
    """没有时间意图的分组统计不应被默认上线时间提示干扰。"""
    resolver = build_resolver()
    result = resolver.resolve("不同部门的项目数量分别是多少？")
    assert "【时间字段】" not in result.prompt


def test_enter_testing_semantics_does_not_require_testing_to_be_unfinished():
    """进入过测试只要求测试开始时间存在，不应隐含测试未完成。"""
    resolver = build_resolver()
    result = resolver.resolve("进入测试的项目有多少？")
    assert "t.testingstartdate IS NOT NULL" in result.prompt
    assert "t.testingstartdate <> ''" in result.prompt
    assert "不得附加 testingfinishdate IS NULL" in result.prompt
