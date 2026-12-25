# 第3篇：**基于向量检索的数据库 Schema 检索服务构建**

**本章目标**：把第二章“采集 + 向量化 + 检索”的能力从脚本级升级为服务级，形成 `RetrievalService`，并接入 DeepSeek 生成 SQL，形成“问题 → 检索相关表 → 构造 Schema Context → LLM → SQL → 简单校验”的最小 Text2SQL 闭环。
**适用范围**：产物是后续 Agent、Text2SQL 章节的基础。
**前置条件**：已完成第二章节，`/data/chatbi/knowledge/schema/schema.json`、`/data/chatbi/vector/chatbi.index`、`/data/chatbi/vector/metadata.pkl` 已生成；已安装 `sentence-transformers`、`faiss-cpu`、`requests`、`python-dotenv`、`openai`、`sseclient-py`等（也可以使用时再安装）；已申请 DeepSeek API Key。
**本章产出**：

- `/data/chatbi/apps/rag/retrieval_service.py`（不带 Schema Context）

- `/data/chatbi/apps/rag/retrieval_service_2.py`（带 Schema Context）

- `/data/chatbi/apps/rag/retrieval_service_withsqlvalidator.py`（返回 Schema Context + 数据库列表）

- `/data/chatbi/apps/service/llm_service.py`（LLM 抽象基类 + 工厂）

- `/data/chatbi/apps/service/llm_deepseek.py`（DeepSeek 实现）

- `/data/chatbi/apps/service/llm_openai.py`（OpenAI 实现，可选）

- `/data/chatbi/apps/service/config.py`（LLM 配置）

- `/data/chatbi/apps/service/prompt_templates.py`（Prompt 模板）

- `/data/chatbi/apps/service/sql_validator.py`（SQL 校验）

- `/data/chatbi/apps/service/db_config.py`（多数据库配置）

- `/data/chatbi/apps/service/chatbi_service.py`（基础整合）

- `/data/chatbi/apps/service/chatbi_service_byprompt.py`（用 Prompt 模板整合）

- `/data/chatbi/apps/service/chatbi_service_bypromptandsqlvalidator.py`（加 SQL 校验整合）

- `/data/chatbi/apps/service/.env.example`（环境变量样例）

**说明**：本章会依次演进 `retrieval_service` 和 `chatbi_service` 的多个版本，每一版解决的问题不同。读者可从 `retrieval_service.py` 开始，逐步叠加到 `retrieval_service_withsqlvalidator.py` 和 `chatbi_service_bypromptandsqlvalidator.py`。后一版不要求覆盖前一版文件，建议保留不同文件名，便于对照学习。

## 0. 凭据与安全说明

本章涉及三类敏感信息，必须做外置管理。

### 0.1 LLM API Key

DeepSeek 和 OpenAI 的 Key 不写入代码、文档、日志、截图和 Git。统一通过环境变量或 `.env` 文件读取：

```bash
export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
export OPENAI_API_KEY="<YOUR_OPENAI_API_KEY>"
```

`.env` 文件权限建议 `chmod 600`，并加入 `.gitignore`。

说明：`.env.example` 只作为模板，示例值必须是占位符，不能放真实 Key。

### 0.2 数据库凭据

数据库账号和密码同样外置。推荐使用只读账号，禁止在代码中硬编码 `root` 和真实密码。

```bash
export DB_HOST_1="192.168.x.x"
export DB_PORT_1="3306"
export DB_USER_1="chatbi_reader"
export DB_PASSWORD_1="<YOUR_DB_PASSWORD>"
export DB_NAME_1="bfpms_prod" # 示例中配置的数据库有两个，即smp和bfpms_prod
export DB_CHARSET_1="utf8mb4"
export DB_DEFAULT="1"
```

说明：`DB_DEFAULT=1` 表示默认使用 `DB_HOST_1` 这一组配置。如果只有一组配置，可省略 `DB_DEFAULT`，由代码自动取第一组。

### 0.3 示例代码的生产局限

本章 `SQLValidator` 的 `is_safe_query` 使用正则匹配危险关键词，存在以下局限：

- 无法识别字符串字面量中的关键词，例如 `WHERE note = 'update'` 会被误判；
- 无法识别函数调用、存储过程、子查询中的危险操作；
- 不是 SQL 最终防线，不能替代 SQL Security Gateway。

说明：本章只做示例级静态校验和 EXPLAIN。企业级必须使用 AST 解析（如 `sqlglot`，后续有使用示例）、SQL Security Gateway 统一拦截、行数/超时/扫描量限制、权限注入，并由独立执行入口管控。

## 1. 创建检索服务

### 1.1 目录准备

```bash
mkdir -p /data/chatbi/apps/rag

cd /data/chatbi
source venv/bin/activate
```

### 1.2 第一版：不依赖 FastAPI 的检索服务

`retrieval_service.py` 的作用是：问题 → Embedding → FAISS → TopK → 返回相关表。先做成可调用 Service，不引入 Web 框架，便于在脚本和后续 Agent 中复用。

创建文件`/data/chatbi/apps/rag/retrieval_service.py`：

```bash
cat > /data/chatbi/apps/rag/retrieval_service.py << 'EOF'
import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer


class RetrievalService:
    def __init__(
        self,
        model_name="BAAI/bge-m3",
        index_file="/data/chatbi/vector/chatbi.index",
        metadata_file="/data/chatbi/vector/metadata.pkl",
    ):
        print("loading embedding model...")
        self.model = SentenceTransformer(model_name)

        print("loading faiss index...")
        self.index = faiss.read_index(index_file)

        with open(metadata_file, "rb") as f:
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
EOF
```

校验语法并运行：

```bash
python3 -m py_compile /data/chatbi/apps/rag/retrieval_service.py

#如果你只是 huggingface.co 被屏蔽、其他外网可达，可以设置镜像地址
export HF_ENDPOINT=https://hf-mirror.com

python3 /data/chatbi/apps/rag/retrieval_service.py
```

示例输出：

```bash
(venv) [opsadm@bd-node-06 scripts]$ python3 /data/chatbi/apps/rag/retrieval_service.py
loading embedding model...
Loading weights: 100%|██████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 4463.59it/s]
loading faiss index...
loaded index records: 196
================================================================================
QUESTION:
最近30天销售额趋势
================================================================================
RESULT:
[0.4575] bfpms_prod.act_cmmn_hi_case_inst
[0.4572] bfpms_prod.act_cmmn_ru_case_inst
[0.4544] bfpms_prod.act_ge_property
[0.4510] bfpms_prod.act_cmmn_hi_plan_item_inst
[0.4450] bfpms_prod.act_hi_procinst
```

说明：示例库是项目管理类库，问题“最近30天销售额趋势”与库内容不匹配，score 约 0.45 属于正常。只要返回结果稳定，就说明检索链路已通。

### 1.3 第二版：返回可直接给 DeepSeek 使用的 Schema Context

第一版只返回 TopK 表名。实际 Text2SQL 需要把表结构拼成 Prompt 上下文。

由于元数据采集步骤中已经保存了完整的元数据信息，故可以针对上面的内容进行部分分装，以便后续步骤使用。

本版增加两个方法：

- `search()`：结构化检索结果；
- `build_schema_context()`：生成 Prompt 可用的文本。

`metadata.pkl` 中已保存完整字段，结构如下：

```json
{
    "database": "...",
    "table": "...",
    "table_comment": "...",
    "columns": [...]
}
```

创建 `/data/chatbi/apps/rag/retrieval_service_2.py`：

```bash
cat > /data/chatbi/apps/rag/retrieval_service_2.py << 'EOF'
import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer


class RetrievalService:
    def __init__(
        self,
        model_name="BAAI/bge-m3",
        index_file="/data/chatbi/vector/chatbi.index",
        metadata_file="/data/chatbi/vector/metadata.pkl",
    ):
        self.model = SentenceTransformer(model_name)
        self.index = faiss.read_index(index_file)

        with open(metadata_file, "rb") as f:
            self.metadata = pickle.load(f)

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

    def build_schema_context(self, question: str, top_k: int = 5) -> str:
        tables = self.search(question=question, top_k=top_k)

        context_list = []
        for table in tables:
            block = []
            block.append(f"数据库: {table['database']}")
            block.append(f"表名: {table['table']}")
            block.append(f"说明: {table['table_comment']}")
            block.append("字段列表:")

            for col in table["columns"]:
                col_name = col.get("name", "")
                col_type = col.get("type", "")
                col_comment = col.get("comment", "")
                block.append(f"- {col_name} ({col_type}) {col_comment}")

            context_list.append("\n".join(block))

        return "\n\n" + ("\n" + "=" * 80 + "\n").join(context_list)


if __name__ == "__main__":
    service = RetrievalService()
    question = "统计每人项目管理的个数"
    print(service.build_schema_context(question, top_k=5))
EOF
```

运行：

```bash
python3 /data/chatbi/apps/rag/retrieval_service_2.py
```

示例输出（节选）：

```
数据库: smp
表名: dms_project_his_t
说明: 项目调整记录
字段列表:
- proj_his_id (int(11)) 主键
- iuser_id (int(11)) 添加人
- idate (datetime) 添加时间
- uuser_id (int(11)) 修改人
- udate (datetime) 修改时间
- proj_id (int(11)) 项目主键
- prod_pre_finish_date (date) 产品设计预计完成时间
- ui_pre_finish_date (date) UI设计预计完成时间
- desi_pre_finish_date (date) 技术设计预计完成时间
- dev_pre_finish_date (date) 系统开发预计完成时间
- test_pre_finish_date (date) 系统测试预计完成时间
- prod_test_pre_finish_date (date) 产品测试预计完成时间
- user_conf_pre_finish_date (date) 用户验收预计完成时间
- issu_pre_finish_date (date) 项目上线预计完成时间
- reason (varchar(500)) 调整原因
...
================================================================================
数据库: smp
表名: dms_project_t
说明: 项目
字段列表:
- hour_proj_id (int(11)) 主键
- iuser_id (int(11)) 添加人
- idate (datetime) 添加时间
- uuser_id (int(11)) 修改人
- udate (datetime) 修改时间
- proj_name (varchar(200)) 项目名称
- proj_start_date (date) 项目开始时间
- proj_end_date (date) 项目结束时间
- remark (varchar(200)) 备注
- proj_no (varchar(15)) 项目编号
- pm_id (int(11)) 项目经理
- tm_id (int(11)) 技术经理
- pdm_id (int(11)) 产品经理
- testingm_id (int(11)) 测试经理
- status (int(1)) 状态，0：无效；1：有效
...
```

说明：

- 表之间的分隔符 `=` 只用于可读性，Prompt 不需要特别解释；

- 上下文长度与 `top_k` 直接相关。`top_k=5` 时约 3000 字符，`top_k=10` 会明显增加 token 成本和噪声；

- 后续可加入 `min_score` 阈值或 rerank，减少无关表进入上下文。

这样后面的 Text2SQL Agent 可以直接：用户问题\-\>RetrievalService\-\>Schema Context\-\>DeepSeek\-\>SQL ，后续在 text2sql\_agent\.py 中的使用方式。

- DeepSeek 直接接收：

```python
schema_context = retrieval_service.build_schema_context(
    question,
    top_k=5
)
```

- 再拼 Prompt：

```python
prompt = f"""
你是一名资深MySQL工程师。

以下是与问题相关的数据库表结构：

{schema_context}

用户问题：
{question}

要求：

1. 只生成MySQL SQL
2. 不要解释
3. 不要Markdown
4. 使用提供的表和字段
"""
```

- 调用

```python
sql = deepseek_service.generate(prompt)
```

- 过滤

由于库表的数量较多，可以减少返回的数量。如：

```python
def search(
    question,
    top_k=10,
    min_score=0.65 # 分数过滤，低于阈值直接过滤。可以明显降低 DeepSeek 的上下文噪声，提高 SQL 生成准确率。
)
```

这就是下一步 `text2sql_agent.py` 的输入来源。完成 `retrieval_service.py` 后，下一阶段就可以开始开发：

```Plain Text
apps/service/llm_service.py

apps/agent/text2sql_agent.py # 封装 DeepSeek API
```

实现第一版：自然语言\-\>检索表\-\>Schema Context\-\>DeepSeek\-\>SQL的完整闭环。

## 2. 封装 DeepSeek Client

不要把 API 调用写死在业务代码里，后续可能要切换到不同的LLM，如 DeepSeek、Qwen、OpenAI、Azure OpenAI 等。

注意：

