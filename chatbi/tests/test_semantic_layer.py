# -*- coding: utf-8 -*-
"""第十三篇语义层离线测试。

不访问数据库、不调用真实 LLM；可直接用
``python tests/test_semantic_layer.py`` 执行。
"""

import importlib
import os
import sys
import types
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from apps.agent.conversation_agent import ConversationAgent
from apps.semantic import SemanticResolver, SemanticStore


def _new_store_and_resolver():
    store = SemanticStore()
    return store, SemanticResolver(store)


def test_load_semantic_knowledge():
    store = SemanticStore()
    assert store.stats() == {
        "metrics": 2,
        "dimensions": 8,
        "terms": 5,
        "combinations": 2,
        "graph_entities": 5,
        "graph_relations": 3,
        "graph_rules": 6,
    }
    assert "user_count" in store.metrics
    assert "project_count" in store.metrics
    assert "role" in store.dimensions
    assert "department" in store.dimensions
    assert "role_user_count" in store.combinations
    assert "project_count_by_department" in store.combinations


def test_alias_matching_longest_and_no_swallowing():
    store = SemanticStore()
    question = "统计不同角色的人员数量"
    assert [item["name"] for item in store.find_metrics(question)] == ["user_count"]
    assert [item["name"] for item in store.find_dimensions(question)] == ["role"]

    normalized = store.normalize_terms("统计项目个数")
    assert normalized == "统计项目数量"
    assert [item["name"] for item in store.find_metrics(normalized)] == ["project_count"]


def test_term_normalization_does_not_rewrite_original_question():
    store = SemanticStore()
    original = "统计项目个数"
    normalized = store.normalize_terms(original)
    assert original == "统计项目个数"
    assert normalized == "统计项目数量"
    # 草稿中“按”被列为“不同”的同义词，会破坏正常的按...统计表达，本章已移除该同义词。
    assert store.normalize_terms("按部门统计项目个数") == "按部门统计项目数量"


def test_role_combination_generic_multi_join():
    _, resolver = _new_store_and_resolver()
    hint = resolver.build_semantic_hint("统计不同角色的人员数量")
    assert "【组合规则：role_user_count】" in hint
    assert "【指标定义】" not in hint
    assert "【维度定义】" not in hint
    assert "COUNT(DISTINCT u.user_id) AS user_count" in hint
    assert "LEFT JOIN sys_user_role ur" in hint
    assert "LEFT JOIN sys_user u" in hint
    assert "u.del_flag = '0'" in hint
    assert "r.del_flag = '0'" in hint
    assert "【实体】" not in hint
    assert "【关系】" not in hint
    assert "【业务规则】" not in hint

    standalone = resolver.build_semantic_hint("统计用户数量")
    assert "【指标定义】" in standalone
    assert "【组合规则" not in standalone
    assert "COUNT(DISTINCT user_id)" in standalone
    assert "u.del_flag = '0'" in standalone


def test_project_combination_with_year_fragment():
    _, resolver = _new_store_and_resolver()
    hint = resolver.build_semantic_hint("统计2026年不同部门项目经理负责的项目个数")
    assert "【组合规则：project_count_by_department】" in hint
    assert "t.pm_id" in hint
    assert "t.issuedate >= '2026-01-01'" in hint
    assert "t.issuedate < '2027-01-01'" in hint
    assert "department_main = '1'" in hint
    assert "COUNT(DISTINCT p.tsfid)" in hint
    assert "{" not in hint.split("SQL 骨架")[1].split("参数：")[0]

    ranged = resolver.build_semantic_hint("2020-2026年各部门项目经理负责的项目个数")
    assert "t.issuedate >= '2020-01-01'" in ranged
    assert "t.issuedate < '2027-01-01'" in ranged

    no_year = resolver.build_semantic_hint("各部门项目经理负责的项目个数")
    assert "【组合规则：project_count_by_department】" in no_year
    assert "t.issuedate >=" not in no_year
    assert "t.issuedate <" not in no_year


