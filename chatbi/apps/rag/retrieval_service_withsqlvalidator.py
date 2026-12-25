
import pickle
from pathlib import Path

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE


class RetrievalService:
    def __init__(
        self,
        model_name="BAAI/bge-m3",
        index_file=VECTOR_INDEX_FILE,
        metadata_file=VECTOR_METADATA_FILE,
    ):
        self.model = SentenceTransformer(model_name)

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

        print(f"检索服务初始化完成，共 {len(self.metadata)} 张表")

    def search(self, question: str, top_k: int = 5):
        query_vector = self.model.encode(
            [question],
            normalize_embeddings=True,
        )
        query_vector = np.array(query_vector, dtype=np.float32)

        scores, ids = self.index.search(query_vector, top_k)

        results = []
        for score, idx in zip(scores[0], ids[0]):
            if idx < 0:
                continue

            item = self.metadata[idx]
            results.append({
                "score": float(score),
                "database": item.get("database"),
                "table": item.get("table"),
                "table_comment": item.get("table_comment", ""),
                "columns": item.get("columns", []),
            })
        return results

    def build_schema_context(
        self,
        question: str,
        top_k: int = 5,
        include_columns: bool = True,
    ):
        """
        构建 Schema 上下文，同时返回涉及的所有数据库。

        Returns:
            tuple: (schema_context, databases)
        """
        tables = self.search(question=question, top_k=top_k)

        context_list = []
        databases = set()

        for table in tables:
            block = []
            db_name = table.get("database", "")
            table_name = table.get("table", "")
            table_comment = table.get("table_comment", "")

            block.append(f"数据库: {db_name}")
            block.append(f"表名: {table_name}")
            block.append(f"说明: {table_comment}")

            if include_columns and table.get("columns"):
                block.append("字段列表:")
                for col in table["columns"]:
                    col_name = col.get("name", "")
                    col_type = col.get("type", "")
                    col_comment = col.get("comment", "")
                    block.append(f"  - {col_name} ({col_type}) {col_comment}")

            context_list.append("\n".join(block))

            if db_name:
                databases.add(db_name)

        return (
            "\n\n" + ("\n" + "=" * 80 + "\n").join(context_list),
            list(databases),
        )


if __name__ == "__main__":
    service = RetrievalService()
    question = "统计每人项目管理的个数"
    context, databases = service.build_schema_context(question, top_k=5)
    print("涉及数据库:", databases)
    print(context)
