
# -*- coding: utf-8 -*-
"""
测试 SQL 修复 Agent
"""

import json
import os
import re
import traceback
from pathlib import Path
from config.environment import load_environment
from config.paths import SCHEMA_FILE
from apps.agent.sql_repair_agent import SQLRepairAgent


def _load_table_schema_context(table_name: str) -> str:
    """
    从项目 Schema 文件中读取指定表的结构，
    转换为 SQL 修复 Agent 所需的上下文。
    """

    if not SCHEMA_FILE.is_file():
        raise FileNotFoundError(
            f"Schema 文件不存在：{SCHEMA_FILE}"
        )

    with SCHEMA_FILE.open("r", encoding="utf-8") as file:
        schema_data = json.load(file)

    table_schema = next(
        (
            item
            for item in schema_data
            if item.get("table") == table_name
        ),
        None
    )

    if table_schema is None:
        raise ValueError(
            f"Schema 文件中不存在表：{table_name}"
        )

    lines = [
        f"数据库：{table_schema.get('database', '')}",
        f"表名：{table_schema.get('table', '')}",
        f"表注释：{table_schema.get('table_comment', '')}",
        "",
        "字段列表："
    ]

    for column in table_schema.get("columns", []):
        name = column.get("name", "")
        column_type = column.get("type", "")
        comment = column.get("comment", "")

        lines.append(
            f"- {name}: {column_type}，{comment}"
        )

    return "\n".join(lines)


def test_repair():
    """测试 SQL 修复 Agent"""

    print("=" * 60)
    print("测试 6: SQL 修复 Agent")
    print("=" * 60)

    # 加载项目环境变量
    load_environment()

    api_key = os.getenv("DEEPSEEK_API_KEY")
    assert api_key, "未设置 DEEPSEEK_API_KEY"

    try:
        agent = SQLRepairAgent(
            llm_provider="deepseek",
            api_key=api_key
        )

        print("SQL 修复 Agent 初始化成功")

        # 第一个用例需要真实表结构。
        # 后两个用例只测试 SQL 语法修复，不涉及字段真实性验证。
        project_schema_context = _load_table_schema_context(
            "dms_project_t"
        )

        test_cases = [
            {
                "sql": (
                    "SELECT proj_name, COUNT(*) AS cnt "
                    "FROM dms_project_t "
                    "GROUP BY proj_nam"
                ),
                "error": (
                    "Unknown column 'proj_nam' in 'GROUP BY'"
                ),
                "schema_context": project_schema_context,
                "expected_field": "proj_name"
            },
            {
                "sql": "SELECT * FORM users WHERE id = 1",
                "error": (
                    "Syntax error: 'FORM' is not a valid keyword"
                ),
                "schema_context": None,
                "expected_field": None
            },
            {
                "sql": "SELECT name, age FORM customers",
                "error": (
                    "Syntax error: 'FORM' should be 'FROM'"
                ),
                "schema_context": None,
                "expected_field": None
            }
        ]

        for i, case in enumerate(test_cases, 1):
            print(f"\n测试用例 {i}:")
            print(f"  原始 SQL: {case['sql']}")
            print(f"  错误信息: {case['error']}")

            result = agent.repair_sql(
                sql=case["sql"],
                error=case["error"],
                schema_context=case["schema_context"]
            )

            fixed_sql = result.get("fixed_sql", "")

            print("\n  修复后的 SQL:")
            print(f"  {'-' * 50}")
            print(f"  {fixed_sql}")
            print(f"  {'-' * 50}")

            # SQLRepairAgent 的实际返回字段是 syntax_valid
            syntax_valid = result.get("syntax_valid", False)

            print(
                f"  语法验证结果: {'通过' if syntax_valid else '未通过'}"
            )

            # SQLRepairAgent 的实际验证详情字段是 syntax_validation
            validation = result.get("syntax_validation", {})

            if validation.get("errors"):
                print(f"  语法错误: {validation['errors']}")

            # 检查是否生成了修复后的 SQL
            assert fixed_sql and fixed_sql.strip(), (
                f"第 {i} 个测试用例没有生成修复后的 SQL"
            )

            # 检查 SQL 是否通过语法验证
            assert syntax_valid is True, (
                f"第 {i} 个测试用例修复后的 SQL 未通过语法验证"
            )

            # 第一个用例额外检查字段是否修复正确
            expected_field = case["expected_field"]

            if expected_field:
                assert re.search(
                    rf"\b{re.escape(expected_field)}\b",
                    fixed_sql,
                    re.IGNORECASE
                ), (
                    f"第 {i} 个测试用例没有正确使用字段 "
                    f"{expected_field}，实际 SQL：{fixed_sql}"
                )

                assert not re.search(
                    r"\bproj_nam\b",
                    fixed_sql,
                    re.IGNORECASE
                ), (
                    f"第 {i} 个测试用例仍然包含错误字段 proj_nam"
                )

        print("\nSQL 修复 Agent 测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        traceback.print_exc()
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ("SQL 修复 Agent", test_repair),
    ]

    failed = []

    for name, test_func in tests:
        try:
            print(f"\n[RUN] {name}", flush=True)
            test_func()
            print(f"[PASS] {name}", flush=True)

        except Exception as exc:
            failed.append((name, exc))

            print(f"\n[FAIL] {name}", flush=True)
            print(
                f"{type(exc).__name__}: {exc}",
                flush=True
            )

            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(
            f"[FAIL] {name}: {type(exc).__name__}: {exc}"
        )

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem

    print(
        f"[TEST-START] {module_name}",
        flush=True
    )

    success = _run_tests()

    if success:
        print(
            f"[TEST-END] {module_name}: PASSED",
            flush=True
        )
        return 0

    print(
        f"[TEST-END] {module_name}: FAILED",
        flush=True
    )

    return 1


if __name__ == "__main__":
    raise SystemExit(main())