def test_combination_requires_exact_dimension_set():
    _, resolver = _new_store_and_resolver()

    without_role = resolver.build_semantic_hint("2026年各部门项目个数")
    assert "【组合规则" not in without_role
    assert "【指标定义】" in without_role
    assert "【维度定义】" in without_role

    with_test_manager = resolver.build_semantic_hint(
        "2026年各部门测试经理负责的项目个数"
    )
    assert "【组合规则" not in with_test_manager
    assert "测试经理" in with_test_manager
    # 命中集合包含 test_manager，不能套用 [department, project_manager] 的组合骨架
    normalized = resolver.store.normalize_terms("2026年各部门测试经理负责的项目个数")
    assert resolver._find_combination(
        resolver.store.find_dimensions(normalized),
        resolver.store.find_metrics(normalized),
    ) is None


def test_time_fields_and_default_time_field():
    _, resolver = _new_store_and_resolver()
    hint = resolver.build_semantic_hint("2026年上线的项目个数")
    assert "「投产上线时间」→ t.issuedate" in hint
    assert "t.issuedate BETWEEN '2026-01-01' AND '2026-12-31'" in hint
    # “上线”已经被时间字段匹配，不能同时被误判为项目阶段的枚举值。
    assert "t.pphase = 6" not in hint

    explicit = resolver.build_semantic_hint("2026年进入测试的项目个数")
    assert "「系统测试开始日期」→ t.testingstartdate" in explicit
    assert "t.testingstartdate BETWEEN '2026-01-01' AND '2026-12-31'" in explicit

    fallback = resolver.build_semantic_hint("项目个数")
    assert "默认使用「投产上线时间」→ t.issuedate" in fallback
    assert "BETWEEN" not in fallback


def test_project_business_scenarios_use_generic_hints():
    _, resolver = _new_store_and_resolver()
    questions = [
        "统计不同项目经理管理的项目个数",
        "统计不同项目经理 2020-2026 年上线的项目个数",
        "统计不同产品经理 2026 年各阶段的项目个数",
        "统计不同测试经理 2026 年处于系统测试阶段的项目个数",
        "对比项目经理和产品经理 2026 年的项目个数",
        "统计 2026 年进入测试的项目个数",
        "统计 2026 年处于开发和测试阶段的项目个数",
    ]
    for question in questions:
        hint = resolver.build_semantic_hint(question)
        assert "【指标定义】" in hint, question
        assert "「项目数量」= COUNT(*)" in hint, question
        assert "【组合规则" not in hint, question

    stage_filter = resolver.build_semantic_hint(
        "统计不同测试经理 2026 年处于系统测试阶段的项目个数"
    )
    assert "t.pphase = 4（系统测试）" in stage_filter

    both_stages = resolver.build_semantic_hint(
        "统计 2026 年处于开发和测试阶段的项目个数"
    )
    assert "t.pphase = 3（系统开发）" in both_stages
    assert "t.pphase = 4（系统测试）" in both_stages

    entered_test = resolver.build_semantic_hint("统计 2026 年进入测试的项目个数")
    assert "t.testingstartdate BETWEEN '2026-01-01' AND '2026-12-31'" in entered_test


def test_graph_gate_and_relevance_filter():
    _, resolver = _new_store_and_resolver()

    long_tail = "最近三个月的活跃用户趋势"
    assert resolver.build_semantic_hint(long_tail) == ""
    assert resolver._build_graph_hint(long_tail) == ""

    business = resolver.build_semantic_hint("各部门有多少人")
    assert "【实体】" in business
    assert "部门（department）" in business
    assert "【关系】" in business
    assert "部门成员" in business
    assert "【业务规则】" in business
    assert "main_department" in business
    assert "project_table_scope" not in business

    project = resolver.build_semantic_hint("2026年项目阶段分布")
    assert "【实体】" in project
    assert "项目（project）" in project
    assert "project_table_scope" in project
    assert "dms_techserviceformhis_t" in project