- 在进行本章阅读时，注意文章的逻辑，最好是按照文章的目录结构整体阅读后再进行动手验证。
- `chatbi_service.py`文件有三个版本，目录中验证的时该版本，其余2个版本分别对文件名称进行明示，同时这2个版本的验证是在该文件下单独进行的验证。
- 文件内容可能存在bug，阅读时根据输出进行核实，本文主要说明的是实现步骤，即将自己的业务数据库与大语言模型进行简单的结合起来，在后续的示例中会展示更多的使用方式。

### 2.1 设计思想

1. 抽象基类：定义统一 LLM 接口；
2. DeepSeek 实现：具体实现 API 调用；
3. 工厂模式：方便切换不同 LLM；
4. 配置驱动：通过环境变量或配置文件管理模型参数。

### 2.2 文件结构

```bash
/data/chatbi/apps/
├── rag/
│   ├── retrieval_service.py # 第一版检索服务
│   ├── retrieval_service_2.py # 第二版检索服务（将检索的库表字段作为context）
│   └── retrieval_service_withsqlvalidator.py # 第三版检索服务（在第二版的基础上增加了sql校验）
├── service/
│   ├── __init__.py # 初始化
│   ├── llm_service.py # LLM 抽象基类和工厂
│   ├── llm_deepseek.py # DeepSeek 实现
│   ├── llm_openai.py # OpenAI 实现（示例）
│   ├── config.py # 配置管理
│   ├── prompt_templates.py # 提示词模板
│   ├── sql_validator.py # SQL 校验
│   ├── db_config.py # 数据库配置
│   ├── chatbi_service.py # ChatBI 整合服务
│   ├── chatbi_service_byprompt.py # ChatBI 整合服务（在第一版基础上增加了调用提示词模板） 
│   ├── chatbi_service_bypromptandsqlvalidator.py # ChatBI 整合服务（在第二版基础上增加了SQL校验）
│   └── .env.example # 环境变量示例
```



### 2.3 抽象基类 `llm_service.py`

```python
cat > /data/chatbi/apps/service/llm_service.py << 'EOF'
"""
LLM 服务抽象基类
定义统一的接口，方便适配不同的 LLM
"""

from abc import ABC, abstractmethod
from typing import Optional, List, Dict, Generator
from dataclasses import dataclass


@dataclass
class Message:
    """消息结构"""
    role: str  # system, user, assistant
    content: str


@dataclass
class ChatResponse:
    """聊天响应结构"""
    content: str
    model: str
    usage: Optional[Dict[str, int]] = None
    finish_reason: Optional[str] = None


class BaseLLMService(ABC):
    """LLM 服务抽象基类"""
    
    def __init__(self, model_name: str = None, **kwargs):
        self.model_name = model_name
        self.config = kwargs
        
    @abstractmethod
    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs
    ) -> ChatResponse:
        """同步对话"""
        pass
    
    @abstractmethod
    def stream_chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs
    ) -> Generator[str, None, None]:
        """流式对话"""
        pass
    
    def format_messages(
        self,
        system_prompt: Optional[str] = None,
        user_prompt: Optional[str] = None,
        history: Optional[List[Dict[str, str]]] = None
    ) -> List[Dict[str, str]]:
        """格式化消息"""
        messages = []
        
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        
        if history:
            messages.extend(history)
        
        if user_prompt:
            messages.append({"role": "user", "content": user_prompt})
        
        return messages


class LLMServiceFactory:
    """LLM 服务工厂"""
    
    _services = {}
    
    @classmethod
    def register(cls, name: str, service_class):
        cls._services[name] = service_class
    
    @classmethod
    def get_service(
        cls,
        name: str,
        model_name: str = None,
        **kwargs
    ) -> BaseLLMService:
        service_class = cls._services.get(name)
        if not service_class:
            raise ValueError(
                f"未知的 LLM 服务: {name}. "
                f"可用的: {list(cls._services.keys())}"
            )
        return service_class(model_name=model_name, **kwargs)
    
    @classmethod
    def list_services(cls) -> List[str]:
        return list(cls._services.keys())
EOF
```

说明：`ChatResponse.usage` 只声明为 `Dict[str, int]`，实际 DeepSeek 返回包含嵌套结构（如 `prompt_tokens_details`），类型声明不严格。这是示例简化，生产可改为 `Dict[str, Any]` 或定义具体模型。

### 2.4 DeepSeek 实现 `llm_deepseek.py`

```bash
cat > /data/chatbi/apps/service/llm_deepseek.py << 'EOF'
"""
DeepSeek LLM 服务实现
"""

import os
import json
from typing import List, Dict, Optional, Generator
import requests
from .llm_service import BaseLLMService, ChatResponse

# 可选导入 sseclient，如果未安装则降级处理
try:
    import sseclient
except ImportError:
    sseclient = None


class DeepSeekService(BaseLLMService):
    """DeepSeek API 服务"""
    
    DEFAULT_BASE_URL = "https://api.deepseek.com"
    DEFAULT_MODEL = "deepseek-chat"
    
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None,
        timeout: int = 120,
        **kwargs
    ):
        super().__init__(model_name=model_name or self.DEFAULT_MODEL, **kwargs)
        
        self.api_key = api_key or os.getenv("DEEPSEEK_API_KEY")
        if not self.api_key:
            raise ValueError(
                "DEEPSEEK_API_KEY 是必须的. "
                "通过环境变量或构造函数设置 DEEPSEEK_API_KEY ."
            )
        
        self.base_url = base_url or os.getenv("DEEPSEEK_BASE_URL") or self.DEFAULT_BASE_URL
        self.timeout = timeout
        
        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
    
    def _build_payload(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        stream: bool = False,
        **kwargs
    ) -> Dict:
        """构建请求 payload"""
        payload = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "stream": stream,
        }
        
        if max_tokens:
            payload["max_tokens"] = max_tokens
        
        # 合并额外参数
        payload.update(self.config.get("extra_params", {}))
        payload.update(kwargs)
        
        return payload
    
    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        **kwargs
    ) -> ChatResponse:
        """同步对话"""
        url = f"{self.base_url}/v1/chat/completions"
        payload = self._build_payload(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            **kwargs
        )
        
        try:
            response = requests.post(
                url,
                headers=self.headers,
                json=payload,
                timeout=self.timeout
            )
            response.raise_for_status()
            
            data = response.json()
            
            choice = data.get("choices", [{}])[0]
            message = choice.get("message", {})
            
            return ChatResponse(
                content=message.get("content", ""),
                model=data.get("model", self.model_name),
                usage=data.get("usage"),
                finish_reason=choice.get("finish_reason")
            )
            
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"DeepSeek API 请求失败: {e}")
    
    def stream_chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        **kwargs
    ) -> Generator[str, None, None]:
        """流式对话"""
        # 检查 sseclient 是否可用
        if sseclient is None:
            raise ImportError("请安装 sseclient-py: pip install sseclient-py")
        
        url = f"{self.base_url}/v1/chat/completions"
        payload = self._build_payload(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            **kwargs
        )
        
        try:
            response = requests.post(
                url,
                headers=self.headers,
                json=payload,
                stream=True,
                timeout=self.timeout
            )
            response.raise_for_status()
            
            client = sseclient.SSEClient(response)
            
            for event in client.events():
                if event.data == "[DONE]":
                    break
                
                try:
                    data = json.loads(event.data)
                    delta = data.get("choices", [{}])[0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        yield content
                except json.JSONDecodeError:
                    continue
                
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"DeepSeek API 流式请求失败: {e}")


# 注册到工厂
from .llm_service import LLMServiceFactory
LLMServiceFactory.register("deepseek", DeepSeekService)
EOF
```

说明：

- `base_url` 默认是 `https://api.deepseek.com`，代码拼接 `/v1/chat/completions`。若企业代理路径不同，请用 `DEEPSEEK_BASE_URL` 覆盖；

- `sseclient-py` 未安装时只有 `stream_chat` 不可用，`chat` 不受影响；

- `model_name` 默认 `deepseek-chat`。示例输出中的 `deepseek-v4-flash` 并非当前标准模型名，请以 DeepSeek 官方模型列表为准，或把返回 `model` 字段作为实际模型标识，不要在代码中依赖硬编码模型名做判断。

### 2.5 OpenAI 实现（示例）`llm_openai.py`

```bash
cat > /data/chatbi/apps/service/llm_openai.py << 'EOF'
"""
OpenAI LLM 服务实现

注意：此文件为可选扩展，如需使用 OpenAI 请安装 openai 包：
pip install openai
"""

import os
from typing import List, Dict, Optional, Generator

from .llm_service import BaseLLMService, ChatResponse


class OpenAIService(BaseLLMService):
    """OpenAI API 服务"""
    
    DEFAULT_MODEL = "gpt-3.5-turbo"
    
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None,
        **kwargs
    ):
        super().__init__(model_name=model_name or self.DEFAULT_MODEL, **kwargs)
        
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is required.")
        
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError("请安装 openai: pip install openai")
        
        self.client = OpenAI(
            api_key=self.api_key,
            base_url=base_url or os.getenv("OPENAI_BASE_URL")
        )
    
    def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        **kwargs
    ) -> ChatResponse:
        response = self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )
        
        choice = response.choices[0]
        return ChatResponse(
            content=choice.message.content or "",
            model=response.model,
            usage=response.usage.model_dump() if response.usage else None,
            finish_reason=choice.finish_reason
        )
    
    def stream_chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = 2000,
        **kwargs
    ) -> Generator[str, None, None]:
        stream = self.client.chat.completions.create(
            model=self.model_name,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            **kwargs
        )
        
        for chunk in stream:
            delta = chunk.choices[0].delta
            if delta.content:
                yield delta.content


# 注册到工厂
from .llm_service import LLMServiceFactory
LLMServiceFactory.register("openai", OpenAIService)
EOF
```

说明：OpenAI 部分是可选项，不配置 `OPENAI_API_KEY` 时请不要 import 该类，避免启动时报错。

### 2.6 配置管理 `config.py`

```bash
cat > /data/chatbi/apps/service/config.py << 'EOF'
"""
LLM 配置管理
"""

import os
from dataclasses import dataclass, field
from typing import Optional, Dict, Any


@dataclass
class LLMConfig:
    """LLM 配置"""
    provider: str = "deepseek"
    model_name: str = "deepseek-chat"
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    timeout: int = 120
    temperature: float = 0.3
    max_tokens: int = 2000
    extra_params: Dict[str, Any] = field(default_factory=dict)
    
    @classmethod
    def from_env(cls, env_file: Optional[str] = None) -> "LLMConfig":
        """从环境变量加载配置"""
        # 如果指定了 .env 文件，加载它
        if env_file and os.path.exists(env_file):
            try:
                from dotenv import load_dotenv
                load_dotenv(env_file)
            except ImportError:
                pass
        
        provider = os.getenv("LLM_PROVIDER", "deepseek").lower()
        
        if provider == "deepseek":
            return cls(
                provider=provider,
                model_name=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
                api_key=os.getenv("DEEPSEEK_API_KEY"),
                base_url=os.getenv("DEEPSEEK_BASE_URL"),
                timeout=int(os.getenv("DEEPSEEK_TIMEOUT", 120)),
                temperature=float(os.getenv("DEEPSEEK_TEMPERATURE", 0.3)),
                max_tokens=int(os.getenv("DEEPSEEK_MAX_TOKENS", 2000)),
                extra_params={
                    "top_p": float(os.getenv("DEEPSEEK_TOP_P", 0.9)),
                    "frequency_penalty": float(os.getenv("DEEPSEEK_FREQUENCY_PENALTY", 0.0)),
                    "presence_penalty": float(os.getenv("DEEPSEEK_PRESENCE_PENALTY", 0.0)),
                }
            )
        elif provider == "openai":
            return cls(
                provider=provider,
                model_name=os.getenv("OPENAI_MODEL", "gpt-3.5-turbo"),
                api_key=os.getenv("OPENAI_API_KEY"),
                base_url=os.getenv("OPENAI_BASE_URL"),
                timeout=int(os.getenv("OPENAI_TIMEOUT", 60)),
                temperature=float(os.getenv("OPENAI_TEMPERATURE", 0.3)),
                max_tokens=int(os.getenv("OPENAI_MAX_TOKENS", 2000)),
            )
        else:
            raise ValueError(f"未知的 LLM 提供商: {provider}")
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "provider": self.provider,
            "model_name": self.model_name,
            "base_url": self.base_url,
            "timeout": self.timeout,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
EOF
```



### 2.7 模块初始化 `__init__.py`

