
# -*- coding: utf-8 -*-
"""
ChatBI 测试套件统一执行入口。

执行方式：
    python -m tests.run_all_tests

职责：
    1. 加载项目环境变量。
    2. 检查必要的 DEEPSEEK_API_KEY。
    3. 依次执行七个测试模块。
    4. 支持手工测试模块和 pytest 测试模块。
    5. 检查测试结果并汇总。
    6. 单个模块失败后继续执行后续模块。

执行模式：
    manual：通过 python -m tests.<module_name> 执行。
    pytest：通过 python -m pytest 执行。
"""

import os
import sys
import subprocess

from config.paths import (
    PROJECT_ROOT,
    TESTS_DIR,
    ENV_FILE,
)
from config.environment import load_environment


# ============================================================
# 测试模块配置
# ============================================================

TESTS = [
    {
        "name": "MySQL 服务",
        "module": "test_mysql_service",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "SQL 验证器",
        "module": "test_sql_validator",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "检索服务",
        "module": "test_retrieval",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "LLM 服务",
        "module": "test_llm",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "Text2SQL Agent",
        "module": "test_text2sql_agent",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "SQL 修复 Agent",
        "module": "test_sql_repair_agent",
        "mode": "manual",
        "timeout": 600,
    },
    {
        "name": "完整 Pipeline",
        "module": "test_pipeline",
        "mode": "pytest",
        "timeout": 600,
    },
]


# ============================================================
# 辅助函数
# ============================================================

def _as_text(value) -> str:
    """兼容 bytes 和 str。"""

    if value is None:
        return ""

    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")

    return value


def has_pass_markers(
    returncode: int,
    stdout: str,
    module_name: str,
) -> bool:
    """
    检查手工测试模块是否真正执行并成功结束。

    必须同时满足：
        1. 子进程退出码为 0；
        2. 存在当前模块的开始标记；
        3. 存在当前模块的 PASSED 标记。
    """

    started = (
        f"[TEST-START] {module_name}" in stdout
    )

    passed = (
        f"[TEST-END] {module_name}: PASSED" in stdout
    )

    return returncode == 0 and started and passed


def build_command(
    module_name: str,
    mode: str,
) -> list:
    """根据测试模块类型构建启动命令。"""

    if mode == "manual":
        return [
            sys.executable,
            "-m",
            f"tests.{module_name}",
        ]

    if mode == "pytest":
        test_file = TESTS_DIR / f"{module_name}.py"

        return [
            sys.executable,
            "-m",
            "pytest",
            "-v",
            str(test_file),
        ]

    raise ValueError(
        f"不支持的测试执行模式：{mode}"
    )


def run_test(
    name: str,
    module_name: str,
    mode: str,
    timeout: int,
) -> bool:
    """运行单个测试模块。"""

    print("\n" + "=" * 70)
    print(f"运行测试: {name}")
    print(f"模块名称: tests.{module_name}")
    print(f"执行模式: {mode}")
    print(f"超时时间: {timeout} 秒")
    print("=" * 70, flush=True)

    try:
        command = build_command(
            module_name=module_name,
            mode=mode,
        )

        result = subprocess.run(
            command,
            cwd=str(PROJECT_ROOT),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=timeout,
        )

    except subprocess.TimeoutExpired as exc:
        stdout = _as_text(exc.stdout)
        stderr = _as_text(exc.stderr)

        if stdout:
            print(stdout, end="")

        if stderr:
            print(stderr, file=sys.stderr, end="")

        print(
            f"\n[FAIL] {name} 执行超时，"
            f"超时时间：{timeout} 秒"
        )

        return False

    except Exception as exc:
        print(
            f"\n[FAIL] {name} 启动异常："
            f"{type(exc).__name__}: {exc}"
        )

        return False

    stdout = result.stdout or ""
    stderr = result.stderr or ""

    if stdout:
        print(stdout, end="")

    if stderr:
        print(stderr, file=sys.stderr, end="")

    # --------------------------------------------------------
    # 根据执行模式判断测试结果
    # --------------------------------------------------------

    if mode == "manual":
        success = has_pass_markers(
            returncode=result.returncode,
            stdout=stdout,
            module_name=module_name,
        )

    elif mode == "pytest":
        # pytest 返回码为 0，表示测试收集和执行成功。
        # 如果没有收集到测试，pytest 会返回非零退出码。
        success = result.returncode == 0

    else:
        success = False

    if success:
        print(f"\n[PASS] {name}")
        return True

    print(f"\n[FAIL] {name}")
    print("退出码:", result.returncode)

    if mode == "manual":
        if f"[TEST-START] {module_name}" not in stdout:
            print("未发现当前模块的测试开始标记")

        if f"[TEST-END] {module_name}: PASSED" not in stdout:
            print("未发现当前模块的测试成功结束标记")

    elif mode == "pytest":
        if result.returncode != 0:
            print(
                "pytest 执行失败，请检查上面的测试失败信息。"
            )

    return False


# ============================================================
# 主执行入口
# ============================================================

def main() -> int:
    """执行全部测试模块并汇总结果。"""

    print("=" * 70)
    print("ChatBI 测试套件")
    print("=" * 70)
    print("项目根目录:", PROJECT_ROOT)
    print("环境配置文件:", ENV_FILE)

    # --------------------------------------------------------
    # 1. 加载项目环境变量
    # --------------------------------------------------------

    try:
        load_environment()

    except Exception as exc:
        print(
            "\n[FAIL] 加载环境变量失败："
            f"{type(exc).__name__}: {exc}"
        )
        return 1

    # --------------------------------------------------------
    # 2. 检查 API Key
    # --------------------------------------------------------

    api_key = os.getenv("DEEPSEEK_API_KEY")

    if not api_key or not api_key.strip():
        print("\n[FAIL] 未读取到 DEEPSEEK_API_KEY。")
        print("请检查环境配置文件:", ENV_FILE)
        return 1

    print("\n[OK] DEEPSEEK_API_KEY 已成功加载。")

    # --------------------------------------------------------
    # 3. 执行测试模块
    # --------------------------------------------------------

    results = []

    for test in TESTS:
        name = test["name"]
        module_name = test["module"]
        mode = test["mode"]
        timeout = test["timeout"]

        passed = run_test(
            name=name,
            module_name=module_name,
            mode=mode,
            timeout=timeout,
        )

        results.append((name, passed))

        if not passed:
            print(
                f"\n测试 '{name}' 失败，"
                "继续执行下一个测试模块。"
            )

    # --------------------------------------------------------
    # 4. 汇总测试结果
    # --------------------------------------------------------

    print("\n" + "=" * 70)
    print("测试结果汇总")
    print("=" * 70)

    for name, passed in results:
        status = "通过" if passed else "失败"
        print(f"  {name}: {status}")

    total = len(results)

    passed_count = sum(
        1 for _, passed in results if passed
    )

    failed_count = total - passed_count

    print("-" * 70)
    print("测试总数:", total)
    print("通过数量:", passed_count)
    print("失败数量:", failed_count)

    if failed_count == 0:
        print("\n所有测试通过！")
        return 0

    print("\n部分测试失败，请检查失败项。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())