# 第4篇：、**基于 LLM 的 Text2SQL Agent 构建与 SQL 处理**


截至目前，已经基本上实现了一个企业级的Text2SQL 的agent了，目前已经做到了：

- Retrieval \+ LLM 已经解耦； 

- Prompt 独立； 

- DatabaseConfigManager 支持多数据源； 

- SQL 自动验证、自动修复； 

- 支持流式输出； 

- 支持多数据库识别。 

这些能力仍然有效，本章要做的是把它们从单一入口文件拆成可独立替换的组件。

**本章目标**：把上一章 `chatbi_service_bypromptandsqlvalidator.py` 中“检索 + 生成 + 校验 + 修复 + 执行”混在一起的职责拆开，形成 Agent、Validator、RepairAgent、MySQLService、Pipeline 五层结构，为后续接入 FastAPI、多数据库和更多 LLM 做准备。

**适用范围**：本章产物是后续 API 层、Agent 编排、Text2SQL 评测的基础。如果有多台机器均需部署，本章产物会被复用。

**前置条件**：

- 已完成第二章元数据采集，`/data/chatbi/knowledge/schema/schema.json`、`/data/chatbi/vector/chatbi.index`、`/data/chatbi/vector/metadata.pkl` 已生成；
- 已完成第三章检索服务，`retrieval_service_2.py` 可正常返回 Schema Context；
- 已完成 LLM 封装，`llm_service.py`、`llm_deepseek.py` 可正常调用；
- 已安装 `sqlglot`、`pymysql`、`sentence-transformers`、`faiss-cpu`；
- 已配置 `DEEPSEEK_API_KEY` 和数据库只读账号环境变量。

**本章产出**：

- `/data/chatbi/apps/agent/text2sql_agent.py`
- `/data/chatbi/apps/agent/sql_repair_agent.py`
- `/data/chatbi/apps/validator/sql_validator.py`
- `/data/chatbi/apps/service/mysql_service.py`
- `/data/chatbi/apps/workflow/pipeline.py`
- 修改 `/data/chatbi/apps/service/prompt_templates.py`
- 修改 `/data/chatbi/apps/rag/retrieval_service_2.py`
- 测试脚本 `/data/chatbi/tests/*.py`

**说明**：本章是教学简化的五层拆分，不等同于企业级 Agent 平台。本章不覆盖多租户、权限注入、SQL 安全网关、指标语义层、评测集和可观测性，这些将在后续章节或企业级设计中补齐。

## 0. 凭据与安全说明

本章涉及两类敏感信息，必须外置管理。

### 0.1 LLM API Key

DeepSeek 的 Key 不写入代码、文档、日志、截图和 Git。统一通过环境变量读取：

```bash
export DEEPSEEK_API_KEY="<YOUR_DEEPSEEK_API_KEY>"
```

如果历史文档或代码中已出现真实 Key，应立即到 DeepSeek 控制台撤销/轮换，并清理 Git 历史、截图和日志。

### 0.2 数据库凭据

使用只读账号，不要使用 root。连接信息通过 `DB_HOST_1`、`DB_PORT_1`、`DB_USER_1`、`DB_PASSWORD_1`、`DB_NAME_1` 等环境变量读取。`.env` 文件权限建议 `chmod 600`，并加入 `.gitignore`。

### 0.3 示例脱敏说明

文档中出现的 `192.168.x.x`、表数量 `189`/`67`、模型名 `deepseek-v4-flash`、数据库名 `smp`/`bfpms_prod` 等均为示例，读者应以实际环境为准。文档中不应出现真实内网 IP、真实密码、真实 Key。

## 1. 重构结构

当前的主程序入口文件为chatbi\_service\_bypromptandsqlvalidator\.py，实际上是一个Text2SQL Agent ，其实现功能如下：

- 检索（Retrieval）
- Prompt构造
- 调LLM
- SQL验证
- SQL修复
- SQL解释
- SQL流式生成
- 数据库选择

从软件扩展及适配角度上说，可能超过一个Agent应当承担的职责。以下是chatbi\_service\_bypromptandsqlvalidator\.py文件的实现逻辑按照五层结构设计进行修改，同时主程序入口文件改名为text2sql\_agent\.py。

### 1.1 五层结构设计

拆成“Agent（编排）\+ Validator（校验）\+ Repair（修复）\+ MySQLService（执行）\+ Pipeline（工作流）”五层结构。

### 1.2 重构后的目录结构

```bash
/data/chatbi/apps/
├── rag/
│   └── retrieval_service_2.py          # 检索服务
├── agent/
│   ├── text2sql_agent.py               # 程序入口（agent）
│   └── sql_repair_agent.py             # SQL修复agent
├── validator/
│   └── sql_validator.py                # SQL 校验
├── service/
│   ├── mysql_service.py                # 数据库服务
│   ├── llm_service.py                  # LLM 抽象基类和工厂
│   ├── llm_deepseek.py                 # DeepSeek 实现
│   ├── llm_openai.py                   # OpenAI 实现
│   ├── config.py                       # 配置管理
│   ├── prompt_templates.py             # 提示词模板
│   ├── db_config.py                    # 数据库配置管理
│   └── .env.example                    # 环境变量
├── workflow/
│   └── pipeline.py                     # 工作流串联
└── api/
    └── main.py                         # FastAPI 入口（后续）
```

重构后的代码结构工作流程如下：Text2SQLAgent \-\> SQLValidator \-\> SQLRepairAgent，这样更符合企业级架构。

### 1.3 职责边界说明

| 组件             | 负责                                  | 不负责                      | 失败时表现                          |
| :--------------- | :------------------------------------ | :-------------------------- | :---------------------------------- |
| Text2SQLAgent    | 检索、构造 Prompt、调用 LLM、提取 SQL | 连库校验、执行、修复        | 返回空 SQL 或异常                   |
| SQLValidator     | sqlglot 语法解析、EXPLAIN、受限执行   | 调用 LLM 修复               | 返回 errors 列表和 validation_level |
| SQLRepairAgent   | 根据错误调用 LLM 生成修复建议         | 判断表/字段是否存在、执行   | 返回 fixed_sql 和语法验证结果       |
| MySQLService     | 统一封装连接、查询、EXPLAIN           | 业务编排、Prompt 构造       | 抛出 RuntimeError                   |
| Text2SQLPipeline | 串联生成、校验、修复、再校验、执行    | 具体 Prompt 和 SQL 解析细节 | 返回 success=False 和 steps         |

**说明**：拆分的目的是让“生成”和“校验”、“修复”和“执行”各自可替换、可测试。Agent 不直接连数据库，避免 LLM 生成的 SQL 在 Agent 内部被意外执行。

## 2. text2sql_agent.py
### 2.1 设计说明

功能：Text2SQL Agent，负责检索、构建 Prompt、调用 LLM 生成 SQL。

### 2.2 代码实现

本 Agent 只做“检索 → 构造 Prompt → 调用 LLM → 提取 SQL”，不做校验、不执行、不修复。主程序入口从 `chatbi_service_bypromptandsqlvalidator.py` 改名为 `text2sql_agent.py`，原因是原入口同时承担了验证、修复、解释、流式、数据库选择等职责，超出单个 Agent 的合理边界。

```python
cat > /data/chatbi/apps/agent/text2sql_agent.py << 'EOF'

"""
Text2SQL Agent：检索 + LLM 生成 SQL
"""

import os
import sys
from typing import Optional, Dict, Any, List, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../service'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../rag'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../validator'))

from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
from prompt_templates import PromptTemplates
from db_config import DatabaseConfigManager
from retrieval_service_2 import RetrievalService
from sql_validator import SQLValidator

class Text2SQLAgent:
    """
    Text2SQL Agent
    负责检索、构建 Prompt、调用 LLM 生成 SQL
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        db_config_name: Optional[str] = None,
        **kwargs
    ):
        """初始化 Text2SQL Agent"""
        print("初始化检索服务...")
        self.retrieval = RetrievalService()

        print(f"初始化 LLM 服务: {llm_provider}")

        if api_key is None and llm_provider == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
        elif api_key is None and llm_provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        self.top_k = top_k
        self.db_manager = DatabaseConfigManager()
        self.default_db_config = db_config_name or self.db_manager.get_default_name()

    def _retrieve_tables(self, question: str, top_k: int) -> Tuple[str, List[Dict], List[str]]:
        """检索相关表"""
        k = top_k or self.top_k
        schema_context, databases = self.retrieval.build_schema_context(
            question=question,
            top_k=k
        )
        tables = self.retrieval.search(question=question, top_k=k)

        print(f"检索到的数据库: {databases}")
        return schema_context, tables, databases

    def _build_prompt(self, question: str, schema_context: str) -> Tuple[str, str, List[Dict[str, str]]]:
        """
        构建 Prompt
        
        Returns:
            tuple: (system_prompt, user_prompt, messages)
        """
        system_prompt = PromptTemplates.TEXT2SQL_SYSTEM
        user_prompt = PromptTemplates.text2sql_user(question, schema_context)
        messages = PromptTemplates.text2sql_messages(
            question=question,
            schema_context=schema_context
        )
        return system_prompt, user_prompt, messages

    def _call_llm(self, messages: List[Dict[str, str]],
                  temperature: float = 0.3,
                  max_tokens: int = 2000,
                  **kwargs) -> Dict[str, Any]:
        """调用 LLM 生成 SQL"""
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )
        return {
            "content": response.content,
            "model": response.model,
            "usage": response.usage
        }

    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL"""
        return SQLValidator.extract_sql(content)

    def generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ) -> Dict[str, Any]:
        """
        生成 SQL
        
        Returns:
            Dict: 包含 sql, schema_context, tables, databases, prompts 等信息
        """
        # 1. 检索相关表
        schema_context, tables, databases = self._retrieve_tables(
            question=question,
            top_k=top_k or self.top_k
        )

        # 2. 构建 Prompt
        system_prompt, user_prompt, messages = self._build_prompt(question, schema_context)

        # 3. 调用 LLM
        llm_response = self._call_llm(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        )

        # 4. 提取 SQL
        sql = self._extract_sql(llm_response["content"])

        databases = sorted(databases)
        
        return {
            "question": question,
            "sql": sql,
            "sql_raw": llm_response["content"],
            "schema_context": schema_context,
            "tables": tables,
            "databases": databases,
            "primary_database": databases[0] if databases else None,
            "model": llm_response["model"],
            "usage": llm_response["usage"],
            "prompts": {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "messages": messages
            }
        }

    def stream_generate_sql(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        **kwargs
    ):
        """流式生成 SQL"""
        schema_context, _, _ = self._retrieve_tables(
            question=question,
            top_k=top_k or self.top_k
        )

        _, _, messages = self._build_prompt(question, schema_context)

        for chunk in self.llm.stream_chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs
        ):
            yield chunk

    def get_prompt_info(self, question: str, top_k: Optional[int] = None) -> Dict[str, Any]:
        """
        获取 Prompt 信息（不调用 LLM，用于调试和预览）
        
        Returns:
            Dict: 包含 system_prompt, user_prompt, messages, schema_context
        """
        schema_context, tables, databases = self._retrieve_tables(
            question=question,
            top_k=top_k or self.top_k
        )

        system_prompt, user_prompt, messages = self._build_prompt(question, schema_context)
        
        databases = sorted(databases)

        return {
            "question": question,
            "schema_context": schema_context,
            "tables": tables,
            "databases": databases,
            "primary_database": databases[0] if databases else None,
            "prompts": {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "messages": messages
            }
        }
EOF
```

**说明**：

- `_retrieve_tables()` 返回 `(schema_context, tables, databases)`，其中 `databases` 来自 `build_schema_context()` 的 tuple 返回值，调用方必须按 tuple 解包；

- `primary_database = databases[0]` 只是默认验证库。如果检索结果是 `list(set)` 顺序不稳定，建议在 Agent 内排序，或由调用方显式指定 `primary_database`；

- `_extract_sql()` 复用 `SQLValidator.extract_sql()`，确保 Agent 和 Validator 使用同一套提取逻辑；

- 本 Agent 不判断 SQL 是否可执行，这是 Pipeline 的职责。Agent 返回 `sql` 和 `sql_raw`，便于排查“LLM 原始输出”和“提取后 SQL”不一致的问题；

- `_retrieve_tables()` 会触发两次 embedding 计算（`build_schema_context` 内部也会调用 `search`）。生产环境建议合并为一次检索，例如先在 RetrievalService 里暴露 `search()`，再由 Agent 基于 `tables` 构造 schema_context；

- 返回结构说明：`generate_sql()` 返回的字典包含 `sql`、`sql_raw`、`schema_context`、`tables`、`databases`、`primary_database`、`model`、`usage`、`prompts`。其中：

  - `sql` 是提取后的 SQL，用于后续校验；
  - `sql_raw` 是 LLM 原始输出，用于排查提取逻辑是否误伤；
  - `schema_context` 是发给 LLM 的表结构上下文，用于复现 Prompt；
  - `tables` 是结构化检索结果，`databases` 是涉及的库名列表；
  - `prompts` 保存 system/user/messages，用于调试和审计。

  下游 Pipeline 只依赖 `sql` 和 `databases`，其余字段是诊断信息。如果后续 API 层不需要 `prompts`，可以在序列化时裁剪，但不要在 Agent 内删除，否则排查问题时会丢失上下文。

