# 第1篇：**ChatBI 项目环境搭建与基础工程初始化**

**本章目标**：在一台操作系统是 CentOS 7.9 机器上完成 Python 3.10、pip、虚拟环境、目录结构和基础依赖安装，并验证向量化与相似度计算能力，为后续 LLM 接入、数据接入、Agent、Text2SQL 和洞察分析提供运行基础。
**适用范围**：如果你有多台机器均可按本章执行；示例 IP、主机名和用户需按实际环境替换。
**前置条件**：具备 sudo 权限；机器可访问 PyPI 和 Hugging Face，或已配置内网镜像/代理；磁盘建议预留 10GB 以上，`sentence-transformers` 和 `torch` 占用较大。
**说明**：CentOS 7.9 已停止维护，本章配置适用于教学、内网测试和原型验证。生产环境建议使用更新的操作系统或容器化部署，避免旧 glibc 与新版 Python 包不兼容。

## 1. 服务器环境

本章使用一台机器，后续章节如无特别说明，需保持 Python 版本、虚拟环境路径和依赖版本一致。

| 主机名     | IP           | 用途        | 备注                |
| :--------- | :----------- | :---------- | :------------------ |
| bd-node-04 | 192.168.1.63 | ChatBI 节点 | 示例 IP，按实际替换 |

操作系统：

```
CentOS 7.9
```

说明：如果是多台机器建议使用同一普通用户（如 `opsadm`）运行应用和虚拟环境，不要使用 root 运行 Python 应用。root 仅用于安装系统包。

## 2. 准备 Python 3.10 和 pip3

如果有多台机器都需要操作。本章不展开 Python 3.10 的编译安装过程，默认系统已按企业软件源或运维规范预装 Python 3.10；本章只验证安装结果并配置 pip。若尚未安装 Python 3.10，请先完成系统级安装，再继续本章。若系统默认 `python3` 不是 3.10，请使用实际路径（如 `/usr/local/bin/python3.10`）或将 3.10 加入 PATH。

切换到 root 用户安装系统组件：

```bash
sudo su -
```

安装编译工具和常用工具：

```bash
yum install -y gcc gcc-c++ make

# tree 非必需，便于查看目录；未安装可用 find 替代
yum install -y tree
```

退出 root，回到普通用户：

```bash
exit
```

验证 Python、pip 和 gcc：

```bash
python3 --version
pip3 --version
gcc --version | head -1
```

示例输出如下。版本号可能因实际安装不同而变化，不要求与示例完全一致，但 Python 必须为 3.10.x。

```bash
[opsadm@bd-node-04 tmp]$ python3 --version
Python 3.10.13

[opsadm@bd-node-04 tmp]$ pip3 --version
pip 26.1.2 from /home/opsadm/.local/lib/python3.10/site-packages/pip (python 3.10)

[opsadm@bd-node-04 tmp]$ gcc --version | head -1
gcc (GCC) 4.8.5 20150623 (Red Hat 4.8.5-44)
```

说明：`pip3` 指向用户目录下的 pip 时，后续在虚拟环境中应使用 `pip`，不要混用系统 `pip3`。虚拟环境激活后，`python` 和 `pip` 应指向 `/data/chatbi/venv`。

## 3. 创建目录结构

如果有多台机器都需要操作。目录用于存放应用代码、日志、配置、知识资产和向量数据。其中有些目录在初期不一定用得到。

```bash
mkdir -p /data/chatbi/{logs,vector,config,scripts}
mkdir -p /data/chatbi/apps/api
mkdir -p /data/chatbi/apps/agent
mkdir -p /data/chatbi/apps/rag
mkdir -p /data/chatbi/apps/service
mkdir -p /data/chatbi/knowledge/schema
mkdir -p /data/chatbi/knowledge/metric
mkdir -p /data/chatbi/knowledge/sql_case
```

查看目录：

```bash
tree -L 2 /data/chatbi
```

如果未安装 `tree`，可使用：

```bash
find /data/chatbi -maxdepth 2 -type d | sort
```

目录用途说明：

