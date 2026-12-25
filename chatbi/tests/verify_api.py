# -*- coding: utf-8 -*-
"""
ChatBI API 验证脚本

验证内容：

1. GET  /health
2. GET  /ready
3. POST /api/v1/chat
4. POST /api/v1/chat/stream
5. POST /api/v1/chat/workflow/stream

节点级 SSE 事件验证：
- start
- node
- complete
- done

运行方式：
    python tests/verify_api.py

前提：
    ChatBI FastAPI 服务已经启动。
"""

import json
import sys
import requests


# ============================================================
# API 配置
# ============================================================

BASE_URL = "http://localhost:8000"

HEALTH_URL = BASE_URL + "/health"
READY_URL = BASE_URL + "/ready"
CHAT_URL = BASE_URL + "/api/v1/chat"
TEXT_STREAM_URL = BASE_URL + "/api/v1/chat/stream"
WORKFLOW_STREAM_URL = BASE_URL + "/api/v1/chat/workflow/stream"

REQUEST_TIMEOUT = (10, 180)


# ============================================================
# 通用辅助函数
# ============================================================

def print_title(title):
    """输出测试标题。"""
    print("\n" + "=" * 60)
    print("测试: " + title)
    print("=" * 60)


def print_payload(payload):
    """输出请求参数。"""
    print(
        "请求:",
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False
        )
    )


def print_result(name, success):
    """输出单项测试结果。"""
    status = "通过" if success else "失败"
    print("{}: {}".format(name, status))


# ============================================================
# 1. 健康检查接口
# ============================================================

def test_health():
    """测试 /health 存活检查接口。"""

    print_title("健康检查接口 /health")

    try:
        resp = requests.get(
            HEALTH_URL,
            timeout=10
        )

        print("状态码:", resp.status_code)
        print("响应:", resp.text)

        if resp.status_code != 200:
            print("健康检查 HTTP 请求失败")
            return False

        result = resp.json()

        if result.get("status") != "UP":
            print("健康检查状态不是 UP")
            return False

        print("健康检查接口测试通过")
        return True

    except Exception as exc:
        print("健康检查请求失败:", exc)
        return False


# ============================================================
# 2. 就绪检查接口
# ============================================================

def test_ready():
    """测试 /ready 就绪检查接口。"""

    print_title("就绪检查接口 /ready")

    try:
        resp = requests.get(
            READY_URL,
            timeout=REQUEST_TIMEOUT
        )

        print("状态码:", resp.status_code)
        print("响应:", resp.text)

        if resp.status_code != 200:
            print("就绪检查 HTTP 请求失败")
            return False

        result = resp.json()

        if result.get("status") != "READY":
            print("就绪检查状态不是 READY")
            return False

        if result.get("workflow") != "langgraph":
            print("工作流类型不是 langgraph")
            return False

        print("就绪检查接口测试通过")
        return True

    except Exception as exc:
        print("就绪检查请求失败:", exc)
        return False


# ============================================================
# 3. 同步 ChatBI 接口
# ============================================================

def test_chat():
    """测试同步 ChatBI 接口。"""

    print_title("同步 ChatBI 接口")

    payload = {
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": False,
        "do_validate": True,
        "auto_repair": False
    }

    print_payload(payload)

    try:
        resp = requests.post(
            CHAT_URL,
            json=payload,
            timeout=REQUEST_TIMEOUT
        )

        print("状态码:", resp.status_code)

        if resp.status_code != 200:
            print("同步接口 HTTP 请求失败")
            print(resp.text[:1000])
            return False

        result = resp.json()

        print(
            "响应:",
            json.dumps(
                result,
                indent=2,
                ensure_ascii=False,
                default=str
            )[:3000]
        )

        if result.get("success") is not True:
            print(
                "同步接口业务执行失败:",
                result.get("error")
            )
            return False

        if not result.get("sql"):
            print("响应中没有生成 SQL")
            return False

        print("同步 ChatBI 接口测试通过")
        return True

    except Exception as exc:
        print("同步接口请求失败:", exc)
        return False


# ============================================================
# 4. 第五章文本流式接口
# ============================================================

def test_stream():
    """
    测试第五章已有的文本流式接口。

    接口：
        POST /api/v1/chat/stream

    该接口输出 SQL 生成阶段的模型文本，
    不属于 LangGraph 节点级 SSE 接口。
    """

    print_title("第五章文本流式接口")

    payload = {
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": False,
        "do_validate": True,
        "auto_repair": False
    }

    print_payload(payload)

    text_chunks = []
    received_done = False

    try:
        with requests.post(
            TEXT_STREAM_URL,
            json=payload,
            stream=True,
            timeout=REQUEST_TIMEOUT
        ) as resp:

            print("状态码:", resp.status_code)
            print(
                "Content-Type:",
                resp.headers.get("Content-Type")
            )

            if resp.status_code != 200:
                print("文本流式接口 HTTP 请求失败")
                print(resp.text[:1000])
                return False

            content_type = resp.headers.get(
                "Content-Type", ""
            )

            if "text/event-stream" not in content_type:
                print("响应类型不是 SSE")
                return False

            resp.encoding = "utf-8"

            for line in resp.iter_lines(
                decode_unicode=True
            ):

                if not line:
                    continue

                if not line.startswith("data: "):
                    continue

                data = line[6:]

                if data == "[DONE]":
                    received_done = True
                    print("收到文本流结束标记")
                    continue

                text_chunks.append(data)

                print(
                    "收到文本片段:",
                    data[:200]
                )

        print("文本片段数量:", len(text_chunks))

        if not received_done:
            print("未收到 [DONE] 结束标记")
            return False

        if not text_chunks:
            print("没有收到 SQL 生成文本")
            return False

        print("第五章文本流式接口测试通过")
        return True

    except Exception as exc:
        print("文本流式接口请求失败:", exc)
        return False


