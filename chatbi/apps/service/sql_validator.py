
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