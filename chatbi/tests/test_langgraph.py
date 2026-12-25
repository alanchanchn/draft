
"""
测试 LangGraph Workflow

通过 Text2SQLPipeline 的正式执行入口测试工作流，
验证工作流初始化、SQL 生成、SQL 校验和结果状态。
"""

import os

import pytest


from apps.workflow.pipeline import Text2SQLPipeline


def test_langgraph():
    print("=" * 70)
    print("测试: LangGraph Workflow")
    print("=" * 70)

    api_key = os.getenv("DEEPSEEK_API_KEY")

    if not api_key:
        pytest.skip("未设置 DEEPSEEK_API_KEY，跳过 LangGraph 集成测试")

    print("\n初始化 Pipeline...")

    pipeline = Text2SQLPipeline(
        llm_provider="deepseek",
        api_key=api_key,
        top_k=3,
        auto_repair=True,
        max_repair_attempts=3
    )

    print("Pipeline 初始化成功")
    print("LangGraph 工作流已由 Pipeline 创建并编译")

    question = "统计每人项目管理的个数"

    print(f"\n问题: {question}")
    print("\n" + "-" * 50)
    print("执行 LangGraph 工作流...")
    print("-" * 50)

    # 通过 Pipeline 正式执行入口调用 LangGraph 工作流。
    # Pipeline 内部负责构造 ChatBIState、调用 app.invoke()
    # 以及整理最终执行结果。
    result = pipeline.run(
        question=question,
        top_k=3,
        execute=False,
        auto_repair=True,
        temperature=0.3,
        max_tokens=2000
    )

    print("\n" + "=" * 70)
    print("执行结果")
    print("=" * 70)

    print(f"当前步骤: {result.get('current_step', 'N/A')}")
    print(f"SQL:\n{result.get('sql', 'N/A')}")
    print(f"是否有效: {result.get('is_valid', False)}")
    print(f"主数据库: {result.get('primary_database')}")
    print(f"修复次数: {result.get('repair_attempts', 0)}")

    validation = result.get("validation") or {}

    if validation:
        print(f"验证级别: {validation.get('validation_level', 'N/A')}")
        print(f"验证结果: {validation}")

    repair_history = result.get("repair_history") or []

    if repair_history:
        print("\n修复历史:")

        for item in repair_history:
            print(
                f"  第 {item.get('attempt')} 次修复: "
                f"is_valid={item.get('is_valid')}"
            )

    execution = result.get("execution")

    if execution:
        print("\n执行结果:")
        print(f"  success: {execution.get('success')}")
        print(f"  skipped: {execution.get('skipped')}")
        print(f"  row_count: {execution.get('row_count', 0)}")

    if result.get("error"):
        print(f"\n错误信息: {result['error']}")

    print("\n" + "=" * 70)
    print("LangGraph Workflow 测试完成")
    print("=" * 70)

    # 使用断言判断测试结果，避免 pytest 忽略 False 返回值。
    assert result.get("sql"), (
        f"工作流未生成 SQL，当前错误信息: {result.get('error')}"
    )

    assert result.get("is_valid") is True, (
        "SQL 校验未通过，"
        f"validation={result.get('validation')}, "
        f"error={result.get('error')}"
    )


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])