
"""
ChatBI 服务：整合检索 + LLM 生成 SQL + 自动验证
支持多数据库自动识别和验证
"""
import os
from typing import Optional, Any, List, Dict

from dotenv import load_dotenv

from config.paths import ENV_FILE
from apps.rag.retrieval_service_withsqlvalidator import RetrievalService
from .llm_service import LLMServiceFactory
from .config import LLMConfig
from .prompt_templates import PromptTemplates

load_dotenv(str(ENV_FILE))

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