| 目录                              | 用途                                 |
| :-------------------------------- | :----------------------------------- |
| `/data/chatbi/logs`               | 应用日志、测试日志                   |
| `/data/chatbi/vector`             | 本地向量索引或缓存文件               |
| `/data/chatbi/config`             | 配置文件，后续存放模型、数据源等配置 |
| `/data/chatbi/scripts`            | 启动、测试、初始化脚本               |
| `/data/chatbi/apps/api`           | API 服务代码                         |
| `/data/chatbi/apps/agent`         | Agent 编排代码                       |
| `/data/chatbi/apps/rag`           | 知识检索与 RAG 代码                  |
| `/data/chatbi/apps/service`       | 公共服务和业务服务代码               |
| `/data/chatbi/knowledge/schema`   | Schema 知识资产                      |
| `/data/chatbi/knowledge/metric`   | 指标知识资产                         |
| `/data/chatbi/knowledge/sql_case` | SQL 案例                             |

说明：本章只创建目录，不要求目录内已有文件。后续章节会逐步填充。生产环境需考虑目录权限、日志轮转和备份。

## 4. 创建虚拟环境并安装基础依赖

### 4.1 创建虚拟环境

如果有多台机器都需要操作。使用 `opsadm` 等普通用户执行，不要使用 root。

```bash
cd /data/chatbi
# 下面命令等于 python3 -m venv /data/chatbi/venv
python3 -m venv venv

source venv/bin/activate
```

激活后提示符应出现 `(venv)`。验证：

```
python -V
pip -V
```

示例：

```bash
(venv) [opsadm@bd-node-04 chatbi]$ python -V
Python 3.10.13

(venv) [opsadm@bd-node-04 chatbi]$ pip -V
pip 26.x from /data/chatbi/venv/lib/python3.10/site-packages/pip (python 3.10)
```

说明：`source venv/bin/activate` 只在当前 shell 生效，重新登录后需重新激活。退出虚拟环境使用 `deactivate`。如果 `python3 -m venv` 报 `ensurepip is not available`，说明 Python 安装缺少 ensurepip，需要重新编译 Python 时加 `--with-ensurepip=install`，或安装对应 venv 组件。

### 4.2 升级 pip、setuptools 和 wheel

```bash
pip install -U pip setuptools wheel
```

说明：pip 版本会随时间变化，不要求与示例一致。后续如遇包解析问题，可适当降级 pip，但优先保持虚拟环境内 pip 为较新版本。

### 4.3 安装 gcc-c++

如果安装 pandas 等包含 C/C++ 扩展的包失败，通常是缺少 g++。如果由多台机器都需要安装。

```bash
sudo yum install -y gcc-c++
g++ --version
```

示例：

```bash
g++ (GCC) 4.8.5 20150623 (Red Hat 4.8.5-44)
```

如果无法使用 yum，可下载 RPM 安装，但 `--nodeps` 有依赖风险，优先使用 yum：

```bash
curl -L -O http://mirrors.aliyun.com/centos/7/os/x86_64/Packages/gcc-c++-4.8.5-44.el7.x86_64.rpm
sudo rpm -ivh gcc-c++-4.8.5-44.el7.x86_64.rpm --nodeps
```

说明：安装系统包后重新进入虚拟环境。不要用 `sudo pip` 安装 Python 包，避免污染系统环境。

### 4.4 分批安装 Python 依赖

建议分批安装，便于定位失败原因。以下命令均在虚拟环境中执行。

```bash
cd /data/chatbi
source venv/bin/activate
```

第一批：Web 框架和基础工具。

关于下面安装的基础工具在后面会有使用，如果不清楚具体功能的可另行查阅。

```bash
pip install fastapi uvicorn pydantic httpx
```

第二批：数据库、缓存和 SQL 解析。

```bash
pip install pymysql redis sqlglot
```

说明：`redis` 是 Python 客户端，不会自动安装 Redis 服务；本专题单机版可能暂不使用 Redis。`pymysql` 是 MySQL 驱动，若后续使用 SQLite 可不依赖 MySQL。

第三批：数值计算基础。CentOS 7 + 旧 gcc 环境下，建议先固定兼容版本。

```bash
pip install numpy==1.23.5
pip install pandas==1.5.3
```

如果 pandas 能正常安装更高版本，也可使用更高版本；若失败，按上述保守版本安装。验证：

