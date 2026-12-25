
# -*- coding: utf-8 -*-

"""
SQL Repair 工作流测试

测试范围：
1. 首次校验失败，修复成功，二次校验通过，执行 SQL。
2. LLM 返回空 SQL。
3. 修复后 SQL 语法错误。
4. 修复后数据库校验仍然失败，继续下一轮修复。
5. 达到最大修复次数后终止。
6. 禁止自动修复时不进入 Repair 节点。

全部使用 Mock，不调用真实 LLM，不执行真实数据库 SQL。
"""

from unittest.mock import patch


from apps.workflow.pipeline import Text2SQLPipeline


# ============================================================
# 测试基础设施
# ============================================================

INITIAL_SQL = """
SELECT
    pm_name,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_name
"""

FIXED_SQL = """
SELECT
    pm_id,
    COUNT(*) AS project_count
FROM dms_hour_project_t
WHERE status = 1
GROUP BY pm_id
"""


class MockSQLValidator:
    """
    模拟 SQLValidator。

    根据 SQL 内容返回固定校验结果：
    - pm_name：模拟 Unknown column。
    - missing_col：模拟修复后仍然存在字段错误。
    - SYNTAX_ERROR：模拟 SQL 语法错误。
    - 其他 SQL：校验通过。
    """

    def __init__(self, db_config_name=None):
        self.db_config_name = db_config_name

    def validate(
        self,
        sql,
        db_name=None,
        db_config_name=None,
        execute=False
    ):
        sql_upper = (sql or "").upper()

        if "SYNTAX_ERROR" in sql_upper:
            return {
                "valid": False,
                "errors": ["SQL syntax error"],
            }

        if "PM_NAME" in sql_upper:
            return {
                "valid": False,
                "errors": [
                    "Unknown column 'pm_name' in field list"
                ],
            }

        if "MISSING_COL" in sql_upper:
            return {
                "valid": False,
                "errors": [
                    "Unknown column 'missing_col' in field list"
                ],
            }

        return {
            "valid": True,
            "errors": [],
        }


def create_pipeline():
    """
    创建 Pipeline。

    这里仍然使用项目真实 Pipeline 和 LangGraph，
    只 Mock 外部 Agent、Validator 和 SQL 执行方法。
    """

    return Text2SQLPipeline(
        max_repair_attempts=3,
        auto_repair=True,
    )


def mock_generate_sql(sql=INITIAL_SQL):
    """
    Mock Text2SQLAgent.generate_sql。

    兼容 graph.py 中的位置参数 question，
    以及 top_k、temperature、max_tokens 等关键字参数。
    """

    def generate_sql(question, **kwargs):
        return {
            "question": question,
            "sql": sql,
            "sql_raw": sql,
            "tables": ["dms_hour_project_t"],
            "databases": ["smp"],
            "primary_database": "smp",
            "schema_context": """
表名：dms_hour_project_t
字段：
- pm_id
- status
            """,
            "model": "mock-model",
            "usage": {},
        }

    return generate_sql


def mock_repair_result(
    fixed_sql,
    syntax_valid=True,
    error=None
):
    """
    构造 SQLRepairAgent.repair_sql 的 Mock 返回值。
    """

    def repair_sql(**kwargs):
        return {
            "original_sql": kwargs.get("sql"),
            "fixed_sql": fixed_sql,
            "full_response": "Mock repair response",
            "syntax_validation": {
                "valid": syntax_valid,
                "errors": [] if syntax_valid else [
                    "Mock SQL syntax error"
                ],
            },
            "syntax_valid": syntax_valid,
            "model": "mock-repair-model",
            "usage": {},
            "db_name": kwargs.get("db_name"),
            "db_config_name": kwargs.get("db_config_name"),
            "error": error,
        }

    return repair_sql


def mock_execute():
    """
    Mock Pipeline._execute_with_limit。

    不连接数据库，直接返回模拟执行结果。
    """

    calls = []

    def execute(**kwargs):
        calls.append(kwargs)

        return {
            "success": True,
            "columns": ["pm_id", "project_count"],
            "rows": [
                (1001, 5),
                (1002, 3),
            ],
            "row_count": 2,
            "error": None,
        }

    return execute, calls


