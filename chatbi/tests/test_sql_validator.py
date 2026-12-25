
"""
测试 SQL 验证器
"""

import inspect
from pathlib import Path
from apps.validator.sql_validator import SQLValidator

# 输出实际导入位置，避免测试文件与运行时模块不是同一份代码
print(f"[诊断] SQLValidator 模块: {SQLValidator.__module__}")
print(f"[诊断] SQLValidator 文件: {inspect.getfile(SQLValidator)}")
print(f"[诊断] 是否存在 validate_syntax_sqlglot: "
      f"{hasattr(SQLValidator, 'validate_syntax_sqlglot')}")
if not hasattr(SQLValidator, "validate_syntax_sqlglot"):
    print("[诊断] 当前类的方法列表:")
    print([name for name in dir(SQLValidator) if not name.startswith("__")])
    raise ImportError(
        "当前导入的 SQLValidator 不包含 validate_syntax_sqlglot；"
        "请检查上面输出的模块文件路径及服务器文件内容。"
    )


def test_sqlglot_parse():
    """测试 sqlglot 语法解析。"""

    print("=" * 60)
    print("测试 2.1: sqlglot 语法解析")
    print("=" * 60)

    validator = SQLValidator()

    sql_correct = "SELECT * FROM dms_project_t WHERE status = 'active'"
    result = validator.validate_syntax_sqlglot(sql_correct)

    print(f"SQL: {sql_correct}")
    print(f"  有效: {result['valid']}")
    print(f"  解析后: {result.get('sql_parsed', 'N/A')}")

    assert result["valid"] is True, (
        f"正确 SQL 解析失败: {result.get('errors', [])}"
    )
    print("正确 SQL 解析成功")

    sql_error = "SELECT * FORM dms_project_t"
    result = validator.validate_syntax_sqlglot(sql_error)

    print(f"\nSQL: {sql_error}")
    print(f"  有效: {result['valid']}")
    print(f"  错误: {result['errors']}")

    assert result["valid"] is False, "错误 SQL 未被检测"
    print("错误 SQL 被正确检测")


def test_extract_sql():
    """测试 SQL 提取。"""

    print("\n" + "=" * 60)
    print("测试 2.2: SQL 提取")
    print("=" * 60)

    content = """
    这是用户的问题，需要生成 SQL。

    ```sql
    SELECT person, COUNT(*) as cnt
    FROM dms_project_t
    GROUP BY person
    ```
    以上就是生成的 SQL。
"""

    extracted = SQLValidator.extract_sql(content)
    print(f"原始内容长度: {len(content)}")
    print(f"提取的 SQL:\n{extracted}")

    expected = (
        "SELECT person, COUNT(*) as cnt\n"
        "    FROM dms_project_t\n"
        "    GROUP BY person"
    )

    assert extracted.strip() == expected.strip(), (
        f"SQL 提取失败\n期望: {expected}\n实际: {extracted}"
    )
    print("SQL 提取成功")


def test_full_validation():
    """测试完整验证流程。"""

    print("\n" + "=" * 60)
    print("测试 2.3: 完整验证流程 (sqlglot -> EXPLAIN -> 执行)")
    print("=" * 60)

    validator = SQLValidator()

    sql = "SELECT * FROM dms_project_t LIMIT 1"
    print(f"SQL: {sql}")

    result = validator.validate(
        sql=sql,
        db_name="smp",
        execute=True,
        execute_limit=1
    )

    print(f"  有效: {result.get('valid', False)}")
    print(f"  验证级别: {result.get('validation_level', 'N/A')}")
    print(f"  是否真正执行: {result.get('executed', False)}")

    if result.get("explain"):
        print(f"  EXPLAIN: {result['explain'].get('valid', False)}")

    if result.get("execution"):
        print(f"  执行: {result['execution'].get('valid', False)}")
        print(f"  行数: {result['execution'].get('row_count', 0)}")

    assert result.get("valid", False) is True, (
        f"验证失败: {result.get('errors', [])}"
    )
    print("完整验证通过")


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('sqlglot 语法解析', test_sqlglot_parse),
        ('SQL 提取', test_extract_sql),
        ('完整 SQL 验证', test_full_validation),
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
            print(f"{type(exc).__name__}: {exc}", flush=True)
            import traceback
            traceback.print_exc()

    print("\n" + "=" * 60)
    print("模块测试汇总")
    print("=" * 60)
    print("测试数量:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return not failed


def main() -> int:
    """模块手工执行入口。"""

    module_name = Path(__file__).stem
    print(f"[TEST-START] {module_name}", flush=True)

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