"""
测试检索服务
"""

from pathlib import Path
from apps.rag.retrieval_service_2 import RetrievalService


def test_retrieval():
    """测试检索服务。"""

    print("=" * 60)
    print("测试 3: 检索服务")
    print("=" * 60)

    try:
        service = RetrievalService()

        question = "统计每人项目管理的个数"
        print(f"问题: {question}")

        tables = service.search(question, top_k=3)
        assert isinstance(tables, list), "检索结果应为列表"

        print(f"检索到 {len(tables)} 张表:")
        for i, table in enumerate(tables, 1):
            assert isinstance(table, dict), (
                f"第 {i} 条检索结果应为字典"
            )
            assert table.get("database"), (
                f"第 {i} 条检索结果缺少 database"
            )
            assert table.get("table"), (
                f"第 {i} 条检索结果缺少 table"
            )
            assert "score" in table, (
                f"第 {i} 条检索结果缺少 score"
            )
            print(
                f"  {i}. {table['database']}.{table['table']} "
                f"(score: {table['score']:.4f})"
            )

        context, databases = service.build_schema_context(
            question,
            top_k=3
        )

        assert isinstance(context, str), (
            "Schema 上下文应为字符串"
        )
        assert isinstance(databases, list), (
            "数据库列表应为列表"
        )

        print(f"\n涉及数据库: {databases}")
        print(f"上下文长度: {len(context)} 字符")
        print(f"上下文预览:\n{context[:500]}...")
        print("检索服务测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('检索服务', test_retrieval),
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