# -*- coding: utf-8 -*-
"""ChatBI 语义层：指标、维度、业务术语、组合规则与领域图谱。

对外提供 SemanticStore（知识加载与索引）和 SemanticResolver（语义提示生成）。
"""

from .loader import SemanticStore, get_semantic_store, semantic_store
from .resolver import SemanticResolver, get_semantic_resolver
from .contracts import (
    SemanticHintResult,
    SemanticDiagnostic,
    SemanticResolutionContext,
)

__all__ = [
    "SemanticStore",
    "SemanticResolver",
    "SemanticHintResult",
    "SemanticDiagnostic",
    "SemanticResolutionContext",
    "get_semantic_store",
    "get_semantic_resolver",
    "semantic_store",
]