# -*- coding: utf-8 -*-
"""
SQL 自动修复场景测试

测试目标：
1. 调用真实 Text2SQLAgent 完成检索和 SQL 生成。
2. 在测试代码中人为替换生成的 SQL，制造数据库对象错误。
3. 使用现有 LangGraph 工作流执行 SQL 校验和自动修复。
4. 验证修复后的 SQL 是否能够重新通过校验。
5. 根据 execute 参数决定是否执行最终 SQL。

"""

import os
import json
import argparse
from typing import Any, Dict

from apps.workflow.graph_runner import ChatBIGraphRunner


def inject_invalid_sql(runner: ChatBIGraphRunner) -> None:
    """
    包装 Text2SQLAgent.generate_sql。

    保留原始检索结果和 schema_context，仅将生成的 SQL 替换为引用不存在的表的 SQL。
    """

    original_generate_sql = runner.pipeline.agent.generate_sql

    def generate_sql_with_error(
        question: str,
        *args: Any,
        **kwargs: Any
    ) -> Dict[str, Any]:

        # 先调用真实生成方法，保留检索结果、数据库和表结构信息。
        result = original_generate_sql(
            question,
            *args,
            **kwargs
        )

        if not isinstance(result, dict):
            raise TypeError(
                "Text2SQLAgent.generate_sql 必须返回字典"
            )

        databases = result.get("databases") or []

        if not databases:
            raise RuntimeError(
                "本次检索没有返回数据库，无法执行故障注入测试"
            )

        # 故意引用一个不存在的数据库表。
        # 该表名只用于测试，不会修改真实数据库。
        invalid_sql = """
SELECT
    COUNT(*) AS test_count
FROM `__chatbi_test_missing_table__`
"""

        result["sql"] = invalid_sql
        result["sql_raw"] = invalid_sql

        print()
        print("=" * 80)
        print("测试模式：已注入错误 SQL")
        print("=" * 80)
        print(invalid_sql)
        print("=" * 80)

        print("检索到的数据库：", databases)

        schema_context = result.get("schema_context") or ""

        print(
            "schema_context 长度：",
            len(schema_context)
        )

        if not schema_context:
            print(
                "警告：本次检索没有返回 schema_context，"
                "修复效果可能受到影响"
            )

        return result

    runner.pipeline.agent.generate_sql = generate_sql_with_error


def print_result(result: Dict[str, Any]) -> None:
    """输出最终测试结果。"""

    print()
    print("=" * 80)
    print("SQL 自动修复测试结果")
    print("=" * 80)

    print("问题：")
    print(result.get("question"))

    print()
    print("最终 SQL：")
    print(result.get("sql"))

    print()
    print("数据库：")
    print(result.get("primary_database"))

    print()
    print("SQL 是否有效：")
    print(result.get("is_valid"))

    print()
    print("修复次数：")
    print(result.get("repair_attempts"))

    print()
    print("当前步骤：")
    print(result.get("current_step"))

    print()
    print("验证结果：")
    print(
        json.dumps(
            result.get("validation"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print()
    print("修复历史：")
    print(
        json.dumps(
            result.get("repair_history"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print()
    print("执行结果：")
    print(
        json.dumps(
            result.get("execution"),
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("=" * 80)


def main() -> None:

    parser = argparse.ArgumentParser(
        description="ChatBI SQL 自动修复测试"
    )

    parser.add_argument(
        "--question",
        default="统计每人项目管理的个数",
        help="用户自然语言问题"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="是否执行最终 SQL"
    )

    parser.add_argument(
        "--max-repair-attempts",
        type=int,
        default=3,
        help="最大 SQL 修复次数"
    )

    args = parser.parse_args()

    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "未设置 DEEPSEEK_API_KEY，请先配置环境变量"
        )

    print("=" * 80)
    print("SQL 自动修复场景测试")
    print("=" * 80)

    print("测试问题：", args.question)
    print("是否执行：", args.execute)
    print("最大修复次数：", args.max_repair_attempts)

    # 初始化 GraphRunner。
    runner = ChatBIGraphRunner(
        llm_provider="deepseek",
        top_k=5,
        auto_repair=True,
        max_repair_attempts=args.max_repair_attempts
    )

    # 在测试层注入错误 SQL。
    inject_invalid_sql(runner)

    # 通过正常 GraphRunner 入口执行。
    result = runner.run(
        question=args.question,
        execute=args.execute,
        auto_repair=True
    )

    print_result(result)

    repair_attempts = result.get("repair_attempts", 0)
    is_valid = result.get("is_valid", False)
    current_step = result.get("current_step")
    execution = result.get("execution")

    print()

    if repair_attempts > 0 and is_valid:
        print("自动修复验证：通过")
        print("修复次数：", repair_attempts)

        if args.execute:
            if execution and execution.get("success"):
                print("最终 SQL 执行：成功")
            else:
                print("最终 SQL 执行：失败或未执行")
        else:
            print("最终 SQL 已通过校验，本次未执行查询")

    elif repair_attempts == 0:
        print("自动修复验证：未触发修复")
        print("请检查测试 SQL 是否进入了预期的错误校验流程")

    else:
        print("自动修复验证：未能修复成功")
        print("最终步骤：", current_step)

    print("=" * 80)


if __name__ == "__main__":
    main()