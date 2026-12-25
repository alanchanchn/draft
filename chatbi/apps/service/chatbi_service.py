# -*- coding: utf-8 -*-
"""
ChatBI 服务：整合检索 + LLM 生成 SQL
"""

import os
import re
from typing import Optional, Dict, Any

from dotenv import load_dotenv

from config.paths import ENV_FILE
from apps.rag.retrieval_service_2 import RetrievalService
from .llm_service import LLMServiceFactory

load_dotenv(str(ENV_FILE))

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

        # 获取 API Key（优先级：参数 > 环境变量）
        if api_key is None:
            api_key = os.getenv(f"{llm_provider.upper()}_API_KEY")
        if not api_key:
            raise ValueError(f"{llm_provider} API_KEY is required")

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
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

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
        match = re.search(
            r"```sql\s*\n?(.*?)\n?```",
            content,
            re.DOTALL | re.IGNORECASE,
        )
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
        **kwargs,
    ):
        """
        流式生成 SQL

        Yields:
            str: 流式输出的文本片段
        """
        k = top_k or self.top_k
        schema_context = self.retrieval.build_schema_context(
            question=question, top_k=k,
        )
        messages = self.llm.format_messages(
            system_prompt=self._build_system_prompt(),
            user_prompt=self._build_user_prompt(question, schema_context),
        )
        yield from self.llm.stream_chat(
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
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