## 3. validator/sql_validator.py
### 3.1 设计说明

实现功能：

- 引入 `sqlglot.parse_one()` 做语法解析

- 验证流程：SQLGlot Parse → EXPLAIN → 真正执行

- 使用 `mysql_service.py` 替代直接 pymysql

`sqlglot` 把 SQL 解析成 AST，可以判断根节点类型、遍历所有表名、识别 DML/DDL 节点。本章仍保留正则作为第一道快速过滤，但真正的安全判断应逐步迁移到 AST。

### 3.2 代码实现

本版引入 `sqlglot` 做 AST 级语法解析，替代上一章的正则 + EXPLAIN 组合。验证流程为：`sqlglot Parse → EXPLAIN → 受限执行`。使用 `mysql_service.py` 替代直接 `pymysql`，便于后续扩展多数据库。

```python
cat > /data/chatbi/apps/validator/sql_validator.py << 'EOF'
"""
SQL 验证和修正工具
验证流程: sqlglot 语法解析 -> EXPLAIN 验证 -> 实际执行验证

安全边界说明：
- 真正的安全判断依赖 sqlglot AST：拒绝多语句、拒绝非查询类型（UPDATE/DELETE/INSERT）。
- is_safe_query() 的正则已降级为“AST 失败时的兜底”，不再前置拦截，避免把 WHERE note = 'update' 之类的字面量误判为危险操作。
- 企业级仍需 SQL Security Gateway、只读账号、行数/超时限制，本文件只是示例级静态校验。

validation_level 取值：
- syntax_only      : 只做了 sqlglot 语法解析，未连接数据库
- explain_failed   : sqlglot 通过，但 EXPLAIN 失败
- explain_passed   : sqlglot 和 EXPLAIN 都通过，但未真正执行（execute=False）
- execution_failed : EXPLAIN 通过，但实际执行失败
- full_validated   : 三层全部通过（execute=True 且执行成功）
"""

import os
import re
import sys
from typing import Any, Dict, List, Optional

import sqlglot
from sqlglot import expressions as exp
from sqlglot import parse_one
from sqlglot.errors import ParseError

# 添加 service 目录到路径
SERVICE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "../service")
)
if SERVICE_DIR not in sys.path:
    sys.path.insert(0, SERVICE_DIR)

from db_config import DatabaseConfigManager
from mysql_service import MySQLService


# 允许作为根节点的查询类型。
# 注意：不包含 exp.Subquery。顶层是 (SELECT ...) 时不能直接加 LIMIT，也不能作为"查询"直接执行，交给数据库报错更清晰。
_QUERY_TYPES = (exp.Select, exp.Union, exp.Intersect, exp.Except)


class SQLValidator:
    """SQL 验证和修正工具"""

    def __init__(self, db_config_name: Optional[str] = None):
        """
        初始化 SQL 验证器

        Args:
            db_config_name: 数据库配置名称
        """
        self.db_manager = DatabaseConfigManager()
        self.db_config_name = db_config_name or self.db_manager.get_default_name()

    # ------------------------------------------------------------------
    # SQL 提取
    # ------------------------------------------------------------------
    @staticmethod
    def extract_sql(content: str) -> str:
        """
        从 LLM 响应中提取 SQL 代码。

        优先级：
        1. ```sql ... ``` 代码块
        2. ``` ... ``` 代码块
        3. 第一个以 SELECT / WITH 开头的行，截取到末尾
        4. 以上都不命中时，返回原始内容（交给后续校验报错）

        返回前会剥离前置块注释，避免 `/* comment */ SELECT ...` 被 is_select_query() 误判。
        """
        match = re.search(
            r"```sql\s*\n?(.*?)\n?```",
            content,
            re.DOTALL | re.IGNORECASE,
        )
        if match:
            return match.group(1).strip()

        match = re.search(r"```\s*\n?(.*?)\n?```", content, re.DOTALL)
        if match:
            return match.group(1).strip()

        lines = content.strip().split("\n")
        for i, line in enumerate(lines):
            stripped = line.strip().upper()
            if stripped.startswith("SELECT") or stripped.startswith("WITH"):
                sql = "\n".join(lines[i:]).strip()
                # 剥离前置块注释
                sql = re.sub(r"^\s*/\*.*?\*/\s*", "", sql, flags=re.DOTALL)
                return sql

        return content.strip()

    # ------------------------------------------------------------------
    # 快速判断（仅用于字符串层面，不承担安全职责）
    # ------------------------------------------------------------------
    @staticmethod
    def is_select_query(sql: str) -> bool:
        """判断是否为 SELECT 查询（快速字符串检查，不作为安全判断依据）"""
        sql_upper = sql.strip().upper()
        return sql_upper.startswith("SELECT") or sql_upper.startswith("WITH")

    @staticmethod
    def is_safe_query(sql: str) -> bool:
        """
        判断是否为安全的查询（正则快速过滤）。

        注意：这只是一道兜底过滤，只在 AST 解析失败时使用。
        它会误判字符串字面量中的危险词，也会漏掉 CALL、LOAD DATA、SELECT ... INTO OUTFILE 等非常见写操作。不要单独依赖它。
        """
        sql_upper = sql.strip().upper()
        dangerous_keywords = [
            "DROP", "DELETE", "TRUNCATE", "ALTER", "CREATE", "INSERT", "UPDATE", "REPLACE", "GRANT", "REVOKE",
        ]
        for keyword in dangerous_keywords:
            if re.search(rf"\b{keyword}\b", sql_upper):
                return False
        return True

    # ------------------------------------------------------------------
    # 第一步：sqlglot 语法解析
    # ------------------------------------------------------------------
    def validate_syntax_sqlglot(self, sql: str) -> Dict[str, Any]:
        """
        使用 sqlglot 进行语法解析验证。

        流程：
        1. 拒绝空 SQL；
        2. 用 sqlglot.parse 解析全部语句，拒绝多语句；
        3. 检查 AST 根节点必须是查询类型；
        4. 解析失败时，用正则 is_safe_query 兜底做最后一道判断。

        Returns:
            Dict: {
                "valid": bool,
                "errors": List[str],
                "sql_parsed": str,
                "is_select": bool,
                "is_safe": bool,
            }
        """
        sql_clean = self.extract_sql(sql)
        result = {
            "valid": True,
            "errors": [],
            "sql_parsed": sql_clean,
            "is_select": False,
            "is_safe": True,
        }

        if not sql_clean:
            result["valid"] = False
            result["errors"].append("SQL 为空")
            return result

        try:
            parsed_list = sqlglot.parse(sql_clean, dialect="mysql")
            parsed_list = [p for p in parsed_list if p is not None]

            if len(parsed_list) == 0:
                result["valid"] = False
                result["errors"].append("sqlglot 无法解析该 SQL")
                return result

            if len(parsed_list) > 1:
                result["valid"] = False
                result["errors"].append(
                    f"拒绝多语句 SQL（检测到 {len(parsed_list)} 条语句）"
                )
                return result

            parsed = parsed_list[0]
            result["is_select"] = isinstance(parsed, _QUERY_TYPES)

            if not result["is_select"]:
                result["valid"] = False
                result["errors"].append(
                    f"AST 根节点不是查询类型（{type(parsed).__name__}），已拒绝"
                )
                return result

            result["sql_parsed"] = parsed.sql(dialect="mysql")
        except ParseError as e:
            result["is_safe"] = self.is_safe_query(sql_clean)
            result["valid"] = False
            result["errors"].append(f"SQL 语法错误: {str(e)}")
        except Exception as e:
            result["is_safe"] = self.is_safe_query(sql_clean)
            result["valid"] = False
            result["errors"].append(f"解析失败: {str(e)}")

        return result

    # ------------------------------------------------------------------
    # 第二步：EXPLAIN 验证
    # ------------------------------------------------------------------
    def validate_explain(
        self,
        sql: str,
        db_name: str,
        db_config_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        通过 EXPLAIN 验证 SQL 是否可执行。

        调用方通常是 validate()，传入的是 sqlglot 重新生成的 sql_parsed，理论上不会有注释和前置说明；这里保留 is_select_query 只作为防御。

        Returns:
            Dict: {"valid": bool, "error": str, "explain_result": list}
        """
        sql_clean = self.extract_sql(sql)
        result = {
            "valid": False,
            "error": None,
            "explain_result": None,
        }

        if not sql_clean:
            result["error"] = "SQL 为空"
            return result

        # 防御性检查：若被单独调用，仍拒绝明显非查询语句
        if not self.is_select_query(sql_clean):
            result["error"] = "只支持 SELECT 和 WITH 查询的 EXPLAIN 验证"
            return result

        config_name = db_config_name or self.db_config_name
        config = self.db_manager.get_config(config_name)
        if not config:
            result["error"] = f"未找到数据库配置: {config_name}"
            return result

        try:
            with MySQLService(config, db_name) as mysql_service:
                explain_result = mysql_service.execute_explain(sql_clean)
                result["valid"] = True
                result["explain_result"] = explain_result
        except Exception as e:
            result["error"] = str(e)
            result["valid"] = False

        return result

    # ------------------------------------------------------------------
    # 第三步：受限执行验证
    # ------------------------------------------------------------------
    def validate_execute(
        self,
        sql: str,
        db_name: str,
        db_config_name: Optional[str] = None,
        limit: int = 1,
    ) -> Dict[str, Any]:
        """
        真正执行 SQL 验证（强制限制外层行数）。

        实现方式：把原 SQL 包成子查询 SELECT * FROM (<sql>) AS _chatbi_sub LIMIT <limit>
        这样不依赖字符串判断原 SQL 是否已有 LIMIT，也避免子查询内 LIMIT 很大时外层不加限制的问题。

        已知限制：
        1、包装后子查询内的 ORDER BY 不保证影响外层顺序（MySQL 不保证子查询顺序），因此 result 的顺序可能与直接执行原 SQL 不同。这里只用于
          "验证可执行"，不追求结果精确排序。
        2、包装后的 SQL 会出现在返回的 sql_used 中，便于排查。

        Returns:
            Dict: {
                "valid": bool,
                "error": str,
                "result": list,
                "row_count": int,
                "sql_used": str,
            }
        """
        sql_clean = self.extract_sql(sql)
        result = {
            "valid": False,
            "error": None,
            "result": None,
            "row_count": 0,
            "sql_used": None,
        }

        if not sql_clean:
            result["error"] = "SQL 为空"
            return result

        config_name = db_config_name or self.db_config_name
        config = self.db_manager.get_config(config_name)
        if not config:
            result["error"] = f"未找到数据库配置: {config_name}"
            return result

        wrapped_sql = (
            f"SELECT * FROM ({sql_clean.rstrip(';')}) "
            f"AS _chatbi_sub LIMIT {limit}"
        )
        result["sql_used"] = wrapped_sql

        try:
            with MySQLService(config, db_name) as mysql_service:
                rows = mysql_service.fetch_all(wrapped_sql)
                result["valid"] = True
                result["result"] = rows
                result["row_count"] = len(rows)
        except Exception as e:
            result["error"] = str(e)
            result["valid"] = False

        return result

    # ------------------------------------------------------------------
    # 完整验证
    # ------------------------------------------------------------------
    def validate(
        self,
        sql: str,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        execute: bool = True,
        execute_limit: int = 1,
    ) -> Dict[str, Any]:
        """
        完整验证流程：sqlglot 解析 -> EXPLAIN -> 实际执行。

        executed 字段：
        - True  : 真正执行过 SQL（execute=True 且成功）
        - False : 只做了解析/EXPLAIN，或执行失败

        下游判断：
        - "SQL 是否可用"：看 valid 的值；
        - "SQL 是否真的跑过数据"：看 executed 执行。
        """
        # 第一步：sqlglot 语法解析
        syntax_result = self.validate_syntax_sqlglot(sql)
        syntax_result.setdefault("executed", False)

        if not syntax_result["valid"]:
            return syntax_result

        # 如果没有 db_name，只做语法验证
        if not db_name:
            syntax_result["validation_level"] = "syntax_only"
            return syntax_result

        # 第二步：EXPLAIN 验证
        explain_result = self.validate_explain(
            sql=syntax_result["sql_parsed"],
            db_name=db_name,
            db_config_name=db_config_name or self.db_config_name,
        )

        syntax_result["explain"] = {
            "valid": explain_result["valid"],
            "error": explain_result.get("error"),
            "explain_result": explain_result.get("explain_result"),
        }

        if not explain_result["valid"]:
            syntax_result["valid"] = False
            syntax_result["errors"].append(
                explain_result.get("error", "EXPLAIN 验证失败")
            )
            syntax_result["validation_level"] = "explain_failed"
            return syntax_result

        # 第三步：实际执行（如果开启）
        if execute:
            exec_result = self.validate_execute(
                sql=syntax_result["sql_parsed"],
                db_name=db_name,
                db_config_name=db_config_name or self.db_config_name,
                limit=execute_limit,
            )

            syntax_result["execution"] = {
                "valid": exec_result["valid"],
                "error": exec_result.get("error"),
                "row_count": exec_result.get("row_count", 0),
                "sql_used": exec_result.get("sql_used"),
                "result_preview": (
                    exec_result.get("result", [])[:5]
                    if exec_result.get("result")
                    else []
                ),
            }

            if not exec_result["valid"]:
                syntax_result["valid"] = False
                syntax_result["errors"].append(
                    exec_result.get("error", "执行验证失败")
                )
                syntax_result["validation_level"] = "execution_failed"
                syntax_result["executed"] = False
                return syntax_result

            syntax_result["executed"] = True
            syntax_result["validation_level"] = "full_validated"
            return syntax_result

        # execute=False：只做到 EXPLAIN
        syntax_result["executed"] = False
        syntax_result["validation_level"] = "explain_passed"
        return syntax_result

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------
    @staticmethod
    def fix_common_errors(sql: str) -> str:
        """修复常见的 SQL 错误（去空行、去尾分号）"""
        sql = SQLValidator.extract_sql(sql)
        sql = sql.rstrip(";")
        lines = [line for line in sql.split("\n") if line.strip()]
        return "\n".join(lines)

    @staticmethod
    def format_for_display(sql: str) -> str:
        """格式化 SQL 用于显示（补尾分号）"""
        sql = SQLValidator.extract_sql(sql)
        if sql.strip() and not sql.strip().endswith(";"):
            sql = sql + ";"
        return sql

    @staticmethod
    def get_table_names(sql: str) -> list:
        """从 SQL 中提取表名（优先 sqlglot，失败时正则兜底）"""
        try:
            parsed = parse_one(sql, dialect="mysql")
            tables = [
                str(t) for t in parsed.find_all(sqlglot.expressions.Table)
            ]
            return sorted(set(tables))
        except Exception:
            sql_upper = sql.upper()
            tables = []
            patterns = [
                r"FROM\s+([`\"'a-zA-Z0-9_]+)",
                r"JOIN\s+([`\"'a-zA-Z0-9_]+)",
            ]
            for pattern in patterns:
                matches = re.findall(pattern, sql_upper, re.IGNORECASE)
                for match in matches:
                    table = match.strip("`\"'").lower()
                    if table and table not in tables:
                        tables.append(table)
            return tables

    @staticmethod
    def extract_multiple_sql(content: str) -> List[str]:
        """
        从内容中提取多个 SQL 语句。

        只接受 ```sql ... ``` 或无语言标识的 ``` ... ``` 代码块。
        """
        sqls = []

        # 优先解析带语言标识的代码块
        pattern = r"```(\w*)\s*\n?(.*?)\n?```"
        matches = re.findall(pattern, content, re.DOTALL)
        for lang, body in matches:
            lang_lower = (lang or "").lower()
            if lang_lower not in ("sql", ""):
                # 非 SQL 代码块，跳过
                continue
            sql = body.strip()
            if sql and SQLValidator.is_select_query(sql):
                sqls.append(sql)

        if sqls:
            return sqls

        # 回退：从纯文本中按 SELECT/WITH 行提取
        lines = content.strip().split("\n")
        current_sql = []
        in_sql_block = False

        for line in lines:
            stripped = line.strip()
            upper = stripped.upper()
            if upper.startswith("SELECT") or upper.startswith("WITH"):
                in_sql_block = True

            if in_sql_block:
                current_sql.append(line)
                if stripped.endswith(";"):
                    sql = "\n".join(current_sql).strip()
                    if sql and SQLValidator.is_select_query(sql):
                        sqls.append(sql)
                    current_sql = []
                    in_sql_block = False

        if current_sql:
            sql = "\n".join(current_sql).strip()
            if sql and SQLValidator.is_select_query(sql):
                sqls.append(sql)

        return sqls
