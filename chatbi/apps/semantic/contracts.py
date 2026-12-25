# -*- coding: utf-8 -*-
"""语义层公共数据契约：解析结果、诊断和单次解析上下文。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

SEMANTIC_RESULT_VERSION = "1.0"


@dataclass(frozen=True)
class SemanticDiagnostic:
    """一次语义解析产生的结构化诊断。"""
    code: str
    level: str
    message: str
    source: str = "resolver"

    def to_dict(self) -> Dict[str, str]:
        return asdict(self)


@dataclass
class SemanticHintResult:
    """Resolver 的结构化输出；prompt 是语义参考文本，不是 SQL AST。"""
    question: str
    prompt: str = ""
    metrics: List[str] = field(default_factory=list)
    dimensions: List[str] = field(default_factory=list)
    combination: str = ""
    graph_entities: List[str] = field(default_factory=list)
    graph_paths: List[Dict[str, Any]] = field(default_factory=list)
    time_filters: List[Dict[str, Any]] = field(default_factory=list)
    entity_filters: List[Dict[str, Any]] = field(default_factory=list)
    diagnostics: List[SemanticDiagnostic] = field(default_factory=list)
    version: str = SEMANTIC_RESULT_VERSION

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "question": self.question,
            "prompt": self.prompt,
            "metrics": list(self.metrics),
            "dimensions": list(self.dimensions),
            "combination": self.combination,
            "graph_entities": list(self.graph_entities),
            "graph_paths": list(self.graph_paths),
            "time_filters": list(self.time_filters),
            "entity_filters": list(self.entity_filters),
            "diagnostics": [item.to_dict() for item in self.diagnostics],
        }

    def to_prompt(self) -> str:
        return self.prompt


@dataclass
class SemanticResolutionContext:
    """单次解析的上下文快照；不跨请求共享，不保存对话历史。"""
    question: str
    db_name: Optional[str] = None
    snapshot_version: str = "initial"
    normalized_question: str = ""
    metrics: List[Dict[str, Any]] = field(default_factory=list)
    dimensions: List[Dict[str, Any]] = field(default_factory=list)
    alias_hits: List[Tuple[int, str, str, str]] = field(default_factory=list)
    graph_context: Any = None
    entity_filters: List[Dict[str, Any]] = field(default_factory=list)
    diagnostics: List[SemanticDiagnostic] = field(default_factory=list)
    prompt_parts: List[str] = field(default_factory=list)


__all__ = [
    "SEMANTIC_RESULT_VERSION",
    "SemanticDiagnostic",
    "SemanticHintResult",
    "SemanticResolutionContext",
]
