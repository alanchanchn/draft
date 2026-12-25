# -*- coding: utf-8 -*-
"""
测试 LangGraph 最大 SQL 修复次数限制。

测试目标：
1. 模拟 SQLValidator 始终校验失败。
2. 模拟 SQLRepairAgent 每次返回非空 SQL。
3. 验证工作流最多调用 SQLRepairAgent 三次。
4. 验证达到上限后工作流正常结束。

本测试不验证真实 LLM 的修复能力，只验证 LangGraph 的修复次数控制逻辑。
"""

import os

from apps.workflow.graph_runner import ChatBIGraphRunner
from apps.validator.sql_validator import SQLValidator


def main():

    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "请先设置 DEEPSEEK_API_KEY"
        )

    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=True,
        max_repair_attempts=3
    )

    # 保存原始方法，测试结束后恢复。
    original_validate = SQLValidator.validate
    original_repair_sql = runner.pipeline.repair_agent.repair_sql
    original_generate_sql = runner.pipeline.agent.generate_sql

    repair_call_count = {"count": 0}

    def fake_generate_sql(
        question,
        *args,
        **kwargs
    ):
        """
        返回语法正确的测试 SQL。后续数据库校验由 Mock 固定返回失败。
        """

        result = original_generate_sql(
            question,
            *args,
            **kwargs
        )

        result["sql"] = (
            "SELECT COUNT(*) AS test_count "
            "FROM `dms_project_t`"
        )

        result["sql_raw"] = result["sql"]

        return result

    def fake_validate(
        self,
        sql,
        db_name=None,
        db_config_name=None,
        execute=True,
        execute_limit=1
    ):
        """
        无论输入什么 SQL，始终返回校验失败。
        """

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

    def fake_repair_sql(
        sql,
        error,
        *args,
        **kwargs
    ):
        """
        模拟 SQLRepairAgent 单次修复。

        每次均返回非空 SQL，但由于 Validator 被固定为失败，工作流会继续进入下一轮修复。
        """

        repair_call_count["count"] += 1

        fixed_sql = (
            "SELECT COUNT(*) AS test_count "
            "FROM `dms_project_t`"
        )

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": fixed_sql,
            "syntax_validation": {
                "valid": True,
                "errors": []
            },
            "syntax_valid": True,
            "model": "mock-model",
            "usage": None
        }

    try:

        # 临时替换测试方法。
        runner.pipeline.agent.generate_sql = fake_generate_sql
        SQLValidator.validate = fake_validate
        runner.pipeline.repair_agent.repair_sql = fake_repair_sql

        result = runner.run(
            question="统计项目数量",
            execute=False,
            auto_repair=True
        )

    finally:

        # 恢复方法，避免影响其他测试。
        SQLValidator.validate = original_validate
        runner.pipeline.agent.generate_sql = original_generate_sql
        runner.pipeline.repair_agent.repair_sql = original_repair_sql

    print("=" * 80)
    print("最大修复次数测试结果")
    print("=" * 80)

    print("repair_attempts:", result.get("repair_attempts"))
    print("repair_call_count:", repair_call_count["count"])
    print("is_valid:", result.get("is_valid"))
    print("current_step:", result.get("current_step"))
    print("execution:", result.get("execution"))

    assert repair_call_count["count"] == 3, (
        "SQLRepairAgent 调用次数不等于 3"
    )

    assert result.get("repair_attempts") == 3, (
        "工作流修复次数不等于 3"
    )

    assert result.get("is_valid") is False, (
        "测试中 SQL 应始终校验失败"
    )

    assert result.get("execution") is None, (
        "SQL 校验失败，不应执行 SQL"
    )

    print()
    print("测试通过：最大修复次数限制有效")
    print("=" * 80)


if __name__ == "__main__":
    main()