def print_result(title, result):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)

    for key in [
        "success",
        "sql",
        "is_valid",
        "validation_status",
        "primary_database",
        "repair_attempts",
        "current_step",
        "error",
    ]:
        print(f"{key}: {result.get(key)}")

    print("\nrepair_history:")

    for item in result.get("repair_history", []):
        print("-" * 50)
        print("attempt:", item.get("attempt"))
        print("original_sql:", item.get("original_sql"))
        print("error:", item.get("error"))
        print("fixed_sql:", item.get("fixed_sql"))
        print("syntax_validation:", item.get("syntax_validation"))
        print("syntax_valid:", item.get("syntax_valid"))
        print("validation:", item.get("validation"))
        print("is_valid:", item.get("is_valid"))

    print("\nexecution:")
    print(result.get("execution"))


# ============================================================
# 测试 1：首次校验失败，修复成功，最终执行成功
# ============================================================

def test_repair_success():

    pipeline = create_pipeline()

    execute_mock, execute_calls = mock_execute()

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    pipeline.repair_agent.repair_sql = mock_repair_result(
        fixed_sql=FIXED_SQL,
        syntax_valid=True,
    )

    pipeline._execute_with_limit = execute_mock

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="统计每人项目管理的个数",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 1：修复成功并执行", result)

    assert result["success"] is True

    assert result["is_valid"] is True

    assert result["repair_attempts"] == 1

    assert len(result["repair_history"]) == 1

    history = result["repair_history"][0]

    assert "pm_name" in history["original_sql"]

    assert "Unknown column" in history["error"]

    assert "pm_id" in history["fixed_sql"]

    assert history["syntax_validation"] is not None

    assert history["validation"]["valid"] is True

    assert history["is_valid"] is True

    assert len(execute_calls) == 1

    assert "pm_id" in execute_calls[0]["sql"]

    print("\n[PASS] 首次校验失败，修复成功，二次校验通过并执行。")


# ============================================================
# 测试 2：LLM 返回空 SQL
# ============================================================

def test_repair_empty_sql():

    pipeline = create_pipeline()

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    pipeline.repair_agent.repair_sql = mock_repair_result(
        fixed_sql="",
        syntax_valid=False,
        error="Mock returned empty SQL",
    )

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试空 SQL 修复",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 2：LLM 返回空 SQL", result)

    assert result["repair_attempts"] == 1

    assert len(result["repair_history"]) == 1

    assert result["repair_history"][0]["fixed_sql"] == ""

    assert result["success"] is False

    assert result["execution"] is None

    print("\n[PASS] 空 SQL 修复失败，工作流没有执行 SQL。")


# ============================================================
# 测试 3：修复后的 SQL 语法错误
# ============================================================

def test_repair_syntax_error():

    pipeline = create_pipeline()

    syntax_error_sql = """
    SELECT SYNTAX_ERROR
    FROM dms_hour_project_t
    """

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    pipeline.repair_agent.repair_sql = mock_repair_result(
        fixed_sql=syntax_error_sql,
        syntax_valid=False,
    )

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试修复后语法错误",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 3：修复后 SQL 语法错误", result)

    # 1. 应达到最大修复次数
    assert result["repair_attempts"] == pipeline.max_repair_attempts

    # 2. 修复历史记录数量应与修复次数一致
    assert len(result["repair_history"]) == pipeline.max_repair_attempts

    # 3. 每次修复的语法检查均失败，数据库校验也失败
    for history in result["repair_history"]:

        assert history["syntax_valid"] is False

        assert history["validation"] is not None

        assert history["validation"]["valid"] is False

        assert history["is_valid"] is False

    # 4. 最终执行失败
    assert result["success"] is False

    assert result["is_valid"] is False

    assert result["execution"] is None

    print("\n[PASS] 修复后的 SQL 语法检查失败，经过多轮修复仍未通过，达到最大修复次数后终止，未执行 SQL。")


# ============================================================
# 测试 4：修复后数据库校验仍然失败，继续下一轮修复
# ============================================================