def test_enum_entity_resolution_and_false_positive_guard():
    store, resolver = _new_store_and_resolver()
    hint = resolver.build_semantic_hint("2026年处于系统测试阶段的项目个数")
    assert "【实体解析】" in hint
    assert "t.pphase = 4（系统测试）" in hint

    manager_hint = resolver.build_semantic_hint("统计测试经理负责的项目个数")
    assert "t.pphase = 4" not in manager_hint
    assert resolver.resolve_entities("统计测试经理负责的项目个数") == []

    # 同时出现“测试经理”和“项目阶段”时，“测试”仍不能让位于角色名称。
    mixed_hint = resolver.build_semantic_hint("2026年测试经理负责的项目阶段分布")
    assert "t.pphase = 4" not in mixed_hint

    state = store.get_dimension("project_phase")
    assert state["field"] == "pphase"


def test_semantic_enabled_switch():
    store = SemanticStore()
    resolver = SemanticResolver(store)
    previous = os.environ.get("SEMANTIC_ENABLED")
    try:
        os.environ["SEMANTIC_ENABLED"] = "false"
        assert resolver.build_semantic_hint("统计不同角色的人员数量") == ""
    finally:
        if previous is None:
            os.environ.pop("SEMANTIC_ENABLED", None)
        else:
            os.environ["SEMANTIC_ENABLED"] = previous
    assert resolver.build_semantic_hint("统计不同角色的人员数量").startswith("【组合规则")


def test_reload_picks_up_added_yaml():
    metric_a = (
        "metrics:\n"
        "  - name: metric_a\n"
        "    label: 指标甲\n"
        "    aliases: [甲指标]\n"
        "    sql_template: COUNT(*)\n"
        "    from: table_a\n"
        "    table_alias: a\n"
    )
    metric_b = (
        "metrics:\n"
        "  - name: metric_b\n"
        "    label: 指标乙\n"
        "    aliases: [乙指标]\n"
        "    sql_template: COUNT(*)\n"
        "    from: table_b\n"
        "    table_alias: b\n"
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "metric").mkdir(parents=True)
        (root / "metric" / "a.yaml").write_text(metric_a, encoding="utf-8")
        store = SemanticStore(root)
        assert "metric_a" in store.metrics
        assert "metric_b" not in store.metrics
        (root / "metric" / "b.yaml").write_text(metric_b, encoding="utf-8")
        assert "metric_b" not in store.metrics
        store.reload()
        assert "metric_a" in store.metrics and "metric_b" in store.metrics
        assert store.stats()["metrics"] == 2


def test_unresolved_placeholder_falls_back_to_generic_hint():
    metrics = (
        "metrics:\n"
        "  - name: m1\n"
        "    label: 测试指标\n"
        "    sql_template: COUNT(*)\n"
        "    from: t1\n"
        "    table_alias: t\n"
    )
    dimensions = (
        "dimensions:\n"
        "  - name: d1\n"
        "    label: 测试维度\n"
        "    field: d1_id\n"
        "    table: dim1\n"
        "    table_alias: d\n"
        "    select_fields: ['{alias}.d1_id']\n"
        "    group_by_fields: ['{alias}.d1_id']\n"
    )
    combinations = (
        "combinations:\n"
        "  - name: broken_combo\n"
        "    dimensions: [d1]\n"
        "    metrics: [m1]\n"
        "    sql_template: 'SELECT {missing_placeholder} FROM dim1'\n"
    )
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for name in ("metric", "dimension", "combination"):
            (root / name).mkdir(parents=True)
        (root / "metric" / "m.yaml").write_text(metrics, encoding="utf-8")
        (root / "dimension" / "d.yaml").write_text(dimensions, encoding="utf-8")
        (root / "combination" / "c.yaml").write_text(combinations, encoding="utf-8")
        store = SemanticStore(root)
        resolver = SemanticResolver(store)
        hint = resolver.build_semantic_hint("按测试维度统计测试指标")
        assert "【组合规则" not in hint
        assert "【指标定义】" in hint
        assert "【维度定义】" in hint


