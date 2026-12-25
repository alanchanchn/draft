# -*- coding: utf-8 -*-


"""
Text2SQL Pipeline

支持两种执行方式：
1. run：使用 LangGraph 编排工作流
2. run_original：使用原始顺序流程，用于对比测试
"""

import re
from typing import Any, Dict, List, Optional

from apps.agent.text2sql_agent import Text2SQLAgent
from apps.agent.sql_repair_agent import SQLRepairAgent
from apps.validator.sql_validator import SQLValidator
from apps.service.mysql_service import MySQLService
from apps.service.db_config import DatabaseConfigManager

from apps.agent.chart_recommendation_agent import ChartRecommendationAgent
from apps.agent.result_analysis_agent import ResultAnalysisAgent

from .graph import create_workflow
from .state import ChatBIState


class Text2SQLPipeline:
    """
    Text2SQL Pipeline

    负责初始化业务组件、创建和编译 LangGraph 工作流，
    并提供统一的工作流执行入口。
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
        **kwargs,
    ):
        """初始化 Pipeline"""

        self.auto_repair = auto_repair
        self.max_repair_attempts = max_repair_attempts
        self.top_k = top_k
        self.db_config_name = db_config_name

        # 初始化 Text2SQL Agent

        self.agent = Text2SQLAgent(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            top_k=top_k,
            db_config_name=db_config_name,
            **kwargs,
        )

        # 结果分析 Agent 复用 Text2SQLAgent 已初始化的 LLM 服务实例。

        self.result_analysis_agent = ResultAnalysisAgent(llm=self.agent.llm)

        # 图表推荐与结果分析复用 Text2SQLAgent 已初始化的 LLM。

        self.chart_recommendation_agent = ChartRecommendationAgent(llm=self.agent.llm)

        # 初始化 SQLRepairAgent
        # 修复次数由 Pipeline 和 LangGraph 管理，不传递给 SQLRepairAgent。

        self.repair_agent = SQLRepairAgent(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            db_config_name=db_config_name,
            **kwargs,
        )

        # 初始化数据库配置管理器

        self.db_manager = DatabaseConfigManager()
        self.default_db_config = db_config_name or self.db_manager.get_default_name()

        # 保留原有组件类引用，供 Pipeline 内部方法使用

        self.mysql_service = MySQLService
        self.validator = SQLValidator

        # 创建并编译 LangGraph 工作流
        # create_workflow() 返回 StateGraph，compile() 在此统一执行

        self.workflow = create_workflow()
        self.app = self.workflow.compile()

    # ========================================================
    # 公共辅助方法
    # ========================================================

    def _pick_primary_db(
        self, databases: Optional[List[str]] = None, explicit_db: Optional[str] = None
    ) -> Optional[str]:
        """
        确定 SQL 使用的主数据库。

        优先级：
        1. 用户明确指定的数据库。
        2. Schema 检索返回的第一个数据库。
        3. 无法确定时返回 None。
        """

        if explicit_db:
            return explicit_db
        if databases:
            return databases[0]
        return None

    @staticmethod
    def _has_top_level_limit(sql: str) -> bool:
        """
        判断 SQL 是否已经存在顶层 LIMIT。

        忽略：
        - 字符串中的 LIMIT
        - 注释中的 LIMIT
        - 子查询内部的 LIMIT

        仅检查 SQL 顶层的 LIMIT 关键字。
        """

        if not sql:
            return False
        depth = 0
        i = 0
        length = len(sql)

        while i < length:
            char = sql[i]

            # 跳过单引号、双引号和反引号内容

            if char in ("'", '"', "`"):
                quote = char
                i += 1
                while i < length:
                    if sql[i] == "\\":
                        i += 2
                        continue
                    if sql[i] == quote:
                        # SQL 中连续两个引号表示转义

                        if i + 1 < length and sql[i + 1] == quote:
                            i += 2
                            continue
                        i += 1
                        break
                    i += 1
                continue
            # 跳过多行注释

            if sql.startswith("/*", i):
                end = sql.find("*/", i + 2)
                if end == -1:
                    return False
                i = end + 2
                continue
            # 跳过 -- 单行注释

            if sql.startswith("--", i) and (i + 2 >= length or sql[i + 2].isspace()):
                end = sql.find("\n", i + 2)
                if end == -1:
                    return False
                i = end + 1
                continue
            # 跳过 # 单行注释

            if char == "#":
                end = sql.find("\n", i + 1)
                if end == -1:
                    return False
                i = end + 1
                continue
            # 跟踪括号层级

            if char == "(":
                depth += 1
                i += 1
                continue
            if char == ")":
                depth = max(0, depth - 1)
                i += 1
                continue
            # 顶层关键字识别

            if depth == 0 and (char.isalpha() or char == "_"):
                start = i
                while i < length and (sql[i].isalnum() or sql[i] in ("_", "$")):
                    i += 1
                keyword = sql[start:i].upper()
                if keyword == "LIMIT":
                    return True
                continue
            i += 1
        return False

    def _execute_with_limit(
        self,
        sql: str,
        db_name: Optional[str] = None,
        db_config_name: Optional[str] = None,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """
        执行 SQL，并限制返回结果行数。

        处理流程：
        1. 检查 SQL 和 limit 参数。
        2. 获取数据库配置。
        3. 创建 MySQLService。
        4. 如果 SQL 没有顶层 LIMIT，则追加 LIMIT。
        5. 执行查询。
        6. 获取字段名称和查询结果。
        7. 对返回结果再次进行行数限制。
        8. 关闭数据库连接。

        注意：
        - 本方法面向 Text2SQL 查询场景。
        - MySQLService.fetch_all() 返回查询结果元组列表。
        - 已存在顶层 LIMIT 时，不覆盖用户 SQL 中的原有限制。
        """

        mysql = None

        result = {
            "success": False,
            "columns": [],
            "rows": [],
            "row_count": 0,
            "error": None,
        }

        try:
            # ------------------------------------------------
            # 1. 检查参数
            # ------------------------------------------------

            if not isinstance(sql, str) or not sql.strip():
                raise ValueError("SQL 不能为空")
            if not isinstance(limit, int) or limit <= 0:
                raise ValueError("SQL 查询结果限制必须是正整数")
            # ------------------------------------------------
            # 2. 获取数据库配置
            # ------------------------------------------------

            actual_config_name = db_config_name or self.default_db_config
            config = self.db_manager.get_config(actual_config_name)

            if config is None:
                raise ValueError(f"数据库配置不存在：{actual_config_name}")
            # ------------------------------------------------
            # 3. 创建数据库服务
            # ------------------------------------------------

            mysql = MySQLService(config=config, database=db_name)

            # ------------------------------------------------
            # 4. 处理 SQL LIMIT
            # ------------------------------------------------

            executable_sql = sql.strip().rstrip(";").strip()
            if not self._has_top_level_limit(executable_sql):
                executable_sql = f"{executable_sql} LIMIT {limit}"
            # ------------------------------------------------
            # 5. 执行查询
            # ------------------------------------------------

            rows = mysql.fetch_all(executable_sql)

            # ------------------------------------------------
            # 6. 获取字段名称
            # ------------------------------------------------

            if mysql.cursor and mysql.cursor.description:
                columns = [item[0] for item in mysql.cursor.description]
            else:
                columns = []
            # ------------------------------------------------
            # 7. 限制返回行数
            # ------------------------------------------------

            rows = list(rows or [])[:limit]

            result.update(
                {
                    "success": True,
                    "columns": columns,
                    "rows": rows,
                    "row_count": len(rows),
                    "error": None,
                }
            )
        except Exception as exc:
            result.update(
                {
                    "success": False,
                    "columns": [],
                    "rows": [],
                    "row_count": 0,
                    "error": str(exc),
                }
            )
        finally:
            # ------------------------------------------------
            # 8. 无论执行成功还是失败，都关闭连接
            # ------------------------------------------------

            if mysql is not None:
                try:
                    mysql.close()
                except Exception as close_exc:
                    result["success"] = False
                    close_error = f"数据库连接关闭失败: {close_exc}"
                    if result.get("error"):
                        result["error"] += f"; {close_error}"
                    else:
                        result["error"] = close_error
        return result

    # ========================================================
    # LangGraph 工作流执行
    # ========================================================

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
        result_limit: int = 100,
        analysis_enabled: bool = True,
        chart_enabled: bool = True,
        session_id: Optional[str] = None,
        conversation_history: Optional[List[Dict[str, Any]]] = None,
        current_intent: Optional[str] = None,
        rewritten_question: Optional[str] = None,
        previous_question: Optional[str] = None,
        previous_sql: Optional[str] = None,
        previous_result: Optional[Dict[str, Any]] = None,
        conversation_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        使用 LangGraph 执行 Text2SQL 工作流。

        参数：
            question: 用户自然语言问题
            top_k: Schema 检索数量
            temperature: LLM 温度参数
            max_tokens: LLM 最大生成 Token 数
            validate: 是否执行 SQL 校验
            execute: 是否执行 SQL
            auto_repair: 是否启用自动修复
            db_config_name: 数据库配置名称
            db_name: 指定数据库名称
            result_limit: 查询结果最大返回行数，范围 1～1000
            analysis_enabled: 是否启用查询结果分析

        返回：
            统一的 Pipeline 执行结果
        """

        # 执行 SQL 必须先通过数据库校验

        if execute and not validate:
            raise ValueError("execute=True 时必须同时设置 validate=True")
        if (
            not isinstance(result_limit, int)
            or isinstance(result_limit, bool)
            or not 1 <= result_limit <= 1000
        ):
            raise ValueError("result_limit 必须是 1 到 1000 之间的整数")
        if not isinstance(analysis_enabled, bool):
            raise TypeError("analysis_enabled 必须是 bool")
        if not isinstance(chart_enabled, bool):
            raise TypeError("chart_enabled 必须是 bool")
        # 解析运行参数

        actual_top_k = top_k if top_k is not None else self.top_k
        repair_enabled = auto_repair if auto_repair is not None else self.auto_repair
        actual_db_config = db_config_name or self.default_db_config

        # 构建 LangGraph 初始状态

        initial_state: ChatBIState = {
            "question": rewritten_question or question,
            "original_question": question,
            "session_id": session_id,
            "conversation_history": conversation_history or [],
            "current_intent": current_intent,
            "rewritten_question": rewritten_question or question,
            "previous_question": previous_question,
            "previous_sql": previous_sql,
            # 未提供上一轮结果时统一使用空字典，避免下游处理 None。
            "previous_result": previous_result or {},
            "conversation_context": conversation_context,
            "pipeline": self,
            "top_k": actual_top_k,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "db_config_name": actual_db_config,
            "db_name": db_name,
            "do_validate": validate,
            "execute": execute,
            "result_limit": result_limit,
            "result_dataset": None,
            "analysis_enabled": analysis_enabled,
            "analysis": None,
            "analysis_status": ("skipped" if not analysis_enabled else "not_run"),
            "analysis_error": None,
            "chart_enabled": chart_enabled,
            "chart_recommendation": None,
            "chart_status": "not_run" if chart_enabled and execute else "skipped",
            "chart_error": None,
            "repair_enabled": repair_enabled,
            "max_repair_attempts": self.max_repair_attempts,
            "repair_attempts": 0,
            "repair_history": [],
            "repair_terminated": False,
            "current_step": "start",
            "error": None,
        }

        # 执行 LangGraph 工作流

        final_state = self.app.invoke(initial_state)

        # 获取工作流结果

        sql = final_state.get("sql")
        is_valid = final_state.get("is_valid", False)
        execution = final_state.get("execution")

        # 区分未校验、校验失败和校验通过

        if not validate:
            validation_status = "skipped"
            success = bool(sql)
        elif not is_valid:
            validation_status = "failed"
            success = False
        else:
            validation_status = "passed"

            # 未要求执行 SQL 时，校验通过即视为流程成功

            if not execute:
                success = True
            # 要求执行 SQL 时，以执行结果为准

            else:
                success = bool(execution and execution.get("success", False))
        return {
            "question": question,
            "session_id": session_id,
            "current_intent": current_intent,
            "rewritten_question": rewritten_question or question,
            "success": success,
            "sql": sql,
            "sql_display": sql,
            "sql_raw": final_state.get("sql_raw"),
            "validation": final_state.get("validation"),
            "validation_status": validation_status,
            "is_valid": is_valid if validate else None,
            "databases": final_state.get("databases", []),
            "primary_database": final_state.get("primary_database"),
            "tables": final_state.get("tables", []),
            "execution": execution,
            "result_dataset": final_state.get("result_dataset"),
            "analysis": final_state.get("analysis"),
            "analysis_status": (
                "skipped"
                if final_state.get("analysis_status") == "not_run"
                else final_state.get("analysis_status")
            ),
            "analysis_error": final_state.get("analysis_error"),
            "chart_recommendation": final_state.get("chart_recommendation"),
            "chart_status": (
                "skipped"
                if final_state.get("chart_status") == "not_run"
                else final_state.get("chart_status")
            ),
            "chart_error": final_state.get("chart_error"),
            # 修复统计
            "repair_attempts": final_state.get("repair_attempts", 0),
            # 修复历史
            "repair_history": final_state.get("repair_history", []),
            "model": final_state.get("model"),
            "usage": final_state.get("usage"),
            "current_step": final_state.get("current_step"),
            "error": final_state.get("error"),
        }

    # ========================================================
    # 原始顺序流程
    # ========================================================

    def run_original(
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
    ) -> Dict[str, Any]:
        """
        使用原始顺序流程执行 Text2SQL。

        保留此方法用于与 LangGraph 版本进行对比测试。

        注意：
        1. 校验阶段只校验，不执行 SQL。
        2. SQL 修复成功后必须重新校验。
        3. SQL 执行统一调用 Pipeline._execute_with_limit()。
        """

        if execute and not validate:
            raise ValueError("execute=True 时必须同时设置 validate=True")
        result = {
            "question": question,
            "steps": [],
            "success": False,
            "sql": None,
            "validation": None,
            "execution": None,
            "repair_attempts": 0,
            "repair_history": [],
        }

        # 解析参数

        actual_top_k = top_k if top_k is not None else self.top_k
        config_name = db_config_name or self.default_db_config
        repair_enabled = auto_repair if auto_repair is not None else self.auto_repair

        # ====================================================
        # Step 1：生成 SQL
        # ====================================================

        print("Step 1: 生成 SQL...")

        agent_result = self.agent.generate_sql(
            question=question,
            top_k=actual_top_k,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        sql = agent_result.get("sql") or ""
        databases = agent_result.get("databases") or []
        schema_context = agent_result.get("schema_context") or ""
        primary_db = self._pick_primary_db(databases=databases, explicit_db=db_name)

        result["sql"] = sql
        result["databases"] = databases
        result["primary_database"] = primary_db

        result["steps"].append(
            {
                "name": "generate_sql",
                "sql": sql,
                "databases": databases,
            }
        )

        if not sql.strip():
            result["error"] = "SQL 生成失败，未返回有效 SQL"
            return result
        # ====================================================
        # Step 2：SQL 校验
        # ====================================================

        if validate:
            validator = SQLValidator(config_name)

            print(f"Step 2: 验证 SQL (数据库: {primary_db})...")

            validation = validator.validate(
                sql=sql, db_name=primary_db, db_config_name=config_name, execute=False
            )

            result["validation"] = validation

            result["steps"].append(
                {
                    "name": "validate",
                    "valid": validation.get("valid", False),
                    "errors": validation.get("errors", []),
                }
            )

            # =================================================
            # Step 3：SQL 修复
            # =================================================

            repair_attempts = 0

            while (
                not validation.get("valid", False)
                and repair_enabled
                and repair_attempts < self.max_repair_attempts
            ):
                errors = validation.get("errors") or []

                if isinstance(errors, str):
                    error = errors
                elif isinstance(errors, (list, tuple)):
                    error = (
                        "; ".join(str(item) for item in errors)
                        if errors
                        else "SQL 校验失败"
                    )
                else:
                    error = str(errors)
                print(f"Step 3: 修复 SQL (第 {repair_attempts + 1} 次)...")

                # 调用 SQLRepairAgent 当前真实接口

                repair_result = self.repair_agent.repair_sql(
                    sql=sql,
                    error=error,
                    schema_context=schema_context,
                    db_name=primary_db,
                    db_config_name=config_name,
                    temperature=0.2,
                )

                if not isinstance(repair_result, dict):
                    raise TypeError("SQLRepairAgent.repair_sql() 必须返回 dict")
                repair_attempts += 1

                fixed_sql = repair_result.get("fixed_sql")
                if not isinstance(fixed_sql, str):
                    fixed_sql = ""
                history_item = {
                    "attempt": repair_attempts,
                    "original_sql": sql,
                    "error": error,
                    "fixed_sql": fixed_sql,
                    "syntax_validation": repair_result.get("syntax_validation"),
                    "syntax_valid": repair_result.get("syntax_valid", False),
                    "validation": None,
                    "is_valid": None,
                    "model": repair_result.get("model"),
                    "usage": repair_result.get("usage"),
                    "full_response": repair_result.get("full_response"),
                }

                result["repair_history"].append(history_item)
                result["repair_attempts"] = repair_attempts

                # 修复没有生成有效 SQL，终止修复

                if not fixed_sql.strip():
                    break
                sql = fixed_sql
                result["sql"] = sql

                # 修复后重新执行数据库校验

                validation = validator.validate(
                    sql=sql,
                    db_name=primary_db,
                    db_config_name=config_name,
                    execute=False,
                )

                history_item["validation"] = validation
                history_item["is_valid"] = bool(validation.get("valid", False))

                result["validation"] = validation

                result["steps"].append(
                    {
                        "name": "validate_after_repair",
                        "attempt": repair_attempts,
                        "valid": validation.get("valid", False),
                        "errors": validation.get("errors", []),
                    }
                )
            result["sql"] = sql
            result["success"] = bool(validation.get("valid", False))
            result["is_valid"] = result["success"]
            result["validation_status"] = "passed" if result["success"] else "failed"
        else:
            # 跳过校验不代表 SQL 已经通过校验

            result["success"] = True
            result["is_valid"] = None
            result["validation_status"] = "skipped"
        # ====================================================
        # Step 4：执行 SQL
        # ====================================================

        if execute and validate and result["success"]:
            if not primary_db:
                result["execution"] = {
                    "success": False,
                    "error": "未能确定 SQL 执行所需的数据库",
                    "columns": [],
                    "rows": [],
                    "row_count": 0,
                }
                result["success"] = False
            else:
                print("Step 4: 执行 SQL...")

                exec_result = self._execute_with_limit(
                    sql=sql, db_name=primary_db, db_config_name=config_name, limit=100
                )

                result["execution"] = exec_result

                if not exec_result.get("success", False):
                    result["success"] = False
        result["steps"].append(
            {
                "name": "complete",
                "success": result["success"],
            }
        )

        result["sql"] = sql

        return result

    # ========================================================
    # 流式生成
    # ========================================================

    def stream_run(self, question: str, **kwargs):
        """
        流式执行 SQL 生成阶段。

        当前只对 Text2SQL Agent 的生成阶段进行流式输出，
        不代表整个 LangGraph 工作流均已实现流式执行。
        """

        for chunk in self.agent.stream_generate_sql(question, **kwargs):
            yield chunk