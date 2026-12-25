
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
        print("loading embedding model...")
        self.model = SentenceTransformer(model_name)

        print("loading faiss index...")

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

        print(f"loaded index records: {len(self.metadata)}")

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


if __name__ == "__main__":
    service = RetrievalService()

    question = "最近30天销售额趋势"
    result = service.search(question, top_k=5)

    print("=" * 80)
    print("QUESTION:")
    print(question)
    print("=" * 80)
    print("RESULT:")
    for item in result:
        print(
            f"[{item['score']:.4f}] "
            f"{item['database']}.{item['table']} "
            f"{item['table_comment']}"
        )