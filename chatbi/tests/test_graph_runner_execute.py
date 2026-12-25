
# -*- coding: utf-8 -*-
"""
ChatBI GraphRunner SQL 执行测试

测试内容：
1. 通过 GraphRunner 生成 SQL。
2. 对生成的 SQL 进行校验。
3. 校验失败时执行自动修复。
4. 校验通过且 execute=True 时执行 SQL。
5. 检查最终执行结果。

注意：
本测试会连接实际数据库并执行生成的 SQL。
请使用测试数据库或具有只读权限的数据库账号。
"""

import os
import json
import argparse
import logging

from apps.workflow.graph_runner import ChatBIGraphRunner


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

logger = logging.getLogger(__name__)


def print_result(result):
    """格式化输出测试结果。"""

    print("\n" + "=" * 70)
    print("ChatBI GraphRunner 测试结果")
    print("=" * 70)

    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
            default=str
        )
    )

    print("=" * 70)


def main() -> int:
    """执行 GraphRunner SQL 生成、校验和执行测试。"""

    parser = argparse.ArgumentParser(
        description="ChatBI GraphRunner SQL 执行测试"
    )

    parser.add_argument(
        "--question",
        type=str,
        required=True,
        help="Text2SQL 测试问题"
    )

    parser.add_argument(
        "--db-name",
        type=str,
        default=None,
        help="指定数据库名称，不指定则使用默认数据库"
    )

    parser.add_argument(
        "--db-config-name",
        type=str,
        default=None,
        help="指定数据库连接配置名称"
    )

    parser.add_argument(
        "--execute",
        action="store_true",
        help="执行生成的 SQL；不指定时只生成和校验 SQL"
    )

    parser.add_argument(
        "--max-repair-attempts",
        type=int,
        default=3,
        help="最大 SQL 修复次数"
    )

    args = parser.parse_args()

    # 不使用占位 API Key。
    # 如果没有配置，应该由 LLM 服务初始化阶段明确报错。
    if not os.getenv("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "未检测到 DEEPSEEK_API_KEY，请先配置 DeepSeek API Key。"
        )

    logger.info("初始化 ChatBIGraphRunner...")

    runner = ChatBIGraphRunner(
        top_k=5,
        auto_repair=True,
        max_repair_attempts=args.max_repair_attempts,
        db_config_name=args.db_config_name
    )

    logger.info("开始执行测试...")
    logger.info("测试问题：%s", args.question)
    logger.info("是否执行 SQL：%s", args.execute)
    logger.info("最大修复次数：%s", args.max_repair_attempts)

    result = runner.run(
        question=args.question,
        execute=args.execute,
        do_validate=True,
        db_name=args.db_name,
        db_config_name=args.db_config_name
    )

    print_result(result)

    # --------------------------------------------------
    # 一、检查基础返回结构
    # --------------------------------------------------

    required_fields = [
        "question",
        "success",
        "sql",
        "validation",
        "validation_status",
        "is_valid",
        "execution",
        "repair_attempts",
        "repair_history",
        "current_step",
        "error"
    ]

    missing_fields = [
        field
        for field in required_fields
        if field not in result
    ]

    assert not missing_fields, (
        "返回结果缺少字段：{}".format(missing_fields)
    )

    assert result["question"] == args.question

    assert isinstance(result["sql"], str), (
        "sql 字段应为字符串"
    )

    assert isinstance(result["repair_attempts"], int), (
        "repair_attempts 字段应为整数"
    )

    assert isinstance(result["repair_history"], list), (
        "repair_history 字段应为列表"
    )

    assert result["repair_attempts"] <= args.max_repair_attempts, (
        "实际修复次数超过最大修复次数"
    )

    logger.info("基础返回结构检查通过")

    # --------------------------------------------------
    # 二、检查 SQL 生成结果
    # --------------------------------------------------

    if not result["sql"].strip():
        raise AssertionError("未生成有效 SQL，无法继续执行测试")

    logger.info("SQL 生成检查通过")

    # --------------------------------------------------
    # 三、检查 SQL 校验结果
    # --------------------------------------------------

    assert result["validation_status"] != "skipped", (
        "本测试要求执行 SQL 校验，但校验状态为 skipped"
    )

    if result["is_valid"] is not True:
        logger.error("SQL 校验未通过，不能执行 SQL")
        logger.error("validation_status=%s", result["validation_status"])
        logger.error("validation=%s", result["validation"])

        assert result["execution"] is None, (
            "SQL 校验未通过，但返回了执行结果"
        )

        raise AssertionError(
            "SQL 最终校验未通过，未能完成 SQL 执行测试"
        )

    logger.info("SQL 校验通过")

    # --------------------------------------------------
    # 四、检查 SQL 执行结果
    # --------------------------------------------------

    if args.execute:
        assert result["execution"] is not None, (
            "execute=True，但没有返回 execution"
        )

        assert result["current_step"] == "execute", (
            "execute=True 且 SQL 校验通过，但未进入 execute_sql_node"
        )

        execution = result["execution"]

        assert isinstance(execution, dict), (
            "execution 应为字典类型"
        )

        assert "success" in execution, (
            "execution 缺少 success 字段"
        )

        if execution["success"] is not True:
            logger.error("SQL 执行失败")
            logger.error("execution=%s", execution)

            raise AssertionError(
                "SQL 校验通过，但数据库执行失败"
            )

        logger.info("SQL 执行成功")

    else:
        assert result["execution"] is None, (
            "execute=False，不应返回 SQL 执行结果"
        )

        assert result["current_step"] == "validate", (
            "execute=False 且 SQL 校验通过时，"
            "当前步骤应为 validate"
        )

        logger.info("SQL 未执行，符合 execute=False 的预期")

    # --------------------------------------------------
    # 五、最终测试结果
    # --------------------------------------------------

    print("\n" + "=" * 70)

    if args.execute:
        print("测试通过：SQL 生成、校验及数据库执行流程正常")
    else:
        print("测试通过：SQL 生成及校验流程正常，未执行 SQL")

    print("=" * 70)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
