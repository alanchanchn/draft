
# -*- coding: utf-8 -*-
"""线程安全的进程内会话存储。

生产环境采用多进程部署时，应将本模块替换为 Redis、
数据库等跨进程共享存储。

注意：
1. 同步 Chat 和异步 SSE 共用同一把会话锁。
2. 会话详情读取和会话删除也必须遵循会话锁约定。
3. clear() 是底层删除原语，调用方必须先取得 session_lock()。
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid

from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Turn:
    """一次用户提问及其处理结果。"""

    turn_id: int
    question: str
    rewritten_question: str = ""
    intent: str = "QUERY"

    sql: Optional[str] = None
    sql_valid: Optional[bool] = None

    result_columns: List[str] = field(default_factory=list)
    result_data: List[List[Any]] = field(default_factory=list)

    chart: Optional[Dict[str, Any]] = None
    analysis: Optional[Any] = None
    response: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    created_at: float = field(default_factory=time.time)
    status: str = "pending"

    def to_dict(self) -> Dict[str, Any]:
        """将轮次对象转换为字典。"""
        return asdict(self)


@dataclass
class Conversation:
    """一个会话及其历史轮次。"""

    session_id: str
    turns: List[Turn] = field(default_factory=list)

    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    next_turn: int = 1
    title: str = "新会话"

    @property
    def last_turn(self) -> Optional[Turn]:
        """返回最近一轮；没有轮次时返回 None。"""
        return self.turns[-1] if self.turns else None

    def to_dict(self) -> Dict[str, Any]:
        """将会话及其全部轮次转换为字典。"""
        return {
            "session_id": self.session_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "turns": [turn.to_dict() for turn in self.turns],
        }


class SessionManager:
    """线程安全的进程内会话管理器。"""

    def __init__(
        self,
        max_turns: int = 20,
        ttl_seconds: int = 3600,
        lock_timeout_seconds: float = 30.0,
    ):
        if max_turns < 1 or ttl_seconds < 1:
            raise ValueError("max_turns 和 ttl_seconds 必须为正整数")

        if lock_timeout_seconds <= 0:
            raise ValueError("lock_timeout_seconds 必须大于 0")

        self.max_turns = max_turns
        self.ttl_seconds = ttl_seconds
        self.lock_timeout_seconds = float(lock_timeout_seconds)

        # session_id -> Conversation
        self._sessions: Dict[str, Conversation] = {}

        # session_id -> threading.Lock
        # 同步接口和异步接口共用同一把锁。
        self._locks: Dict[str, threading.Lock] = {}

        # session_id -> 锁使用者数量
        #
        # 同时统计：
        # 1. 当前已经取得锁的请求；
        # 2. 已登记但仍在等待锁的请求。
        #
        # 不能仅依赖 Lock.locked() 判断会话是否正在使用，
        # 因为 locked() 无法识别尚未取得锁的等待者。
        self._lock_users: Dict[str, int] = {}

        # 保护会话、锁对象和锁使用者计数。
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _gc_locked(self) -> None:
        """清理已经过期且当前没有锁使用者的会话。

        调用本方法时必须已经持有 self._lock。
        """

        now = time.time()
        expired = []

        for session_id, conversation in self._sessions.items():
            lock = self._locks.get(session_id)

            # 正在处理或正在等待会话锁的请求不能被清理。
            if self._lock_users.get(session_id, 0) > 0:
                continue

            # 兼容锁对象已被占用但使用者登记尚未完成的情况。
            if lock is not None and lock.locked():
                continue

            if now - conversation.updated_at > self.ttl_seconds:
                expired.append(session_id)

        for session_id in expired:
            self._sessions.pop(session_id, None)
            self._locks.pop(session_id, None)

    def _get_lock_and_register(
        self,
        session_id: str,
    ) -> threading.Lock:
        """取得会话锁对象，并登记一个锁使用者。

        调用本方法时必须已经持有 self._lock。
        """

        lock = self._locks.get(session_id)
        conversation = self._sessions.get(session_id)

        if lock is None or conversation is None:
            raise KeyError("会话不存在或已过期")

        self._lock_users[session_id] = (
            self._lock_users.get(session_id, 0) + 1
        )

        conversation.updated_at = time.time()

        return lock

    def _unregister_lock_user(self, session_id: str) -> None:
        """注销一个锁使用者。

        调用本方法时必须已经持有 self._lock。
        """

        remaining = self._lock_users.get(session_id, 0) - 1

        if remaining > 0:
            self._lock_users[session_id] = remaining
        else:
            self._lock_users.pop(session_id, None)

    def _trim(self, conversation: Conversation) -> None:
        """限制单个会话保留的历史轮次数量。"""

        if len(conversation.turns) > self.max_turns:
            conversation.turns = conversation.turns[-self.max_turns:]

    # ------------------------------------------------------------------
    # 会话创建与读取
    # ------------------------------------------------------------------

    def create_session(self) -> Conversation:
        """创建一个新的会话。"""

        with self._lock:
            self._gc_locked()

            session_id = "session_" + uuid.uuid4().hex

            conversation = Conversation(session_id=session_id)

            self._sessions[session_id] = conversation
            self._locks[session_id] = threading.Lock()

            return conversation

    def get(self, session_id: str) -> Optional[Conversation]:
        """获取会话。

        注意：返回的是进程内会话对象，不是独立副本。
        如果调用方需要读取完整轮次快照，应在 session_lock()
        保护范围内调用 to_dict()。
        """

        with self._lock:
            self._gc_locked()

            conversation = self._sessions.get(session_id)

            if conversation is not None:
                conversation.updated_at = time.time()

            return conversation

    def get_or_create(
        self,
        session_id: Optional[str],
    ) -> Conversation:
        """获取已有会话；未提供 session_id 时创建新会话。

        如果客户端提供了未知或已经过期的 session_id，
        不会静默创建新会话，避免请求错误地进入其他会话。
        """

        with self._lock:
            self._gc_locked()

            if session_id:
                conversation = self._sessions.get(session_id)

                if conversation is not None:
                    conversation.updated_at = time.time()
                    return conversation

                raise KeyError("会话不存在或已过期，请创建新会话")

            return self.create_session()

    # ------------------------------------------------------------------
    # 会话锁
    # ------------------------------------------------------------------

    @contextmanager
    def session_lock(self, session_id: str):
        """同步接口使用的会话互斥锁。

        最多等待 lock_timeout_seconds 秒。
        超时抛出 TimeoutError。

        锁使用者在等待前就会登记，避免 TTL 清理删除
        正在等待锁的会话。
        """

        with self._lock:
            # 在登记锁使用者、刷新 updated_at 之前先执行 TTL 清理。
            # 否则一个尚未被其他操作清理的过期会话，可能仅因请求
            # 获取锁而被刷新时间，形成“过期会话复活”。
            self._gc_locked()
            lock = self._get_lock_and_register(session_id)

        acquired = False

        try:
            acquired = lock.acquire(
                timeout=self.lock_timeout_seconds
            )

            if not acquired:
                raise TimeoutError("等待会话锁超时，请稍后重试")

            with self._lock:
                # 等待期间可能发生会话删除。
                # 必须确认当前锁对象仍然属于该会话。
                if (
                    self._locks.get(session_id) is not lock
                    or session_id not in self._sessions
                ):
                    raise KeyError("会话不存在或已过期")

                self._sessions[session_id].updated_at = time.time()

            yield

        finally:
            if acquired:
                lock.release()

            with self._lock:
                self._unregister_lock_user(session_id)

    @asynccontextmanager
    async def async_session_lock(self, session_id: str):
        """异步 SSE 接口使用的会话互斥锁。

        与 session_lock() 共用同一把 threading.Lock。

        采用非阻塞轮询方式等待锁，不会在事件循环中执行
        阻塞式 acquire()。

        最多等待 lock_timeout_seconds 秒。
        超时抛出 TimeoutError。

        任务取消或生成器提前退出时，finally 仍会执行，
        负责释放已取得的锁并注销锁使用者。
        """

        with self._lock:
            # 同步接口相同：先清理过期会话，再登记等待者。
            self._gc_locked()
            lock = self._get_lock_and_register(session_id)

        acquired = False

        try:
            deadline = (
                time.monotonic() + self.lock_timeout_seconds
            )

            while not lock.acquire(blocking=False):
                remaining = deadline - time.monotonic()

                if remaining <= 0:
                    raise TimeoutError(
                        "等待会话锁超时，请稍后重试"
                    )

                # 最长等待 10 毫秒，并根据剩余时间调整。
                await asyncio.sleep(min(0.01, remaining))

            acquired = True

            with self._lock:
                if (
                    self._locks.get(session_id) is not lock
                    or session_id not in self._sessions
                ):
                    raise KeyError("会话不存在或已过期")

                self._sessions[session_id].updated_at = time.time()

            yield

        finally:
            if acquired:
                lock.release()

            with self._lock:
                self._unregister_lock_user(session_id)

    # ------------------------------------------------------------------
    # 轮次管理
    # ------------------------------------------------------------------

    def reserve_turn(
        self,
        session_id: str,
        question: str,
    ) -> Turn:
        """为会话预留一个新的轮次。

        分配单调递增的 turn_id，并将轮次初始状态设置为 pending。

        正常情况下，API 层应在取得对应 session_lock() 后调用。
        """

        with self._lock:
            conversation = self._sessions.get(session_id)

            if conversation is None:
                raise KeyError("会话不存在或已过期")

            turn = Turn(
                turn_id=conversation.next_turn,
                question=question,
            )

            conversation.next_turn += 1
            conversation.turns.append(turn)

            # 首轮问题作为会话标题。
            if conversation.title == "新会话":
                conversation.title = question[:40]

            conversation.updated_at = time.time()

            self._trim(conversation)

            return turn

    def update_turn(
        self,
        session_id: str,
        turn_id: int,
        **fields: Any,
    ) -> None:
        """更新指定轮次。

        只更新 Turn 定义中允许修改的字段。
        turn_id 和 created_at 不允许被覆盖。

        无论调用方传入多少行结果，存储层最终都会
        将 result_data 限制为最多 100 行。
        """

        if "status" in fields and fields["status"] not in {
            "pending", "completed", "failed"
        }:
            raise ValueError(
                "Turn.status 只能是 pending、completed 或 failed"
            )

        with self._lock:
            conversation = self._sessions.get(session_id)

            if conversation is None:
                raise KeyError("会话不存在或已过期")

            target = next(
                (
                    turn
                    for turn in conversation.turns
                    if turn.turn_id == turn_id
                ),
                None,
            )

            if target is None:
                raise KeyError(f"轮次不存在: {turn_id}")

            allowed_fields = (
                set(Turn.__dataclass_fields__)
                - {"turn_id", "created_at"}
            )

            for key, value in fields.items():
                if key in allowed_fields:
                    setattr(target, key, value)

            # 存储层兜底裁剪结果数据。
            target.result_data = self._normalize_result_data(
                target.result_columns,
                target.result_data,
            )

            conversation.updated_at = time.time()

    @staticmethod
    def _normalize_result_data(
        columns: Optional[List[str]],
        rows: Optional[List[Any]],
        max_rows: int = 100,
    ) -> List[List[Any]]:
        """统一结果行格式，并限制最多保留 max_rows 行。

        支持：
        1. 字典行：按照 columns 的顺序提取字段；
        2. 列表或元组行：转换为列表；
        3. 其他类型：包装为单列数据。
        """

        column_names = list(columns or [])
        normalized = []

        for row in (rows or [])[:max(0, int(max_rows))]:
            if isinstance(row, dict):
                if column_names:
                    normalized.append(
                        [row.get(name) for name in column_names]
                    )
                else:
                    normalized.append(list(row.values()))

            elif isinstance(row, (list, tuple)):
                normalized.append(list(row))

            else:
                normalized.append([row])

        return normalized

    # ------------------------------------------------------------------
    # 会话删除与列表
    # ------------------------------------------------------------------

    def clear(self, session_id: str) -> bool:
        """删除指定会话。

        这是底层删除原语，不负责等待会话锁。

        调用方必须先取得 session_lock(session_id)，
        再调用本方法。不要在未取得会话锁时直接删除
        正在被请求使用的会话。
        """

        with self._lock:
            existed = session_id in self._sessions

            self._sessions.pop(session_id, None)
            self._locks.pop(session_id, None)

            # 不主动清除 _lock_users。
            # 已登记的锁使用者需要在各自 finally 中注销，
            # 避免破坏仍在退出的上下文清理流程。

            return existed

    def list_sessions(self) -> List[Dict[str, Any]]:
        """列出当前进程中的会话摘要。

        按最近更新时间倒序排列。
        """

        with self._lock:
            self._gc_locked()

            return [
                {
                    "session_id": conversation.session_id,
                    "title": conversation.title,
                    "created_at": conversation.created_at,
                    "updated_at": conversation.updated_at,
                    "turn_count": len(conversation.turns),
                }
                for conversation in sorted(
                    self._sessions.values(),
                    key=lambda item: item.updated_at,
                    reverse=True,
                )
            ]

    # ------------------------------------------------------------------
    # 统计信息
    # ------------------------------------------------------------------

    def stats(self) -> Dict[str, int]:
        """返回当前进程中的会话数量和轮次数量。"""

        with self._lock:
            self._gc_locked()

            return {
                "session_count": len(self._sessions),
                "turn_count": sum(
                    len(conversation.turns)
                    for conversation in self._sessions.values()
                ),
            }


# 模块级单例。
# API 路由和其他业务组件应复用该实例，
# 不要在不同模块中重复创建 SessionManager。
session_manager = SessionManager()