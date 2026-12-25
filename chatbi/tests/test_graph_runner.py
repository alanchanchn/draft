
# -*- coding: utf-8 -*-
"""
测试 ChatBI LangGraph Runner

测试内容：
1. GraphRunner 初始化
2. Pipeline 调用
3. SQL 生成
4. SQL 校验
5. SQL 自动修复
6. 修复后重新校验
7. execute=False 时不执行 SQL
"""

import json

from apps.workflow.graph_runner import ChatBIGraphRunner


def print_result(result):
    """打印工作流执行结果"""

    print()
    print("=" * 80)
    print("GraphRunner 执行结果")
    print("=" * 80)

    print("\n问题：")
    print(result.get("question"))

    print("\nSQL：")
    print(result.get("sql"))

    print("\n数据库：")
    print(result.get("primary_database"))

    print("\n涉及数据库：")
    print(result.get("databases"))

    print("\n涉及表：")
    print(result.get("tables"))

    print("\n验证结果：")
    print(
        json.dumps(
            result.get("validation"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("\n是否有效：")
    print(result.get("is_valid"))

    print("\n修复次数：")
    print(result.get("repair_attempts"))

    print("\n修复历史：")
    print(
        json.dumps(
            result.get("repair_history"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("\n执行结果：")
    print(result.get("execution"))

    print("\n当前步骤：")
    print(result.get("current_step"))

    print("\n整体成功状态：")
    print(result.get("success"))

    print("\n错误信息：")
    print(result.get("error"))

    print("=" * 80)


def main() -> int:
    """执行 GraphRunner 接口及返回结果结构测试。"""

    print("=" * 80)
    print("开始测试 ChatBI LangGraph Runner")
    print("=" * 80)

    # 初始化 GraphRunner
    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=True,
        max_repair_attempts=3,
    )

    # 测试问题
    question = "统计每人项目管理的个数"

    print("\n测试问题：")
    print(question)

    # 执行工作流，但不执行最终 SQL
    result = runner.run(
        question=question,
        execute=False,
        do_validate=True,
        auto_repair=True,
    )

    print_result(result)

    # 检查返回结果结构
    required_fields = [
        "question",
        "sql",
        "validation",
        "is_valid",
        "repair_attempts",
        "repair_history",
        "execution",
        "current_step",
        "success",
        "error",
    ]

    missing_fields = [
        field
        for field in required_fields
        if field not in result
    ]

    assert not missing_fields, (
        "返回结果缺少字段: {}".format(missing_fields)
    )

    # 检查没有执行 SQL
    assert result.get("execution") is None, (
        "execute=False 时不应执行 SQL"
    )

    # 检查修复次数没有超过配置上限
    assert result.get("repair_attempts", 0) <= 3, (
        "修复次数超过最大限制"
    )

    # 检查最终状态
    if result.get("is_valid") is True:

        assert result.get("success") is True, (
            "SQL 校验通过且不执行 SQL 时，success 应为 True"
        )

        print("\n[PASS] SQL 校验通过，未执行 SQL。")

    else:

        print("\n[INFO] SQL 未通过校验。")

        print(
            "工作流已返回当前验证结果，"
            "请结合 error 和 repair_history 分析修复情况。"
        )

    print("\n[PASS] GraphRunner 接口及返回结果结构验证通过。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def test_stream_result_preserves_original_and_rewritten_question_metadata():
    state = {
        "question": "统计2026年张三负责的项目数量",
        "original_question": "只看张三",
        "rewritten_question": "统计2026年张三负责的项目数量",
        "session_id": "session_test",
        "current_intent": "FILTER",
        "sql": "SELECT 1",
        "is_valid": True,
        "execution": None,
        "repair_history": [],
    }

    result = ChatBIGraphRunner._build_stream_result(
        state, do_validate=True, execute=False
    )

    assert result["question"] == "只看张三"
    assert result["session_id"] == "session_test"
    assert result["current_intent"] == "FILTER"
    assert result["rewritten_question"] == "统计2026年张三负责的项目数量"