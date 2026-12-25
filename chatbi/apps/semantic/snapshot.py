# -*- coding: utf-8 -*-
"""知识快照构建与原子激活基础设施。

本模块不监听文件变化；Watcher 在后续工程化阶段负责触发候选快照构建。
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Mapping

_SNAPSHOT_FIELDS = (
    "metrics", "dimensions", "terms", "relative_time_terms", "combinations",
    "graph_entities", "graph_relations", "graph_rules", "alias_index",
    "_sorted_aliases",
)


@dataclass(frozen=True)
class KnowledgeSnapshot:
    version: str
    created_at: str
    payload: Mapping[str, Any]

    @classmethod
    def from_store(cls, store: Any, version: str = "") -> "KnowledgeSnapshot":
        """从已完整加载的候选 Store 复制一份一致的知识快照。"""
        with store.lock:
            payload = {name: copy.deepcopy(getattr(store, name)) for name in _SNAPSHOT_FIELDS}
            loaded = bool(getattr(store, "_loaded", False))
        if not loaded:
            raise RuntimeError("候选 SemanticStore 尚未完成加载")
        if not version:
            encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            version = hashlib.sha256(encoded).hexdigest()
        return cls(
            version=version,
            created_at=datetime.now(timezone.utc).isoformat(),
            payload=payload,
        )

    def activate(self, store: Any) -> None:
        """在 Store 锁内一次性替换所有知识集合和索引。"""
        missing = [name for name in _SNAPSHOT_FIELDS if name not in self.payload]
        if missing:
            raise ValueError("知识快照缺少字段: " + ", ".join(missing))
        replacement = {name: copy.deepcopy(self.payload[name]) for name in _SNAPSHOT_FIELDS}
        with store.lock:
            for name, value in replacement.items():
                setattr(store, name, value)
            store._loaded = True
            store._snapshot_version = self.version


__all__ = ["KnowledgeSnapshot"]