```bash
cat > /data/chatbi/apps/service/__init__.py << 'EOF'
"""
LLM 服务模块
"""

from .llm_service import BaseLLMService, LLMServiceFactory, ChatResponse, Message
from .llm_deepseek import DeepSeekService
try:
    from .llm_openai import OpenAIService
except ImportError:
    OpenAIService = None
from .config import LLMConfig
from .prompt_templates import PromptTemplates
from .sql_validator import SQLValidator

# 验证 DeepSeek 已注册
_available = LLMServiceFactory.list_services()
if not _available:
    import warnings
    warnings.warn(f"No LLM services registered. Available: {_available}")

__all__ = [
    "BaseLLMService",
    "LLMServiceFactory",
    "ChatResponse",
    "Message",
    "DeepSeekService",
    "PromptTemplates",
    "SQLValidator",
    "OpenAIService",
    "LLMConfig",
]
EOF
```

### 2.8 SQL 校验 `sql_validator.py`

`sql_validator.py` 提供两层校验：

- `validate_syntax()`：静态检查，判断是否 SELECT、是否含危险关键词；
- `validate_execution()`：通过 `EXPLAIN` 验证 SQL 能否在数据库中解析。

同时支持多数据库配置。

```python
cat > /data/chatbi/apps/service/sql_validator.py << 'EOF'

"""
SQL 验证和修正工具
支持多数据库验证
"""

import re
from typing import Dict, Any, Optional, List

import pymysql

from .db_config import DatabaseConfigManager


class SQLValidator:
    """SQL 验证和修正工具"""
    # MySQL 保留字列表
    MYSQL_RESERVED = {
        "select", "from", "where", "join", "inner", "left", "right", "outer",
        "on", "group", "by", "having", "order", "limit", "offset", "union",
        "insert", "update", "delete", "drop", "create", "alter", "table",
        "database", "schema", "index", "view", "procedure", "function",
        "if", "else", "case", "when", "then", "end", "and", "or", "not",
        "is", "null", "true", "false", "in", "like", "between", "exists",
    }

    @classmethod
    def extract_sql(cls, content: str) -> str:
        """从 LLM 响应中提取 SQL 代码"""
        match = re.search(r"```sql\s*\n?(.*?)\n?```", content, re.DOTALL | re.IGNORECASE)
        if match:
            return match.group(1).strip()

        match = re.search(r"```\s*\n?(.*?)\n?```", content, re.DOTALL)
        if match:
            return match.group(1).strip()

        lines = content.strip().split("\n")
        for line in lines:
            stripped = line.strip()
            if stripped.upper().startswith(("SELECT", "WITH")):
                return content.strip()
        return content.strip()

    @classmethod
    def is_select_query(cls, sql: str) -> bool:
        """判断是否为 SELECT 查询"""
        sql_upper = sql.strip().upper()
        return sql_upper.startswith(("SELECT", "WITH"))

    @classmethod
    def is_safe_query(cls, sql: str) -> bool:
        """判断是否为安全的查询"""
        sql_upper = sql.strip().upper()
        dangerous_keywords = [
            "DROP", "DELETE", "TRUNCATE", "ALTER", "CREATE",
            "INSERT", "UPDATE", "REPLACE", "GRANT", "REVOKE",
        ]
        for keyword in dangerous_keywords:
            if re.search(rf"\b{keyword}\b", sql_upper):
                return False
        return True

    @classmethod
    def validate_syntax(cls, sql: str) -> Dict[str, Any]:
        """语法层面的快速验证"""
        sql_clean = cls.extract_sql(sql)
        result = {
            "valid": True,
            "is_select": cls.is_select_query(sql_clean),
            "is_safe": cls.is_safe_query(sql_clean),
            "sql_clean": sql_clean,
            "errors": [],
        }
        if not sql_clean:
            result["valid"] = False
            result["errors"].append("SQL 为空")
            return result
        if not result["is_select"]:
            result["valid"] = False
            result["errors"].append("不是有效的 SELECT 或 WITH 查询")
        if not result["is_safe"]:
            result["valid"] = False
            result["errors"].append("包含危险操作，已阻止")
        return result

    @classmethod
    def validate_execution(
        cls, sql: str,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        通过数据库执行 EXPLAIN 验证 SQL 是否可运行
        
        Args:
            sql: 要验证的 SQL
            db_config_name: 数据库配置名称（如 "host1", "host2"）
            db_name: 具体的数据库名称（如 "smp", "bfpms_prod"）
        
        Returns:
            Dict: 包含 valid, error, explain_result 等信息
        """
        sql_clean = cls.extract_sql(sql)
        result = {
            "valid": False,
            "error": None,
            "explain_result": None,
            "sql_clean": sql_clean,
            "db_config_name": db_config_name,
            "db_name": db_name,
        }
        if not sql_clean:
            result["error"] = "SQL 为空"
            return result
        if not cls.is_select_query(sql_clean):
            result["error"] = "只支持 SELECT 和 WITH 查询的执行验证"
            return result

        # 获取数据库配置
        db_manager = DatabaseConfigManager()
        config = db_manager.get_config(db_config_name)
        if not config:
            result["error"] = f"未找到数据库配置: {db_config_name or 'default'}"
            return result
            
        # 准备连接参数（to_dict() 默认已用 entry_database = 第一个库）
        conn_config = config.to_dict()

        # 若上游明确指定 db_name，只取第一个（兼容传入逗号串的情况）
        if db_name:
            dbs = [x.strip() for x in str(db_name).split(",") if x.strip()]
            if dbs:
                conn_config["database"] = dbs[0]
            else:
                result["error"] = "db_name 无效"
                return result

        # 执行 EXPLAIN
        try:
            conn = pymysql.connect(**conn_config)
            try:
                with conn.cursor() as cursor:
                    cursor.execute(f"EXPLAIN {sql_clean}")
                    result["explain_result"] = cursor.fetchall()
                    result["valid"] = True
            finally:
                conn.close()
        except pymysql.err.ProgrammingError as e:
            result["error"] = f"SQL 语法错误: {e}"
        except pymysql.err.OperationalError as e:
            result["error"] = f"SQL 执行错误: {e}"
        except Exception as e:
            result["error"] = f"验证失败: {e}"
        return result

    @classmethod
    def validate(
        cls, sql: str,
        execute: bool = True,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        完整的 SQL 验证
        
        Args:
            sql: 要验证的 SQL
            execute: 是否执行数据库验证
            db_config_name: 数据库配置名称
            db_name: 具体的数据库名称
        
        Returns:
            Dict: 包含 valid, errors, explain_result 等信息
        """
        syntax_result = cls.validate_syntax(sql)
        if not syntax_result["valid"]:
            return syntax_result

        if execute and syntax_result["is_select"]:
            execution_result = cls.validate_execution(
                sql, db_config_name=db_config_name, db_name=db_name,
            )
            syntax_result["valid"] = execution_result["valid"]
            syntax_result["execution_valid"] = execution_result["valid"]
            if execution_result.get("error"):
                syntax_result["errors"].append(execution_result["error"])
            if execution_result.get("explain_result"):
                syntax_result["explain_result"] = execution_result["explain_result"]
        return syntax_result

    @classmethod
    def fix_common_errors(cls, sql: str) -> str:
        """修复常见的 SQL 错误"""
        sql = cls.extract_sql(sql)
        sql = sql.rstrip(";")
        lines = [line for line in sql.split("\n") if line.strip()]
        return "\n".join(lines)

    @classmethod
    def format_for_display(cls, sql: str) -> str:
        """格式化 SQL 用于显示"""
        sql = cls.extract_sql(sql)
        if sql.strip() and not sql.strip().endswith(";"):
            sql = sql + ";"
        return sql

    @classmethod
    def get_table_names(cls, sql: str) -> List[str]:
        """从 SQL 中提取表名"""
        sql_upper = sql.upper()
        tables = []
        patterns = [
            r"FROM\s+([`\"'a-zA-Z0-9_]+)",
            r"JOIN\s+([`\"'a-zA-Z0-9_]+)",
        ]
        for pattern in patterns:
            for match in re.findall(pattern, sql_upper, re.IGNORECASE):
                table = match.strip("`\"'").lower()
                if table and table not in tables:
                    tables.append(table)
        return tables

    @classmethod
    def extract_multiple_sql(cls, content: str) -> List[str]:
        """从内容中提取多个 SQL 语句"""
        sqls = []
        pattern = r"```(?:sql)?\s*\n?(.*?)\n?```"
        for match in re.findall(pattern, content, re.DOTALL | re.IGNORECASE):
            sql = match.strip()
            if sql and cls.is_select_query(sql):
                sqls.append(sql)
        if sqls:
            return sqls

        lines = content.strip().split("\n")
        current_sql, in_sql_block = [], False
        for line in lines:
            stripped = line.strip()
            if stripped.upper().startswith(("SELECT", "WITH")):
                in_sql_block = True
            if in_sql_block:
                current_sql.append(line)
                if stripped.endswith(";"):
                    sql = "\n".join(current_sql).strip()
                    if sql and cls.is_select_query(sql):
                        sqls.append(sql)
                    current_sql, in_sql_block = [], False
        if current_sql:
            sql = "\n".join(current_sql).strip()
            if sql and cls.is_select_query(sql):
                sqls.append(sql)
        return sqls
EOF
```

正则校验存在误判和漏判，例如 `WHERE note LIKE '%update%'` 会被错误拦截，`WITH ... UPDATE` 可能漏过，生产必须用 `sqlglot` AST 解析 + SQL Security Gateway。

### 2.9 数据库配置 `db_config.py`

```bash
cat > /data/chatbi/apps/service/db_config.py << 'EOF'
"""
数据库配置管理，支持同一个ip多个数据库以及多个ip的数据库
"""

from dotenv import load_dotenv
load_dotenv("/data/chatbi/apps/service/.env", override=True)

import os
from typing import Dict, Any, Optional, List
from dataclasses import dataclass


@dataclass
class DatabaseConfig:
    """单数据库实例配置."""
    host: str
    port: int = 3306
    user: str = ""
    password: str = ""
    charset: str = "utf8mb4"
    default_database: Optional[str] = None
    name: Optional[str] = None

    @property
    def databases(self) -> List[str]:
        """DB_NAME_x 按逗号拆成库列表，如 'smp,bfpms_prod' → ['smp','bfpms_prod']"""
        if not self.default_database:
            return []
        return [x.strip() for x in self.default_database.split(",") if x.strip()]

    @property
    def entry_database(self) -> Optional[str]:
        """连库时用的入口库（第一个）"""
        dbs = self.databases
        return dbs[0] if dbs else None

    def to_dict(self, database: Optional[str] = None) -> Dict[str, Any]:
        """不传 database 时用入口库（第一个库）"""
        config = {
            "host": self.host, "port": self.port, "user": self.user,
            "password": self.password, "charset": self.charset
        }
        db = database if database is not None else self.entry_database
        if db:
            config["database"] = db
        return config


class DatabaseConfigManager:
    """数据库配置管理."""

    _instance = None
    _configs: Dict[str, DatabaseConfig] = {}
    _default_name: Optional[str] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._load_from_env()
        return cls._instance

    def _load_from_env(self):
        """从环境变量中加载数据库配置."""
        configs = {}
        default_name = None

        host_keys = [k for k in os.environ.keys() if k.startswith("DB_HOST_")]
        if host_keys:
            for key in host_keys:
                suffix = key.replace("DB_HOST_", "")
                name = suffix.lower()

                config = DatabaseConfig(
                    name=name,
                    host=os.environ.get(f"DB_HOST_{suffix}", ""),
                    port=int(os.environ.get(f"DB_PORT_{suffix}", 3306)),
                    user=os.environ.get(f"DB_USER_{suffix}", ""),
                    password=os.environ.get(f"DB_PASSWORD_{suffix}", ""),
                    charset=os.environ.get(f"DB_CHARSET_{suffix}", "utf8mb4"),
                    default_database=os.environ.get(f"DB_NAME_{suffix}")
                )
                if config.host:
                    configs[name] = config

            default_name = os.environ.get("DB_DEFAULT", list(configs.keys())[0] if configs else None)

        if not configs:
            default_config = DatabaseConfig(
                name="default",
                host=os.environ.get("DB_HOST", "192.168.x.x"),
                port=int(os.environ.get("DB_PORT", 3306)),
                user=os.environ.get("DB_USER", ""),
                password=os.environ.get("DB_PASSWORD", ""),
                charset=os.environ.get("DB_CHARSET", "utf8mb4"),
                default_database=os.environ.get("DB_NAME")
            )
            configs["default"] = default_config
            default_name = "default"

        self._configs = configs
        self._default_name = default_name

    def add_config(self, name: str, config: DatabaseConfig):
        """新增数据库配置."""
        self._configs[name] = config

    def get_config(self, name: Optional[str] = None) -> Optional[DatabaseConfig]:
        """获取数据库配置."""
        if name is None:
            name = self._default_name
        return self._configs.get(name)

    def get_all_configs(self) -> Dict[str, DatabaseConfig]:
        """获取所有数据库配置."""
        return self._configs

    def get_database_list(self, config_name: Optional[str] = None) -> List[str]:
        """返回 .env 里声明的库列表，不连库。
        DB_NAME_1=smp,bfpms_prod → ['smp','bfpms_prod']
        """
        config = self.get_config(config_name)
        if not config:
            return []
        return config.databases

    def set_default(self, name: str):
        """设置默认的数据库."""
        if name in self._configs:
            self._default_name = name

    def get_default_name(self) -> Optional[str]:
        """获取默认的数据库配置."""
        return self._default_name
        
    def get_connection_dict(self, config_name: Optional[str] = None,
                            database: Optional[str] = None) -> Dict[str, Any]:
        """获取数据库"""
        config = self.get_config(config_name)
        if not config:
            raise ValueError(f"Database config not found: {config_name or self._default_name}")
        return config.to_dict(database=database)