def test_repair_multiple_attempts():

    pipeline = create_pipeline()

    pipeline.max_repair_attempts = 3

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    repair_calls = []

    def repair_sql(**kwargs):
        repair_calls.append(kwargs)

        # 第一次修复仍然错误
        if len(repair_calls) == 1:
            fixed_sql = """
            SELECT missing_col
            FROM dms_hour_project_t
            """
        # 第二次修复成功
        else:
            fixed_sql = FIXED_SQL

        return {
            "original_sql": kwargs.get("sql"),
            "fixed_sql": fixed_sql,
            "full_response": "Mock repair response",
            "syntax_validation": {
                "valid": True,
                "errors": [],
            },
            "syntax_valid": True,
            "model": "mock-repair-model",
            "usage": {},
        }

    pipeline.repair_agent.repair_sql = repair_sql

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试多轮 SQL 修复",
            validate=True,
            execute=False,
            auto_repair=True,
        )

    print_result("测试 4：多轮修复", result)

    assert result["repair_attempts"] == 2

    assert len(result["repair_history"]) == 2

    # 第一次修复后的数据库验证失败
    assert result["repair_history"][0]["validation"]["valid"] is False

    # 第二次修复后的数据库验证通过
    assert result["repair_history"][1]["validation"]["valid"] is True

    assert result["is_valid"] is True

    assert result["success"] is True

    print("\n[PASS] 第一次修复后仍失败，第二次修复后通过。")


# ============================================================
# 测试 5：达到最大修复次数后终止
# ============================================================

def test_max_repair_attempts():

    pipeline = create_pipeline()

    pipeline.max_repair_attempts = 2

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    repair_calls = []

    def repair_sql(**kwargs):
        repair_calls.append(kwargs)

        return {
            "original_sql": kwargs.get("sql"),
            "fixed_sql": """
                SELECT missing_col
                FROM dms_hour_project_t
            """,
            "full_response": "Mock repair response",
            "syntax_validation": {
                "valid": True,
                "errors": [],
            },
            "syntax_valid": True,
            "model": "mock-repair-model",
            "usage": {},
        }

    pipeline.repair_agent.repair_sql = repair_sql

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试最大修复次数",
            validate=True,
            execute=True,
            auto_repair=True,
        )

    print_result("测试 5：最大修复次数限制", result)

    assert result["repair_attempts"] == 2

    assert len(repair_calls) == 2

    assert len(result["repair_history"]) == 2

    assert result["is_valid"] is False

    assert result["success"] is False

    assert result["execution"] is None

    print("\n[PASS] 达到最大修复次数后停止，没有继续调用 Repair Agent。")


# ============================================================
# 测试 6：禁止自动修复
# ============================================================

def test_repair_disabled():

    pipeline = create_pipeline()

    pipeline.agent.generate_sql = mock_generate_sql(INITIAL_SQL)

    repair_calls = []

    def repair_sql(**kwargs):
        repair_calls.append(kwargs)

        return mock_repair_result(FIXED_SQL)()

    pipeline.repair_agent.repair_sql = repair_sql

    with patch(
        "apps.workflow.graph.SQLValidator",
        MockSQLValidator
    ):
        result = pipeline.run(
            question="测试禁止自动修复",
            validate=True,
            execute=False,
            auto_repair=False,
        )

    print_result("测试 6：禁止自动修复", result)

    assert result["repair_attempts"] == 0

    assert len(result["repair_history"]) == 0

    assert len(repair_calls) == 0

    assert result["is_valid"] is False

    assert result["success"] is False

    print("\n[PASS] 禁止自动修复时没有调用 Repair Agent。")


# ============================================================
# 主程序
# ============================================================

if __name__ == "__main__":

    tests = [
        test_repair_success,
        test_repair_empty_sql,
        test_repair_syntax_error,
        test_repair_multiple_attempts,
        test_max_repair_attempts,
        test_repair_disabled,
    ]

    failed = []

    for test in tests:
        try:
            test()
        except Exception as exc:
            failed.append((test.__name__, exc))

            print("\n[FAIL]", test.__name__)
            print(type(exc).__name__, exc)

    print("\n" + "=" * 70)
    print("测试汇总")
    print("=" * 70)

    print("总测试数:", len(tests))
    print("通过数量:", len(tests) - len(failed))
    print("失败数量:", len(failed))

    for name, exc in failed:
        print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    if failed:
        raise SystemExit(1)

    print("\n所有 SQL Repair 工作流测试通过。")