def _load_agent_without_optional_runtime_dependencies():
    """加载真实 Text2SQLAgent 源码；仅替换缺失的重依赖模块。"""

    fake_retrieval = types.ModuleType("apps.rag.retrieval_service_2")
    fake_retrieval.RetrievalService = object
    fake_validator = types.ModuleType("apps.validator.sql_validator")

    class FakeSQLValidator:
        @staticmethod
        def extract_sql(content: str) -> str:
            marker = "```sql"
            if marker in content:
                body = content.split(marker, 1)[1].split("```", 1)[0]
                return body.strip()
            return content.strip()

    fake_validator.SQLValidator = FakeSQLValidator
    old_modules = {}
    for name, module in {
        "apps.rag.retrieval_service_2": fake_retrieval,
        "apps.validator.sql_validator": fake_validator,
    }.items():
        old_modules[name] = sys.modules.get(name)
        sys.modules[name] = module
    sys.modules.pop("apps.agent.text2sql_agent", None)
    try:
        module = importlib.import_module("apps.agent.text2sql_agent")
    finally:
        sys.modules.pop("apps.agent.text2sql_agent", None)
        for name, old in old_modules.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module.Text2SQLAgent


def test_text2sql_agent_prompt_injection():
    Text2SQLAgent = _load_agent_without_optional_runtime_dependencies()
    agent = object.__new__(Text2SQLAgent)
    hint = agent._safe_semantic_hint("统计不同角色的人员数量")
    assert hint.startswith("【组合规则：role_user_count】")

    _, user_prompt, messages = agent._build_prompt(
        "统计不同角色的人员数量",
        "可用的数据库表结构：\n【数据库】bfpms_prod\n【表】sys_role ...",
        semantic_hint=hint,
    )
    assert "# 语义参考" in user_prompt
    assert "【组合规则：role_user_count】" in user_prompt
    assert user_prompt.index("【组合规则") < user_prompt.index("用户问题：")
    assert messages[1]["role"] == "user"
    assert messages[1]["content"] == user_prompt

    _, plain_prompt, _ = agent._build_prompt(
        "最近三个月的活跃用户趋势",
        "schema",
        semantic_hint=agent._safe_semantic_hint("最近三个月的活跃用户趋势"),
    )
    assert "# 语义参考" not in plain_prompt


def test_text2sql_generate_and_prompt_info_return_semantic_hint():
    Text2SQLAgent = _load_agent_without_optional_runtime_dependencies()

    class FakeRetrieval:
        def build_schema_context(self, question, top_k):
            return "可用的数据库表结构：sys_role, sys_user_role, sys_user", ["bfpms_prod"]

        def search(self, question, top_k):
            return [{"database": "bfpms_prod", "table": "sys_role"}]

    class FakeLLM:
        def __init__(self):
            self.messages = None

        def chat(self, messages, temperature=0.3, max_tokens=2000, **kwargs):
            self.messages = messages
            return SimpleNamespace(
                content="```sql\nSELECT 1\n```", model="fake-model", usage={"total_tokens": 1}
            )

    agent = object.__new__(Text2SQLAgent)
    agent.retrieval = FakeRetrieval()
    agent.llm = FakeLLM()
    agent.top_k = 5

    result = agent.generate_sql("统计不同角色的人员数量", temperature=0.1)
    assert result["sql"] == "SELECT 1"
    assert result["semantic_hint"].startswith("【组合规则：role_user_count】")
    assert "# 语义参考" in result["prompts"]["user_prompt"]
    assert "# 语义参考" in agent.llm.messages[1]["content"]

    info = agent.get_prompt_info("统计不同角色的人员数量")
    assert info["semantic_hint"].startswith("【组合规则：role_user_count】")
    assert "# 语义参考" in info["prompts"]["user_prompt"]