```bash
python -c "import numpy, pandas; print('numpy:', numpy.__version__); print('pandas:', pandas.__version__)"
```

如果之前安装过不兼容的 numpy，先卸载再安装：

```bash
pip uninstall numpy -y
pip install numpy==1.23.5
pip install pandas==1.5.3
```

说明：`numpy==1.23.5` 与 `pandas==1.5.3` 是 CentOS 7 下较稳妥的组合。不要同时保留 pandas 2.x 与 numpy 1.23.5 的不兼容组合。

第四批：机器学习和向量化相关。`scikit-learn` 用于相似度计算示例，`sentence-transformers` 用于文本向量化。

```bash
pip install scikit-learn
pip install langchain langgraph
pip install openai
pip install sentence-transformers
```

说明：`sentence-transformers` 会安装 `torch`、`transformers` 等较大依赖，首次安装时间较长，磁盘占用较大。CPU 环境可先安装 CPU 版 torch，再安装 sentence-transformers，例如：

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install sentence-transformers
```

如果 CentOS 7 导入 torch 报 GLIBC 版本错误，说明当前 torch wheel 与系统 glibc 不兼容，需要降级 torch，或改用容器/更新操作系统。这是 CentOS 7 常见兼容性问题。

第五批：向量检索组件。后面第二章的 `build_vector.py` 会导入 `faiss` 并创建 `IndexFlatIP`，因此本教程主线将 `faiss-cpu` 视为必需依赖。若目标平台无法安装 FAISS，不能直接跳过后继续执行第二章；应先实现并验证等价的内存/关键词检索适配器，再按替代路径继续。

```bash
pip install faiss-cpu
```

说明：`langchain`、`langgraph`、`openai`、`sentence-transformers` 版本更新较快，后续章节代码应锁定版本。安装完成后建议生成锁文件：

```bash
pip freeze > /data/chatbi/requirements-lock.txt
```

如果有多台机器保持一致时，可在其他机器执行 `pip install -r /data/chatbi/requirements-lock.txt`。

### 4.5 验证包导入

```bash
python -c "
import fastapi, uvicorn, pydantic, httpx
import pymysql, redis, sqlglot
import numpy, pandas
import langchain, langgraph, openai
import sentence_transformers, sklearn
import faiss
print('所有基础包安装成功！')
print('numpy:', numpy.__version__)
print('pandas:', pandas.__version__)
print('langchain:', langchain.__version__)
print(faiss.__version__)
"
```

安装完的组件列表如下（也可以在使用时再安装）

```bash
(venv) [opsadm@bd-node-04 chatbi]$ pip list
Package                  Version
------------------------ ------------
annotated-doc            0.0.5
annotated-types          0.8.0
anyio                    4.14.2
APScheduler              3.10.4
async-timeout            5.0.1
backports.asyncio.runner 1.2.0
bcrypt                   5.0.0
certifi                  2026.7.22
charset-normalizer       3.4.9
click                    8.4.2
cycler                   0.12.1
distro                   1.9.0
exceptiongroup           1.3.1
faiss-cpu                1.7.4
fastapi                  0.141.1
filelock                 3.32.2
fonttools                4.64.0
fsspec                   2026.7.0
h11                      0.16.0
hf-xet                   1.5.2
httpcore                 1.0.9
httpx                    0.28.1
huggingface_hub          1.25.1
idna                     3.18
iniconfig                2.3.0
Jinja2                   3.1.6
jiter                    0.16.0
joblib                   1.5.3
jsonpatch                1.33
jsonpointer              3.1.1
kiwisolver               1.5.1
langchain                1.3.14
langchain-core           1.5.2
langchain-protocol       0.0.18
langgraph                1.2.10
langgraph-checkpoint     4.1.1
langgraph-prebuilt       1.1.0
langgraph-sdk            0.4.2
langsmith                0.10.12
markdown-it-py           4.2.0
MarkupSafe               3.0.3
matplotlib               3.5.3
mdurl                    0.1.2
mpmath                   1.3.0
networkx                 3.4.2
numpy                    1.23.5
nvidia-cublas-cu12       12.4.5.8
nvidia-cuda-cupti-cu12   12.4.127
nvidia-cuda-nvrtc-cu12   12.4.127
nvidia-cuda-runtime-cu12 12.4.127
nvidia-cudnn-cu12        9.1.0.70
nvidia-cufft-cu12        11.2.1.3
nvidia-curand-cu12       10.3.5.147
nvidia-cusolver-cu12     11.6.1.9
nvidia-cusparse-cu12     12.3.1.170
nvidia-cusparselt-cu12   0.6.2
nvidia-nccl-cu12         2.21.5
nvidia-nvjitlink-cu12    12.4.127
nvidia-nvtx-cu12         12.4.127
openai                   2.50.0
orjson                   3.11.9
ormsgpack                1.12.2
packaging                26.2
pandas                   1.5.3
pillow                   12.2.0
pip                      26.2.1
pluggy                   1.6.0
pydantic                 2.13.4
pydantic_core            2.46.4
Pygments                 2.20.0
PyJWT                    2.14.0
PyMySQL                  1.2.0
pyparsing                3.3.2
pytest                   9.1.1
pytest-asyncio           1.4.0
python-dateutil          2.9.0.post0
python-dotenv            1.2.2
pytz                     2026.3.post1
PyYAML                   6.0.3
redis                    8.0.1
regex                    2026.7.19
requests                 2.34.2
requests-toolbelt        1.0.0
rich                     15.0.0
safetensors              0.8.0
scikit-learn             1.7.2
scipy                    1.15.3
sentence-transformers    5.6.1
setuptools               83.0.0
shellingham              1.5.4
six                      1.17.0
sniffio                  1.3.1
sqlglot                  30.14.0
sqlparse                 0.6.0
sseclient-py             1.9.0
starlette                1.3.1
sympy                    1.13.1
tenacity                 9.1.4
threadpoolctl            3.6.0
tokenizers               0.22.2
tomli                    2.4.1
torch                    2.6.0
tqdm                     4.70.0
transformers             5.14.1
triton                   3.2.0
typer                    0.27.0
typing_extensions        4.16.0
typing-inspection        0.4.2
tzlocal                  5.4.4
urllib3                  2.7.0
uuid_utils               0.17.0
uvicorn                  0.52.0
websockets               15.0.1
wheel                    0.47.0
xxhash                   3.8.1
zstandard                0.25.0
```



## 5. 验证环境

三台机器都需要验证。首次运行 `SentenceTransformer('all-MiniLM-L6-v2')` 时，会从 Hugging Face 下载约 80MB 的预训练模型，需要网络正常并等待下载完成。

必须在虚拟环境中执行：

```bash
source /data/chatbi/venv/bin/activate
```

创建验证脚本：

```bash
cat > /data/chatbi/test_env.py << 'EOF'
from sentence_transformers import SentenceTransformer
from sklearn.metrics.pairwise import cosine_similarity