EOF
```

**说明**：

- 路径插入应为 `../service`，而不是 `.`。`sql_validator.py` 位于 `validator/`，`db_config.py`、`mysql_service.py` 位于 `service/`，插入 `.` 会找不到模块；
- `extract_sql()` 应返回从 `SELECT`/`WITH` 行开始的 SQL，而不是整段文本，否则前置说明会被带入 `EXPLAIN`；
- `validate()` 执行失败时不应把 `validation_level` 覆盖为 `full_validated`，失败分支应直接 `return`；
- `is_safe_query()` 的正则只能做示例级拦截，无法识别字符串字面量、函数调用、存储过程；`WITH ... UPDATE` 仅靠 `startswith("WITH")` 不够安全，生产应判断 AST 是否为 Select；
- `validate_execute()` 会真正执行 SQL，必须使用只读账号，并加 `LIMIT`、超时、行数上限。

### 3.3 安全边界与已知局限

- `sqlglot` 语法通过 ≠ 表/字段存在；
- `EXPLAIN` 通过 ≠ 业务口径正确；
- 执行通过 ≠ 结果符合预期；
- 三层验证只覆盖“可解析、可执行”，不覆盖“业务正确”。

**三层验证逐层含义**：

| 层级                      | 做什么                                                       | 能发现什么                                           | 不能发现什么                         |
| :------------------------ | :----------------------------------------------------------- | :--------------------------------------------------- | :----------------------------------- |
| `validate_syntax_sqlglot` | AST 解析 + 多语句拒绝 + 根节点类型检查；正则仅在解析失败时兜底 | 语法错误、多语句、非查询类型、AST 失败时的明显危险词 | 表/字段不存在、业务口径错误          |
| `validate_explain`        | 连库执行 `EXPLAIN`                                           | 表/字段不存在、权限不足、SQL 不可解析                | 结果是否正确、是否慢查询             |
| `validate_execute`        | 带 `LIMIT` 真正执行                                          | 运行时错误、空结果、类型问题                         | 业务口径、数据质量、结果是否符合预期 |

`validation_level` 的五个值说明：

- `syntax_only`：只做了 sqlglot 语法解析；
- `explain_failed`：sqlglot 通过，EXPLAIN 失败；
- `explain_passed`：sqlglot + EXPLAIN 通过，未真正执行（`execute=False`）；
- `execution_failed`：EXPLAIN 通过，实际执行失败；
- `full_validated`：三层全部通过（`execute=True` 且执行成功）。

`executed` 字段独立表示“是否真正执行过”，下游判断“可执行”看 `valid`，“真的跑过数据”看 `executed` 或 `execution.success`。

## 4. service/mysql_service.py
### 4.1 设计说明

功能：统一封装数据库连接和执行操作

### 4.2 代码实现

本服务统一封装连接、查询、`EXPLAIN`、元数据读取。后续接入 Postgres、Oracle、ClickHouse、StarRocks 时，只需新增 Service 实现，只要接口一致，Agent 和 Pipeline 不用改。

```python
cat > /data/chatbi/apps/service/mysql_service.py << 'EOF'

"""
MySQL 数据库服务
统一封装数据库连接和执行操作
"""

from typing import Optional, List, Dict, Any, Tuple
import pymysql
from pymysql import Error

try:
    from .db_config import DatabaseConfig
except ImportError:
    from db_config import DatabaseConfig


