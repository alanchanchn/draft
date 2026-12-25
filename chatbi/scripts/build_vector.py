
import json
import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import (
    SCHEMA_FILE,
    VECTOR_DIR,
    VECTOR_INDEX_FILE,
    VECTOR_METADATA_FILE,
)

MODEL_NAME = "BAAI/bge-m3"


def build_document(item: dict) -> str:
    lines = [
        f"数据库：{item.get('database', '')}",
        f"表名：{item.get('table', '')}",
        f"说明：{item.get('table_comment', '')}",
    ]
    for col in item.get("columns", []):
        lines.append(
            f"字段：{col.get('name', '')} | "
            f"类型：{col.get('type', '')} | "
            f"说明：{col.get('comment', '')}"
        )
    return "\n".join(lines)


def main():
    print(f"加载 Embedding 模型：{MODEL_NAME}")
    model = SentenceTransformer(MODEL_NAME)

    with open(SCHEMA_FILE, "r", encoding="utf-8") as f:
        schemas = json.load(f)

    documents = []
    metadata = []

    for item in schemas:
        documents.append(build_document(item))
        metadata.append({
            "database": item["database"],
            "table": item["table"],
            "table_comment": item.get("table_comment", ""),
            "columns": item.get("columns", []),
        })

    print(f"开始向量化，共 {len(documents)} 张表")
    vectors = model.encode(
        documents,
        normalize_embeddings=True,
        show_progress_bar=True,
    )
    vectors = np.array(vectors, dtype=np.float32)

    dimension = vectors.shape[1]
    print(f"向量维度：{dimension}")

    # normalize_embeddings=True + IndexFlatIP 等价于余弦相似度
    index = faiss.IndexFlatIP(dimension)
    index.add(vectors)

    # 写入前创建向量目录
    VECTOR_DIR.mkdir(parents=True, exist_ok=True)

    # 保存 FAISS 索引
    faiss.write_index(index, str(VECTOR_INDEX_FILE))

    # 保存 metadata
    with VECTOR_METADATA_FILE.open("wb") as f:
        pickle.dump(metadata, f)

    print("构建完成")
    print("索引文件：", VECTOR_INDEX_FILE)
    print("元数据文件：", VECTOR_METADATA_FILE)


if __name__ == "__main__":
    main()
