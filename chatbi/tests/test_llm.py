
"""
测试 LLM 服务
"""

import os
from pathlib import Path
from config.environment import load_environment

# 使用完整包路径导入，支持模块内部的相对导入
from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
load_environment()

def test_llm():
    """测试 LLM 服务"""

    print("=" * 60)
    print("测试 4: LLM 服务")
    print("=" * 60)

    api_key = os.getenv("DEEPSEEK_API_KEY")
    assert api_key, "未设置 DEEPSEEK_API_KEY"

    try:
        # 注册服务
        LLMServiceFactory.register("deepseek", DeepSeekService)

        # 获取服务
        service = LLMServiceFactory.get_service(
            "deepseek",
            api_key=api_key
        )
        print("LLM 服务初始化成功")

        # 测试对话
        messages = [
            {"role": "user", "content": "请回复 OK"}
        ]

        response = service.chat(messages, max_tokens=10)

        print(f"响应: {response.content}")
        print(f"模型: {response.model}")
        print(f"Token 使用: {response.usage}")

        assert response.content, "LLM 服务返回内容为空"
        print("LLM 服务测试通过")

    except Exception as e:
        print(f"测试失败: {e}")
        raise


def _run_tests() -> bool:
    """按顺序执行当前模块的手工测试，并汇总异常。"""

    tests = [
        ('LLM 服务', test_llm),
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