class MySQLService:
    """MySQL 数据库服务"""

    def __init__(self, config: DatabaseConfig, database: Optional[str] = None):
        """
        初始化 MySQL 服务

        Args:
            config: 数据库配置
            database: 数据库名称（可选）
        """
        self.config = config
        self.database = database or config.default_database
        self.connection = None
        self.cursor = None

    def connect(self) -> None:
        """连接数据库（幂等：已连接时直接返回）"""
        if self.connection is not None:
            return

        conn_config = self.config.to_dict()
        conn_config.setdefault("connect_timeout", 5)
        conn_config.setdefault("read_timeout", 30)
        conn_config.setdefault("autocommit", True)

        if self.database:
            conn_config["database"] = self.database

        try:
            self.connection = pymysql.connect(**conn_config)
            self.cursor = self.connection.cursor()
        except Error as e:
            # 连接失败时清理半开状态，避免下次 connect() 误判为已连接
            self.connection = None
            self.cursor = None
            raise RuntimeError(f"数据库连接失败: {e}")

    def close(self) -> None:
        """
        关闭连接。

        使用嵌套 try/finally 确保：
        - cursor.close() 抛异常时，connection 仍会被关闭；
        - connection.close() 抛异常时，属性仍会被置 None，避免残留半开连接。
        """
        try:
            if self.cursor:
                self.cursor.close()
        finally:
            self.cursor = None
            try:
                if self.connection:
                    self.connection.close()
            finally:
                self.connection = None

    def ping(self, reconnect: bool = True) -> bool:
        """
        检查连接是否有效。

        注意：当 connection 为 None 且 reconnect=True 时，会尝试建立连接，
        但按原有语义仍返回 False。如需"重连并返回 True"，请调用方在 ping()
        之后再次检查 self.connection。
        """
        if self.connection is None:
            if reconnect:
                self.connect()
            return False
        try:
            self.connection.ping(reconnect)
            return True
        except Error:
            return False

    def execute(self, sql: str) -> int:
        """
        执行 SQL（写操作，生产入口不应暴露给 Text2SQL 流程）

        Returns:
            int: 影响的行数
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            self.connection.commit()
            return self.cursor.rowcount
        except Error as e:
            self.connection.rollback()
            raise RuntimeError(f"SQL 执行失败: {e}")

    def fetch_all(self, sql: str) -> List[Tuple]:
        """
        执行查询并返回所有结果。

        注意：本方法不加 LIMIT，调用方需自行限制行数。

        Returns:
            List[Tuple]: 查询结果
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            return self.cursor.fetchall()
        except Error as e:
            raise RuntimeError(f"查询失败: {e}")

    def fetch_one(self, sql: str) -> Optional[Tuple]:
        """
        执行查询并返回一条结果

        Returns:
            Optional[Tuple]: 查询结果
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql)
            return self.cursor.fetchone()
        except Error as e:
            raise RuntimeError(f"查询失败: {e}")

    def execute_explain(self, sql: str) -> List[Tuple]:
        """
        执行 EXPLAIN 验证 SQL

        Returns:
            List[Tuple]: EXPLAIN 结果
        """
        explain_sql = f"EXPLAIN {sql.rstrip(';')}"
        return self.fetch_all(explain_sql)

    def get_tables(self, db_name: Optional[str] = None) -> List[str]:
        """
        获取数据库中的表列表

        Args:
            db_name: 数据库名称，默认使用当前数据库

        Returns:
            List[str]: 表名列表
        """
        target_db = db_name or self.database
        if not target_db:
            raise ValueError("未指定数据库名称")

        sql = """
            SELECT TABLE_NAME
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = %s
            ORDER BY TABLE_NAME
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql, (target_db,))
            return [row[0] for row in self.cursor.fetchall()]
        except Error as e:
            raise RuntimeError(f"获取表列表失败: {e}")

    def get_columns(self, table_name: str,
                    db_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        获取表的字段信息

        Args:
            table_name: 表名
            db_name: 数据库名称，默认使用当前数据库

        Returns:
            List[Dict]: 字段信息列表
        """
        target_db = db_name or self.database
        if not target_db:
            raise ValueError("未指定数据库名称")

        sql = """
            SELECT
                COLUMN_NAME,
                COLUMN_TYPE,
                IS_NULLABLE,
                COLUMN_KEY,
                IFNULL(COLUMN_COMMENT, '')
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = %s
            AND TABLE_NAME = %s
            ORDER BY ORDINAL_POSITION
        """
        if self.connection is None:
            self.connect()

        try:
            self.cursor.execute(sql, (target_db, table_name))
            columns = self.cursor.fetchall()
            return [
                {
                    "name": col[0],
                    "type": col[1],
                    "nullable": col[2],
                    "key": col[3],
                    "comment": col[4]
                }
                for col in columns
            ]
        except Error as e:
            raise RuntimeError(f"获取字段信息失败: {e}")

    def __enter__(self):
        """上下文管理器入口"""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """上下文管理器出口"""
        self.close()
EOF
```

**说明**：后续接入其他数据库时，建议保持接口一致：`connect()`、`close()`、`fetch_all()`、`fetch_one()`、`execute_explain()`。Agent 依赖的是抽象能力，不依赖具体数据库。

### 4.3 执行安全说明

- `fetch_all()` 默认不限行数，Pipeline 执行阶段必须自行加 `LIMIT` 或使用 `fetch_many(max_rows=...)`；
- `execute()` 支持写操作，生产入口不应暴露给 Text2SQL 流程，或改名为 `execute_write()` 并限制权限；
- 建议增加 `connect_timeout`、`read_timeout`，避免慢查询拖垮服务；
- Pipeline 执行阶段由 `_execute_with_limit()` 统一处理，采用 `SELECT * FROM (<sql>) AS _chatbi_sub LIMIT N` 包装方式强制限制外层行数，与 `SQLValidator.validate_execute()` 的处理方式一致。不要把它改回正则判断——子查询内已有 `LIMIT` 时，正则会把原 SQL 误判为"已有外层限制"，导致外层不再加限制，大表可能被拉全量。

## 5. agent/sql_repair_agent.py
### 5.1 修复链路说明

功能：基于验证错误信息调用 LLM 修复 SQL

例如：SQL\-\>Validator\-\>Unknown column\-\>SQLRepairAgent\-\>Prompt\-\>DeepSeek\-\>重新SQL

RepairAgent 适合修复“语法级、字段名拼写、表名别名、聚合写法”类错误。不适合修复“业务口径错误”“Join 路径错误”“指标定义错误”，因为这些问题需要 Schema 关系、指标语义和业务知识，单靠错误信息无法修复。

### 5.2 代码实现

本 Agent 根据验证错误信息调用 LLM 生成修复建议。修复链路为：`SQL → Validator → 错误 → RepairAgent → Prompt → LLM → 新 SQL → 语法验证`。默认只做语法级验证，不连接数据库。

```python
cat > /data/chatbi/apps/agent/sql_repair_agent.py << 'EOF'
"""
SQL Repair Agent
基于错误信息调用 LLM 修复 SQL

职责边界：
- 只做语法级修复：根据错误信息让 LLM 重新生成 SQL，并用 sqlglot 做语法验证。
- 不做数据库校验、不执行 SQL、不判断表/字段是否存在。
- is_valid=True 只代表语法通过，不代表可执行。Pipeline 必须在修复后重新调用 SQLValidator.validate() 做完整校验。
"""

import os
import sys
from typing import Optional, Dict, Any, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../service')))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../validator')))

from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
from prompt_templates import PromptTemplates
from db_config import DatabaseConfigManager
from sql_validator import SQLValidator


class SQLRepairAgent:
    """
    SQL 修复 Agent
    负责根据验证错误信息修复 SQL（只做语法验证）
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        db_config_name: Optional[str] = None,
        max_repair_attempts: int = 3,
        **kwargs
    ):
        """初始化 SQL 修复 Agent"""
        print(f"初始化 SQL 修复 Agent: {llm_provider}")

        if max_repair_attempts < 1:
            raise ValueError("max_repair_attempts 必须 >= 1")

        if api_key is None and llm_provider == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
        elif api_key is None and llm_provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        self.db_manager = DatabaseConfigManager()
        self.default_db_config = db_config_name or self.db_manager.get_default_name()
        self.max_repair_attempts = max_repair_attempts

        # 复用同一个 Validator，避免每次修复都新建 DatabaseConfigManager 单例
        self._validator = SQLValidator(self.default_db_config)

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------
    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL"""
        return SQLValidator.extract_sql(content or "")

    def _build_repair_prompt(self, sql: str, error: str) -> List[Dict[str, str]]:
        """构建修复 Prompt"""
        return PromptTemplates.fix_sql_messages(sql, error)

    def _validate_syntax(self, sql: str) -> Dict[str, Any]:
        """只做语法验证，不连接数据库"""
        return self._validator.validate_syntax_sqlglot(sql)

    @staticmethod
    def _empty_result(sql: str, error: str) -> Dict[str, Any]:
        """构建结构完整的失败结果，避免下游 KeyError"""
        return {
            "original_sql": sql,
            "fixed_sql": "",
            "full_response": "",
            "validation": {
                "valid": False,
                "errors": [error],
                "sql_parsed": "",
                "is_select": False,
                "is_safe": True,
            },
            "is_valid": False,
            "model": None,
            "usage": None,
        }

    # ------------------------------------------------------------------
    # 单次修复
    # ------------------------------------------------------------------
    def repair_sql(
        self,
        sql: str,
        error: str,
        temperature: float = 0.2,
        **kwargs
    ) -> Dict[str, Any]:
        """
        修复 SQL（只做语法验证）

        Args:
            sql: 有问题的 SQL
            error: 错误信息
            temperature: LLM 温度
            **kwargs: 透传给 LLM 的额外参数

        Returns:
            Dict: 包含修复后的 SQL 和语法验证结果，字段结构固定：
                  original_sql, fixed_sql, full_response, validation, is_valid, model, usage
        """
        # 剥离 DB 参数，避免透传给 LLM
        kwargs.pop("db_name", None)
        kwargs.pop("db_config_name", None)

        error_text = error or "未知错误"

        # 构建修复 Prompt
        messages = self._build_repair_prompt(sql, error_text)

        # 调用 LLM 修复，异常兜底为结构完整的失败结果
        try:
            response = self.llm.chat(
                messages=messages,
                temperature=temperature,
                **kwargs
            )
        except Exception as e:
            return self._empty_result(sql, f"LLM 调用失败: {e}")

        content = response.content or ""
        fixed_sql = self._extract_sql(content)

        # 只做语法验证，不连接数据库
        validation = self._validate_syntax(fixed_sql)

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": content,
            "validation": validation,
            "is_valid": bool(fixed_sql) and validation.get("valid", False),
            "model": response.model,
            "usage": response.usage,
        }

    # ------------------------------------------------------------------
    # 带重试的修复
    # ------------------------------------------------------------------
    def repair_with_retry(
        self,
        sql: str,
        error: str,
        **kwargs
    ) -> Dict[str, Any]:
        """
        带重试的 SQL 修复（只做语法验证）

        终止条件：
        1. 某次修复语法验证通过；
        2. LLM 返回空 SQL；
        3. 达到 max_repair_attempts。

        Returns:
            Dict: 包含最终修复结果和修复历史，字段结构固定：
                  original_sql, fixed_sql, full_response, validation,
                  is_valid, model, usage, repair_history, attempts, max_attempts_reached, terminated_early
        """
        # 避免透传给 LLM
        kwargs.pop("db_name", None)
        kwargs.pop("db_config_name", None)

        repair_history: List[Dict[str, Any]] = []
        current_sql = sql
        current_error = error or "未知错误"
        last_result = None

        terminated_early = False

        for attempt in range(1, self.max_repair_attempts + 1):
            result = self.repair_sql(
                sql=current_sql,
                error=current_error,
                **kwargs
            )
            last_result = result

            repair_history.append({
                "attempt": attempt,
                "sql": current_sql,
                "error": current_error,
                "fixed_sql": result["fixed_sql"],
                "is_valid": result["is_valid"],
                "validation": result["validation"],
            })

            if result["is_valid"]:
                result["repair_history"] = repair_history
                result["attempts"] = attempt
                result["max_attempts_reached"] = False
                result["terminated_early"] = False
                return result

            # 修复结果为空
            if not result["fixed_sql"]:
                current_error = "LLM 未返回有效 SQL"
                terminated_early = True
                break

            # 更新为当前修复结果继续尝试
            current_sql = result["fixed_sql"]
            errors = result["validation"].get("errors") or []
            current_error = errors[0] if errors else "SQL 仍然无效"

        # 达到最大尝试次数或提前终止
        if last_result is not None:
            last_result["repair_history"] = repair_history
            last_result["attempts"] = len(repair_history)
            last_result["max_attempts_reached"] = (
                len(repair_history) >= self.max_repair_attempts
            )
            last_result["terminated_early"] = terminated_early
            return last_result

        # 理论上不会走到这里（max_repair_attempts >= 1），兜底返回完整结构
        fallback = self._empty_result(sql, "未执行任何修复尝试")
        fallback["repair_history"] = []
        fallback["attempts"] = 0
        fallback["max_attempts_reached"] = False
        fallback["terminated_early"] = False
        return fallback
EOF
```

**说明**：

- `repair_with_retry()` 的 `**kwargs` 不应接收 `db_name`、`db_config_name`。这两个参数会一路透传到 `llm.chat()`，最终进入 DeepSeek payload，可能导致 API 报未知参数；
- `is_valid=True` 只代表 `sqlglot` 语法通过，不代表表/字段存在、也不代表可执行；
- Pipeline 必须在修复后重新调用 `SQLValidator.validate()`，不能只凭 RepairAgent 的语法验证判定成功；
- 测试用例中的 `users`、`customers` 表可能不存在，语法通过不代表可执行。

### 5.3 扩展多 LLM 的说明

后续可以把 RepairAgent 扩展为多 LLM 链：DeepSeek → Qwen → Claude。只要保持 `repair_sql()` 和 `repair_with_retry()` 接口一致，Pipeline 不需要改。

## 6. workflow/pipeline.py
### 6.1 工作流说明

功能：串联完整工作流

Pipeline 与直接调用 Agent 的区别：

| 调用方式                                    | 适用场景              | 是否校验 | 是否修复 | 是否执行 |
| :------------------------------------------ | :-------------------- | :------- | :------- | :------- |
| `agent.generate_sql()`                      | 调试 Prompt、预览 SQL | 否       | 否       | 否       |
| `agent.stream_generate_sql()`               | 前端流式展示          | 否       | 否       | 否       |
| `pipeline.run(validate=True)`               | 正式生成可用 SQL      | 是       | 可选     | 否       |
| `pipeline.run(validate=True, execute=True)` | 生成并返回结果        | 是       | 可选     | 是       |

生产入口应优先使用 `pipeline.run()`，不要直接调用 Agent 后自行拼校验，否则容易出现“校验逻辑不一致”“修复后未重新校验”等问题。

### 6.2 代码实现

Pipeline 负责串联：生成 → 验证 → 修复 → 再验证 → 执行。验证阶段建议只做 `EXPLAIN`，执行阶段单独控制。修复成功后必须重新完整校验，不能只凭 RepairAgent 的语法验证判定成功。

```python
cat > /data/chatbi/apps/workflow/pipeline.py << 'EOF'

"""
Text2SQL Pipeline
串联：检索 → 生成 → 验证 → 修复 → 再验证 → 执行

职责边界：
- Pipeline 只负责编排，不实现 Prompt、SQL 解析、连接管理。
- 验证阶段只做 EXPLAIN（execute=False），不执行数据查询；执行阶段单独控制。
- 修复后必须重新完整校验，不能只凭 RepairAgent 的语法验证判定成功。
- validate=False 时禁止 execute=True，避免执行未验证 SQL。
- 执行阶段强制加 LIMIT、使用只读账号、通过 with 管理连接。