class FakeEntityProvider:
    """以固定 (id, name) 列表替代数据库查询。"""

    def __init__(self, values):
        self.values = values
        self.calls = []

    def fetch(
        self,
        *,
        table,
        id_field,
        name_field,
        where=None,
        database=None,
        db_config_name=None,
    ):
        self.calls.append(
            {
                "table": table,
                "id_field": id_field,
                "name_field": name_field,
                "where": where,
                "database": database,
                "db_config_name": db_config_name,
            }
        )
        return list(self.values.get((table, id_field, name_field), []))


def test_entity_resolution_from_value_source():
    store = SemanticStore()
    provider = FakeEntityProvider(
        {
            ("dms_user_t", "user_id", "user_name"): [
                (5, "张三"),
                (7, "张三丰"),
                (8, "李四"),
            ]
        }
    )
    resolver = SemanticResolver(store, entity_provider=provider)

    hint = resolver.build_semantic_hint("统计2026年项目经理张三负责的项目数量")
    assert "【实体解析】" in hint
    assert "t.pm_id = 5（张三）" in hint
    assert provider.calls
    assert provider.calls[0]["database"] == "smp"
    assert provider.calls[0]["table"] == "dms_user_t"

    # 更长的姓名“张三丰”先占用字符区间，不能错误解析为“张三”。
    longer = resolver.build_semantic_hint("统计2026年项目经理张三丰负责的项目数量")
    assert "t.pm_id = 7（张三丰）" in longer
    assert "t.pm_id = 5（张三）" not in longer

    # 没有命中角色维度时，不知道用户名应落到哪个角色字段，不能猜 pm_id。
    before = len(provider.calls)
    no_dimension = resolver.build_semantic_hint("只看张三")
    assert "【实体解析】" not in no_dimension
    assert len(provider.calls) == before


def test_entity_resolution_skips_ambiguous_names():
    store = SemanticStore()
    provider = FakeEntityProvider(
        {
            ("dms_user_t", "user_id", "user_name"): [
                (5, "张三"),
                (9, "张三"),
            ]
        }
    )
    resolver = SemanticResolver(store, entity_provider=provider)
    hint = resolver.build_semantic_hint("统计2026年项目经理张三负责的项目数量")
    assert "【实体解析】" not in hint


def test_conversation_agent_semantic_fast_path():
    agent = ConversationAgent()

    assert agent._classify_by_keyword("换成柱状图") == "CHART_CHANGE"
    assert agent._classify_by_keyword("换个图") == "CHART_CHANGE"
    assert agent._classify_by_keyword("按数量排") == "SORT"
    assert agent._classify_by_keyword("从高到低排序") == "SORT"
    assert agent._classify_by_keyword("下载柱状图") is None

    assert agent._classify_by_semantic("项目数量和用户数量对比", {}) == "COMPARE"
    assert agent._classify_by_semantic("项目经理和产品经理对比", {}) == "COMPARE"
    assert agent._classify_by_semantic("各阶段项目数量对比", {}) == "COMPARE"
    assert (
        agent._classify_by_semantic("只看张三", {"has_history": True}) == "FILTER"
    )
    assert agent._classify_by_semantic("最近三个月的活跃用户趋势", {}) is None

    # 第十二篇约束：无历史时除 CHART_CHANGE 外仍为 QUERY，语义候选不能越权。
    no_history = agent.classify_intent(
        "项目数量和用户数量对比", {"has_history": False}
    )
    assert no_history["intent"] == "QUERY"

    # 多轮但未配置 LLM 时，语义快判作为规则降级，返回 semantic_rule。
    semantic = agent.classify_intent(
        "只看张三", {"has_history": True, "turns": []}
    )
    assert semantic == {"intent": "FILTER", "reason": "semantic_rule"}

    keyword = agent.classify_intent(
        "按数量排", {"has_history": True, "turns": []}
    )
    assert keyword == {"intent": "SORT", "reason": "keyword_rule"}

    chart = agent.classify_intent("换成柱状图", {"has_history": False})
    assert chart["intent"] == "CHART_CHANGE"
    assert chart["reason"] == "keyword_rule"


