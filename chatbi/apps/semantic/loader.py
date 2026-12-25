# -*- coding: utf-8 -*-
"""语义层 YAML 加载器与内存索引。

知识目录::

    knowledge/
        metric/*.yaml
        dimension/*.yaml
        term/*.yaml
        combination/*.yaml
        graph/entity/*.yaml
        graph/relation/*.yaml
        graph/rule/*.yaml

加载器只负责读取、校验顶层结构和建立索引。它不访问数据库，也不调用 LLM。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from config.paths import KNOWLEDGE_DIR


logger = logging.getLogger(__name__)


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


def _normalize_entity(raw: Any, kind: str, source: str) -> Optional[Dict[str, Any]]:
    """统一实体名称字段，并把同义词并入 aliases。"""

    if not isinstance(raw, dict):
        logger.warning("[semantic] %s in %s 不是映射，已跳过", kind, source)
        return None

    name = raw.get("name") or raw.get("term") or raw.get("id")
    if not name:
        logger.warning("[semantic] %s in %s 缺少 name/term/id，已跳过", kind, source)
        return None

    entity = dict(raw)
    entity["name"] = str(name)

    aliases: List[str] = [str(a) for a in _as_list(entity.get("aliases")) if a]
    if kind == "term":
        aliases += [str(s) for s in _as_list(entity.get("synonyms")) if s]

    seen = set()
    unique: List[str] = []
    for alias in aliases:
        if alias not in seen:
            seen.add(alias)
            unique.append(alias)
    entity["aliases"] = unique
    entity["_source"] = source
    entity["_kind"] = kind
    return entity


_CONTAINER_KEYS = {
    "metric": ("metrics", "metric"),
    "dimension": ("dimensions", "dimension"),
    "term": ("terms", "term"),
    "combination": ("combinations", "combination"),
}

def _extract_entities(doc: Any, kind: str, source: str) -> List[Dict[str, Any]]:
    """兼容列表、单实体以及 name -> 定义 三种 YAML 组织方式。"""

    results: List[Dict[str, Any]] = []
    if doc is None:
        return results

    if isinstance(doc, list):
        for item in doc:
            entity = _normalize_entity(item, kind, source)
            if entity:
                results.append(entity)
        return results

    if not isinstance(doc, dict):
        logger.warning("[semantic] %s in %s 顶层类型为 %s，已跳过", kind, source, type(doc).__name__)
        return results

    for container_key in _CONTAINER_KEYS[kind]:
        if container_key not in doc:
            continue
        inner = doc.get(container_key)
        if isinstance(inner, list):
            for item in inner:
                entity = _normalize_entity(item, kind, source)
                if entity:
                    results.append(entity)
            return results
        if isinstance(inner, dict):
            for name, value in inner.items():
                if isinstance(value, dict):
                    value = dict(value)
                    value.setdefault("name", name)
                    entity = _normalize_entity(value, kind, source)
                    if entity:
                        results.append(entity)
            return results
        logger.warning(
            "[semantic] %s.%s in %s 不是列表或映射，已跳过",
            kind,
            container_key,
            source,
        )
        return results

    if any(key in doc for key in ("name", "term", "id", "expression", "definition")):
        entity = _normalize_entity(doc, kind, source)
        if entity:
            results.append(entity)
        return results

    for name, value in doc.items():
        if isinstance(value, dict):
            value = dict(value)
            value.setdefault("name", name)
            entity = _normalize_entity(value, kind, source)
            if entity:
                results.append(entity)
    return results


class SemanticStore:
    """语义知识的内存索引。

    alias_index 按别名保存多个 ``(kind, name)``，避免同一词同时属于
    维度和术语时后加载者覆盖先加载者。匹配时按别名长度降序进行，
    已占用的字符区间不再参与更短别名的匹配。
    """

    def __init__(
        self,
        knowledge_root: Optional[Any] = None,
        auto_load: bool = True,
    ):
        self.knowledge_root: Path = (
            Path(knowledge_root) if knowledge_root is not None else KNOWLEDGE_DIR
        )
        self._lock = threading.RLock()

        self.metrics: Dict[str, Dict[str, Any]] = {}
        self.dimensions: Dict[str, Dict[str, Any]] = {}
        self.terms: List[Dict[str, Any]] = []
        self.relative_time_terms: List[Dict[str, Any]] = []
        self.combinations: Dict[str, Dict[str, Any]] = {}

        self.graph_entities: Dict[str, Dict[str, Any]] = {}
        self.graph_relations: List[Dict[str, Any]] = []
        self.graph_rules: List[Dict[str, Any]] = []

        self.alias_index: Dict[str, List[Tuple[str, str]]] = {}
        self._sorted_aliases: List[str] = []
        self._loaded = False
        self._snapshot_version = "initial"

        if auto_load:
            self.reload()

    @property
    def lock(self):
        return self._lock

    def _calculate_snapshot_version(self) -> str:
        """根据当前完整知识集合和索引计算稳定版本摘要。"""
        payload = {
            "metrics": self.metrics,
            "dimensions": self.dimensions,
            "terms": self.terms,
            "relative_time_terms": self.relative_time_terms,
            "combinations": self.combinations,
            "graph_entities": self.graph_entities,
            "graph_relations": self.graph_relations,
            "graph_rules": self.graph_rules,
            "alias_index": self.alias_index,
            "sorted_aliases": self._sorted_aliases,
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, default=str
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    # ------------------------------------------------------------------
    # 加载
    # ------------------------------------------------------------------

    def reload(self) -> None:
        """重新读取全部 YAML。

        该方法用于运维或调试时显式刷新内存中的知识，不启动文件系统监听线程。
        加载期间持有可重入锁，Resolver 的一次完整解析不会看到半套知识。
        """

        with self._lock:
            self.metrics = {}
            self.dimensions = {}
            self.terms = []
            self.relative_time_terms = []
            self.combinations = {}
            self.graph_entities = {}
            self.graph_relations = []
            self.graph_rules = []
            self.alias_index = {}
            self._sorted_aliases = []

            self._load_dir("metric", list_mode=False, store_attr="metrics")
            self._load_dir("dimension", list_mode=False, store_attr="dimensions")
            self._load_dir("term", list_mode=True, store_attr="terms")
            self._load_relative_time_terms()
            self._load_dir("combination", list_mode=False, store_attr="combinations")
            self._load_graph()
            self._build_alias_index()
            self._loaded = True
            self._snapshot_version = self._calculate_snapshot_version()
            logger.info("[semantic] reload 完成: %s", self.stats())

    def _load_relative_time_terms(self) -> None:
        """从 term/time_terms.yaml 读取相对时间范围配置。"""
        path = self.knowledge_root / "term" / "time_terms.yaml"
        if not path.is_file():
            return
        doc = self._safe_yaml(path, "relative time terms")
        raw_items = doc.get("relative_time_terms") or []
        if not isinstance(raw_items, list):
            logger.warning("[semantic] relative_time_terms 必须是列表: %s", path)
            return
        valid = []
        for item in raw_items:
            if not isinstance(item, dict) or not item.get("name") or not item.get("period"):
                logger.warning("[semantic] 忽略无效相对时间配置: %r", item)
                continue
            valid.append(item)
        self.relative_time_terms = valid

    def _load_dir(self, subdir: str, list_mode: bool, store_attr: str) -> None:
        directory = self.knowledge_root / subdir
        if not directory.is_dir():
            logger.info("[semantic] 目录不存在，跳过: %s", directory)
            return

        files = sorted(list(directory.glob("*.yaml")) + list(directory.glob("*.yml")))  # 分类目录只扫描第一层
        if not files:
            logger.info("[semantic] 目录为空: %s", directory)
            return

        for path in files:
            try:
                with open(path, "r", encoding="utf-8") as file:
                    doc = yaml.safe_load(file)
            except Exception as exc:  # noqa: BLE001
                logger.error("[semantic] 解析失败 %s: %s", path, exc)
                continue

            entities = _extract_entities(doc, subdir, path.name)
            target = getattr(self, store_attr)
            for entity in entities:
                if list_mode:
                    target.append(entity)
                else:
                    name = entity["name"]
                    if name in target:
                        logger.warning(
                            "[semantic] 重复 %s '%s' 来自 %s，覆盖前者",
                            subdir,
                            name,
                            path.name,
                        )
                    target[name] = entity

    @staticmethod
    def _glob_graph_files(graph_dir: Path, prefix: str) -> List[Path]:
        files = set()
        for pattern in (prefix + "*.yaml", prefix + "*.yml"):
            files.update(graph_dir.glob(pattern))
        subdir = graph_dir / prefix
        if subdir.is_dir():
            files.update(subdir.glob("*.yaml"))
            files.update(subdir.glob("*.yml"))
        return sorted(files)

    def _load_graph(self) -> None:
        graph_dir = self.knowledge_root / "graph"
        if not graph_dir.is_dir():
            logger.info("[semantic] graph 目录不存在，跳过")
            return

        for path in self._glob_graph_files(graph_dir, "entity"):
            doc = self._safe_yaml(path, "graph entity")
            for entity in (doc or {}).get("entities") or []:
                if isinstance(entity, dict) and entity.get("name"):
                    name = entity["name"]
                    if name in self.graph_entities:
                        logger.warning(
                            "[semantic] graph 实体重复 '%s' 来自 %s，覆盖前者",
                            name,
                            path.name,
                        )
                    self.graph_entities[name] = entity

        for path in self._glob_graph_files(graph_dir, "relation"):
            doc = self._safe_yaml(path, "graph relation")
            for relation in (doc or {}).get("relations") or []:
                if isinstance(relation, dict) and relation.get("name"):
                    self.graph_relations.append(relation)

        for path in self._glob_graph_files(graph_dir, "rule"):
            doc = self._safe_yaml(path, "graph rule")
            for rule in (doc or {}).get("rules") or []:
                if isinstance(rule, dict) and rule.get("id"):
                    self.graph_rules.append(rule)

        logger.info(
            "[semantic] graph 加载完成: entities=%d, relations=%d, rules=%d",
            len(self.graph_entities),
            len(self.graph_relations),
            len(self.graph_rules),
        )

    @staticmethod
    def _safe_yaml(path: Path, label: str) -> Dict[str, Any]:
        try:
            with open(path, "r", encoding="utf-8") as file:
                doc = yaml.safe_load(file)
            return doc if isinstance(doc, dict) else {}
        except Exception as exc:  # noqa: BLE001
            logger.error("[semantic] %s 解析失败 %s: %s", label, path, exc)
            return {}

    # ------------------------------------------------------------------
    # 别名索引与查询
    # ------------------------------------------------------------------

    def _add_alias(self, alias: Any, kind: str, name: str) -> None:
        if alias is None:
            return
        alias = str(alias).strip()
        if not alias:
            return
        bucket = self.alias_index.setdefault(alias, [])
        item = (kind, name)
        if item not in bucket:
            bucket.append(item)

    def _build_alias_index(self) -> None:
        self.alias_index = {}

        for name, metric in self.metrics.items():
            self._add_alias(name, "metric", name)
            self._add_alias(metric.get("label"), "metric", name)
            for alias in metric.get("aliases") or []:
                self._add_alias(alias, "metric", name)
            for time_field in (metric.get("time_fields") or {}).values():
                if not isinstance(time_field, dict):
                    continue
                self._add_alias(time_field.get("label"), "time_field", name)
                for alias in time_field.get("aliases") or []:
                    self._add_alias(alias, "time_field", name)

        for name, dimension in self.dimensions.items():
            self._add_alias(name, "dimension", name)
            self._add_alias(dimension.get("label"), "dimension", name)
            for alias in dimension.get("aliases") or []:
                self._add_alias(alias, "dimension", name)
            for word in (dimension.get("value_aliases") or {}).keys():
                self._add_alias(word, "dimension_value", name)

        for term in self.terms:
            name = term["name"]
            self._add_alias(name, "term", name)
            for alias in term.get("aliases") or []:
                self._add_alias(alias, "term", name)

        for name, entity in self.graph_entities.items():
            self._add_alias(name, "graph_entity", name)
            self._add_alias(entity.get("label"), "graph_entity", name)
            for alias in entity.get("aliases") or []:
                self._add_alias(alias, "graph_entity", name)

        self._sorted_aliases = sorted(self.alias_index.keys(), key=lambda x: (-len(x), x))

    def stats(self) -> Dict[str, int]:
        return {
            "metrics": len(self.metrics),
            "dimensions": len(self.dimensions),
            "terms": len(self.terms),
            "relative_time_terms": len(self.relative_time_terms),
            "combinations": len(self.combinations),
            "graph_entities": len(self.graph_entities),
            "graph_relations": len(self.graph_relations),
            "graph_rules": len(self.graph_rules),
        }

    def info(self) -> Dict[str, Any]:
        return {
            **self.stats(),
            "aliases": len(self.alias_index),
            "knowledge_root": str(self.knowledge_root),
        }

    def get_metric(self, name: str) -> Optional[Dict[str, Any]]:
        return self.metrics.get(name)

    def get_dimension(self, name: str) -> Optional[Dict[str, Any]]:
        return self.dimensions.get(name)

    def get_combination(self, name: str) -> Optional[Dict[str, Any]]:
        return self.combinations.get(name)

    def get_term(self, name: str) -> Optional[Dict[str, Any]]:
        for term in self.terms:
            if term["name"] == name:
                return term
        return None

    def get_by_alias(
        self, alias: str, kind: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        hits = self.alias_index.get(alias) or []
        if kind is not None:
            hits = [hit for hit in hits if hit[0] == kind]
        if len(hits) != 1:
            return None
        hit_kind, name = hits[0]
        if hit_kind == "metric":
            return self.metrics.get(name)
        if hit_kind == "dimension":
            return self.dimensions.get(name)
        if hit_kind == "combination":
            return self.combinations.get(name)
        if hit_kind == "term":
            return self.get_term(name)
        if hit_kind == "graph_entity":
            return self.graph_entities.get(name)
        return None

    def iter_aliases(self) -> List[str]:
        return list(self._sorted_aliases)

    def find_aliases_in(
        self,
        text: str,
        min_len: int = 2,
        kinds: Optional[List[str]] = None,
    ) -> List[Tuple[int, str, str, str]]:
        """无重叠的长别名优先匹配。

        返回 ``(start, alias, kind, name)``，按出现位置升序排列。
        kinds 为空时匹配所有类型；同一位置可返回多个类型的绑定。
        """

        if not text:
            return []

        allowed = set(kinds) if kinds else None
        used = [False] * len(text)
        found: List[Tuple[int, str, str, str]] = []

        for alias in self._sorted_aliases:
            if len(alias) < min_len:
                continue
            bindings = self.alias_index.get(alias) or []
            if allowed is not None:
                bindings = [binding for binding in bindings if binding[0] in allowed]
            if not bindings:
                continue

            start = 0
            while True:
                index = text.find(alias, start)
                if index < 0:
                    break
                end = index + len(alias)
                if not any(used[index:end]):
                    for position in range(index, end):
                        used[position] = True
                    for kind, name in bindings:
                        found.append((index, alias, kind, name))
                start = index + len(alias)

        found.sort(key=lambda item: (item[0], -len(item[1])))
        return found

    def _find_by_kind(self, text: str, kind: str) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        seen = set()
        for _, _, hit_kind, name in self.find_aliases_in(text, kinds=[kind]):
            if hit_kind != kind or name in seen:
                continue
            seen.add(name)
            entity = self.metrics.get(name) if kind == "metric" else self.dimensions.get(name)
            if entity:
                results.append(entity)
        return results

    def find_metrics(self, text: str) -> List[Dict[str, Any]]:
        """返回问题中命中的指标，按问题中出现顺序去重。"""

        return self._find_by_kind(text, "metric")

    def find_dimensions(self, text: str) -> List[Dict[str, Any]]:
        """返回问题中命中的维度，按问题中出现顺序去重。"""

        return self._find_by_kind(text, "dimension")

    def normalize_terms(self, text: str) -> str:
        """把普通术语的同义词替换为标准词，仅用于匹配阶段。

        带 maps_to 的时间术语不做词面替换，避免“投产上线”被改写成“上线”。
        """

        if not text:
            return text
        pairs: List[Tuple[str, str]] = []
        for term in self.terms:
            if term.get("maps_to"):
                continue
            canonical = term["name"]
            for synonym in term.get("aliases") or []:
                if synonym and synonym != canonical:
                    pairs.append((str(synonym), canonical))
        pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
        for synonym, canonical in pairs:
            if synonym in text:
                text = text.replace(synonym, canonical)
        return text


semantic_store = SemanticStore()


def get_semantic_store() -> SemanticStore:
    return semantic_store


__all__ = [
    "SemanticStore",
    "get_semantic_store",
    "semantic_store",
]