db_config_manager = DatabaseConfigManager()
EOF
```

说明：

- 原文 `DB_DEFAULT=1` 实际是匹配 `DB_HOST_1` 的后缀，代码已支持；

- 未配置 `DB_HOST` 且没有 `DB_HOST_*` 时，默认配置的 host 为空，会在连接时报错，属于快速失败，便于发现配置缺失；

- `DatabaseConfigManager` 是单例，进程启动时读取环境变量，后续不会自动刷新。修改配置后需重启进程。

### 2.10 Prompt 模板 `prompt_templates.py`

```bash
cat > /data/chatbi/apps/service/prompt_templates.py << 'EOF'
"""
Prompt 模板管理
"""

from typing import Optional


class PromptTemplates:
    """Prompt 模板集合"""
    
    # Text2SQL 系统提示词
    TEXT2SQL_SYSTEM = """你是一个专业的 SQL 生成助手。你的任务是根据用户的问题和提供的数据库表结构，生成准确的 SQL 查询语句。

## 要求
1. 只生成 SQL 语句，不要有多余的解释
2. 根据提供的表结构选择合适的表和字段
3. SQL 语句要符合 MySQL 语法
4. 如果问题不明确，给出最合理的 SQL
5. 生成的 SQL 用 ```sql 代码块包裹

## 数据库说明
- bfpms_prod: 项目管理数据库，包含项目、任务、工时等表
- smp: 企业管理系统数据库，包含项目、审批、预算等表

## 注意事项
- 表名和字段名在 SQL 中需要用反引号 ` 包裹
- 字符串比较注意大小写
- 聚合函数使用 GROUP BY 时，SELECT 中的字段必须都在 GROUP BY 中或是聚合函数
- 表关联时注意使用正确的 JOIN 条件
- 字段名如果包含特殊字符或中文，需要用反引号包裹"""

    # Text2SQL 用户提示词模板
    TEXT2SQL_USER = """用户问题：{question}

可用的数据库表结构如下：
{schema_context}

请根据以上表结构，生成能够回答用户问题的 SQL 查询语句。
只输出 SQL 代码，不要添加额外说明。"""

    # SQL 修正系统提示词
    SQL_FIX_SYSTEM = """你是一个 SQL 修正专家。请修正以下有错误的 SQL 语句，使其能够正确执行。

## 要求
1. 只输出修正后的 SQL 语句
2. 保持原有查询意图不变
3. 修正语法错误
4. 如果无法修正，说明原因"""

    # SQL 解释系统提示词
    SQL_EXPLAIN_SYSTEM = """你是一个 SQL 解释专家。请用通俗易懂的语言解释以下 SQL 语句的含义。

## 要求
1. 用中文解释
2. 说明查询的目的
3. 解释关键条件和聚合逻辑
4. 如果有复杂关联，说明表之间的关系"""

    @classmethod
    def text2sql_user(cls, question: str, schema_context: str) -> str:
        """构建 Text2SQL 用户提示词"""
        return cls.TEXT2SQL_USER.format(
            question=question,
            schema_context=schema_context
        )
    
    @classmethod
    def text2sql_messages(
        cls,
        question: str,
        schema_context: str,
        system_prompt: Optional[str] = None
    ) -> list:
        """构建 Text2SQL 完整消息列表"""
        system = system_prompt or cls.TEXT2SQL_SYSTEM
        user = cls.text2sql_user(question, schema_context)
        
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ]
    
    @classmethod
    def fix_sql_messages(cls, sql: str, error: Optional[str] = None) -> list:
        """构建 SQL 修正消息列表"""
        content = f"有错误的 SQL：\n```sql\n{sql}\n```"
        if error:
            content += f"\n\n错误信息：{error}"
        
        return [
            {"role": "system", "content": cls.SQL_FIX_SYSTEM},
            {"role": "user", "content": content}
        ]
    
    @classmethod
    def explain_sql_messages(cls, sql: str) -> list:
        """构建 SQL 解释消息列表"""
        return [
            {"role": "system", "content": cls.SQL_EXPLAIN_SYSTEM},
            {"role": "user", "content": f"请解释以下 SQL：\n```sql\n{sql}\n```"}
        ]
EOF
```

说明：

- 生产环境建议把库说明、术语和业务规则拆到 Knowledge Center 或 Semantic Layer，而不是写死在 Prompt 中。

### 2.11 基础整合 `chatbi_service.py`

```bash
cat > /data/chatbi/apps/service/chatbi_service.py << 'EOF'
"""
ChatBI 服务：整合检索 + LLM 生成 SQL
"""

import os
import sys
import re
from typing import Optional, Dict, Any

from dotenv import load_dotenv
load_dotenv("/data/chatbi/apps/service/.env")

from .llm_service import LLMServiceFactory

sys.path.insert(0, "/data/chatbi/apps/rag")
from retrieval_service_2 import RetrievalService


class ChatBIService:
	"""ChatBI 服务：检索 + LLM 生成 SQL"""
    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        **kwargs,
    ):
   	 """
        初始化 ChatBI 服务
        
        Args:
            llm_provider: LLM 提供商 (deepseek, openai)
            llm_model: 模型名称
            api_key: API Key
            top_k: 检索返回的表数量
            **kwargs: 其他参数传递给 LLM
        """
        
        # 初始化检索服务
        print("初始化检索服务...")
        self.retrieval = RetrievalService()

	    # 初始化 LLM 服务
        print(f"初始化 LLM 服务: {llm_provider}")
        if api_key is None:
            api_key = os.getenv(f"{llm_provider.upper()}_API_KEY")
        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

		# 获取 API Key（优先级：参数 > 环境变量）
        self.llm = LLMServiceFactory.get_service(
            llm_provider, model_name=llm_model, api_key=api_key, **kwargs,
        )
        self.top_k = top_k
        self.provider = llm_provider
        print("ChatBI 服务初始化完成")

    def generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs,
    ) -> Dict[str, Any]:
    	"""
        根据问题生成 SQL
        
        Args:
            question: 用户问题
            top_k: 检索返回的表数量（默认使用初始化时的值）
            temperature: LLM 温度参数
            max_tokens: 最大输出 token 数
            **kwargs: 其他 LLM 参数
        
        Returns:
            Dict: 包含 sql, schema_context, tables 等信息
        """
        # 1. 检索相关表结构
        k = top_k or self.top_k
        schema_context = self.retrieval.build_schema_context(
            question=question, top_k=k,
        )
        # 2. 获取检索到的表信息（用于返回）
        tables = self.retrieval.search(question=question, top_k=k)

		# 3. 构建 Prompt，调用 LLM 生成 SQL
        messages = self.llm.format_messages(
            system_prompt=self._build_system_prompt(),
            user_prompt=self._build_user_prompt(question, schema_context),
        )
        response = self.llm.chat(messages=messages, temperature=temperature, max_tokens=max_tokens, **kwargs)
        # 4. 提取 SQL（从响应中提取代码块）
        sql = self._extract_sql(response.content)

        return {
            "question": question,
            "sql": sql,
            "full_response": response.content,
            "schema_context": schema_context,
            "tables": tables,
            "model": response.model,
            "usage": response.usage,
        }

    def _build_system_prompt(self) -> str:
    	"""构建系统提示词"""
        return """你是一个专业的 SQL 生成助手。你的任务是根据用户的问题和提供的数据库表结构，生成准确的 SQL 查询语句。

要求：
1. 只生成 SQL 语句，不要有多余的解释
2. 根据提供的表结构选择合适的表和字段
3. SQL 语句要符合 MySQL 语法
4. 如果问题不明确，给出最合理的 SQL
5. 如果无法生成，返回空字符串

生成的 SQL 直接用 ```sql 代码块包裹。"""

    def _build_user_prompt(self, question: str, schema_context: str) -> str:
    	"""构建用户提示词"""
        return f"""用户问题：{question}

可用的数据库表结构如下：
{schema_context}

请根据以上表结构，生成能够回答用户问题的 SQL 查询语句。
只输出 SQL 代码，不要添加额外说明。"""

    def _extract_sql(self, content: str) -> str:
    	"""从 LLM 响应中提取 SQL 代码"""
    	# 尝试提取 ```sql ... ``` 代码块
        match = re.search(r"```sql\s*\n?(.*?)\n?```", content, re.DOTALL | re.IGNORECASE)
        if match:
            return match.group(1).strip()
        # 尝试提取 ``` ... ``` 代码块
        match = re.search(r"```\s*\n?(.*?)\n?```", content, re.DOTALL)
        if match:
            return match.group(1).strip()
        # 如果都没有，返回全部内容（可能是纯 SQL）
        return content.strip()

    def stream_generate_sql(
        self, question: str, top_k: Optional[int] = None,
        temperature: float = 0.3, max_tokens: int = 2000, **kwargs,
    ):
    	"""
        流式生成 SQL
        
        Yields:
            str: 流式输出的文本片段
        """
        k = top_k or self.top_k
        schema_context = self.retrieval.build_schema_context(question=question, top_k=k)
        messages = self.llm.format_messages(
            system_prompt=self._build_system_prompt(),
            user_prompt=self._build_user_prompt(question, schema_context),
        )
        yield from self.llm.stream_chat(
            messages=messages, temperature=temperature, max_tokens=max_tokens, **kwargs,
        )


if __name__ == "__main__":
    if not os.getenv("DEEPSEEK_API_KEY"):
        print("请设置环境变量: export DEEPSEEK_API_KEY=your_key")
        exit(1)
    service = ChatBIService()
    question = "统计每人项目管理的个数"
    result = service.generate_sql(question)
    print("=" * 80)
    print(f"问题: {result['question']}")
    print("=" * 80)
    print(f"生成的 SQL:\n{result['sql']}")
    print("=" * 80)
    print(f"使用的模型: {result['model']}")
    print(f"Token 使用: {result['usage']}")
EOF
```

说明：

- `api_key` 的读取通用化，`deepseek` 读取 `DEEPSEEK_API_KEY`，`openai` 读取 `OPENAI_API_KEY`；

- 本文件未接入 SQL 校验，只验证“检索 + LLM → SQL”。校验版本见 2.13；

- `load_dotenv` 失败不报错，但会在后续因 Key 缺失而失败，属预期行为。

chatbi_service.py检索服务使用有如下方式：

- 通过命令行使用

  ```bash
  # 设置 API Key
  export DEEPSEEK_API_KEY="your_api_key_here"
  # 测试*
  cd /data/chatbi
  source venv/bin/activate
  
  python -m apps.service.chatbi_service
  ```

  示例输出节选

  ```text
  (venv) [opsadm@bd-node-06 chatbi]$ python -m apps.service.chatbi_service
  初始化检索服务...
  Loading weights: 100%|██████████████████████████████████████████████████████████████████████████████████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6863.91it/s]
  初始化 LLM 服务: deepseek
  ChatBI 服务初始化完成
  ================================================================================
  问题: 统计每人项目管理的个数
  ================================================================================
  生成的 SQL:
  SELECT pm_id AS user_id, COUNT(*) AS project_count
  FROM dms_hour_project_t
  WHERE status = 1
  GROUP BY pm_id;
  ================================================================================
  使用的模型: deepseek-flash
  Token 使用: {'prompt_tokens': 1372, 'completion_tokens': 36, 'total_tokens': 1408, 'prompt_tokens_details': {'cached_tokens': 0}, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 1372}
  ```

  

- 在代码程序中引用

  ```python
  from service.chatbi_service import ChatBIService
  
  # 初始化
  service = ChatBIService()
  
  # 生成 SQL
  result = service.generate_sql("统计每人项目管理的个数")
  
  print("SQL:", result["sql"])
  print("使用的表:", [t["table"] for t in result["tables"]])
  ```

  

- 在流式中输出

  ```python
  service = ChatBIService()
  
  for chunk in service.stream_generate_sql("统计每人项目管理的个数"):
      print(chunk, end="")
  ```

  

### 2.12 使用 Prompt 模板整合 `chatbi_service_byprompt.py`

```bash
cat > /data/chatbi/apps/service/chatbi_service_byprompt.py << 'EOF'
"""
ChatBI 服务：整合检索 + LLM 生成 SQL（使用 PromptTemplates）
"""

