# -*- coding: utf-8 -*-

"""
ChatBI LangGraph Runner

职责：
1. 初始化或持有 Text2SQLPipeline；
2. 为 API 层提供同步 run()；
3. 为 SSE 接口提供 LangGraph 节点级异步流；
4. 累计节点更新，整理最终工作流结果。

工作流的创建和编译由 Text2SQLPipeline 负责。
Runner 不重复创建或编译 StateGraph。
"""

from typing import Any, AsyncGenerator, Dict, Optional

from .pipeline import Text2SQLPipeline


class ChatBIGraphRunner:
    """ChatBI LangGraph 工作流执行器"""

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
        print("初始化 ChatBI LangGraph Runner...")

        self.pipeline = Text2SQLPipeline(
            llm_provider=llm_provider,
            llm_model=llm_model,
            api_key=api_key,
            top_k=top_k,
            db_config_name=db_config_name,
            auto_repair=auto_repair,
            max_repair_attempts=max_repair_attempts,
            **kwargs,
        )

        self.top_k = top_k
        self.db_config_name = db_config_name
        self.auto_repair = auto_repair
        self.max_repair_attempts = max_repair_attempts

        print("ChatBI LangGraph Runner 初始化完成")

    def run(
        self,
        question: str,
        top_k: Optional[int] = None,
        execute: bool = False,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        auto_repair: Optional[bool] = None,
        do_validate: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        result_limit: int = 100,
        analysis_enabled: bool = True,
        chart_enabled: bool = True,
        session_id: Optional[str] = None,
        conversation_history=None,
        current_intent: Optional[str] = None,
        rewritten_question: Optional[str] = None,
        previous_question: Optional[str] = None,
        previous_sql: Optional[str] = None,
        previous_result=None,
        conversation_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        同步执行工作流。

        具体状态构建、工作流调用和结果整理由 Pipeline 负责。
        """

        return self.pipeline.run(
            question=question,
            top_k=(top_k if top_k is not None else self.top_k),
            temperature=temperature,
            max_tokens=max_tokens,
            validate=do_validate,
            execute=execute,
            auto_repair=auto_repair,
            db_config_name=(db_config_name or self.db_config_name),
            db_name=db_name,
            result_limit=result_limit,
            analysis_enabled=analysis_enabled,
            chart_enabled=chart_enabled,
            session_id=session_id,
            conversation_history=conversation_history,
            current_intent=current_intent,
            rewritten_question=rewritten_question,
            previous_question=previous_question,
            previous_sql=previous_sql,
            previous_result=previous_result,
            conversation_context=conversation_context,
        )

    @staticmethod
    def _public_repair_history(history):
        """仅保留允许对外返回的修复历史字段。"""

        public_fields = (
            "attempt",
            "original_sql",
            "fixed_sql",
            "syntax_valid",
            "is_valid",
            "validation",
            "error",
        )

        return [
            {key: item.get(key) for key in public_fields}
            for item in (history or [])
            if isinstance(item, dict)
        ]

    def _build_stream_initial_state(
        self,
        question: str,
        top_k: Optional[int] = None,
        execute: bool = False,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        auto_repair: Optional[bool] = None,
        do_validate: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        result_limit: int = 100,
        analysis_enabled: bool = True,
        chart_enabled: bool = True,
        session_id: Optional[str] = None,
        conversation_history=None,
        current_intent: Optional[str] = None,
        rewritten_question: Optional[str] = None,
        previous_question: Optional[str] = None,
        previous_sql: Optional[str] = None,
        previous_result=None,
        conversation_context: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        构建与 Text2SQLPipeline.run() 对齐的工作流初始状态。

        注意：max_repair_attempts 使用 Pipeline 初始化时的配置；
        本章不支持单次 HTTP 请求覆盖最大修复次数。
        """
        if execute and not do_validate:
            raise ValueError("execute=True 时必须同时设置 do_validate=True")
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

        repair_enabled = auto_repair if auto_repair is not None else self.auto_repair
        actual_top_k = top_k if top_k is not None else self.top_k
        actual_db_config = (
            db_config_name or self.db_config_name or self.pipeline.default_db_config
        )

        return {
            "question": rewritten_question or question,
            "original_question": question,
            "session_id": session_id,
            "conversation_history": conversation_history or [],
            "current_intent": current_intent,
            "rewritten_question": rewritten_question or question,
            "previous_question": previous_question,
            "previous_sql": previous_sql,
            # 与 Pipeline.run() 保持一致：缺省上一轮结果统一为 {}。
            "previous_result": previous_result or {},
            "conversation_context": conversation_context,
            "pipeline": self.pipeline,
            "top_k": actual_top_k,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "db_config_name": actual_db_config,
            "db_name": db_name,
            "do_validate": do_validate,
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
            "max_repair_attempts": self.pipeline.max_repair_attempts,
            "repair_attempts": 0,
            "repair_history": [],
            "repair_terminated": False,
            "current_step": "start",
            "error": None,
        }

    @staticmethod
    def _build_stream_result(
        state: Dict[str, Any], do_validate: bool, execute: bool
    ) -> Dict[str, Any]:
        """
        按 Text2SQLPipeline.run() 的语义整理流式执行最终结果。

        保持 success、validation_status 和 is_valid 的语义一致。
        """

        sql = state.get("sql")
        is_valid = state.get("is_valid", False)
        execution = state.get("execution")

        if not do_validate:
            validation_status = "skipped"
            success = bool(sql)
            response_is_valid = None
        elif not is_valid:
            validation_status = "failed"
            success = False
            response_is_valid = False
        else:
            validation_status = "passed"
            response_is_valid = True

            if not execute:
                success = True
            else:
                success = bool(execution and execution.get("success", False))

        return {
            # 对外 question 统一表示用户原始输入；工作流内部 question 仍是改写问题。
            "question": state.get("original_question", state.get("question")),
            "session_id": state.get("session_id"),
            "current_intent": state.get("current_intent"),
            "rewritten_question": state.get("rewritten_question", state.get("question")),
            "success": success,
            "sql": sql,
            "sql_display": sql,
            "sql_raw": state.get("sql_raw"),
            "validation": state.get("validation"),
            "validation_status": validation_status,
            "is_valid": response_is_valid,
            "databases": state.get("databases", []),
            "primary_database": state.get("primary_database"),
            "tables": state.get("tables", []),
            "execution": execution,
            "result_dataset": state.get("result_dataset"),
            "analysis": state.get("analysis"),
            "analysis_status": (
                "skipped"
                if state.get("analysis_status") == "not_run"
                else state.get("analysis_status")
            ),
            "analysis_error": state.get("analysis_error"),
            "chart_recommendation": state.get("chart_recommendation"),
            "chart_status": (
                "skipped"
                if state.get("chart_status") == "not_run"
                else state.get("chart_status")
            ),
            "chart_error": state.get("chart_error"),
            "repair_attempts": state.get("repair_attempts", 0),
            "repair_history": ChatBIGraphRunner._public_repair_history(
                state.get("repair_history")
            ),
            "model": state.get("model"),
            "usage": state.get("usage"),
            "current_step": state.get("current_step"),
            "error": state.get("error"),
        }

    @staticmethod
    def _public_stream_state(state: Dict[str, Any]) -> Dict[str, Any]:
        """
        只提取允许发送给客户端的状态字段。

        不向 SSE 暴露 Pipeline 对象、schema_context 等内部对象。
        节点级 SSE 保留 not_run，表示对应节点尚未执行；最终结果中的 not_run 会统一转换为 skipped。
        """

        return {
            "question": state.get("original_question", state.get("question")),
            "original_question": state.get("original_question", state.get("question")),
            "rewritten_question": state.get("rewritten_question", state.get("question")),
            "session_id": state.get("session_id"),
            "current_intent": state.get("current_intent"),
            "sql": state.get("sql"),
            "sql_raw": state.get("sql_raw"),
            "is_valid": state.get("is_valid"),
            "validation": state.get("validation"),
            "databases": state.get("databases", []),
            "primary_database": state.get("primary_database"),
            "tables": state.get("tables", []),
            "repair_attempts": state.get("repair_attempts", 0),
            "repair_history": ChatBIGraphRunner._public_repair_history(
                state.get("repair_history")
            ),
            "execution": state.get("execution"),
            "result_dataset": state.get("result_dataset"),
            "analysis": state.get("analysis"),
            "analysis_status": state.get("analysis_status"),
            "analysis_error": state.get("analysis_error"),
            "chart_recommendation": state.get("chart_recommendation"),
            "chart_status": state.get("chart_status"),
            "chart_error": state.get("chart_error"),
            "current_step": state.get("current_step"),
            "error": state.get("error"),
        }

    async def astream_with_metadata(
        self,
        question: str,
        top_k: Optional[int] = None,
        execute: bool = False,
        db_config_name: Optional[str] = None,
        db_name: Optional[str] = None,
        auto_repair: Optional[bool] = None,
        do_validate: bool = True,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        result_limit: int = 100,
        analysis_enabled: bool = True,
        chart_enabled: bool = True,
        session_id: Optional[str] = None,
        conversation_history=None,
        current_intent: Optional[str] = None,
        rewritten_question: Optional[str] = None,
        previous_question: Optional[str] = None,
        previous_sql: Optional[str] = None,
        previous_result=None,
        conversation_context: Optional[str] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        以 LangGraph 节点更新为单位执行工作流。

        每个普通事件包含：
            node：节点名称
            step：节点执行阶段
            data：当前节点返回的局部更新
            state：累计后的公开状态

        工作流正常结束后，额外产生 type=complete 的最终结果事件。
        """

        initial_state = self._build_stream_initial_state(
            question=question,
            top_k=top_k,
            execute=execute,
            db_config_name=db_config_name,
            db_name=db_name,
            auto_repair=auto_repair,
            do_validate=do_validate,
            temperature=temperature,
            max_tokens=max_tokens,
            result_limit=result_limit,
            analysis_enabled=analysis_enabled,
            chart_enabled=chart_enabled,
            session_id=session_id,
            conversation_history=conversation_history,
            current_intent=current_intent,
            rewritten_question=rewritten_question,
            previous_question=previous_question,
            previous_sql=previous_sql,
            previous_result=previous_result,
            conversation_context=conversation_context,
        )

        # updates 模式返回每个节点本轮产生的状态更新。
        # 必须累计，才能得到跨节点的完整状态。
        accumulated_state = dict(initial_state)

        async for update in self.pipeline.app.astream(
            initial_state, stream_mode="updates"
        ):
            if not isinstance(update, dict):
                continue
            for node_name, node_update in update.items():
                if not isinstance(node_update, dict):
                    continue
                accumulated_state.update(node_update)

                yield {
                    "type": "node",
                    "node": node_name,
                    "step": node_update.get("current_step", node_name),
                    "data": (
                        {
                            **node_update,
                            "repair_history": self._public_repair_history(
                                node_update.get("repair_history")
                            ),
                        }
                        if "repair_history" in node_update
                        else node_update
                    ),
                    "state": self._public_stream_state(accumulated_state),
                }

        # 不通过某个特定节点判断完成。
        # 无论正常结束于校验失败、跳过校验、修复终止还是执行节点，
        # 只要 astream 正常耗尽，就统一构建最终结果。
        final_result = self._build_stream_result(
            accumulated_state, do_validate=do_validate, execute=execute
        )

        yield {
            "type": "complete",
            "node": None,
            "step": "complete",
            "data": final_result,
            "state": self._public_stream_state(accumulated_state),
            "result": final_result,
        }