# ============================================================
# 5. 第七章 LangGraph 节点级 SSE 接口
# ============================================================

def test_workflow_stream():
    """
    测试 LangGraph 节点级 SSE 接口。

    接口：
        POST /api/v1/chat/workflow/stream

    必须验证：
        start
        node
        complete
        done
    """

    print_title("LangGraph 节点级流式接口")

    payload = {
        "question": "统计每人项目管理的个数",
        "top_k": 5,
        "execute": False,
        "do_validate": True,
        "auto_repair": True
    }

    print_payload(payload)

    required_events = {
        "start",
        "node",
        "complete",
        "done"
    }

    events = set()

    event_count = 0
    current_event = None

    complete_data = None
    error_data = None

    try:
        with requests.post(
            WORKFLOW_STREAM_URL,
            json=payload,
            stream=True,
            timeout=REQUEST_TIMEOUT
        ) as resp:

            print("状态码:", resp.status_code)
            print(
                "Content-Type:",
                resp.headers.get("Content-Type")
            )

            if resp.status_code != 200:
                print("节点级流式接口 HTTP 请求失败")
                print(resp.text[:1000])
                return False

            content_type = resp.headers.get(
                "Content-Type", ""
            )

            if "text/event-stream" not in content_type:
                print("响应类型不是 SSE")
                return False

            resp.encoding = "utf-8"

            for line in resp.iter_lines(
                decode_unicode=True
            ):

                if not line:
                    current_event = None
                    continue

                if line.startswith("event: "):
                    current_event = line[7:].strip()
                    events.add(current_event)

                elif line.startswith("data: "):

                    raw_data = line[6:]
                    event_count += 1

                    if current_event == "complete":
                        try:
                            complete_data = json.loads(
                                raw_data
                            )
                        except json.JSONDecodeError:
                            print(
                                "complete 事件 JSON 解析失败"
                            )
                            return False

                    elif current_event == "error":
                        try:
                            error_data = json.loads(
                                raw_data
                            )
                        except json.JSONDecodeError:
                            error_data = raw_data

                    elif current_event == "done":
                        if raw_data != "[DONE]":
                            print(
                                "done 事件结束标记不正确:",
                                raw_data
                            )
                            return False

                    print(
                        "收到事件:",
                        current_event,
                        raw_data[:300]
                    )

            print("事件总数:", event_count)
            print("事件类型:", sorted(events))

            # 检查是否收到 error 事件。
            if error_data is not None:
                print("工作流发生异常:", error_data)
                return False

            # 检查必要事件是否全部收到。
            missing = required_events - events

            if missing:
                print("缺少必要事件:", missing)
                return False

            # 检查 complete 事件。
            if not isinstance(complete_data, dict):
                print("没有收到有效的 complete 事件")
                return False

            if complete_data.get("success") is not True:
                print(
                    "工作流未成功:",
                    complete_data.get("error")
                )
                return False

            if not complete_data.get("sql"):
                print("最终结果没有 SQL")
                return False

            print("LangGraph 节点级 SSE 接口测试通过")
            return True

    except Exception as exc:
        print("节点级 SSE 请求失败:", exc)
        return False


# ============================================================
# 6. 主测试入口
# ============================================================

def main():
    """执行全部 API 验证。"""

    print("\nChatBI API 验证开始")
    print("服务地址:", BASE_URL)

    results = []

    results.append(
        ("健康检查接口", test_health())
    )

    results.append(
        ("就绪检查接口", test_ready())
    )

    results.append(
        ("同步 ChatBI 接口", test_chat())
    )

    # 第五章已有的文本流式接口必须保留。
    results.append(
        ("第五章文本流式接口", test_stream())
    )

    # 第七章新增的节点级 SSE 接口。
    results.append(
        ("LangGraph 节点级 SSE 接口", test_workflow_stream())
    )

    print("\n" + "=" * 60)
    print("API 验证汇总")
    print("=" * 60)

    passed = 0

    for name, success in results:
        print_result(name, success)

        if success:
            passed += 1

    total = len(results)

    print("-" * 60)
    print("测试总数:", total)
    print("通过数量:", passed)
    print("失败数量:", total - passed)

    if passed == total:
        print("全部 API 验证通过")
        return 0

    print("部分 API 验证未通过")
    return 1


if __name__ == "__main__":
    sys.exit(main())