validation_level 与 executed 的关系（来自 SQLValidator）：
- explain_passed  : 验证阶段（execute=False）通过，executed=False
- full_validated  : 真正执行（execute=True）通过，executed=True
- Pipeline 验证阶段固定 execute=False，因此 validation_level 通常是 explain_passed。
- "SQL 是否可用"看 valid；"是否真的跑过数据"看 executed 或 execution.success。
"""

import os
import sys
from typing import Optional, Dict, Any

# 统一使用项目根目录，确保 apps 包可以正常导入
_BASE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.abspath(
    os.path.join(_BASE, "../..")
)

if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# 保留原有模块搜索路径，兼容尚未统一为包路径的模块
for _rel in ("../agent", "../service", "../validator"):
    _p = os.path.abspath(os.path.join(_BASE, _rel))
    if _p not in sys.path:
        sys.path.insert(0, _p)

from text2sql_agent import Text2SQLAgent
from sql_repair_agent import SQLRepairAgent
from sql_validator import SQLValidator
from mysql_service import MySQLService
from db_config import DatabaseConfigManager


class Text2SQLPipeline:
    """
    Text2SQL 工作流
    Question -> Retrieve -> Prompt -> Generate SQL -> Validate -> Repair -> Re-validate -> Execute -> Return
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        top_k: int = 5,
        db_config_name: Optional[str] = None,
        auto_repair: bool = True,
        max_repair_attempts: int = 3,
        **kwargs
    ):
        """初始化 Pipeline"""
        if max_repair_attempts < 1:
            raise ValueError("max_repair_attempts 必须 >= 1")

        self.auto_repair = auto_repair
        self.max_repair_attempts = max_repair_attempts

        # 初始化生成 Agent
        self.agent = Text2SQLAgent(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            top_k=top_k,
            db_config_name=db_config_name,
            **kwargs
        )

        # 初始化修复 Agent
        self.repair_agent = SQLRepairAgent(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            db_config_name=db_config_name,
            max_repair_attempts=max_repair_attempts,
            **kwargs
        )

        self.db_manager = DatabaseConfigManager()
        self.default_db_config = db_config_name or self.db_manager.get_default_name()

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------
    @staticmethod
    def _pick_primary_db(databases, explicit_db):
        """
        稳定选择主库：显式传入优先，其次排序后的第一个。避免 list(set) 顺序不稳定导致主库选错。
        """
        if explicit_db:
            return explicit_db
        if not databases:
            return None
        return sorted(databases)[0]

    def _execute_with_limit(
        self,
        sql: str,
        primary_db: str,
        config_name: str,
        limit: int = 100
    ) -> Dict[str, Any]:
        """
        执行 SQL，强制限制外层行数，使用上下文管理器确保连接释放。

        返回结构：
            {"success": bool, "error": str, "row_count": int, "result": list, "sql_used": str}
        """
        config = self.db_manager.get_config(config_name)
        if not config:
            return {
                "success": False,
                "error": f"数据库配置未找到: {config_name}",
                "sql_used": None,
            }

        safe_sql = sql.rstrip(";")
        wrapped_sql = (
            f"SELECT * FROM ({safe_sql}) "
            f"AS _chatbi_sub LIMIT {limit}"
        )

        try:
            with MySQLService(config, primary_db) as svc:
                rows = svc.fetch_all(wrapped_sql)
                return {
                    "success": True,
                    "row_count": len(rows),
                    "result": rows[:10],
                    "sql_used": wrapped_sql,
                }
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "sql_used": wrapped_sql,
            }

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    def run(
        self,
        question: str,
        top_k: Optional[int] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        validate: bool = True,
        execute: bool = False,
        auto_repair: Optional[bool] = None,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        execute_limit: int = 100,
        **kwargs
    ) -> Dict[str, Any]:
        """
        运行完整工作流

        Args:
            question: 用户问题
            top_k: 检索表数量
            temperature: LLM 温度
            max_tokens: 最大输出 token
            validate: 是否验证；False 时禁止 execute=True
            execute: 是否真正执行；仅在验证通过后执行
            auto_repair: 是否自动修复；None 时使用初始化配置
            db_config_name: 数据库配置名
            db_name: 显式指定主库；None 时从检索结果中稳定选择
            execute_limit: 执行阶段强制 LIMIT 行数

        Returns:
            Dict: 完整流程结果，字段包括：
                question, steps, success, sql, validation, execution, repair（可选）, model, usage, primary_database
        """
        result: Dict[str, Any] = {
            "question": question,
            "steps": [],
            "success": False,
            "sql": None,
            "validation": None,
            "execution": None,
            "repair": None,
            "model": None,
            "usage": None,
            "primary_database": None,
        }

        config_name = db_config_name or self.default_db_config
        repair_enabled = auto_repair if auto_repair is not None else self.auto_repair
        validator = SQLValidator(config_name)

        # 参数冲突：未验证不允许执行
        if (not validate) and execute:
            result["execution"] = {
                "success": False,
                "error": "validate=False 时禁止 execute=True，请先完成 SQL 验证",
            }
            result["steps"].append({"name": "complete", "success": False})
            return result

        # ------------------------------------------------------------------
        # Step 1: 生成 SQL
        # ------------------------------------------------------------------
        print("Step 1: 生成 SQL...")
        try:
            agent_result = self.agent.generate_sql(
                question=question,
                top_k=top_k,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs
            )
        except Exception as e:
            result["steps"].append({
                "name": "generate_sql",
                "success": False,
                "error": str(e),
            })
            result["steps"].append({"name": "complete", "success": False})
            return result

        sql = agent_result.get("sql") or ""
        databases = agent_result.get("databases") or []
        primary_db = self._pick_primary_db(databases, db_name)

        result["model"] = agent_result.get("model")
        result["usage"] = agent_result.get("usage")
        result["primary_database"] = primary_db
        result["sql"] = sql
        result["steps"].append({
            "name": "generate_sql",
            "success": bool(sql),
            "sql": sql,
            "databases": sorted(databases),
        })

        if not sql:
            result["steps"].append({"name": "complete", "success": False})
            return result

        # ------------------------------------------------------------------
        # Step 2: 验证（只做 EXPLAIN，不执行数据查询）
        # ------------------------------------------------------------------
        if validate:
            print(f"Step 2: 验证 SQL (数据库: {primary_db})...")
            validation = validator.validate(
                sql=sql,
                db_name=primary_db,
                db_config_name=config_name,
                execute=False,   # 固定 False，执行阶段单独控制
            )
            result["validation"] = validation
            result["steps"].append({
                "name": "validate",
                "success": validation.get("valid", False),
                "valid": validation.get("valid", False),
                "validation_level": validation.get("validation_level"),
                "errors": validation.get("errors", []),
            })

            # ------------------------------------------------------------------
            # Step 3: 修复（验证失败、开启修复、且有错误信息）
            # ------------------------------------------------------------------
            if (not validation.get("valid", False)) and repair_enabled and validation.get("errors"):
                print("Step 3: 修复 SQL...")
                error = validation["errors"][0] if validation["errors"] else "SQL 语法错误"

                # 不传 db_name/db_config_name，避免透传给 LLM
                repair_result = self.repair_agent.repair_with_retry(
                    sql=sql,
                    error=error,
                )
                result["repair"] = repair_result
                result["steps"].append({
                    "name": "repair",
                    "success": repair_result.get("is_valid", False),
                    "attempts": repair_result.get("attempts", 0),
                    "is_valid": repair_result.get("is_valid", False),
                    "terminated_early": repair_result.get("terminated_early", False),
                    "max_attempts_reached": repair_result.get("max_attempts_reached", False),
                })

                if repair_result.get("is_valid", False):
                    fixed_sql = repair_result["fixed_sql"]
                    # 修复后必须重新完整校验（只做 EXPLAIN）
                    re_validation = validator.validate(
                        sql=fixed_sql,
                        db_name=primary_db,
                        db_config_name=config_name,
                        execute=False,
                    )
                    result["validation"] = re_validation
                    result["sql"] = fixed_sql
                    result["success"] = re_validation.get("valid", False)
                    result["steps"].append({
                        "name": "re_validate_after_repair",
                        "success": re_validation.get("valid", False),
                        "valid": re_validation.get("valid", False),
                        "validation_level": re_validation.get("validation_level"),
                        "errors": re_validation.get("errors", []),
                    })
                else:
                    # 修复失败：保留原始 SQL，success=False
                    result["sql"] = sql
                    result["success"] = False
            else:
                # 没触发修复：以首次验证结果为准
                result["sql"] = sql
                result["success"] = validation.get("valid", False)
        else:
            # validate=False：不做验证，也不执行
            result["sql"] = sql
            result["success"] = bool(sql)

        # ------------------------------------------------------------------
        # Step 4: 执行（仅在 success=True 且 primary_db 存在时）
        # ------------------------------------------------------------------
        if execute and result["success"] and primary_db:
            print("Step 4: 执行 SQL...")
            result["execution"] = self._execute_with_limit(
                sql=result["sql"],
                primary_db=primary_db,
                config_name=config_name,
                limit=execute_limit,
            )
            result["steps"].append({
                "name": "execute",
                "success": result["execution"].get("success", False),
                "row_count": result["execution"].get("row_count", 0),
                "sql_used": result["execution"].get("sql_used"),
                "error": result["execution"].get("error"),
            })
            # 执行失败时，整体 success 以执行为准
            if not result["execution"].get("success", False):
                result["success"] = False

        result["steps"].append({
            "name": "complete",
            "success": result["success"],
        })
        return result

    # ------------------------------------------------------------------
    # 流式生成（不校验、不执行）
    # ------------------------------------------------------------------
    def stream_run(self, question: str, **kwargs):
        """
        流式执行工作流（仅生成阶段流式输出）。

        注意：
        - 本方法只做"检索 + 生成"，不做校验、不做修复、不执行。
        - 流式输出的 SQL 不能直接当作可用 SQL，调用方如需执行，必须走 run()。
        - 如需"流式生成 + 后续校验"，建议前端收齐 SQL 后调用 run() 或单独调用 SQLValidator。
        """
        for chunk in self.agent.stream_generate_sql(question, **kwargs):
            yield chunk