import os
import sys
from typing import Optional, Dict, Any

from dotenv import load_dotenv
load_dotenv("/data/chatbi/apps/service/.env")

from .llm_service import LLMServiceFactory
from .prompt_templates import PromptTemplates

sys.path.insert(0, "/data/chatbi/apps/rag")
from retrieval_service_2 import RetrievalService


class ChatBIService:
    """ChatBI 服务：检索 + LLM 生成 SQL"""

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        **kwargs
    ):
        """
        初始化 ChatBI 服务

        Args:
            llm_provider: LLM 提供商 (deepseek, openai)
            llm_model: 模型名称
            api_key: API Key
            top_k: 检索返回的表数量
            **kwargs: 其他参数传递给 LLM
        """
        # 初始化检索服务
        print("初始化检索服务...")
        self.retrieval = RetrievalService()

        # 初始化 LLM 服务
        print(f"初始化 LLM 服务: {llm_provider}")

        # 获取 API Key（优先级：参数 > 环境变量）
        if api_key is None:
            api_key = os.getenv(f"{llm_provider.upper()}_API_KEY")

        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        self.top_k = top_k
        self.provider = llm_provider

        print("ChatBI 服务初始化完成")

    def generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ) -> Dict[str, Any]:
        """
        根据问题生成 SQL

        Args:
            question: 用户问题
            top_k: 检索返回的表数量（默认使用初始化时的值）
            temperature: LLM 温度参数
            max_tokens: 最大输出 token 数
            **kwargs: 其他 LLM 参数

        Returns:
            Dict: 包含 sql, schema_context, tables 等信息
        """
        # 1. 检索相关表结构
        k = top_k or self.top_k
        schema_context = self.retrieval.build_schema_context(
            question=question,
            top_k=k
        )

        # 2. 获取检索到的表信息（用于返回）
        tables = self.retrieval.search(question=question, top_k=k)

        # 3. 构建 Prompt（使用 PromptTemplates）
        messages = PromptTemplates.text2sql_messages(
            question=question,
            schema_context=schema_context
        )

        # 4. 调用 LLM 生成 SQL
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )

        # 5. 提取 SQL（从响应中提取代码块）
        sql = self._extract_sql(response.content)

        return {
            "question": question,
            "sql": sql,
            "full_response": response.content,
            "schema_context": schema_context,
            "tables": tables,
            "model": response.model,
            "usage": response.usage
        }

    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL 代码"""
        import re

        # 尝试提取 ```sql ... ``` 代码块
        match = re.search(r"```sql\s*\n?(.*?)\n?```", content, re.DOTALL | re.IGNORECASE)
        if match:
            return match.group(1).strip()

        # 尝试提取 ``` ... ``` 代码块
        match = re.search(r"```\s*\n?(.*?)\n?```", content, re.DOTALL)
        if match:
            return match.group(1).strip()

        # 如果都没有，返回全部内容（可能是纯 SQL）
        return content.strip()

    def stream_generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ):
        """
        流式生成 SQL

        Yields:
            str: 流式输出的文本片段
        """
        k = top_k or self.top_k
        schema_context = self.retrieval.build_schema_context(
            question=question,
            top_k=k
        )

        # 使用 PromptTemplates.text2sql_messages()
        messages = PromptTemplates.text2sql_messages(
            question=question,
            schema_context=schema_context
        )

        yield from self.llm.stream_chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )

    def fix_sql(self, sql: str, error: Optional[str] = None) -> Dict[str, Any]:
        """修正有错误的 SQL"""
        messages = PromptTemplates.fix_sql_messages(sql, error)
        response = self.llm.chat(messages=messages, temperature=0.2)

        return {
            "original_sql": sql,
            "fixed_sql": self._extract_sql(response.content),
            "full_response": response.content,
            "model": response.model
        }

    def explain_sql(self, sql: str) -> Dict[str, Any]:
        """解释 SQL 语句"""
        messages = PromptTemplates.explain_sql_messages(sql)
        response = self.llm.chat(messages=messages, temperature=0.2)

        return {
            "sql": sql,
            "explanation": response.content,
            "model": response.model
        }


if __name__ == "__main__":
    # 测试
    if not os.getenv("DEEPSEEK_API_KEY"):
        print("请设置环境变量: export DEEPSEEK_API_KEY=your_key")
        exit(1)

    service = ChatBIService()

    question = "统计每人项目管理的个数"
    result = service.generate_sql(question)

    print("=" * 80)
    print(f"问题: {result['question']}")
    print("=" * 80)
    print(f"生成的 SQL:\n{result['sql']}")
    print("=" * 80)
    print(f"使用的模型: {result['model']}")
    print(f"Token 使用: {result['usage']}")
EOF
```

说明：这一版与 `chatbi_service.py` 的差别只是 Prompt 来源改为 `PromptTemplates`。删除了原来的 `_build_system_prompt` 和 `_build_user_prompt` 方法，避免两处维护 Prompt 内容。

简单验证命令及结果如下

```bash
cd /data/chatbi
source venv/bin/activate

python -c "
from apps.service.chatbi_service_byprompt import ChatBIService

print('=== 测试 ChatBI 服务(使用提示词模板) ===')
service = ChatBIService()

question = '统计每人项目管理的个数'
print(f'问题: {question}')
print()

result = service.generate_sql(question)

print('=' * 60)
print('生成的 SQL:')
print('-' * 60)
print(result['sql'])
print('=' * 60)
print(f'使用的模型: {result[\"model\"]}')
if result['usage']:
    print(f'Token 使用: {result[\"usage\"]}')
print(f'检索到的表: {[t[\"table\"] for t in result[\"tables\"]]}')
"

# 运行结果
=== 测试 ChatBI 服务(使用提示词模板) ===
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 8093.12it/s]
初始化 LLM 服务: deepseek
ChatBI 服务初始化完成
问题: 统计每人项目管理的个数

============================================================
生成的 SQL:
------------------------------------------------------------
SELECT pm_id, COUNT(*) AS project_count
FROM `dms_project_t`
WHERE status = 2
GROUP BY pm_id;
============================================================
使用的模型: deepseek-v4-flash
Token 使用: {'prompt_tokens': 1491, 'completion_tokens': 32, 'total_tokens': 1523, 'prompt_tokens_details': {'cached_tokens': 0}, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 1491}
检索到的表: ['dms_project_his_t', 'dms_hour_project_t', 'dms_project_t', 'dms_budget_proj_t', 'dms_approval_t']
```



### 2.13 加 SQL 校验整合 `chatbi_service_bypromptandsqlvalidator.py`

上面`2.12 使用 Prompt 模板整合 `chatbi_service_byprompt.py 示例出现的sql其实不能运行，这一版在 2.12 基础上增加 SQL 校验和自动修复，解决“生成的 SQL 语法正确但不可执行”的问题。

本示例实现的是根据检索的问题，自动生成可运行的sql，并且支持多个数据库ip和同ip下多个实例。

以下内容修改涉及上述示例或新增的内容。

#### 2.13.1、修改检索服务

为支持多数据库验证，`build_schema_context()` 需要同时返回涉及的数据库列表，供后续 SQL 校验选择连接。

创建 `retrieval_service_withsqlvalidator.py`

```python
cat > /data/chatbi/apps/rag/retrieval_service_withsqlvalidator.py << 'EOF'
import pickle

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer


class RetrievalService:
    def __init__(
        self,
        model_name="BAAI/bge-m3",
        index_file="/data/chatbi/vector/chatbi.index",
        metadata_file="/data/chatbi/vector/metadata.pkl",
    ):
        self.model = SentenceTransformer(model_name)
        self.index = faiss.read_index(index_file)

        with open(metadata_file, "rb") as f:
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
EOF
```

简单验证：

```bash
cd /data/chatbi
source venv/bin/activate

python -c "
import sys
sys.path.insert(0, '/data/chatbi/apps/rag')
from retrieval_service_withsqlvalidator import RetrievalService

service = RetrievalService()
question = '统计每人项目管理的个数'
context, databases = service.build_schema_context(question, top_k=5)
print(f'检索到的数据库: {databases}')
print(f'上下文长度: {len(context)} 字符')
print(context[:500])
"
```

示例输出：

```
检索服务初始化完成，共 196 张表
检索到的数据库: ['smp']
上下文长度: 3165 字符

数据库: smp
表名: dms_project_his_t
说明: 项目调整记录
字段列表:
  - proj_his_id (int(11)) 主键
  - iuser_id (int(11)) 添加人
...
```

说明：

- `build_schema_context()` 返回值从 `str` 改为 `tuple`，调用方需同步调整，不要新旧接口混用；

- `databases` 是集合转列表，顺序不稳定。若后续逻辑依赖首个数据库，建议在调用方排序或显式传优先库。

#### 2.13.2、修改后的整合检索服务

```python
cat > /data/chatbi/apps/service/chatbi_service_bypromptandsqlvalidator.py << 'EOF'

"""
ChatBI 服务：整合检索 + LLM 生成 SQL + 自动验证
支持多数据库自动识别和验证
"""

from dotenv import load_dotenv
load_dotenv("/data/chatbi/apps/service/.env")

import os
import sys
from typing import Optional, Dict, Any, List

from .llm_service import LLMServiceFactory
from .prompt_templates import PromptTemplates
from .sql_validator import SQLValidator
from .db_config import DatabaseConfigManager

# 导入检索服务
sys.path.insert(0, "/data/chatbi")
sys.path.insert(0, "/data/chatbi/apps")
sys.path.insert(0, "/data/chatbi/apps/service")
from rag.retrieval_service_withsqlvalidator import RetrievalService


class ChatBIService:
    """ChatBI 服务：检索 + LLM 生成 SQL + 自动验证"""

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        db_config_name: Optional[str] = None,
        auto_fix: bool = True,
        max_retry: int = 2,
        **kwargs,
    ):
        """
        初始化 ChatBI 服务

        Args:
            llm_provider: LLM 提供商 (deepseek, openai)
            llm_model: 模型名称
            api_key: API Key
            top_k: 检索返回的表数量
            db_config_name: 默认数据库配置名称（用于验证）
            auto_fix: 是否自动修复无效的 SQL
            max_retry: 最大重试次数
            **kwargs: 其他参数传递给 LLM
        """
        # 初始化检索服务
        print("初始化检索服务...")
        self.retrieval = RetrievalService()

        # 初始化 LLM 服务
        print(f"初始化 LLM 服务: {llm_provider}")

        # 获取 API Key（优先级：参数 > 环境变量）
        if api_key is None:
            api_key = os.getenv(f"{llm_provider.upper()}_API_KEY")

        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs,
        )

        self.top_k = top_k
        self.provider = llm_provider
        self.validator = SQLValidator
        self.db_manager = DatabaseConfigManager()
        self.default_db_config = db_config_name or self.db_manager.get_default_name()
        self.auto_fix = auto_fix
        self.max_retry = max_retry

        print(f"默认数据库配置: {self.default_db_config}")
        print(f"自动修复: {'开启' if auto_fix else '关闭'}")
        print("ChatBI 服务初始化完成")

    def generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        validate: bool = True,
        execute_validate: bool = True,
        db_config_name: Optional[str] = None,
        auto_fix: Optional[bool] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        根据问题生成 SQL，自动识别数据库

        Args:
            question: 用户问题
            top_k: 检索返回的表数量
            temperature: LLM 温度参数
            max_tokens: 最大输出 token 数
            validate: 是否验证 SQL
            execute_validate: 是否通过数据库执行验证
            db_config_name: 数据库配置名称（可选，默认使用初始化配置）
            auto_fix: 是否自动修复（可选，默认使用初始化配置）
            **kwargs: 其他 LLM 参数

        Returns:
            Dict: 包含 sql, validation, databases, primary_database 等信息
        """
        # 1. 检索相关表结构，同时获取涉及的所有数据库
        k = top_k or self.top_k
        schema_context, databases = self.retrieval.build_schema_context(
            question=question,
            top_k=k,
        )

        tables = self.retrieval.search(question=question, top_k=k)

        # 2. 自动确定验证用的数据库
        primary_db = None
        if databases:
            first = str(databases[0])
            primary_db = first.split(",")[0].strip() if "," in first else first.strip()
            if not primary_db:
                primary_db = None

        config_name = db_config_name or self.default_db_config
        fix_enabled = auto_fix if auto_fix is not None else self.auto_fix

        print(f"检索到的数据库: {databases}")
        print(f"验证使用数据库: {primary_db}")

        # 3. 构建 Prompt
        messages = PromptTemplates.text2sql_messages(
            question=question,
            schema_context=schema_context,
        )

        # 4. 生成并验证 SQL
        sql, validation_result, fixed_count, fix_history = self._generate_and_validate(
            messages=messages,
            db_config_name=config_name,
            db_name=primary_db,
            auto_fix=fix_enabled,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

        sql_display = self.validator.format_for_display(sql) if sql else sql

        # 5. 构建返回结果
        return {
            "question": question,
            "sql": sql,
            "sql_display": sql_display,
            "validation": validation_result,
            "is_valid": validation_result.get("valid", False) if validation_result else False,
            "fixed_count": fixed_count,
            "fix_history": fix_history,
            "databases": databases,
            "primary_database": primary_db,
            "schema_context": schema_context,
            "tables": tables,
            "model": validation_result.get("model") if validation_result else None,
            "usage": validation_result.get("usage") if validation_result else None,
            "db_config_name": config_name,
            "db_name": primary_db,
        }

    def _generate_and_validate(
        self,
        messages: List[Dict[str, str]],
        db_config_name: str,
        db_name: Optional[str] = None,
        auto_fix: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        retry_count: int = 0,
        fix_history: List[Dict[str, Any]] = None,
        **kwargs,
    ) -> tuple:
        """
        生成并验证 SQL，必要时自动修复或重新生成

        Returns:
            tuple: (sql, validation_result, fixed_count, fix_history)
        """
        if fix_history is None:
            fix_history = []

        # 调用 LLM 生成 SQL
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

        sql_raw = response.content
        sql = self.validator.extract_sql(sql_raw)

        # 验证 SQL
        validation_result = self.validator.validate(
            sql,
            execute=True,
            db_config_name=db_config_name,
            db_name=db_name,
        )

        # 如果验证通过，直接返回
        if validation_result.get("valid", False):
            validation_result["model"] = response.model
            validation_result["usage"] = response.usage
            return sql, validation_result, len(fix_history), fix_history

        # 验证失败，尝试修复
        if auto_fix and retry_count < self.max_retry:
            # 记录修复历史
            fix_history.append({
                "attempt": retry_count + 1,
                "sql": sql,
                "error": (
                    validation_result.get("errors", ["未知错误"])[0]
                    if validation_result.get("errors") else "未知错误"
                ),
                "validation": validation_result,
            })

            # 尝试自动修复
            fixed_sql = self.validator.fix_common_errors(sql)

            if fixed_sql != sql:
                re_validation = self.validator.validate(
                    fixed_sql,
                    execute=True,
                    db_config_name=db_config_name,
                    db_name=db_name,
                )

                if re_validation.get("valid", False):
                    re_validation["model"] = response.model
                    re_validation["usage"] = response.usage
                    return fixed_sql, re_validation, len(fix_history), fix_history

            # 尝试从多个 SQL 中提取
            all_sqls = self.validator.extract_multiple_sql(sql_raw)
            if len(all_sqls) > 1:
                for s in all_sqls:
                    v = self.validator.validate(
                        s,
                        execute=True,
                        db_config_name=db_config_name,
                        db_name=db_name,
                    )
                    if v.get("valid", False):
                        v["model"] = response.model
                        v["usage"] = response.usage
                        v["selected_from_multiple"] = True
                        return s, v, len(fix_history), fix_history

            # 使用 LLM 重新生成（带错误信息）
            error_msg = (
                validation_result.get("errors", ["未知错误"])[0]
                if validation_result.get("errors") else "未知错误"
            )
            fix_messages = PromptTemplates.fix_sql_messages(sql, error_msg)

            return self._generate_and_validate(
                messages=fix_messages,
                db_config_name=db_config_name,
                db_name=db_name,
                auto_fix=auto_fix,
                temperature=temperature + 0.1,
                max_tokens=max_tokens,
                retry_count=retry_count + 1,
                fix_history=fix_history,
                **kwargs,
            )

        # 达到最大重试次数或自动修复关闭
        validation_result["model"] = response.model
        validation_result["usage"] = response.usage
        validation_result["auto_fix"] = auto_fix
        validation_result["max_retry_reached"] = retry_count >= self.max_retry

        return sql, validation_result, len(fix_history), fix_history

    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL 代码"""
        return self.validator.extract_sql(content)

    def stream_generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs,
    ):
        """
        流式生成 SQL

        Yields:
            str: 流式输出的文本片段
        """
        k = top_k or self.top_k
        schema_context, _ = self.retrieval.build_schema_context(
            question=question,
            top_k=k,
        )

        messages = PromptTemplates.text2sql_messages(
            question=question,
            schema_context=schema_context,
        )

        yield from self.llm.stream_chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    def fix_sql(
        self,
        sql: str,
        error: Optional[str] = None,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """修正有错误的 SQL"""
        config_name = db_config_name or self.default_db_config

        fixed = self.validator.fix_common_errors(sql)
        validation = self.validator.validate(
            fixed,
            execute=True,
            db_config_name=config_name,
            db_name=db_name,
        )

        if validation.get("valid", False):
            return {
                "original_sql": sql,
                "fixed_sql": fixed,
                "full_response": "自动修复成功",
                "model": "local",
                "auto_fixed": True,
                "validation": validation,
            }

        messages = PromptTemplates.fix_sql_messages(sql, error)
        response = self.llm.chat(messages=messages, temperature=0.2)

        fixed_sql = self.validator.extract_sql(response.content)
        validation = self.validator.validate(
            fixed_sql,
            execute=True,
            db_config_name=config_name,
            db_name=db_name,
        )

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": response.content,
            "model": response.model,
            "auto_fixed": False,
            "validation": validation,
        }

    def explain_sql(self, sql: str) -> Dict[str, Any]:
        """解释 SQL 语句"""
        messages = PromptTemplates.explain_sql_messages(sql)
        response = self.llm.chat(messages=messages, temperature=0.2)

        return {
            "sql": sql,
            "explanation": response.content,
            "model": response.model,
        }

    def validate_sql(
        self,
        sql: str,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """验证 SQL 语句"""
        config_name = db_config_name or self.default_db_config
        return self.validator.validate(
            sql,
            execute=True,
            db_config_name=config_name,
            db_name=db_name,
        )

    def get_tables_from_sql(self, sql: str) -> List[str]:
        return self.validator.get_table_names(sql)

    def get_databases(self, db_config_name: Optional[str] = None) -> List[str]:
        config_name = db_config_name or self.default_db_config
        return self.db_manager.get_database_list(config_name)


if __name__ == "__main__":
    # 测试
    if not os.getenv("DEEPSEEK_API_KEY"):
        print("请设置环境变量: export DEEPSEEK_API_KEY=your_key")
        exit(1)

    service = ChatBIService(auto_fix=True, max_retry=3)

    question = "统计每人项目管理的个数"
    result = service.generate_sql(question)

    print("=" * 80)
    print(f"问题: {result['question']}")
    print("=" * 80)
    print(f"可用的 SQL:\n{result['sql']}")
    print("=" * 80)
    print(f"SQL 是否可用: {'是' if result['is_valid'] else '否'}")
    print(f"涉及数据库: {result.get('databases', [])}")
    print(f"验证使用数据库: {result.get('primary_database')}")

    if result.get("validation"):
        v = result["validation"]
        print("验证结果:")
        print(f"  - 是 SELECT: {v.get('is_select', False)}")
        print(f"  - 安全: {v.get('is_safe', False)}")
        if v.get("errors"):
            print(f"  - 错误: {v['errors']}")

    if result.get("fixed_count", 0) > 0:
        print(f"  - 修复次数: {result['fixed_count']}")

    print("=" * 80)
    print(f"使用的模型: {result.get('model')}")
    if result.get("usage"):
        print(f"Token 使用: {result['usage']}")
EOF
```



#### 2.13.3、增加数据库配置

此处增加了多数据库配置，内容详见 `2.9 数据库配置 db_config.py`  章节，严格来说该部分与本章专题关系不大。

#### 2.13.4 、验证

此处验证的是该章节下的带上提示词与SQL校验的流式与非流式的问答情况。

在验证该部分的时候，需要把环境变量配置好，也就是本章节的2.14（2.14章节介绍的是样例，需要将.example扩展名去掉）。

- 验证文件是否存在

  ```bash
  # 确认关键文件存在
  ls -la /data/chatbi/apps/rag/retrieval_service_withsqlvalidator.py
  ls -la /data/chatbi/apps/service/chatbi_service_bypromptandsqlvalidator.py
  ls -la /data/chatbi/apps/service/sql_validator.py
  ls -la /data/chatbi/apps/service/db_config.py
  ls -la /data/chatbi/apps/service/__init__.py
  ```

  

- 验证检索服务功能

  ```bash
  cd /data/chatbi
  source venv/bin/activate
  
  python -c "
  import sys
  sys.path.insert(0, '/data/chatbi/apps/rag')
  from retrieval_service_withsqlvalidator import RetrievalService
  
  print('=== 测试检索服务 ===')
  service = RetrievalService()
  
  question = '统计每人项目管理的个数'
  context, databases = service.build_schema_context(question, top_k=5)
  
  print(f'检索到的数据库: {databases}')
  print(f'上下文长度: {len(context)} 字符')
  print('上下文预览:')
  print(context[:500])
  "
  
  # 运行结果
  === 测试检索服务 ===
  Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 7754.41it/s]
  检索服务初始化完成，共 196 张表
  检索到的数据库: ['smp']
  上下文长度: 3165 字符
  上下文预览:
  
  
  数据库: smp
  表名: dms_project_his_t
  说明: 项目调整记录
  字段列表:
    - proj_his_id (int(11)) 主键
  ......
  ```
  
  
  
- 验证sql生成

  ```bash
  cd /data/chatbi
  source venv/bin/activate
  export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
  
  python -c "
  import sys
  sys.path.insert(0, '/data/chatbi')
  sys.path.insert(0, '/data/chatbi/apps')
  sys.path.insert(0, '/data/chatbi/apps/service')
  
  # 使用绝对导入
  from apps.service.chatbi_service_bypromptandsqlvalidator import ChatBIService
  
  print('=== 测试 ChatBI 服务（不验证SQL是否可用）===')
  
  service = ChatBIService(auto_fix=True, max_retry=2)
  
  question = '统计每人项目管理的个数'
  result = service.generate_sql(
      question,
      validate=False,
      execute_validate=False
  )
  
  print('=' * 60)
  print(f'问题: {result[\"question\"]}')
  print('=' * 60)
  print(f'生成的 SQL:\n{result[\"sql\"]}')
  print('=' * 60)
  print(f'涉及数据库: {result.get(\"databases\", [])}')
  print(f'主数据库: {result.get(\"primary_database\")}')
  "
  
  # 运行结果
  === 测试 ChatBI 服务（不验证SQL是否可用）===
  初始化检索服务...
  Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 7057.38it/s]
  检索服务初始化完成，共 196 张表
  初始化 LLM 服务: deepseek
  默认数据库配置: 1
  自动修复: 开启
  ChatBI 服务初始化完成
  检索到的数据库: ['smp']
  验证使用数据库: smp
  ============================================================
  问题: 统计每人项目管理的个数
  ============================================================
  生成的 SQL:
  SELECT
    `pm_id`,
    COUNT(*) AS project_count
  FROM `dms_hour_project_t`
  WHERE `status` = 1
    AND `pm_id` IS NOT NULL
  GROUP BY `pm_id`;
  ============================================================
  涉及数据库: ['smp']
  主数据库: smp
  ```

  

- 测试流程验证

  ```bash
  cd /data/chatbi
  source venv/bin/activate
  export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
  
  python -c "
  import sys
  sys.path.insert(0, '/data/chatbi')
  sys.path.insert(0, '/data/chatbi/apps')
  sys.path.insert(0, '/data/chatbi/apps/service')
  
  # 使用绝对导入
  from apps.service.chatbi_service_bypromptandsqlvalidator import ChatBIService
  
  print('=' * 70)
  print('Text2SQL 完整流程测试')
  print('=' * 70)
  
  service = ChatBIService(auto_fix=True, max_retry=3)
  
  questions = [
      '统计每人项目管理的个数',
      '查询最近30天的销售额趋势',
      '获取所有项目的名称和状态'
  ]
  
  for i, question in enumerate(questions, 1):
      print(f'\n测试 {i}: {question}')
      print('-' * 50)
      
      try:
          result = service.generate_sql(
              question,
              validate=True,
              execute_validate=True
          )
          
          print(f' SQL 生成成功')
          print(f'SQL:\n{result[\"sql\"]}')
          print(f'数据库: {result.get(\"databases\", [])}')
          print(f'是否有效: {result.get(\"is_valid\", False)}')
          
          if result.get('validation') and result['validation'].get('errors'):
              print(f'验证错误: {result[\"validation\"][\"errors\"]}')
              
      except Exception as e:
          print(f' 失败: {e}')
  "
  
  # 运行结果
  ======================================================================
  Text2SQL 完整流程测试
  ======================================================================
  初始化检索服务...
  Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 6912.40it/s]
  检索服务初始化完成，共 196 张表
  初始化 LLM 服务: deepseek
  默认数据库配置: 1
  自动修复: 开启
  ChatBI 服务初始化完成
  
  测试 1: 统计每人项目管理的个数
  --------------------------------------------------
  检索到的数据库: ['smp']
  验证使用数据库: smp
   SQL 生成成功
  SQL:
  SELECT
    u.`iuser_id` AS `user_id`,
    COUNT(DISTINCT p.`proj_id`) AS `project_count`
  FROM `dms_project_t` p
  LEFT JOIN `dms_hour_project_t` hp ON p.`proj_id` = hp.`proj_id`
  LEFT JOIN `dms_budget_proj_t` bp ON p.`proj_id` = bp.`budget_id`
  LEFT JOIN `dms_approval_t` a ON bp.`budget_id` = a.`budget_id`
  LEFT JOIN `dms_project_his_t` ph ON p.`proj_id` = ph.`proj_id`
  LEFT JOIN (
    SELECT `iuser_id`, `proj_id` FROM `dms_project_t`
    UNION ALL
    SELECT `pm_id`, `proj_id` FROM `dms_hour_project_t`
    UNION ALL
    SELECT `pm_id`, `budget_id` AS `proj_id` FROM `dms_budget_proj_t`
  ) u ON u.`proj_id` = p.`proj_id`
  WHERE p.`status` IN (1, 2, 3)
  GROUP BY u.`iuser_id`
  ORDER BY `project_count` DESC;
  数据库: ['smp']
  是否有效: False
  验证错误: ['SQL 执行错误: (1054, "Unknown column \'proj_id\' in \'field list\'")']
  
  测试 2: 查询最近30天的销售额趋势
  --------------------------------------------------
  检索到的数据库: ['bfpms_prod']
  验证使用数据库: bfpms_prod
   SQL 生成成功
  SQL:
  SELECT '未找到销售额相关表' AS message;
  数据库: ['bfpms_prod']
  是否有效: True
  
  测试 3: 获取所有项目的名称和状态
  --------------------------------------------------
  检索到的数据库: ['bfpms_prod', 'smp']
  验证使用数据库: bfpms_prod
   SQL 生成成功
  SQL:
  SELECT `proj_name` AS `项目名称`, `status` AS `状态`
  FROM `smp`.`dms_project_t`;
  数据库: ['bfpms_prod', 'smp']
  是否有效: True
  ```

  

- 测试流式SQL生成

  ```bash
  cd /data/chatbi
  source venv/bin/activate
  export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
  
  python -c "
  import sys
  sys.path.insert(0, '/data/chatbi')
  sys.path.insert(0, '/data/chatbi/apps')
  sys.path.insert(0, '/data/chatbi/apps/service')
  
  # 使用绝对导入
  from apps.service.chatbi_service_bypromptandsqlvalidator import ChatBIService
  
  service = ChatBIService()
  
  question = '统计每人项目管理的个数'
  print(f'流式生成 SQL: {question}')
  print('=' * 50)
  
  for chunk in service.stream_generate_sql(question):
      print(chunk, end='', flush=True)
  print('\n' + '=' * 50)
  "
  
  # 运行结果
  初始化检索服务...
  Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 7325.13it/s]
  检索服务初始化完成，共 196 张表
  初始化 LLM 服务: deepseek
  默认数据库配置: 1
  自动修复: 开启
  ChatBI 服务初始化完成
  流式生成 SQL: 统计每人项目管理的个数
  ==================================================
  ```sql
  SELECT
    `pm_id`,
    COUNT(*) AS `project_count`
  FROM `dms_hour_project_t`
  WHERE `status` = 1
  GROUP BY `pm_id`;
  ```

  

### 2.14 环境变量样例 `.env.example`

这个部分也不是必须的，.env文件是必须的（前面样例代码已经加载了该文件），填写对应的值即可。

```bash
cat > /data/chatbi/apps/service/.env.example << 'EOF'
# ============ LLM 配置 ============
LLM_PROVIDER=deepseek

DEEPSEEK_API_KEY=<YOUR_DEEPSEEK_API_KEY>
DEEPSEEK_MODEL=deepseek-chat
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_TEMPERATURE=0.3
DEEPSEEK_MAX_TOKENS=2000
DEEPSEEK_TOP_P=0.9

# OpenAI 配置（可选）
OPENAI_API_KEY=<YOUR_OPENAI_API_KEY>
OPENAI_MODEL=gpt-3.5-turbo
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_TEMPERATURE=0.3
OPENAI_MAX_TOKENS=2000

# ============ 多数据库配置示例 ============
# 数据库实例 1（主库）
DB_HOST_1=<YOUR_DB_HOST>
DB_PORT_1=3306
DB_USER_1=chatbi_reader
DB_PASSWORD_1=<YOUR_DB_PASSWORD>
DB_NAME_1=<YOUR_DB_NAME>
DB_CHARSET_1=utf8mb4

# 数据库实例 2（可选，从库）
# DB_HOST_2=<YOUR_DB_HOST>
# DB_PORT_2=3306
# DB_USER_2=chatbi_reader
# DB_PASSWORD_2=<YOUR_DB_PASSWORD>
# DB_NAME_2=<YOUR_DB_NAME>
# DB_CHARSET_2=utf8mb4

# 默认使用的配置后缀，对应 DB_HOST_1 中的 1
DB_DEFAULT=1
EOF
```

说明：

- `.env.example` 只作为模板，需复制成 `.env` 后填入真实值，并将 `.env` 加入 `.gitignore`、`chmod 600`；

- `DB_DEFAULT` 应填后缀名（如 `1`），而不是文件名或配置对象；

## 3. 验证`chatbi_service.py`

该部分验证的是主程序整合检索服务(2.11 基础整合 `chatbi_service.py`)的步骤，但其没有使用到SQL校验与提示词模板，关于这两部分的验证在各自源码下面。

### 3.1 设置环境和APIkey

```bash
cd /data/chatbi
source venv/bin/activate

# 如果未设置，执行以下命令（替换为你的真实 Key）
export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
export OPENAI_API_KEY="<YOUR_OPENAI_API_KEY>"

# 验证是否设置成功
echo $DEEPSEEK_API_KEY
echo $OPENAI_API_KEY
```

### 3.2 验证检索服务

```bash
cd /data/chatbi
source venv/bin/activate

python -c "
# 设置目录
import sys
sys.path.insert(0, '/data/chatbi/apps/rag')

from retrieval_service_2 import RetrievalService

print('=== 测试检索服务 ===')
service = RetrievalService()

question = '统计每人项目管理的个数'
print(f'问题: {question}')
print()

context = service.build_schema_context(question, top_k=5)
print('检索到的表结构:')
print(context[:800])
print('...')
"
```

示例输出（节选）：

```bash
# 运行结果
=== 测试检索服务 ===
Loading weights: 100%|████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 4121.16it/s]
问题: 统计每人项目管理的个数

检索到的表结构:


数据库: smp
表名: dms_project_his_t
说明: 项目调整记录
字段列表:
- proj_his_id (int(11)) 主键
- iuser_id (int(11)) 添加人
...
- reason (varchar(500)) 调整原因
================================================================================
数据库: smp
表名: dms_project_t
说明: 项目
字段列表:
- proj_id (int(11)) 主键
- iuser_id (int(11)) 添加人
- idate (datetime) 添加时间
- uuser_id (int(11)) 修改人
- udate (datetime)
...
```



### 3.3 验证 LLM 连接

```bash
export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"

cd /data/chatbi
source venv/bin/activate

python -c "
import os
import requests

api_key = os.getenv('DEEPSEEK_API_KEY')
if not api_key:
    print('DEEPSEEK_API_KEY 未设置')
    exit(1)

url = 'https://api.deepseek.com/v1/chat/completions'
headers = {
    'Authorization': f'Bearer {api_key}',
    'Content-Type': 'application/json'
}
payload = {
    'model': 'deepseek-chat',
    'messages': [{'role': 'user', 'content': '你好，请回复"OK"'}],
    'max_tokens': 10
}

try:
    response = requests.post(url, headers=headers, json=payload, timeout=30)
    print(f'状态码: {response.status_code}')
    if response.status_code == 200:
        print(' API 连接成功')
        print(f'响应: {response.json()[\"choices\"][0][\"message\"][\"content\"]}')
    else:
        print(f'API 错误: {response.text}')
except Exception as e:
    print(f'连接失败: {e}')
"

# 运行输出
状态码: 200
 API 连接成功
响应: OK
```

示例输出：

```
状态码: 200
OK
```

说明：模型名以 DeepSeek 官方文档当前支持的为准。示例 `deepseek-chat` 为通用对话模型，代码不依赖返回模型名。

### 3.4 验证 SQL 生成

```bash
cd /data/chatbi
source venv/bin/activate

python -c "
from apps.service.chatbi_service import ChatBIService

print('=== 测试 ChatBI 服务 ===')
service = ChatBIService()

question = '统计每人项目管理的个数'
print(f'问题: {question}')
print()

result = service.generate_sql(question)

print('=' * 60)
print('生成的 SQL:')
print('-' * 60)
print(result['sql'])
print('=' * 60)
print(f'使用的模型: {result[\"model\"]}')
if result['usage']:
    print(f'Token 使用: {result[\"usage\"]}')
print(f'检索到的表: {[t[\"table\"] for t in result[\"tables\"]]}')
"
```

示例输出：

```bash
# 运行结果
=== 测试 ChatBI 服务 ===
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 8640.53it/s]
初始化 LLM 服务: deepseek
ChatBI 服务初始化完成
问题: 统计每人项目管理的个数

============================================================
生成的 SQL:
------------------------------------------------------------
SELECT iuser_id, COUNT(*) AS project_count
FROM dms_project_t
GROUP BY iuser_id;
============================================================
使用的模型: deepseek-v4-flash
Token 使用: {'prompt_tokens': 1394, 'completion_tokens': 27, 'total_tokens': 1421, 'prompt_tokens_details': {'cached_tokens': 0}, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 1394}
检索到的表: ['dms_project_his_t', 'dms_hour_project_t', 'dms_project_t', 'dms_budget_proj_t', 'dms_approval_t']
```

说明：示例输出中 `deepseek-v4-flash` 不是当前标准模型名，实际返回模型以 DeepSeek 服务为准。本文保留该示例只是为了让读者看到字段结构，代码不依赖模型名。

### 3.5 验证流式输出

```bash
python -c "
import sys
sys.path.insert(0, '/data/chatbi')
sys.path.insert(0, '/data/chatbi/apps')
sys.path.insert(0, '/data/chatbi/apps/service')

from apps.service.chatbi_service import ChatBIService

service = ChatBIService()
question = '统计每人项目管理的个数'
print(f'流式生成 SQL: {question}')
print('=' * 50)
for chunk in service.stream_generate_sql(question):
    print(chunk, end='', flush=True)
print()
"
```

说明：流式输出只用于展示，不做 SQL 校验。需要执行或校验时，仍要走非流式接口。

### 3.6 完整流程测试

```bash
cd /data/chatbi
source venv/bin/activate
# 执行
echo '"""Apps package"""' > apps/__init__.py


python << 'EOF'
import os
from apps.service.chatbi_service import ChatBIService

# 检查 API Key
api_key = os.getenv('DEEPSEEK_API_KEY')
if not api_key:
    print("请先设置环境变量: export DEEPSEEK_API_KEY=your_key")
    exit(1)

print("=" * 70)
print("Text2SQL 完整流程测试")
print("=" * 70)

# 初始化服务
print("\n1. 初始化 ChatBI 服务...")
service = ChatBIService()

# 测试问题
questions = [
    "统计每人项目管理的个数",
    "查询最近30天的销售额趋势",
    "获取所有项目的名称和状态"
]

for i, question in enumerate(questions, 1):
    print(f"\n{'=' * 70}")
    print(f"测试 {i}: {question}")
    print('-' * 70)
    
    try:
        result = service.generate_sql(question, top_k=3)
        print(f" SQL 生成成功")
        print(f"\n生成的 SQL:\n{result['sql']}")
        print(f"\n使用的表: {[t['table'] for t in result['tables']]}")
        
    except Exception as e:
        print(f"失败: {e}")

print("\n" + "=" * 70)
print("测试完成")
EOF
```

输出示例（节选）：

```bash
# 运行结果
======================================================================
Text2SQL 完整流程测试
======================================================================

1. 初始化 ChatBI 服务...
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 8231.85it/s]
初始化 LLM 服务: deepseek
ChatBI 服务初始化完成

======================================================================
测试 1: 统计每人项目管理的个数
----------------------------------------------------------------------
 SQL 生成成功

生成的 SQL:
SELECT iuser_id, COUNT(*) AS project_count
FROM smp.dms_project_t
GROUP BY iuser_id;

使用的表: ['dms_project_his_t', 'dms_hour_project_t', 'dms_project_t']

======================================================================
测试 2: 查询最近30天的销售额趋势
----------------------------------------------------------------------
 SQL 生成成功

生成的 SQL:
SELECT
    DATE(oper_time) AS sale_date,
    COUNT(*) AS order_count,
    SUM(CAST(JSON_EXTRACT(json_result, '$.totalAmount') AS DECIMAL(10,2))) AS total_sales
FROM bfpms_prod.sys_oper_log
WHERE business_type = 1
  AND title = '订单'
  AND oper_time >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
  AND oper_time < CURDATE()
GROUP BY DATE(oper_time)
ORDER BY sale_date;

使用的表: ['act_cmmn_ru_case_inst', 'act_cmmn_hi_case_inst', 'sys_oper_log']

======================================================================
测试 3: 获取所有项目的名称和状态
----------------------------------------------------------------------
 SQL 生成成功

生成的 SQL:
SELECT proj_name AS 项目名称, status AS 状态
FROM smp.dms_project_t;

使用的表: ['dms_project_his_t', 'dms_project_rev_t', 'dms_project_t']

======================================================================
测试完成
```



### 3.7 运行主程序

```bash
cd /data/chatbi
source venv/bin/activate

python -m apps.service.chatbi_service
```

说明：

- `python -m apps.service.chatbi_service` 要求 `/data/chatbi/apps/__init__.py` 存在。原文用 `echo '"""Apps package"""' > apps/__init__.py` 创建过；

- 若报 `No module named apps`，请确认工作目录是 `/data/chatbi`，且 `apps/__init__.py` 存在；

- 不需要额外 `sys.path` 插入，`-m` 方式以当前目录为基准。

输出示例（节选）：

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python -m apps.service.chatbi_service
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████| 391/391 [00:00<00:00, 7956.40it/s]
初始化 LLM 服务: deepseek
ChatBI 服务初始化完成
================================================================================
问题: 统计每人项目管理的个数
================================================================================
生成的 SQL:
SELECT iuser_id, COUNT(*) AS project_count
FROM dms_project_t
GROUP BY iuser_id;
================================================================================
使用的模型: deepseek-v4-flash
Token 使用: {'prompt_tokens': 1394, 'completion_tokens': 27, 'total_tokens': 1421, 'prompt_tokens_details': {'cached_tokens': 1280}, 'prompt_cache_hit_tokens': 1280, 'prompt_cache_miss_tokens': 114}
```



### 3.8 使用示例

```python
#!/usr/bin/env python
"""
LLM 服务使用示例
"""

import os
from service.llm_service import LLMServiceFactory
from service.config import LLMConfig


def demo_deepseek():
    """DeepSeek 使用示例"""
    
    # 方式一：直接使用工厂
    service = LLMServiceFactory.get_service(
        "deepseek",
        model_name="deepseek-chat",
        api_key=os.getenv("DEEPSEEK_API_KEY"),
        extra_params={
            "top_p": 0.9,
            "frequency_penalty": 0.0,
            "presence_penalty": 0.0,
        }
    )
    
    # 同步对话
	messages = [{"role": "user", "content": "请介绍一下你自己"}]
    
    response = service.chat(messages, temperature=0.7)
    print("同步响应:", response.content)
    print("Token 使用:", response.usage)
    
    # 流式对话
    print("\n流式响应:")
    for chunk in service.stream_chat(messages, temperature=0.7):
        print(chunk, end="")
    print()


def demo_with_config():
    """使用配置的方式"""
    
    # 从环境变量加载配置
    config = LLMConfig.from_env()
    
    service = LLMServiceFactory.get_service(
        config.provider,
        model_name=config.model_name,
        api_key=config.api_key,
        base_url=config.base_url,
        extra_params=config.extra_params
    )
    
    # 使用 system prompt
    system_prompt = "你是一个数据分析助手"
    user_prompt = "解释一下什么是销售额趋势分析"
    
    # 示例方法
    response = service.chat_with_prompt(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=0.5
    )
    
    print(response.content)


def demo_switch_llm():
    """切换不同 LLM"""
    
    # 切换到 DeepSeek
    service = LLMServiceFactory.get_service("deepseek", api_key=os.getenv("DEEPSEEK_API_KEY"))
    response = service.chat([{"role": "user", "content": "你好"}])
    
    # 切换到 OpenAI（需要配置 API Key）
    # service = LLMServiceFactory.get_service("openai", api_key=os.getenv("OPENAI_API_KEY"))
    # response = service.chat([{"role": "user", "content": "你好"}])
    
    print(response.content)


if __name__ == "__main__":
    demo_deepseek()
```



说明：

示例中如果直接 `from service.llm_service import ...`，需要工作目录在 `/data/chatbi/apps`，或显式 `sys.path.insert(0, "/data/chatbi/apps")`；

示例调用了 `service.chat_with_prompt(...)`，但 `BaseLLMService` 没有该方法，会报 `AttributeError`。请使用 `format_messages()` + `chat()` 组合。

### 3.9 扩展新 LLM

1. 创建新类继承 `BaseLLMService`

2. 实现 `chat` 和 `stream_chat` 方法

3. 注册到工厂：`LLMServiceFactory.register("新名称", 新类)`

```python
from service.llm_service import BaseLLMService, LLMServiceFactory

class AzureOpenAIService(BaseLLMService):
    def chat(self, messages, temperature=0.3, max_tokens=2000, **kwargs):
        ...

    def stream_chat(self, messages, temperature=0.3, max_tokens=2000, **kwargs):
        ...

LLMServiceFactory.register("azure", AzureOpenAIService)
```

说明：注册后，`ChatBIService` 通过 `LLMServiceFactory.get_service("azure", ...)` 即可切换，不需要修改业务层代码。

## 4. 常见问题与处理

| 问题                                   | 可能原因                              | 处理方式                                                    |
| :------------------------------------- | :------------------------------------ | :---------------------------------------------------------- |
| `ImportError: No module named apps`    | 工作目录不对或缺少 `apps/__init__.py` | `cd /data/chatbi`，创建 `apps/__init__.py`                  |
| `DEEPSEEK_API_KEY is required`         | 未设置环境变量或 `.env` 未加载        | `export DEEPSEEK_API_KEY=...`，确认 `load_dotenv` 路径      |
| `.env` 加载失败但无报错                | `python-dotenv` 未安装或路径错误      | `pip install python-dotenv`，确认文件路径                   |
| `sseclient` 导入失败                   | 未安装                                | `pip install sseclient-py`                                  |
| 检索服务与 LLM 服务同名冲突            | `sys.path` 顺序问题                   | 用绝对导入 `from apps.service...`，或统一使用 `-m`          |
| `build_schema_context` 返回 tuple 报错 | 调用方仍按 str 处理                   | 改为 `context, databases = ...`                             |
| SQL 校验全部失败                       | `DB_*` 环境变量不完整                 | 检查 `DB_HOST_1`、`DB_USER_1`、`DB_PASSWORD_1`、`DB_NAME_1` |
| `EXPLAIN` 报 Unknown column            | LLM 关联错误或字段不属于该表          | 这是校验目的，属于预期错误，检查 Prompt 和 Schema 上下文    |
| 跨库 SQL 无法执行                      | 连接库与 SQL 中库名不一致             | 显式写库名，或调整 `primary_database`                       |
| 返回模型名是 `deepseek-v4-flash`       | 示例输出与真实模型不一致              | 以官方模型名和返回 `model` 为准，不硬编码依赖               |
| 自动修复不生效                         | `auto_fix=False` 或已到 `max_retry`   | 检查初始化参数和返回 `max_retry_reached`                    |
| 多数据库检索顺序不稳定                 | `set` 转 `list`                       | 排序或显式指定 `primary_database`                           |

## 5. 本章验收标准

完成本章后，应满足：

1. `retrieval_service.py` 可执行，能返回 TopK 表及 score；
2. `retrieval_service_2.py` 可返回 Schema Context 字符串；
3. `retrieval_service_withsqlvalidator.py` 可返回 `(schema_context, databases)`；
4. `LLMServiceFactory` 可列出 `deepseek`，并可创建 `DeepSeekService`；
5. `DeepSeekService.chat` 在配置 `DEEPSEEK_API_KEY` 后可正常返回；
6. `PromptTemplates.text2sql_messages` 可生成 system + user 消息；
7. `SQLValidator.validate` 可区分 `is_select`、`is_safe`、执行结果；
8. `DatabaseConfigManager` 可从 `DB_HOST_1` 等环境变量读取配置，并支持默认配置后缀；
9. `ChatBIService.generate_sql` 可返回 `sql`、`schema_context`、`tables`、`model`、`usage`；
10. `chatbi_service_bypromptandsqlvalidator` 可在校验失败时自动修复或返回错误；
11. 至少 1 个问题能生成可执行 SQL，至少 1 个问题能正确暴露字段/关联错误；
12. 环境中不包含真实 API Key、数据库密码、Redis 密码；`.env` 权限 600，已加入 `.gitignore`。

## 6. 与下一章的衔接

本章完成了“检索 → Prompt → LLM → SQL → 基础校验”的最小闭环，并暴露了三个待解决点：

1. **Schema 上下文噪声**：`top_k=5` 仍可能带入无关表，导致 LLM 生成多余关联；
2. **Join 路径缺失**：当前 Schema 没有主外键和关系信息，LLM 容易错连；
3. **校验能力有限**：`EXPLAIN` 只能验证可解析，不能验证业务口径和结果正确。

------

### 附录：本章多版本文件对照

| 文件                                        | 解决的问题                       | 是否依赖 SQL 校验 | 后续是否推荐 |
| :------------------------------------------ | :------------------------------- | :---------------- | :----------- |
| `retrieval_service.py`                      | 基础检索                         | 否                | 参考学习     |
| `retrieval_service_2.py`                    | 返回 Schema Context              | 否                | 参考学习     |
| `retrieval_service_withsqlvalidator.py`     | 返回 Schema Context + 数据库列表 | 是                | **推荐**     |
| `chatbi_service.py`                         | 检索 + LLM 生成 SQL              | 否                | 参考学习     |
| `chatbi_service_byprompt.py`                | Prompt 模板化                    | 否                | 参考学习     |
| `chatbi_service_bypromptandsqlvalidator.py` | 生成 + 校验 + 自动修复           | 是                | **推荐**     |
| `llm_service.py`                            | LLM 抽象基类 + 工厂              | 无                | **必选**     |
| `llm_deepseek.py`                           | DeepSeek 实现                    | 无                | **必选**     |
| `llm_openai.py`                             | OpenAI 实现                      | 无                | 可选         |
| `config.py`                                 | LLM 配置                         | 无                | **必选**     |
| `prompt_templates.py`                       | Prompt 模板                      | 无                | **必选**     |
| `sql_validator.py`                          | 静态 + EXPLAIN 校验              | 是                | **必选**     |
| `db_config.py`                              | 多数据库配置                     | 是                | **必选**     |