model = SentenceTransformer('all-MiniLM-L6-v2')
embeddings = model.encode(['Hello world', 'Hello AI'])
sim = cosine_similarity([embeddings[0]], [embeddings[1]])

print(f'向量化功能正常，向量维度: {len(embeddings[0])}')
print(f'相似度计算正常，相似度: {sim[0][0]:.4f}')
EOF
```

运行：

```bash
python3 /data/chatbi/test_env.py
```

如果模型下载失败，可临时设置 Hugging Face 国内镜像：

```bash
export HF_ENDPOINT=https://hf-mirror.com
# 重新执行
python3 /data/chatbi/test_env.py
```

说明：`HF_ENDPOINT` 只对当前 shell 生效。如需长期生效，可写入 `~/.bashrc` 或启动脚本。模型默认缓存到 `~/.cache/huggingface`，请确保用户目录磁盘空间充足。

正常输出示例：

```
向量化功能正常，向量维度: 384
相似度计算正常，相似度: 0.6348
```

说明：相似度数值不要求与示例完全一致，只要脚本能正常输出向量维度和相似度即可。`all-MiniLM-L6-v2` 的向量维度为 384。若不想依赖 sklearn，也可用 numpy 计算余弦相似度，但本章保留 sklearn 版本，便于后续扩展。



## 6. 常见问题与处理

| 问题                              | 可能原因                           | 处理方式                                                     |
| :-------------------------------- | :--------------------------------- | :----------------------------------------------------------- |
| `pip install pandas` 失败         | 缺少 g++ 或编译器版本旧            | 安装 `gcc-c++`，使用 `pandas==1.5.3` 和 `numpy==1.23.5`      |
| numpy 与 pandas 不兼容            | 版本组合不匹配                     | 卸载 numpy，固定 `numpy==1.23.5`、`pandas==1.5.3`            |
| 导入 torch 报 GLIBC 错误          | CentOS 7 glibc 与新版 torch 不兼容 | 降级 torch，或使用容器/更新 OS；生产不建议长期使用 CentOS 7  |
| Hugging Face 模型下载失败         | 网络或镜像问题                     | 设置 `HF_ENDPOINT=https://hf-mirror.com`，或手动下载模型并指定本地路径 |
| `faiss-cpu` 安装失败              | 编译依赖或平台兼容问题             | 暂停主线；先实现并验证替代检索适配器，不可直接跳过第二章的 FAISS 调用 |
| `tree` 命令不存在                 | 未安装 tree                        | `sudo yum install -y tree`，或使用 `find`                    |
| `source venv/bin/activate` 不生效 | 路径错误或 shell 不同              | 确认在 `/data/chatbi` 下执行，检查提示符是否出现 `(venv)`    |
| `pip` 指向系统环境                | 未激活虚拟环境                     | 重新执行 `source /data/chatbi/venv/bin/activate`，用 `which pip` 检查 |
| 三台机器版本不一致                | 分别安装导致                       | 用 `pip freeze` 生成锁文件，在其他机器按锁文件安装           |
| `rpm --nodeps` 后系统异常         | 跳过依赖有风险                     | 优先使用 yum；必须使用 rpm 时记录变更并验证                  |