EOF
```



### 6.3 关键说明：修复后重新校验

- 不把 `db_name`/`db_config_name` 传给 `repair_with_retry`；
- 修复成功后重新调用 `validator.validate(..., execute=False)`，以 `re_validation.valid` 作为最终 `success`；
- `validate=False` 时直接拒绝 `execute=True`；
- 验证阶段固定 `execute=False`，执行阶段单独控制；
- 执行阶段通过 `_execute_with_limit()` 强制加 `LIMIT`、使用 `with MySQLService(...) as svc:`。

## 7. 修改 service/prompt_templates.py
### 7.1 检查与追加说明

需要在 `prompt_templates.py` 中添加 `fix_sql_messages` 方法：

```bash
# 检查 prompt_templates.py 是否有 fix_sql_messages 方法
grep -n "fix_sql_messages" /data/chatbi/apps/service/prompt_templates.py
```

### 7.2 修改命令

```bash
# 如果没有，添加
cat >> /data/chatbi/apps/service/prompt_templates.py << 'EOF'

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
EOF
```



## 8. 修改 rag/retrieval_service_2.py
### 8.1 变更说明

修改 `/data/chatbi/apps/rag/retrieval_service_2.py` 中的 `build_schema_context` 方法

接口变更的影响范围：`build_schema_context()` 从返回 `str` 改为返回 `(schema_context, databases)`，会影响以下调用方：

- `agent/text2sql_agent.py` 的 `_retrieve_tables()`；
- `workflow/pipeline.py` 的 `run()`；
- 上一章 `chatbi_service.py`、`chatbi_service_byprompt.py`、`chatbi_service_bypromptandsqlvalidator.py`（如果仍保留）；
- 任何直接调用 `build_schema_context()` 的测试脚本。

迁移时应全局搜索 `build_schema_context(`，逐个改为 tuple 解包。不要保留“有时返回 str、有时返回 tuple”的兼容逻辑，否则调用方无法判断返回值类型。

### 8.2 修改命令

原代码（只返回字符串）：

```Python
def build_schema_context(
    self,
    question: str,
    top_k: int = 5
) -> str:
    tables = self.search(...)
    ...
    return "\n\n" + ...  # 只返回一个值
```

修改为（返回两个值）：

```Python
def build_schema_context(
    self,
    question: str,
    top_k: int = 5
):
    """
    构建 Schema 上下文，同时返回涉及的所有数据库
    
    Returns:
        tuple: (schema_context, databases)
    """
    tables = self.search(...)
    
    context_list = []
    databases = set()
    
    for table in tables:
        db_name = table.get("database", "")
        ...
        if db_name:
            databases.add(db_name)
    
    return (
        "\n\n" + ("\n" + "=" * 80 + "\n").join(context_list),
        sorted(databases)
    )
```

快速修改命令

```Python
cd /data/chatbi/apps/rag
cp retrieval_service_2.py retrieval_service_2.py.bak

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

        print(f"检索服务初始化完成，共 {len(self.metadata)} 张表")

    def search(
        self,
        question: str,
        top_k: int = 5,
    ):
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
            databases 已按字符串排序，避免 list(set) 顺序不稳定。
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
                    block.append(
                        f"  - {col_name} "
                        f"({col_type}) "
                        f"{col_comment}"
                    )

            context_list.append("\n".join(block))

            if db_name:
                databases.add(db_name)

        return (
            "\n\n" + ("\n" + "=" * 80 + "\n").join(context_list),
            sorted(databases),
        )


if __name__ == "__main__":
    service = RetrievalService()

    question = "统计每人项目管理的个数"
    context, databases = service.build_schema_context(question, top_k=5)
    print("涉及数据库:", databases)
    print(context)
EOF
```

## 9. 验证
### 9.1 安装 sqlglot

测试用于确认 `sqlglot`、`pymysql`、`sentence-transformers`、`faiss-cpu` 已安装。

```bash
cd /data/chatbi
source venv/bin/activate

# 安装 sqlglot
pip install sqlglot

# 确认已安装的包
pip list | grep -E "sqlglot|pymysql|sentence-transformers|faiss-cpu|requests"
```

如果 `pip list | grep sqlglot` 没有输出，说明 `sqlglot` 未安装，后续 `test_sql_validator.py` 会 `ImportError`。如果 `pymysql` 未安装，`test_mysql_service.py` 会失败。这两个包是本章的依赖，必须先装好。

### 9.2 测试 MySQLService

测试目的：验证连接、`ping`、表列表读取。本脚本使用 `get_config()` 取默认配置，会按 `DB_DEFAULT` 指定的后缀（如 `DB_HOST_1` 的 `1`）自动选择配置。如果你的 `.env` 只配置了 `DB_HOST_default` 之外的变量，请确认 `DB_DEFAULT` 已设置。

```python
# 1. 更新测试脚本
cat > /data/chatbi/tests/test_mysql_service.py << 'EOF'
"""
测试 MySQL 服务
"""

import sys
import os

sys.path.insert(0, '/data/chatbi/apps/service')
sys.path.insert(0, '/data/chatbi/apps')

from db_config import DatabaseConfigManager
from mysql_service import MySQLService


def test_mysql_connection():
    print("=" * 60)
    print("测试 1: MySQL 数据库连接")
    print("=" * 60)

    try:
        db_manager = DatabaseConfigManager()
        config = db_manager.get_config()

        if not config:
            print("未找到数据库配置")
            return False

        print(f"配置: {config.host}:{config.port}/{config.default_database}")

        mysql = MySQLService(config, "smp")
        mysql.connect()
        print("数据库连接成功")

        if mysql.ping():
            print("ping 成功")
        else:
            print("ping 失败")

        tables = mysql.get_tables()
        print(f"获取表列表成功，共 {len(tables)} 张表")
        print(f"前5张表: {tables[:5]}")

        mysql.close()
        print("连接关闭成功")
        return True

    except Exception as e:
        print(f"测试失败: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    ok = test_mysql_connection()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 2. 执行测试
cd /data/chatbi
source venv/bin/activate

python /data/chatbi/tests/test_mysql_service.py
```

示例输出（节选）

```bash
# 运行输出
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/test_mysql_service.py
============================================================
测试 1: MySQL 数据库连接
============================================================
配置: 192.168.xxx.xxx:3306/smp,bfpms_prod
数据库连接成功
ping 成功
获取表列表成功，共 74 张表
前5张表: ['dms_approval_t', 'dms_attach_t', 'dms_budget_funlist_t', 'dms_budget_his_t', 'dms_budget_proj_t']
连接关闭成功
```



### 9.3 测试 SQLValidator

测试目的：验证 `sqlglot` 解析、SQL 提取、`EXPLAIN`、受限执行。

```python
cat > /data/chatbi/tests/test_sql_validator.py << 'EOF'

"""
测试 SQL 验证器
"""

import sys
sys.path.insert(0, '/data/chatbi')
from apps.validator.sql_validator import SQLValidator
import inspect

# 输出实际导入位置，避免测试文件与运行时模块不是同一份代码
print(f"[诊断] SQLValidator 模块: {SQLValidator.__module__}")
print(f"[诊断] SQLValidator 文件: {inspect.getfile(SQLValidator)}")
print(f"[诊断] 是否存在 validate_syntax_sqlglot: "
      f"{hasattr(SQLValidator, 'validate_syntax_sqlglot')}")
if not hasattr(SQLValidator, "validate_syntax_sqlglot"):
    print("[诊断] 当前类的方法列表:")
    print([name for name in dir(SQLValidator) if not name.startswith("__")])
    raise ImportError(
        "当前导入的 SQLValidator 不包含 validate_syntax_sqlglot；"
        "请检查上面输出的模块文件路径及服务器文件内容。"
    )


def test_sqlglot_parse():
    """测试 sqlglot 语法解析"""
    print("=" * 60)
    print("测试 2.1: sqlglot 语法解析")
    print("=" * 60)

    validator = SQLValidator()

    # 测试正确的 SQL
    sql_correct = "SELECT * FROM dms_project_t WHERE status = 'active'"
    result = validator.validate_syntax_sqlglot(sql_correct)

    print(f"SQL: {sql_correct}")
    print(f"  有效: {result['valid']}")
    print(f"  解析后: {result.get('sql_parsed', 'N/A')}")

    if result['valid']:
        print("正确 SQL 解析成功")
    else:
        print(f"正确 SQL 解析失败: {result['errors']}")
        return False

    # 测试错误的 SQL
    sql_error = "SELECT * FORM dms_project_t"
    result = validator.validate_syntax_sqlglot(sql_error)

    print(f"\nSQL: {sql_error}")
    print(f"  有效: {result['valid']}")
    print(f"  错误: {result['errors']}")

    if not result['valid']:
        print("错误 SQL 被正确检测")
    else:
        print("错误 SQL 未被检测")
        return False

    return True


def test_extract_sql():
    """测试 SQL 提取"""
    print("\n" + "=" * 60)
    print("测试 2.2: SQL 提取")
    print("=" * 60)

    content = """
    这是用户的问题，需要生成 SQL。

    ```sql
    SELECT person, COUNT(*) as cnt
    FROM dms_project_t
    GROUP BY person
```
    以上就是生成的 SQL。
"""

    extracted = SQLValidator.extract_sql(content)
    print(f"原始内容长度: {len(content)}")
    print(f"提取的 SQL:\n{extracted}")
    
    expected = "SELECT person, COUNT(*) as cnt\n    FROM dms_project_t\n    GROUP BY person"
    
    if extracted.strip() == expected.strip():
        print("SQL 提取成功")
        return True
    else:
        print("SQL 提取失败")
        print(f"  期望: {expected}")
        print(f"  实际: {extracted}")
        return False


def test_full_validation():
    """测试完整验证流程"""
    print("\n" + "=" * 60)
    print("测试 2.3: 完整验证流程 (sqlglot -> EXPLAIN -> 执行)")
    print("=" * 60)

    validator = SQLValidator()
    
    # 测试一个实际存在的表
    sql = "SELECT * FROM dms_project_t LIMIT 1"
    print(f"SQL: {sql}")
    
    result = validator.validate(
        sql=sql,
        db_name="smp",
        execute=True,
        execute_limit=1
    )
    
    print(f"  有效: {result.get('valid', False)}")
    print(f"  验证级别: {result.get('validation_level', 'N/A')}")
    print(f"  是否真正执行: {result.get('executed', False)}")
    
    if result.get('explain'):
        print(f"  EXPLAIN: {result['explain'].get('valid', False)}")
    
    if result.get('execution'):
        print(f"  执行: {result['execution'].get('valid', False)}")
        print(f"  行数: {result['execution'].get('row_count', 0)}")
    
    if result.get('valid', False):
        print("完整验证通过")
        return True
    else:
        print(f"验证失败: {result.get('errors', [])}")
        return False


if __name__ == "__main__":
    results = []
    results.append(("sqlglot 解析", test_sqlglot_parse()))
    results.append(("SQL 提取", test_extract_sql()))
    results.append(("完整验证", test_full_validation()))

    print("\n" + "=" * 60)
    print("测试结果汇总")
    print("=" * 60)
    
    for name, passed in results:
        status = "通过" if passed else "失败"
        print(f"  {name}: {status}")
    
    all_passed = all(passed for _, passed in results)
    sys.exit(0 if all_passed else 1)
EOF 
```

执行测试命令

```bash
cd /data/chatbi
source venv/bin/activate

python /data/chatbi/tests/test_sql_validator.py
```

示例输出（节选）

```bash
# 运行结果如下
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/test_sql_validator.py
[诊断] SQLValidator 模块: apps.validator.sql_validator
[诊断] SQLValidator 文件: /data/chatbi/apps/validator/sql_validator.py
[诊断] 是否存在 validate_syntax_sqlglot: True
============================================================
测试 2.1: sqlglot 语法解析
============================================================
SQL: SELECT * FROM dms_project_t WHERE status = 'active'
  有效: True
  解析后: SELECT * FROM dms_project_t WHERE status = 'active'
正确 SQL 解析成功

SQL: SELECT * FORM dms_project_t
  有效: False
  错误: ['SQL 语法错误: Invalid expression / Unexpected token. Line 1, Col: 27.\n  SELECT * FORM \x1b[4mdms_project_t\x1b[0m']
错误 SQL 被正确检测

============================================================
测试 2.2: SQL 提取
============================================================
原始内容长度: 138
提取的 SQL:
SELECT person, COUNT(*) as cnt
    FROM dms_project_t
    GROUP BY person
SQL 提取成功

============================================================
测试 2.3: 完整验证流程 (sqlglot -> EXPLAIN -> 执行)
============================================================
SQL: SELECT * FROM dms_project_t LIMIT 1
  有效: True
  验证级别: full_validated
  是否真正执行: True
  EXPLAIN: True
  执行: True
  行数: 1
完整验证通过

============================================================
测试结果汇总
============================================================
  sqlglot 解析: 通过
  SQL 提取: 通过
  完整验证: 通过
```

运行结果中的 `full_validated` 只代表‘可解析 + 可执行’，不代表业务正确。

### 9.4 测试检索服务

测试目的：验证 TopK 和 Schema Context。注意：`build_schema_context()` 已返回 tuple，必须按两个值解包。

```python
cat > /data/chatbi/tests/test_retrieval.py << 'EOF'
"""
测试检索服务
"""

import sys
import os
sys.path.insert(0, '/data/chatbi/apps/rag')

from retrieval_service_2 import RetrievalService


def test_retrieval():
    """测试检索服务"""
    print("=" * 60)
    print("测试 3: 检索服务")
    print("=" * 60)
    
    try:
        service = RetrievalService()
        
        question = "统计每人项目管理的个数"
        print(f"问题: {question}")
        
        # 测试检索
        tables = service.search(question, top_k=3)
        print(f"检索到 {len(tables)} 张表:")
        for i, t in enumerate(tables, 1):
            print(f"  {i}. {t['database']}.{t['table']} (score: {t['score']:.4f})")
        
        # 测试构建 Schema
        context, databases = service.build_schema_context(question, top_k=3)
        print(f"\n涉及数据库: {databases}")
        print(f"上下文长度: {len(context)} 字符")
        print(f"上下文预览:\n{context[:500]}...")
        
        print("检索服务测试通过")
        return True
        
    except Exception as e:
        print(f"测试失败: {e}")
        return False


if __name__ == "__main__":
    ok = test_retrieval()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 执行测试
cd /data/chatbi
source venv/bin/activate

python /data/chatbi/tests/test_retrieval.py
```

示例输出（节选）

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/test_retrieval.py
============================================================
测试 3: 检索服务
============================================================
Loading weights: 100%|███████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 7967.07it/s]
检索服务初始化完成，共 196 张表
问题: 统计每人项目管理的个数
检索到 3 张表:
  1. smp.dms_project_his_t (score: 0.5670)
  2. smp.dms_project_t (score: 0.5587)
  3. smp.dms_hour_project_t (score: 0.5585)

涉及数据库: ['smp']
上下文长度: 1983 字符
上下文预览:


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
  - user_conf_pre_finish_dat...
检索服务测试通过
```



### 9.5 测试 LLM 服务

测试目的：验证 API Key 和基础对话。注意：模型名 `deepseek-v4-flash` 是示例，以官方文档为准，代码不依赖返回模型名。

```python
cat > /data/chatbi/tests/test_llm.py << 'EOF'

"""
测试 LLM 服务
"""

import os
import sys

# 将项目根目录添加到 Python 模块搜索路径
sys.path.insert(0, "/data/chatbi")

# 使用完整包路径导入，支持模块内部的相对导入
from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService


def test_llm():
    """测试 LLM 服务"""

    print("=" * 60)
    print("测试 4: LLM 服务")
    print("=" * 60)

    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print("未设置 DEEPSEEK_API_KEY")
        return False

    try:
        # 注册服务
        LLMServiceFactory.register("deepseek", DeepSeekService)

        # 获取服务
        service = LLMServiceFactory.get_service(
            "deepseek",
            api_key=api_key
        )
        print("LLM 服务初始化成功")

        # 测试对话
        messages = [
            {"role": "user", "content": "请回复 OK"}
        ]

        response = service.chat(messages, max_tokens=10)

        print(f"响应: {response.content}")
        print(f"模型: {response.model}")
        print(f"Token 使用: {response.usage}")

        print("LLM 服务测试通过")
        return True

    except Exception as e:
        print(f"测试失败: {e}")
        return False


if __name__ == "__main__":
    ok = test_llm()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 执行测试
cd /data/chatbi
source venv/bin/activate

export DEEPSEEK_API_KEY="<Your_DEEPSEEK_API_KEY>"

python /data/chatbi/tests/test_llm.py
```

示例输出（节选）

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/test_llm.py
============================================================
测试 4: LLM 服务
============================================================
LLM 服务初始化成功
响应: OK
模型: deepseek-flash
Token 使用: {'prompt_tokens': 7, 'completion_tokens': 1, 'total_tokens': 8, 'prompt_tokens_details': {'cached_tokens': 0}, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 7}
LLM 服务测试通过
```



### 9.6 测试 Text2SQLAgent

测试目的：验证 SQL 生成，不做执行。注意：只检查 SQL 非空不够，建议检查是否以 `SELECT`/`WITH` 开头。

```python
cat > /data/chatbi/tests/test_text2sql_agent.py << 'EOF'
"""
测试 Text2SQL Agent
"""

import os
import sys
# 将项目根目录添加到 Python 模块搜索路径
sys.path.insert(0, "/data/chatbi")

# 使用完整包路径导入，支持模块内部的相对导入
from apps.agent.text2sql_agent import Text2SQLAgent


def test_agent():
    """测试 Text2SQL Agent"""
    print("=" * 60)
    print("测试 5: Text2SQL Agent")
    print("=" * 60)
    
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print("未设置 DEEPSEEK_API_KEY")
        return False
    
    try:
        agent = Text2SQLAgent(
            llm_provider="deepseek",
            api_key=api_key,
            top_k=3
        )
        print("Agent 初始化成功")
        
        question = "统计每人项目管理的个数"
        print(f"问题: {question}")
        
        result = agent.generate_sql(question)
        
        print(f"\n生成的 SQL:")
        print("-" * 40)
        print(result['sql'])
        print("-" * 40)
        print(f"涉及数据库: {result.get('databases', [])}")
        print(f"主数据库: {result.get('primary_database')}")
        
        sql = result.get("sql", "").strip()
        if sql and sql.upper().startswith(("SELECT", "WITH")):
            print("Text2SQL Agent 测试通过")
            return True
        else:
            print("未生成 SQL")
            return False
        
    except Exception as e:
        print(f"测试失败: {e}")
        return False


if __name__ == "__main__":
    ok = test_agent()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 执行测试
cd /data/chatbi
source venv/bin/activate

export DEEPSEEK_API_KEY="<Your_DEEPSEEK_API_KEY>"

python /data/chatbi/tests/test_text2sql_agent.py
```

示例输出（节选）

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/test_text2sql_agent.py
============================================================
测试 5: Text2SQL Agent
============================================================
初始化检索服务...
Loading weights: 100%|███████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8353.40it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
Agent 初始化成功
问题: 统计每人项目管理的个数
检索到的数据库: ['smp']

生成的 SQL:
----------------------------------------
SELECT `iuser_id`, COUNT(*) AS `project_count`
FROM `smp`.`dms_project_t`
GROUP BY `iuser_id`;
----------------------------------------
涉及数据库: ['smp']
主数据库: smp
Text2SQL Agent 测试通过
```



### 9.7 测试 SQLRepairAgent

1. 接收错误的 SQL → 2\. 解析错误信息 → 3\. 构建修复 Prompt → 4\. 调用 LLM → 5\. 生成修复后的 SQL → 6\. 语法验证通过

测试目的：验证语法级修复。注意：`is_valid=True` 只代表语法通过，不代表表/字段存在、也不代表可执行。

```python
cat > /data/chatbi/tests/test_sql_repair_agent.py << 'EOF'
"""
测试 SQL 修复 Agent
"""

import os
import sys

# 将项目根目录添加到 Python 模块搜索路径
sys.path.insert(0, "/data/chatbi")

# 使用完整包路径导入
from apps.agent.sql_repair_agent import SQLRepairAgent


def test_repair():
    """测试 SQL 修复 Agent"""

    print("=" * 60)
    print("测试 6: SQL 修复 Agent")
    print("=" * 60)

    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print("未设置 DEEPSEEK_API_KEY")
        return False

    try:
        agent = SQLRepairAgent(
            llm_provider="deepseek",
            api_key=api_key,
            max_repair_attempts=2
        )
        print("SQL 修复 Agent 初始化成功")

        # 测试用例：各种常见的 SQL 错误
        test_cases = [
            {
                "sql": "SELECT person, COUNT(*) as cnt FROM dms_project_t GROUP BY persn",
                "error": "Unknown column 'persn' in 'GROUP BY'"
            },
            {
                "sql": "SELECT * FORM users WHERE id = 1",
                "error": "Syntax error: 'FORM' is not a valid keyword"
            },
            {
                "sql": "SELECT name, age FORM customers",
                "error": "Syntax error: 'FORM' should be 'FROM'"
            }
        ]

        all_passed = True

        for i, case in enumerate(test_cases, 1):
            print(f"\n测试用例 {i}:")
            print(f"  原始 SQL: {case['sql']}")
            print(f"  错误信息: {case['error']}")

            result = agent.repair_sql(
                sql=case["sql"],
                error=case["error"]
            )

            print("\n  修复后的 SQL:")
            print(f"  {'-' * 50}")
            print(f"  {result['fixed_sql']}")
            print(f"  {'-' * 50}")
            print(f"  是否有效: {'是' if result.get('is_valid', False) else '否'}")

            if result.get("validation"):
                v = result["validation"]
                if v.get("errors"):
                    print(f"  语法错误: {v['errors']}")

            if not result.get("fixed_sql") or not result.get("is_valid", False):
                all_passed = False

        if all_passed:
            print("\nSQL 修复 Agent 测试通过")
            return True

        print("\n部分测试失败")
        return False

    except Exception as e:
        print(f"测试失败: {e}")
        import traceback
        traceback.print_exc()
        return False


if __name__ == "__main__":
    ok = test_repair()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 执行测试
cd /data/chatbi
source venv/bin/activate

export DEEPSEEK_API_KEY="<Your_DEEPSEEK_API_KEY>"

python /data/chatbi/tests/test_sql_repair_agent.py
```

示例输出（节选）

```bash
# 运行结果
(venv) [opsadm@bd-node-06 rag]$ python /data/chatbi/tests/test_sql_repair_agent.py
============================================================
测试 6: SQL 修复 Agent
============================================================
初始化 SQL 修复 Agent: deepseek
SQL 修复 Agent 初始化成功

测试用例 1:
  原始 SQL: SELECT person, COUNT(*) as cnt FROM dms_project_t GROUP BY persn
  错误信息: Unknown column 'persn' in 'GROUP BY'

  修复后的 SQL:
  --------------------------------------------------
  SELECT person, COUNT(*) as cnt FROM dms_project_t GROUP BY person
  --------------------------------------------------
  是否有效: 是

测试用例 2:
  原始 SQL: SELECT * FORM users WHERE id = 1
  错误信息: Syntax error: 'FORM' is not a valid keyword

  修复后的 SQL:
  --------------------------------------------------
  SELECT * FROM users WHERE id = 1
  --------------------------------------------------
  是否有效: 是

测试用例 3:
  原始 SQL: SELECT name, age FORM customers
  错误信息: Syntax error: 'FORM' should be 'FROM'

  修复后的 SQL:
  --------------------------------------------------
  SELECT name, age FROM customers
  --------------------------------------------------
  是否有效: 是

SQL 修复 Agent 测试通过
```



### 9.8 测试完整 Pipeline

测试目的：验证完整工作流。注意：原文 `成功: {'' if result['success'] else 'success'}` 逻辑写反，成功时输出空、失败时输出 `success`。

```python
cat > /data/chatbi/tests/test_pipeline.py << 'EOF'
"""
测试完整 Pipeline
"""

import os
import sys

# 将项目根目录添加到 Python 模块搜索路径
sys.path.insert(0, "/data/chatbi")

from apps.workflow.pipeline import Text2SQLPipeline


def test_pipeline():
    """测试完整 Pipeline"""
    print("=" * 60)
    print("测试 7: 完整 Text2SQL Pipeline")
    print("=" * 60)
    
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print("未设置 DEEPSEEK_API_KEY")
        return False
    
    try:
        pipeline = Text2SQLPipeline(
            llm_provider="deepseek",
            api_key=api_key,
            top_k=3,
            auto_repair=True,
            max_repair_attempts=2
        )
        print("Pipeline 初始化成功")
        
        questions = [
            "统计每人项目管理的个数",
            "查询最近30天的销售额趋势",
            "获取所有项目的名称和状态"
        ]
        
        for i, question in enumerate(questions, 1):
            print(f"\n{'=' * 60}")
            print(f"测试 {i}: {question}")
            print('-' * 40)
            
            result = pipeline.run(
                question=question,
                validate=True,
                execute=False,
                auto_repair=True
            )
            
            print(f"成功: {'是' if result['success'] else '否'}")
            if result['success']:
                print(f"SQL:\n{result['sql']}")
                if result.get('validation'):
                    print(f"验证: {result['validation'].get('validation_level', 'N/A')}")
            else:
                print(f"失败原因: {result.get('validation', {}).get('errors', ['未知错误'])}")
        
        print("\n" + "=" * 60)
        print(" Pipeline 整体测试完成")
        return True
        
    except Exception as e:
        print(f" 测试失败: {e}")
        return False


if __name__ == "__main__":
    ok = test_pipeline()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 执行测试
cd /data/chatbi
source venv/bin/activate

export DEEPSEEK_API_KEY="<Your_DEEPSEEK_API_KEY>"

python /data/chatbi/tests/test_pipeline.py
```

示例输出（节选）

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/test_pipeline.py
============================================================
测试 7: 完整 Text2SQL Pipeline
============================================================
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8610.86it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
Pipeline 初始化成功

============================================================
测试 1: 统计每人项目管理的个数
----------------------------------------
Step 1: 生成 SQL...
检索到的数据库: ['smp']
Step 2: 验证 SQL (数据库: smp)...
成功: 是
SQL:
SELECT
  `iuser_id`,
  COUNT(*) AS `project_count`
FROM `smp`.`dms_project_t`
GROUP BY `iuser_id`
ORDER BY `project_count` DESC;
验证: explain_passed

============================================================
测试 2: 查询最近30天的销售额趋势
----------------------------------------
Step 1: 生成 SQL...
检索到的数据库: ['bfpms_prod']
Step 2: 验证 SQL (数据库: bfpms_prod)...
成功: 是
SQL:
-- 当前提供的表结构中不包含销售额相关字段（如金额、订单、销售记录等），
-- 无法直接查询销售额趋势。以下为基于现有表结构最接近的替代查询：
-- 按天统计最近30天内的案例实例数量作为趋势参考。

SELECT
    DATE(`START_TIME_`) AS `stat_date`,
    COUNT(*) AS `case_count`
FROM `act_cmmn_hi_case_inst`
WHERE `START_TIME_` >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
GROUP BY DATE(`START_TIME_`)
ORDER BY `stat_date` ASC;
验证: explain_passed

============================================================
测试 3: 获取所有项目的名称和状态
----------------------------------------
Step 1: 生成 SQL...
检索到的数据库: ['smp']
Step 2: 验证 SQL (数据库: smp)...
成功: 是
SQL:
SELECT `proj_name`, `status` FROM `smp`.`dms_project_t`;
验证: explain_passed

============================================================
 Pipeline 整体测试完成
```



### 9.9 一键运行所有测试

测试目的：一键运行所有测试。注意：依赖子测试退出码，子测试失败时必须 `sys.exit(1)`，否则汇总会误报‘所有测试通过’。

```python
cat > /data/chatbi/tests/run_all_tests.py << 'EOF'
"""
运行所有测试
"""

import os
import sys
import subprocess

def run_test(name, script_path):
    """运行单个测试"""
    print(f"\n{'=' * 70}")
    print(f"运行测试: {name}")
    print('=' * 70)
    
    result = subprocess.run(
        [sys.executable, script_path],
        capture_output=False,
        text=True
    )
    return result.returncode == 0


def main():
    print("=" * 70)
    print("Text2SQL 测试套件")
    print("=" * 70)
    
    # 检查环境变量
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        print(" 未设置 DEEPSEEK_API_KEY，请设置后重试")
        print("export DEEPSEEK_API_KEY=your_key")
        sys.exit(1)
    
    tests = [
        ("MySQL 服务", "/data/chatbi/tests/test_mysql_service.py"),
        ("SQL 验证器", "/data/chatbi/tests/test_sql_validator.py"),
        ("检索服务", "/data/chatbi/tests/test_retrieval.py"),
        ("LLM 服务", "/data/chatbi/tests/test_llm.py"),
        ("Text2SQL Agent", "/data/chatbi/tests/test_text2sql_agent.py"),
        ("SQL 修复 Agent", "/data/chatbi/tests/test_sql_repair_agent.py"),
        ("完整 Pipeline", "/data/chatbi/tests/test_pipeline.py"),
    ]
    
    results = []
    for name, script in tests:
        passed = run_test(name, script)
        results.append((name, passed))
        if not passed:
            print(f" 测试 '{name}' 失败，继续执行下一个...")
    
    # 汇总
    print("\n" + "=" * 70)
    print("测试结果汇总")
    print("=" * 70)
    for name, passed in results:
        print(f"  {name}: {' 通过' if passed else '失败'}")
    
    all_passed = all(passed for _, passed in results)
    if all_passed:
        print("\n 所有测试通过！")
    else:
        print("\n 部分测试失败，请检查失败项")
    return all_passed

if __name__ == "__main__":
    ok = main()
    sys.exit(0 if ok else 1)
EOF
```

执行命令

```bash
# 执行所有测试
cd /data/chatbi
source venv/bin/activate

export DEEPSEEK_API_KEY="<Your_DEEPSEEK_API_KEY>"

python /data/chatbi/tests/run_all_tests.py
```

示例输出（节选）：

```bash
# 运行结果
(venv) [opsadm@bd-node-06 chatbi]$ python /data/chatbi/tests/run_all_tests.py
======================================================================
Text2SQL 测试套件
======================================================================

======================================================================
运行测试: MySQL 服务
======================================================================
============================================================
测试 1: MySQL 数据库连接
============================================================
配置: 192.168.10.44:3306/smp,bfpms_prod
数据库连接成功
ping 成功
获取表列表成功，共 74 张表
前5张表: ['dms_approval_t', 'dms_attach_t', 'dms_budget_funlist_t', 'dms_budget_his_t', 'dms_budget_proj_t']
连接关闭成功

======================================================================
运行测试: SQL 验证器
======================================================================
[诊断] SQLValidator 模块: apps.validator.sql_validator
[诊断] SQLValidator 文件: /data/chatbi/apps/validator/sql_validator.py
[诊断] 是否存在 validate_syntax_sqlglot: True
============================================================
测试 2.1: sqlglot 语法解析
============================================================
SQL: SELECT * FROM dms_project_t WHERE status = 'active'
  有效: True
  解析后: SELECT * FROM dms_project_t WHERE status = 'active'
正确 SQL 解析成功

SQL: SELECT * FORM dms_project_t
  有效: False
  错误: ['SQL 语法错误: Invalid expression / Unexpected token. Line 1, Col: 27.\n  SELECT * FORM \x1b[4mdms_project_t\x1b[0m']
错误 SQL 被正确检测

============================================================
测试 2.2: SQL 提取
============================================================
原始内容长度: 138
提取的 SQL:
SELECT person, COUNT(*) as cnt
    FROM dms_project_t
    GROUP BY person
SQL 提取成功

============================================================
测试 2.3: 完整验证流程 (sqlglot -> EXPLAIN -> 执行)
============================================================
SQL: SELECT * FROM dms_project_t LIMIT 1
  有效: True
  验证级别: full_validated
  是否真正执行: True
  EXPLAIN: True
  执行: True
  行数: 1
完整验证通过

============================================================
测试结果汇总
============================================================
  sqlglot 解析: 通过
  SQL 提取: 通过
  完整验证: 通过

======================================================================
运行测试: 检索服务
======================================================================
============================================================
测试 3: 检索服务
============================================================
Loading weights: 100%|████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 4176.48it/s]
检索服务初始化完成，共 196 张表
问题: 统计每人项目管理的个数
检索到 3 张表:
  1. smp.dms_project_his_t (score: 0.5670)
  2. smp.dms_project_t (score: 0.5587)
  3. smp.dms_hour_project_t (score: 0.5585)

涉及数据库: ['smp']
上下文长度: 1983 字符
上下文预览:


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
  - user_conf_pre_finish_dat...
检索服务测试通过

======================================================================
运行测试: LLM 服务
======================================================================
============================================================
测试 4: LLM 服务
============================================================
LLM 服务初始化成功
响应: OK
模型: deepseek-flash
Token 使用: {'prompt_tokens': 7, 'completion_tokens': 1, 'total_tokens': 8, 'prompt_tokens_details': {'cached_tokens': 0}, 'prompt_cache_hit_tokens': 0, 'prompt_cache_miss_tokens': 7}
LLM 服务测试通过

======================================================================
运行测试: Text2SQL Agent
======================================================================
============================================================
测试 5: Text2SQL Agent
============================================================
初始化检索服务...
Loading weights: 100%|█████████████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 8243.14it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
Agent 初始化成功
问题: 统计每人项目管理的个数
检索到的数据库: ['smp']

生成的 SQL:
----------------------------------------
SELECT
  `pm_id` AS `user_id`,
  COUNT(*) AS `project_count`
FROM `smp`.`dms_hour_project_t`
WHERE `status` = 1
GROUP BY `pm_id`;
----------------------------------------
涉及数据库: ['smp']
主数据库: smp
Text2SQL Agent 测试通过

======================================================================
运行测试: SQL 修复 Agent
======================================================================
============================================================
测试 6: SQL 修复 Agent
============================================================
初始化 SQL 修复 Agent: deepseek
SQL 修复 Agent 初始化成功

测试用例 1:
  原始 SQL: SELECT person, COUNT(*) as cnt FROM dms_project_t GROUP BY persn
  错误信息: Unknown column 'persn' in 'GROUP BY'

  修复后的 SQL:
  --------------------------------------------------
  SELECT person, COUNT(*) as cnt FROM dms_project_t GROUP BY person
  --------------------------------------------------
  是否有效: 是

测试用例 2:
  原始 SQL: SELECT * FORM users WHERE id = 1
  错误信息: Syntax error: 'FORM' is not a valid keyword

  修复后的 SQL:
  --------------------------------------------------
  SELECT * FROM users WHERE id = 1
  --------------------------------------------------
  是否有效: 是

测试用例 3:
  原始 SQL: SELECT name, age FORM customers
  错误信息: Syntax error: 'FORM' should be 'FROM'

  修复后的 SQL:
  --------------------------------------------------
  SELECT name, age FROM customers
  --------------------------------------------------
  是否有效: 是

SQL 修复 Agent 测试通过

======================================================================
运行测试: 完整 Pipeline
======================================================================
============================================================
测试 7: 完整 Text2SQL Pipeline
============================================================
初始化检索服务...
Loading weights: 100%|██████████████████████████████████████████████████████████████| 391/391 [00:00<00:00, 6777.73it/s]
检索服务初始化完成，共 196 张表
初始化 LLM 服务: deepseek
初始化 SQL 修复 Agent: deepseek
Pipeline 初始化成功

============================================================
测试 1: 统计每人项目管理的个数
----------------------------------------
Step 1: 生成 SQL...
检索到的数据库: ['smp']
Step 2: 验证 SQL (数据库: smp)...
成功: 是
SQL:
SELECT
  pm_id AS user_id,
  COUNT(*) AS project_count
FROM `smp`.`dms_hour_project_t`
WHERE `status` = 1
GROUP BY `pm_id`
ORDER BY project_count DESC;
验证: explain_passed

============================================================
测试 2: 查询最近30天的销售额趋势
----------------------------------------
Step 1: 生成 SQL...
检索到的数据库: ['bfpms_prod']
Step 2: 验证 SQL (数据库: bfpms_prod)...
成功: 是
SQL:
-- 当前提供的表结构中不存在销售额相关字段（如金额、订单、销售明细等），
-- 无法直接查询销售额趋势。以下为基于现有表结构的最合理尝试：
-- 若业务上以流程实例数量近似代表销售趋势，可按天统计流程实例创建数量。

SELECT
    DATE(`START_TIME_`) AS `sale_date`,
    COUNT(*) AS `sales_amount`
FROM `bfpms_prod`.`act_cmmn_hi_case_inst`
WHERE `START_TIME_` >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)
GROUP BY DATE(`START_TIME_`)
ORDER BY `sale_date` ASC;
验证: explain_passed

