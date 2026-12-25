"""
测试 MySQL 服务
"""

from pathlib import Path
from apps.service.db_config import DatabaseConfigManager
from apps.service.mysql_service import MySQLService


def test_mysql_connection():
    print("=" * 60)
    print("测试 1: MySQL 数据库连接")
    print("=" * 60)

    mysql = None

    try:
        db_manager = DatabaseConfigManager()
        config = db_manager.get_config()

        assert config is not None, "未找到数据库配置"

        print(
            f"配置: {config.host}:{config.port}/"
            f"{config.default_database}"
        )

        mysql = MySQLService(config, "smp")
        mysql.connect()
        print("数据库连接成功")

        assert mysql.ping() is True, "MySQL ping 失败"
        print("ping 成功")

        tables = mysql.get_tables()
        assert isinstance(tables, list), (
            "get_tables() 应返回列表"
        )

        print(f"获取表列表成功，共 {len(tables)} 张表")
        print(f"前5张表: {tables[:5]}")
        print("MySQL 数据库连接测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        import traceback
        traceback.print_exc()
        raise

    finally:
        if mysql is not None:
            mysql.close()
            print("连接关闭成功")


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('MySQL 数据库连接', test_mysql_connection),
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