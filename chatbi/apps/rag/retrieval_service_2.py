# -*- coding: utf-8 -*-

import os
import pickle
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE


class RetrievalService:
    """基于 SentenceTransformer + FAISS 的数据库表结构检索服务。"""

    def __init__(
        self,
        model_name=None,
        index_file=VECTOR_INDEX_FILE,
        metadata_file=VECTOR_METADATA_FILE,
    ):
        # 优先使用构造参数，其次使用环境变量。
        # 两者均未配置时，不回退到某台服务器的个人缓存路径。
        model_path = model_name or os.getenv("EMBEDDING_MODEL_PATH")

        if not model_path:
            raise ValueError(
                "未配置 Embedding 模型目录，请设置 EMBEDDING_MODEL_PATH"
            )

        # 检查本地模型目录
        if not os.path.isdir(model_path):
            raise FileNotFoundError(
                f"Embedding 模型目录不存在: {model_path}"
            )

        # 仅从本地加载模型，不访问 Hugging Face 下载模型
        self.model = SentenceTransformer(
            model_path,
            local_files_only=True,
        )

        # 加载 FAISS 索引和元数据
        index_path = Path(index_file)
        metadata_path = Path(metadata_file)

        if not index_path.is_file():
            raise FileNotFoundError(
                f"FAISS 索引文件不存在: {index_path}"
            )

        if not metadata_path.is_file():
            raise FileNotFoundError(
                f"向量元数据文件不存在: {metadata_path}"
            )

        self.index = faiss.read_index(str(index_path))

        with metadata_path.open("rb") as f:
            self.metadata = pickle.load(f)

        if not isinstance(self.metadata, list):
            raise TypeError(
                "向量元数据格式错误：metadata.pkl 应为列表"
            )

        # FAISS ID 与 metadata 下标必须一一对应。
        if self.index.ntotal != len(self.metadata):
            raise ValueError(
                "FAISS 索引与 metadata 数量不一致："
                f"index.ntotal={self.index.ntotal}, "
                f"metadata_count={len(self.metadata)}"
            )

        print(
            f"检索服务初始化完成，共 {len(self.metadata)} 张表"
        )

    # ============================================================
    # Metadata 辅助方法
    # ============================================================

    @staticmethod
    def _normalize_table_name(table_name: Any) -> str:
        """统一表名格式，用于精确匹配和去重。"""

        if not isinstance(table_name, str):
            return ""

        name = table_name.strip().strip("`")

        if "." in name:
            name = name.split(".")[-1].strip().strip("`")

        return name.lower()

    @staticmethod
    def _metadata_to_result(
        item: Dict[str, Any],
        score: Optional[float],
        retrieval_source: str,
    ) -> Dict[str, Any]:
        """将 metadata 记录转换为统一的检索结果结构。"""

        return {
            "score": (
                float(score)
                if score is not None
                else None
            ),
            "database": item.get("database"),
            "table": item.get("table"),
            "table_comment": item.get("table_comment", ""),
            "columns": item.get("columns", []),
            "retrieval_source": retrieval_source,
        }

    def _find_required_tables(
        self,
        required_tables: Optional[Sequence[str]],
    ) -> List[Dict[str, Any]]:
        """
        从 metadata 中精确查找语义必选来源表。

        这里只接受明确的表名，不根据自然语言猜测表名。

        如果必选表不在 metadata 中，则记录警告并跳过，
        不会构造虚假的表结构。
        """

        if not required_tables:
            return []

        required_names = []

        for table_name in required_tables:
            normalized = self._normalize_table_name(table_name)

            if normalized and normalized not in required_names:
                required_names.append(normalized)

        if not required_names:
            return []

        # 构建 metadata 表名索引。
        # 使用 setdefault，避免同名表存在多个数据库时
        # 静默覆盖后续记录；同名表的情况会在匹配阶段检查。
        metadata_by_table: Dict[str, List[Dict[str, Any]]] = {}

        for item in self.metadata:
            if not isinstance(item, dict):
                continue

            normalized = self._normalize_table_name(
                item.get("table")
            )

            if not normalized:
                continue

            metadata_by_table.setdefault(
                normalized,
                []
            ).append(item)

        results: List[Dict[str, Any]] = []

        for table_name in required_names:
            matched_items = metadata_by_table.get(
                table_name,
                []
            )

            if not matched_items:
                print(
                    "[RetrievalService] "
                    f"语义必选表不在 metadata 中，已跳过: {table_name}"
                )
                continue

            if len(matched_items) > 1:
                logger_message = (
                    "[RetrievalService] "
                    f"语义必选表存在多个 metadata 记录: {table_name}，"
                    "将保留全部匹配记录"
                )
                print(logger_message)

            for item in matched_items:
                results.append(
                    self._metadata_to_result(
                        item=item,
                        score=None,
                        retrieval_source="semantic",
                    )
                )

        return results

    # ============================================================
    # 向量检索
    # ============================================================

    def search(
        self,
        question: str,
        top_k: int = 5,
        required_tables: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        检索与问题相关的表。

        检索结果由两部分组成：

        1. required_tables：
           从 metadata 中精确查找的语义必选来源表。
        2. FAISS Top K：
           根据用户问题向量相似度检索到的相关表。

        两部分合并后按 database + table 去重。

        语义必选表优先保留，不受 FAISS Top K 排名限制。
        """

        if not question or not question.strip():
            raise ValueError("question 不能为空")

        if top_k <= 0:
            raise ValueError("top_k 必须大于 0")

        # 1. 从 metadata 中获取语义必选表。
        semantic_results = self._find_required_tables(
            required_tables
        )

        # 2. 执行 FAISS 向量检索。
        query_vector = self.model.encode(
            [question],
            normalize_embeddings=True,
        )

        query_vector = np.asarray(
            query_vector,
            dtype=np.float32,
        )

        if query_vector.ndim != 2:
            raise ValueError(
                "Embedding 查询向量维度错误："
                f"shape={query_vector.shape}"
            )

        if query_vector.shape[1] != self.index.d:
            raise ValueError(
                "Embedding 维度与 FAISS 索引不一致："
                f"query_dim={query_vector.shape[1]}, "
                f"index_dim={self.index.d}"
            )

        search_k = min(
            top_k,
            self.index.ntotal,
        )

        if search_k > 0:
            scores, ids = self.index.search(
                query_vector,
                search_k,
            )
        else:
            scores = np.empty((1, 0), dtype=np.float32)
            ids = np.empty((1, 0), dtype=np.int64)

        vector_results: List[Dict[str, Any]] = []

        for score, idx in zip(scores[0], ids[0]):
            if idx < 0:
                continue

            if idx >= len(self.metadata):
                continue

            item = self.metadata[idx]

            if not isinstance(item, dict):
                continue

            vector_results.append(
                self._metadata_to_result(
                    item=item,
                    score=float(score),
                    retrieval_source="vector",
                )
            )

        # 3. 合并语义必选表和 FAISS 检索结果。
        #
        # 语义必选表排在前面，确保其进入 Schema Context。
        # 同时保留 FAISS 命中的相似度分数。
        results: List[Dict[str, Any]] = []
        result_index: Dict[tuple, int] = {}

        def make_key(item: Dict[str, Any]) -> tuple:
            return (
                str(item.get("database") or "").strip().lower(),
                self._normalize_table_name(
                    item.get("table")
                ),
            )

        # 先加入语义必选表。
        for item in semantic_results:
            key = make_key(item)

            if not key[1] or key in result_index:
                continue

            result_index[key] = len(results)
            results.append(item)

        # 再加入 FAISS 结果。
        for item in vector_results:
            key = make_key(item)

            if not key[1]:
                continue

            if key in result_index:
                # 如果某张语义必选表也被 FAISS 命中，
                # 保留语义必选表的位置，同时补充真实相似度分数。
                existing_index = result_index[key]
                existing = results[existing_index]

                existing["score"] = item.get("score")
                existing["retrieval_source"] = "semantic+vector"
                continue

            result_index[key] = len(results)
            results.append(item)

        print(
            "[RetrievalService] "
            f"FAISS Top K={search_k}, "
            f"语义必选表={len(semantic_results)}, "
            f"最终返回表数={len(results)}"
        )

        return results

    # ============================================================
    # Schema Context 构建
    # ============================================================

    def build_schema_context(
        self,
        question: str,
        top_k: int = 5,
        include_columns: bool = True,
        tables: Optional[List[Dict[str, Any]]] = None,
    ):
        """
        构建 Schema 上下文，同时返回涉及的所有数据库。

        参数：
            question:
                用户问题。仅在 tables=None 时用于执行检索。

            top_k:
                向量检索数量。仅在 tables=None 时生效。

            include_columns:
                是否包含字段列表。

            tables:
                已经检索完成的表列表。
                如果传入，则直接使用该列表构建上下文，
                不再执行 search()。

        Returns:
            tuple:
                (schema_context, databases)

            databases 已按字符串排序，
            避免 list(set) 顺序不稳定。
        """

        # 兼容原有调用方式：
        # 未传 tables 时，仍然根据 question 执行检索。
        #
        # Agent 新调用方式：
        # 传入已经合并好的 tables，避免重复执行 FAISS 检索。
        if tables is None:
            tables = self.search(
                question=question,
                top_k=top_k,
            )

        context_list = []
        databases = set()

        for table in tables or []:
            if not isinstance(table, dict):
                continue

            block = []

            db_name = table.get("database", "") or ""
            table_name = table.get("table", "") or ""
            table_comment = table.get("table_comment", "") or ""

            block.append(f"数据库: {db_name}")
            block.append(f"表名: {table_name}")
            block.append(f"说明: {table_comment}")

            if include_columns and table.get("columns"):
                block.append("字段列表:")

                for col in table["columns"]:
                    if not isinstance(col, dict):
                        continue

                    col_name = col.get("name", "")
                    col_type = col.get("type", "")
                    col_comment = col.get("comment", "")

                    block.append(
                        f"  - {col_name} "
                        f"({col_type}) "
                        f"{col_comment}"
                    )

            context_list.append(
                "\n".join(block)
            )

            if db_name:
                databases.add(db_name)

        separator = "\n" + "=" * 80 + "\n"

        schema_context = (
            "\n\n" + separator.join(context_list)
            if context_list
            else ""
        )

        return (
            schema_context,
            sorted(databases),
        )


if __name__ == "__main__":
    service = RetrievalService()

    question = "统计每人项目管理的个数"

    context, databases = service.build_schema_context(
        question,
        top_k=5,
    )

    print("涉及数据库:", databases)
    print(context)