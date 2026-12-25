"""
测试 Text2SQL Agent
"""

import os
from pathlib import Path
from config.environment import load_environment

load_environment()
# 使用完整包路径导入，支持模块内部的相对导入
from apps.agent.text2sql_agent import Text2SQLAgent


def test_agent():
    """测试 Text2SQL Agent。"""

    print("=" * 60)
    print("测试 5: Text2SQL Agent")
    print("=" * 60)

    api_key = os.getenv("DEEPSEEK_API_KEY")
    assert api_key, "未设置 DEEPSEEK_API_KEY"

    try:
        agent = Text2SQLAgent(
            llm_provider="deepseek",
            api_key=api_key,
            top_k=3
        )
        print("Agent 初始化成功")

        question = "统计每人项目管理的个数"
        print(f"问题: {question}")

        result = agent.generate_sql(question)

        print("\n生成的 SQL:")
        print("-" * 40)
        print(result["sql"])
        print("-" * 40)
        print(f"涉及数据库: {result.get('databases', [])}")
        print(f"主数据库: {result.get('primary_database')}")

        sql = result.get("sql", "").strip()
        assert sql, "Text2SQL Agent 未生成 SQL"
        assert sql.upper().startswith(("SELECT", "WITH")), (
            f"生成的 SQL 不是 SELECT 或 WITH 查询: {sql}"
        )

        print("Text2SQL Agent 测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('Text2SQL Agent', test_agent),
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