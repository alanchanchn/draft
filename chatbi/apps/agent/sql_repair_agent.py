# -*- coding: utf-8 -*-
"""
SQL Repair Agent

根据 SQL、验证错误和数据库表结构调用 LLM 修复 SQL。
只负责单次修复和 SQL 语法验证，不负责工作流重试和数据库验证。
"""

import os
from typing import Optional, Dict, Any, List

from apps.service.llm_service import LLMServiceFactory
from apps.service.llm_deepseek import DeepSeekService
from apps.service.prompt_templates import PromptTemplates
from apps.validator.sql_validator import SQLValidator


class SQLRepairAgent:
    """
    SQL 修复 Agent

    职责：
    1. 接收待修复 SQL 和验证错误。
    2. 将数据库表结构加入修复 Prompt。
    3. 调用 LLM 生成修复后的 SQL。
    4. 对修复结果进行 SQL 语法验证。

    不负责：
    1. 数据库连接和 SQL 执行。
    2. SQL 最终数据库验证。
    3. 多轮修复和重试控制。
    """

    def __init__(
        self,
        llm_provider: str = "deepseek",
        llm_model: Optional[str] = None,
        api_key: Optional[str] = None,
        db_config_name: Optional[str] = None,
        **kwargs
    ):
        """初始化 SQL 修复 Agent"""

        print(f"初始化 SQL 修复 Agent: {llm_provider}")

        if api_key is None and llm_provider == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
        elif api_key is None and llm_provider == "openai":
            api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise ValueError(
                f"{llm_provider} API_KEY is required"
            )

        self.llm = LLMServiceFactory.get_service(
            llm_provider,
            model_name=llm_model,
            api_key=api_key,
            **kwargs
        )

        self.db_config_name = db_config_name

    def _extract_sql(self, content: str) -> str:
        """从 LLM 响应中提取 SQL"""

        return SQLValidator.extract_sql(content or "")

    def _build_repair_prompt(
        self,
        sql: str,
        error: str,
        schema_context: Optional[str] = None
    ) -> List[Dict[str, str]]:
        """构建包含数据库表结构的 SQL 修复 Prompt"""

        return PromptTemplates.fix_sql_messages(
            sql=sql,
            error=error,
            schema_context=schema_context
        )

    def _validate_syntax(self, sql: str) -> Dict[str, Any]:
        """
        只进行 SQL 语法验证，不连接数据库。

        注意：
        此结果只代表语法验证结果，不代表数据库最终验证通过。
        """

        validator = SQLValidator()

        return validator.validate_syntax_sqlglot(sql)

    def repair_sql(
        self,
        sql: str,
        error: str,
        schema_context: Optional[str] = None,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        temperature: float = 0.2,
        **kwargs
    ) -> Dict[str, Any]:
        """
        单次 SQL 修复。

        Args:
            sql: 待修复 SQL。
            error: SQL 验证错误信息。
            schema_context: 检索得到的数据库表结构。
            db_name: 当前 SQL 所属数据库名称。
            db_config_name: 数据库配置名称。
            temperature: LLM 温度参数。

        Returns:
            包含修复前 SQL、修复后 SQL、语法验证结果等信息。
        """

        if not sql or not sql.strip():
            return {
                "original_sql": sql or "",
                "fixed_sql": "",
                "full_response": "",
                "syntax_validation": {
                    "valid": False,
                    "errors": ["待修复 SQL 为空"]
                },
                "syntax_valid": False,
                "model": None,
                "usage": None,
                "error": "待修复 SQL 为空"
            }

        if not error:
            error = "SQL 验证失败，请检查 SQL 语法和字段引用"

        # 1. 构建修复 Prompt
        messages = self._build_repair_prompt(
            sql=sql,
            error=error,
            schema_context=schema_context
        )

        # 2. 调用 LLM
        response = self.llm.chat(
            messages=messages,
            temperature=temperature,
            **kwargs
        )

        # 3. 提取修复后的 SQL
        fixed_sql = self._extract_sql(
            response.content or ""
        )

        # 4. 检查修复结果并进行语法验证
        if not fixed_sql or not fixed_sql.strip():
            validation = {
                "valid": False,
                "errors": ["LLM 未返回有效的 SQL 内容"]
            }
        else:
            validation = self._validate_syntax(fixed_sql)

        syntax_valid = bool(
            validation.get("valid", False)
        )

        return {
            "original_sql": sql,
            "fixed_sql": fixed_sql,
            "full_response": response.content,
            "syntax_validation": validation,
            "syntax_valid": syntax_valid,
            "model": response.model,
            "usage": response.usage,
            "db_name": db_name,
            "db_config_name": (
                db_config_name or self.db_config_name
            )
        }