============================================================
测试 3: 获取所有项目的名称和状态
----------------------------------------
Step 1: 生成 SQL...
检索到的数据库: ['smp']
Step 2: 验证 SQL (数据库: smp)...
成功: 是
SQL:
SELECT `proj_name`, `status` FROM `smp`.`dms_project_t`;
验证: explain_passed

============================================================
 Pipeline 整体测试完成

======================================================================
测试结果汇总
======================================================================
  MySQL 服务:  通过
  SQL 验证器:  通过
  检索服务:  通过
  LLM 服务:  通过
  Text2SQL Agent:  通过
  SQL 修复 Agent:  通过
  完整 Pipeline:  通过

 所有测试通过！
```



### 9.10 测试顺序与可信验收

**测试顺序**：先 `test_mysql_service` → `test_sql_validator` → `test_retrieval` → `test_llm` → `test_text2sql_agent` → `test_sql_repair_agent` → `test_pipeline`。

**可信验收**：每个子测试失败时必须 `sys.exit(1)`；`run_all_tests.py` 才能正确汇总。否则会出现“子测试失败但汇总显示全部通过”的假阳性。



## 10. 常见问题与处理

| 问题                                           | 可能原因                                             | 处理方式                                                     |
| :--------------------------------------------- | :--------------------------------------------------- | :----------------------------------------------------------- |
| `ModuleNotFoundError: db_config`               | `sql_validator.py` 的 `sys.path` 指向 validator 目录 | 改为插入 `../service`                                        |
| `ImportError: cannot import name SQLValidator` | 迁移后 `service/__init__.py` 仍引用旧路径            | 移除旧引用，或改从 `validator.sql_validator` 导入            |
| `too many values to unpack`                    | `build_schema_context()` 已返回 tuple                | 改为 `schema_context, databases = ...`                       |
| DeepSeek 报未知参数                            | `db_name`/`db_config_name` 被透传到 LLM              | 在 RepairAgent 中剥离这两个参数                              |
| 修复后仍不可执行                               | RepairAgent 只做语法验证                             | Pipeline 修复后重新 `SQLValidator.validate()`                |
| 测试显示全部通过但实际失败                     | 子测试未 `sys.exit`                                  | 每个测试加 `sys.exit(0/1)`                                   |
| `full_validated` 但业务不对                    | 验证只覆盖可解析/可执行                              | 需要业务口径校验和人工评审                                   |
| 多数据库主库选错                               | Agent 返回的 `databases` 来自 `list(set)`            | 通过 Pipeline 调用时已排序；单独调用 Agent 时需自行 `sorted(databases)[0]`，或显式传 `db_name` |

## 11. 本章验收标准

完成本章后，应满足：

1. `text2sql_agent.py` 可独立运行，返回 `sql`、`schema_context`、`tables`、`databases`、`primary_database`；
2. `sql_validator.py` 可区分 `syntax_only`、`explain_failed`、`explain_passed`、`execution_failed`、`full_validated`，并通过 `executed` 字段区分“只做 EXPLAIN”和“真正执行”；
3. `sql_repair_agent.py` 只做语法验证，不连接数据库，不透传 DB 参数给 LLM；
4. `pipeline.py` 修复后重新完整校验，未验证 SQL 禁止执行；
5. `retrieval_service_2.py` 返回 `(schema_context, databases)`，所有旧调用方已同步；
6. `prompt_templates.py` 的 `fix_sql_messages` 不重复定义；
7. 所有测试脚本的 `__main__` 已加入 `sys.exit(0 if ok else 1)`，`run_all_tests.py` 汇总结果可信；
8. 至少 1 个问题能生成可执行 SQL，至少 1 个问题能正确暴露字段/关联错误；
9. 环境中不包含真实 API Key、数据库密码、内网 IP；`.env` 权限 600，已加入 `.gitignore`；
10. 文档中的示例输出与实际环境无关的部分已脱敏；
11. `pipeline.run(validate=False, execute=True)` 应拒绝执行，并返回明确错误，而不是执行未验证 SQL；
12. `pipeline.run()` 返回的 `steps` 至少包含 `generate_sql`、`validate`、`complete` 三个节点；如果触发修复，还应包含 `repair` 和 `re_validate_after_repair`。

## 12. 与下一章衔接

本章完成了“生成 → 校验 → 修复 → 再校验 → 执行”的最小闭环，并暴露了四个待解决点：

1. **Schema 上下文噪声**：TopK 仍可能带入无关表；
2. **Join 路径缺失**：Schema 没有主外键和关系信息，LLM 容易错连；
3. **校验能力有限**：`sqlglot` + `EXPLAIN` 只能验证“可解析、可执行”，不能验证业务口径；
4. **执行安全**：`LIMIT`、超时、只读账号、SQL 安全网关尚未接入。

下一章将在本章基础上：

- 接入 FastAPI，提供 HTTP 接口；
- 引入 Schema Tool，提供 `schema_search`、`schema_get`、`schema_related`；
- 引入语义层，补充业务描述和 Join 路径；
- 引入评测集，量化 Text2SQL 准确率。

## 附录：本章文件对照与职责边界

| 文件                          | 职责                         | 是否推荐 | 说明               |
| :---------------------------- | :--------------------------- | :------- | :----------------- |
| `agent/text2sql_agent.py`     | 检索 + 生成 SQL              | 推荐     | 不校验、不执行     |
| `agent/sql_repair_agent.py`   | 语法级修复                   | 推荐     | 修复后必须重新校验 |
| `validator/sql_validator.py`  | sqlglot + EXPLAIN + 受限执行 | 推荐     | 不能替代业务校验   |
| `service/mysql_service.py`    | 连接与查询封装               | 推荐     | 只读账号、加超时   |
| `workflow/pipeline.py`        | 工作流编排                   | 推荐     | 未验证禁止执行     |
| `service/prompt_templates.py` | Prompt 模板                  | 推荐     | 避免重复定义       |
| `rag/retrieval_service_2.py`  | 检索 + Schema Context        | 推荐     | 返回 tuple         |



## 本版修订说明（与 LangGraph/API 共用的数据与执行契约）

本章核心 Agent、SQL Validator、RepairAgent 和 MySQLService 实现按“已基本验证”处理，本次不擅自重写其算法。后续章节必须遵守本章已有的安全边界：

1. `validator.validate(sql, execute=False, ...)` 只做 SQLGlot 解析、安全检查和 MySQL `EXPLAIN`，不实际查询业务数据。
2. `execute=False` 表示不执行最终查询；不能因验证节点或修复节点而额外执行查询。
3. 只有 `execute=True` 且验证通过时，才进入最终执行；最终执行统一调用本章 Pipeline 的 `_execute_with_limit()`，不得直接 `fetch_all(sql)` 后仅截断 Python 列表。
4. `_execute_with_limit()` 的外层 `LIMIT` 是数据库端限制；返回的 `result[:10]` 只是响应预览限制，二者不能混为一谈。
5. 显式传入的 `db_name` 优先于 Agent 检索得到的数据库列表。若未显式指定，沿用本章 `_pick_primary_db()` 的稳定选择规则。
6. 验证阶段的 `execute` 参数必须是 `False`。若验证结果包含 `executed=True`，说明调用方错误地把“验证”与“最终执行”混在一起。

### Pipeline 返回值的兼容映射

第四章 Pipeline 的内部结果字段与 API/Graph State 字段不完全同名。后续层在映射时应明确处理：

| 统一字段               | 第四章可能来源                   | 处理方式                                  |
| ---------------------- | -------------------------------- | ----------------------------------------- |
| `sql_raw`              | Agent `sql_raw`                  | 原样保留                                  |
| `tables` / `databases` | Agent 返回值                     | 原样保留，不默认空数组覆盖                |
| `repair_attempts`      | `repair.attempts` 或修复历史长度 | 映射为整数                                |
| `repair_history`       | 修复过程记录                     | 统一为列表                                |
| `execution`            | `result` 或 `execution`          | 统一为状态字典                            |
| `validation.status`    | `valid` / `skipped`              | 映射为 `passed`、`failed`、`skipped` 三态 |

不得仅根据 `is_valid` 一个布尔值判断验证是否真正执行过。跳过验证必须保持 `status="skipped"`，并且 `is_valid=False`。
