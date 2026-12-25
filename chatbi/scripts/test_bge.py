from sentence_transformers import SentenceTransformer

print("loading model...")
model = SentenceTransformer("BAAI/bge-m3")
print("model loaded")

vec = model.encode("最近30天销售额趋势")
print("vector dim =", len(vec))