## 7. 本章验收标准

完成本章后，如果有多台机器均应满足：

1. `python3 --version` 显示 Python 3.10.x；
2. `pip3 --version` 或虚拟环境内 `pip -V` 正常；
3. `/data/chatbi/venv` 虚拟环境可创建并激活，提示符出现 `(venv)`；
4. 基础包可导入：fastapi、uvicorn、pydantic、httpx、pymysql、redis、sqlglot、numpy、pandas、langchain、langgraph、openai、sentence_transformers、sklearn；
5. `test_env.py` 可运行，输出向量维度 384 和相似度；
6. `/data/chatbi` 目录结构创建完成；
7. 已生成 `requirements-lock.txt`，三台机器依赖版本一致或已记录差异；
8. 已知问题（如 faiss 跳过、torch 降级）已记录在环境说明中。

## 8. 与下一章的衔接

本章只完成基础环境。下一章将进行元数据采集示例。

------

### 附录：依赖版本记录说明

文中的 `pip list` 可作为安装时的版本快照保留，但版本号会随时间变化，不建议作为验收硬性标准。实际应以 `pip freeze > requirements-lock.txt` 为准。关键包示例版本如下，仅用于对照：

| 包                    | 示例版本 | 说明                           |
| :-------------------- | :------- | :----------------------------- |
| fastapi               | 0.141.1  | Web 框架                       |
| uvicorn               | 0.52.0   | ASGI 服务                      |
| pydantic              | 2.13.4   | 数据模型                       |
| numpy                 | 1.23.5   | 与 pandas 1.5.3 兼容的保守版本 |
| pandas                | 1.5.3    | CentOS 7 下较稳妥              |
| langchain             | 1.3.14   | 版本更新快，后续需锁定         |
| langgraph             | 1.2.10   | Agent 编排                     |
| openai                | 2.50.0   | 可用于兼容 DeepSeek API 的调用 |
| sentence-transformers | 5.6.1    | 文本向量化                     |
| scikit-learn          | 1.7.2    | 相似度计算示例                 |
| sqlglot               | 30.14.0  | SQL 解析与校验                 |
| PyMySQL               | 1.2.0    | MySQL 驱动                     |
| redis                 | 8.0.1    | Redis 客户端，非服务端         |
| torch                 | 2.6.0    | 注意 CentOS 7 glibc 兼容性     |

说明：如果安装时出现版本差异，优先保证 Python 3.10、numpy/pandas 组合、sentence-transformers 可运行，并记录实际版本。后续章节如涉及 API 变化，会给出对应版本约束。
