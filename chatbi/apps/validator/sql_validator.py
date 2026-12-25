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

import re
from typing import Any, Dict, List, Optional

import sqlglot
from sqlglot import expressions as exp
from sqlglot import parse_one
from sqlglot.errors import ParseError

from apps.service.db_config import DatabaseConfigManager
from apps.service.mysql_service import MySQLService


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