def test_llm_prompt_receives_semantic_candidate():
    class CaptureLLM:
        def __init__(self):
            self.prompt = ""

        def chat(self, **kwargs):
            self.prompt = kwargs["messages"][0]["content"]
            return SimpleNamespace(
                content='{"intent":"FILTER","reason":"模型分类"}'
            )

    llm = CaptureLLM()
    agent = ConversationAgent(llm)
    result = agent.classify_intent(
        "只看张三",
        {"has_history": True, "turns": [{"question": "统计项目数量"}]},
    )
    assert result["intent"] == "FILTER"
    assert "语义层候选意图" in llm.prompt
    assert "FILTER" in llm.prompt


def test_text2sql_schema_filter():
    Text2SQLAgent = _load_agent_without_optional_runtime_dependencies()

    assert Text2SQLAgent._is_table_allowed("dms_techserviceform_t")
    assert not Text2SQLAgent._is_table_allowed("dms_techserviceformhis_t")
    assert not Text2SQLAgent._is_table_allowed("dms_project_rev_t")
    assert not Text2SQLAgent._is_table_allowed("dms_department_t_copy1")
    assert not Text2SQLAgent._is_table_allowed("act_ru_task")
    assert not Text2SQLAgent._is_table_allowed("dms_test_t")
    # 不能沿用草稿的任意子串 act_ 规则，否则业务表 dms_contract_t 会被误删。
    assert Text2SQLAgent._is_table_allowed("dms_contract_t")

    separator = "=" * 80
    context = (
        "数据库: smp\n表名: dms_contract_t\n说明: 合同信息"
        + separator
        + "数据库: smp\n表名: dms_techserviceformhis_t\n说明: 历史表"
        + separator
        + "数据库: smp\n表名: dms_techserviceform_t\n说明: 项目"
    )
    agent = object.__new__(Text2SQLAgent)
    filtered = agent._filter_schema_context(context)
    assert "dms_contract_t" in filtered
    assert "dms_techserviceform_t" in filtered
    assert "dms_techserviceformhis_t" not in filtered

    class FilteringRetrieval:
        def build_schema_context(self, question, top_k):
            return context, ["smp"]

        def search(self, question, top_k):
            return [
                {"database": "smp", "table": "dms_contract_t"},
                {"database": "smp", "table": "dms_techserviceformhis_t"},
                {"database": "smp", "table": "dms_techserviceform_t"},
            ]

    agent.retrieval = FilteringRetrieval()
    agent.top_k = 5
    schema_context, tables, databases = agent._retrieve_tables("统计项目数量", 5)
    assert [item["table"] for item in tables] == [
        "dms_contract_t",
        "dms_techserviceform_t",
    ]
    assert "dms_techserviceformhis_t" not in schema_context
    assert databases == ["smp"]


def _run_all():
    tests = [
        (name, obj)
        for name, obj in sorted(globals().items())
        if name.startswith("test_") and callable(obj)
    ]
    failed = []
    for name, function in tests:
        try:
            function()
            print("[PASS]", name)
        except Exception as exc:  # noqa: BLE001
            failed.append((name, exc))
            print("[FAIL]", name, type(exc).__name__, exc)
            import traceback

            traceback.print_exc()
    print("总测试数=%d 通过=%d 失败=%d" % (len(tests), len(tests) - len(failed), len(failed)))
    return not failed


if __name__ == "__main__":
    raise SystemExit(0 if _run_all() else 1)
