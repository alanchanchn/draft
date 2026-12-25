
"""
测试 LangGraph Workflow
"""

import os

from apps.workflow.pipeline import Text2SQLPipeline


def test_langgraph():
    print("=" * 70)
    print("测试: LangGraph Workflow")
    print("=" * 70)

    # 检查 DeepSeek API Key
    api_key = os.getenv("DEEPSEEK_API_KEY")

    assert api_key, "未设置 DEEPSEEK_API_KEY"

    print("\n初始化 Pipeline...")

    pipeline = Text2SQLPipeline(
        llm_provider="deepseek",
        api_key=api_key,
        top_k=3,
        auto_repair=True,
        max_repair_attempts=3
    )

    print("Pipeline 初始化成功")

    # 获取 Pipeline 已经编译的 LangGraph 工作流
    # 工作流创建和编译统一由 Text2SQLPipeline 负责
    print("\n获取 LangGraph 工作流...")

    app = pipeline.app

    print("LangGraph 工作流获取成功")

    question = "统计每人项目管理的个数"

    print(f"\n问题: {question}")

    # 准备工作流初始状态
    initial_state = {
        "question": question,
        "top_k": 3,

        "db_config_name": pipeline.default_db_config,
        "db_name": None,

        "repair_enabled": True,
        "max_repair_attempts": 3,
        "repair_attempts": 0,
        "repair_history": [],
        "repair_terminated": False,

        "execute": False,

        "temperature": 0.3,
        "max_tokens": 2000,

        "pipeline": pipeline
    }

    print("\n" + "-" * 50)
    print("执行 LangGraph 工作流...")
    print("-" * 50)

    try:
        result = app.invoke(initial_state)
    except Exception as e:
        print(f"\nLangGraph 执行异常: {e}")
        raise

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
        print(
            f"验证级别: "
            f"{validation.get('validation_level', 'N/A')}"
        )

        if validation.get("errors"):
            print(f"验证错误: {validation['errors']}")

    repair_history = result.get("repair_history") or []

    if repair_history:
        print("\n修复历史:")

        for item in repair_history:
            print(
                f"  第 {item.get('attempt')} 次修复: "
                f"is_valid={item.get('is_valid')}"
            )

    tables = result.get("tables") or []

    if tables:
        print(
            f"\n检索到的表: "
            f"{[t.get('table') for t in tables]}"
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

    # pytest 通过断言判断测试是否成功
    assert result.get("is_valid", False), (
        f"LangGraph 工作流执行后 SQL 无效，"
        f"错误信息: {result.get('error')}"
    )


if __name__ == "__main__":
    test_langgraph()
