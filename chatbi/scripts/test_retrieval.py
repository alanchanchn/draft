
import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from config.paths import VECTOR_INDEX_FILE, VECTOR_METADATA_FILE

MODEL_NAME = "BAAI/bge-m3"


def main() -> int:
    # 加载 Embedding 模型
    model = SentenceTransformer(MODEL_NAME)

    # 读取 FAISS 索引
    index = faiss.read_index(str(VECTOR_INDEX_FILE))

    # 读取 metadata
    with VECTOR_METADATA_FILE.open("rb") as f:
        metadata = pickle.load(f)

    # 保留原有查询文本
    question = "最近30天销售额趋势"

    # 查询文本向量化
    query_vector = model.encode(
        [question],
        normalize_embeddings=True,
    )
    query_vector = np.array(query_vector, dtype=np.float32)

    # 执行 Top-5 检索
    scores, ids = index.search(query_vector, 5)

    print("\n问题:", question)
    print("\n检索结果:")

    for score, idx in zip(scores[0], ids[0]):
        if idx < 0:
            continue

        table = metadata[idx]
        print(
            f"score={score:.4f} | "
            f"{table['database']}.{table['table']} | "
            f"{table['table_comment']}"
        )

    return 0

# 既可以直接运行，也可以通过模块方式运行
if __name__ == "__main__":
    raise SystemExit(main())
