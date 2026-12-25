
# -*- coding: utf-8 -*-
"""
测试关闭自动 SQL 修复时的工作流行为。

测试目标：
1. 模拟 Text2SQLAgent 生成 SQL。
2. 模拟 SQLValidator 始终校验失败。
3. 关闭自动修复功能。
4. 验证 SQLRepairAgent 不会被调用。
5. 验证 repair_attempts 为 0。
6. 验证 repair_history 为空列表。
7. 验证 SQL 不会执行。
8. 验证工作流正常结束。

本测试不验证真实 LLM 的 SQL 生成或修复能力，
只验证 repair_enabled=False 时的工作流路由逻辑。
"""

import os

from apps.workflow.graph_runner import ChatBIGraphRunner
from apps.validator.sql_validator import SQLValidator


def main():

    # 检查 API Key，Runner 初始化需要 LLM 服务配置。
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "请先设置 DEEPSEEK_API_KEY"
        )

    print("=" * 80)
    print("测试：关闭自动 SQL 修复")
    print("=" * 80)

    # --------------------------------------------------
    # 1. 初始化 Runner，关闭自动修复
    # --------------------------------------------------

    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=False,
        max_repair_attempts=3
    )

    # --------------------------------------------------
    # 2. 保存原始方法
    # --------------------------------------------------

    original_generate_sql = runner.pipeline.agent.generate_sql
    original_validate = SQLValidator.validate
    original_repair_sql = runner.pipeline.repair_agent.repair_sql

    # 记录方法调用次数
    call_count = {
        "generate": 0,
        "validate": 0,
        "repair": 0
    }

    # --------------------------------------------------
    # 3. Mock SQL 生成
    # --------------------------------------------------

    def fake_generate_sql(
        question,
        *args,
        **kwargs
    ):
        """
        返回固定 SQL。

        这里不调用真实 LLM，避免生成结果不确定。
        SQL 本身语法正确，但后续校验会被 Mock 固定为失败。
        """

        call_count["generate"] += 1

        fake_sql = (
            "SELECT COUNT(*) AS test_count "
            "FROM `dms_project_t`"
        )

        return {
            "sql": fake_sql,
            "sql_raw": fake_sql,
            "tables": [
                {
                    "database": "smp",
                    "table": "dms_project_t",
                    "table_comment": "项目表",
                    "columns": [
                        {
                            "name": "proj_id",
                            "type": "int",
                            "comment": "项目ID"
                        }
                    ]
                }
            ],
            "databases": ["smp"],
            "primary_database": "smp",
            "schema_context": (
                "数据库: smp\n"
                "表名: dms_project_t\n"
                "字段: proj_id"
            ),
            "model": "mock-model",
            "usage": None
        }

    # --------------------------------------------------
    # 4. Mock SQL 校验
    # --------------------------------------------------

    def fake_validate(
        self,
        sql,
        db_name=None,
        db_config_name=None,
        execute=False,
        execute_limit=1
    ):
        """
        无论输入什么 SQL，始终返回校验失败。

        通过该故障注入，确保工作流一定进入
        route_after_validation 路由判断。
        """

        call_count["validate"] += 1

        return {
            "valid": False,
            "errors": [
                "测试故障注入：强制 SQL 校验失败"
            ],
            "sql_parsed": sql,
            "is_select": True,
            "is_safe": True,
            "validation_level": "test_failed"
        }

    # --------------------------------------------------
    # 5. Mock SQL 修复
    # --------------------------------------------------

    def fake_repair_sql(
        sql,
        error,
        *args,
        **kwargs
    ):
        """
        如果工作流错误地进入 repair 节点，本方法会记录调用次数。

        正确情况下，本方法不应该被调用。
        """

        call_count["repair"] += 1

        return {
            "original_sql": sql,
            "fixed_sql": sql,
            "full_response": sql,
            "syntax_validation": {
                "valid": True,
                "errors": []
            },
            "syntax_valid": True,
            "model": "mock-model",
            "usage": None
        }

    # --------------------------------------------------
    # 6. 执行测试
    # --------------------------------------------------

    try:

        # 临时替换方法
        runner.pipeline.agent.generate_sql = fake_generate_sql
        SQLValidator.validate = fake_validate
        runner.pipeline.repair_agent.repair_sql = fake_repair_sql

        print()
        print("测试配置：")
        print("auto_repair=False")
        print("max_repair_attempts=3")
        print("execute=False")
        print()

        result = runner.run(
            question="统计每人项目管理的个数",
            execute=False,
            auto_repair=False
        )

    finally:

        # 恢复原始方法，避免影响其他测试
        SQLValidator.validate = original_validate
        runner.pipeline.agent.generate_sql = original_generate_sql
        runner.pipeline.repair_agent.repair_sql = original_repair_sql

    # --------------------------------------------------
    # 7. 输出测试结果
    # --------------------------------------------------

    print()
    print("=" * 80)
    print("关闭自动修复测试结果")
    print("=" * 80)

    print("SQL:", result.get("sql"))
    print("is_valid:", result.get("is_valid"))
    print("repair_enabled:", False)
    print("repair_attempts:", result.get("repair_attempts"))
    print("repair_history:", result.get("repair_history"))
    print("current_step:", result.get("current_step"))
    print("execution:", result.get("execution"))

    print()
    print("方法调用次数：")
    print("generate_sql:", call_count["generate"])
    print("validate:", call_count["validate"])
    print("repair_sql:", call_count["repair"])

    # --------------------------------------------------
    # 8. 断言
    # --------------------------------------------------

    assert call_count["generate"] == 1, (
        "SQL 生成节点应该执行一次"
    )

    assert call_count["validate"] == 1, (
        "SQL 校验节点应该执行一次"
    )

    assert call_count["repair"] == 0, (
        "自动修复已关闭，不应调用 SQLRepairAgent"
    )

    assert result.get("is_valid") is False, (
        "测试注入的 SQL 应始终校验失败"
    )

    assert result.get("repair_attempts") == 0, (
        "自动修复关闭时，修复次数应为 0"
    )

    assert result.get("repair_history") == [], (
        "自动修复关闭时，修复历史应为空列表"
    )

    assert result.get("execution") is None, (
        "SQL 校验失败，不应执行 SQL"
    )

    assert result.get("current_step") == "validate", (
        "自动修复关闭后，工作流应在 validate 阶段结束"
    )

    print()
    print("=" * 80)
    print("测试通过：关闭自动修复后，工作流正常结束")
    print("=" * 80)


if __name__ == "__main__":
    main()