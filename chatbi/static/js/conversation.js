(function () {
  "use strict";

  const API = "/api/v1";

  const $ = (id) => document.getElementById(id);

  const state = {
    sessionId: localStorage.getItem("chatbi_session_id") || "",
    busy: false
  };

  // 图表渲染诊断日志。生产环境默认关闭，需要排查时可临时开启。
  const CHART_DEBUG = false;

  function chartDebug(label, data) {
    if (!CHART_DEBUG || !window.console) {
      return;
    }

    if (typeof data === "undefined") {
      console.log("[ChatBI 图表诊断] " + label);
    } else {
      console.log("[ChatBI 图表诊断] " + label, data);
    }
  }

  chartDebug("conversation.js 已加载，图表诊断日志已开启");

  // =========================================================
  // 一、通用界面处理
  // =========================================================

  function showError(message) {
    const panel = $("errorPanel");
    panel.hidden = false;
    panel.textContent = message || "请求处理失败";
  }

  function clearError() {
    const panel = $("errorPanel");
    panel.hidden = true;
    panel.textContent = "";
  }

  function setBusy(busy) {
    state.busy = busy;

    $("submitButton").disabled = busy;
    $("newSessionButton").disabled = busy;
    $("deleteSessionButton").disabled = busy || !state.sessionId;

    document.querySelectorAll(".session-item").forEach((button) => {
      button.disabled = busy;
    });
  }

  function resetProgress() {
    $("progressList").replaceChildren();
    $("statusText").textContent = "等待提交";
  }

  function resetResultPanels() {
    $("chartPanel").hidden = true;
    $("analysisPanel").hidden = true;
    $("sqlPanel").hidden = true;

    $("chartTitle").textContent = "查询结果";
    $("sqlText").textContent = "";
    $("analysisText").replaceChildren();
    $("chartContainer").replaceChildren();
    $("resultTableContainer").replaceChildren();
  }

  function addHistoryMessage(role, text, meta) {
    const item = document.createElement("article");
    item.className = "history-message " + role;

    const heading = document.createElement("strong");
    heading.textContent = role === "user" ? "用户" : "ChatBI";

    const body = document.createElement("p");
    body.textContent = text || (
      role === "assistant" ? "查询已完成" : ""
    );

    item.append(heading, body);

    const note = document.createElement("small");
    note.textContent = meta || "";
    note.hidden = !meta;

    item.appendChild(note);

    $("conversationHistory").appendChild(item);

    if (typeof item.scrollIntoView === "function") {
      item.scrollIntoView({ block: "nearest" });
    }

    return item;
  }

  function resetHistory(message) {
    const history = $("conversationHistory");
    history.replaceChildren();

    if (message) {
      const empty = document.createElement("p");
      empty.className = "history-empty";
      empty.textContent = message;
      history.appendChild(empty);
    }
  }

  // =========================================================
  // 二、历史轮次数据兼容
  // =========================================================

  /**
   * 将历史 Turn 转换为结果展示函数可识别的数据结构。
   *
   * 优先使用 turn.response。
   * 如果 response 中没有查询结果，则尝试使用 Turn 自身保存的字段。
   */
  function buildTurnResponse(turn) {
    const response = turn.response &&
      typeof turn.response === "object"
      ? { ...turn.response }
      : {};

    const hasExecution =
      response.execution ||
      response.result ||
      response.result_dataset;

    if (
      !hasExecution &&
      Array.isArray(turn.result_columns) &&
      Array.isArray(turn.result_data)
    ) {
      response.execution = {
        columns: turn.result_columns,
        rows: turn.result_data
      };
    }

    if (!response.sql && turn.sql) {
      response.sql = turn.sql;
    }

    if (!response.analysis && turn.analysis) {
      response.analysis = turn.analysis;
    }

    if (!response.chart && turn.chart) {
      response.chart = turn.chart;
    }

    return response;
  }

  // =========================================================
  // 三、查询结果恢复与展示
  // =========================================================

  function restoreResult(result) {
    chartDebug("restoreResult() 开始", {
      hasResult: !!result,
      resultType: typeof result,
      intent: result && result.intent,
      turnId: result && result.turn_id,
      chartStatus: result && result.chart_status,
      chartRecommendationSuccess:
        result && result.chart_recommendation
          ? result.chart_recommendation.success
          : undefined,
      chartRecommendationSource:
        result && result.chart_recommendation
          ? result.chart_recommendation.source
          : undefined,
      chartRecommendation:
        result && result.chart_recommendation
          ? result.chart_recommendation.chart
          : undefined,
      directChart: result && result.chart
    });

    const chartContainer = $("chartContainer");

    chartContainer.replaceChildren();
    $("resultTableContainer").replaceChildren();

    if (!result || typeof result !== "object") {
      chartDebug("结果对象无效，回退为空表格", {
        result,
        resultType: typeof result
      });
      resetResultPanels();

      window.ChatBIChart.render(chartContainer, {
        chart_type: "table",
        columns: [],
        rows: []
      });

      return;
    }

    /*
     * 兼容不同查询结果字段。
     * 字段优先级与原代码保持一致：
     * execution → result → result_dataset。
     */
    const executionKey = [
      "execution",
      "result",
      "result_dataset"
    ].find((key) => {
      const value = result[key];
      return value &&
        typeof value === "object" &&
        Array.isArray(value.columns) &&
        value.columns.length > 0 &&
        Array.isArray(value.rows) &&
        value.success !== false;
    });

    const execution = executionKey
      ? result[executionKey]
      : {};

    const columns = execution.columns || [];
    const rows = execution.rows || [];

    const normalizedRows = rows.map((row) => {
      if (Array.isArray(row)) {
        return row;
      }

      if (row && typeof row === "object") {
        return columns.map((name) => row[name]);
      }

      return [row];
    });

    chartDebug("查询结果数据解析完成", {
      executionKey: executionKey || null,
      executionSuccess: execution.success,
      columns,
      rawRowCount: rows.length,
      rawRows: rows,
      normalizedRowCount: normalizedRows.length,
      normalizedRows
    });

    // SQL 展示
    $("sqlPanel").hidden = !result.sql;

    if (result.sql) {
      $("sqlText").textContent = result.sql;
    } else {
      $("sqlText").textContent = "";
    }

    // 分析内容展示
    const analysis = result.analysis;
    const analysisText = analysis && (
      analysis.content || analysis.summary
    );

    $("analysisPanel").hidden = !analysisText;

    if (analysisText) {
      window.ChatBIChart.renderAnalysis(
        $("analysisText"),
        analysisText
      );
    } else {
      $("analysisText").replaceChildren();
    }

    /*
     * 图表推荐兼容：
     * 1. result.chart_recommendation.chart
     * 2. result.chart
     */
    const recommendation =
      (
        result.chart_recommendation &&
        result.chart_recommendation.chart
      ) ||
      result.chart ||
      null;

    const chartRenderConditions = {
      hasRecommendation: !!recommendation,
      hasColumns: columns.length > 0,
      hasRows: normalizedRows.length > 0,
      hasChartType: !!(recommendation && recommendation.chart_type),
      chartType: recommendation && recommendation.chart_type,
      isNotTable: !!(
        recommendation &&
        recommendation.chart_type &&
        recommendation.chart_type !== "table"
      )
    };
    chartRenderConditions.shouldRenderChart =
      chartRenderConditions.hasRecommendation &&
      chartRenderConditions.hasColumns &&
      chartRenderConditions.hasRows &&
      chartRenderConditions.hasChartType &&
      chartRenderConditions.isNotTable;

    chartDebug("图表推荐及渲染条件", {
      recommendation,
      columns,
      rowCount: normalizedRows.length,
      conditions: chartRenderConditions,
      chatBIChartAvailable: !!window.ChatBIChart,
      renderFunctionType: window.ChatBIChart
        ? typeof window.ChatBIChart.render
        : "unavailable"
    });

    if (
      recommendation &&
      columns.length &&
      normalizedRows.length &&
      recommendation.chart_type &&
      recommendation.chart_type !== "table"
    ) {
      const xName = columns.includes(recommendation.x)
        ? recommendation.x
        : columns[0];

      const yName = columns.includes(recommendation.y)
        ? recommendation.y
        : (
          columns.find((name) => name !== xName) ||
          columns[0]
        );

      const xIndex = columns.indexOf(xName);
      const yIndex = columns.indexOf(yName);

      const chartData = {
        chart_type: recommendation.chart_type || "bar",
        title: recommendation.title || "查询结果",
        x_axis: xName,
        y_axis: yName,
        x_data: normalizedRows.map((row) => row[xIndex]),
        y_data: normalizedRows.map((row) => row[yIndex]),
        series_data: normalizedRows.map((row) => ({
          name: row[xIndex],
          value: row[yIndex]
        }))
      };

      chartDebug("图表数据映射完成，即将调用 ChatBIChart.render()", {
        xName,
        yName,
        xIndex,
        yIndex,
        chartData
      });

      // 必须先显示面板，再初始化 ECharts；隐藏面板中的容器尺寸为 0。
      const chartPanel = $("chartPanel");
      chartPanel.hidden = false;

      // 强制浏览器完成布局计算，确保 ECharts 获取到有效尺寸。
      void chartPanel.offsetHeight;

      const containerRect = chartContainer.getBoundingClientRect();
      chartDebug("调用图表渲染前的容器尺寸", {
        chartPanelHidden: chartPanel.hidden,
        width: containerRect.width,
        height: containerRect.height,
        clientWidth: chartContainer.clientWidth,
        clientHeight: chartContainer.clientHeight,
        offsetWidth: chartContainer.offsetWidth,
        offsetHeight: chartContainer.offsetHeight,
        display: getComputedStyle(chartContainer).display,
        visibility: getComputedStyle(chartContainer).visibility
      });

      $("chartTitle").textContent = chartData.title;

      try {
        const renderResult = window.ChatBIChart.render(
          chartContainer,
          chartData
        );
        chartDebug("ChatBIChart.render() 执行完成", {
          chartType: chartData.chart_type,
          renderResult,
          containerChildCount: chartContainer.childElementCount,
          containerText: chartContainer.textContent,
          width: chartContainer.clientWidth,
          height: chartContainer.clientHeight
        });

        if (!renderResult || renderResult.success !== true) {
          console.error(
            "[ChatBI 图表诊断] 图表没有成功渲染",
            renderResult,
            chartData
          );
        }
      } catch (error) {
        console.error(
          "[ChatBI 图表诊断] ChatBIChart.render() 执行异常",
          error,
          chartData
        );
        throw error;
      }

      // 图表模式下继续展示数据表，使用独立容器，避免与 ECharts 共用容器。
      const table = document.createElement("table");
      table.className = "result-table";

      const thead = document.createElement("thead");
      const headRow = document.createElement("tr");

      columns.forEach((name) => {
        const th = document.createElement("th");
        th.textContent = String(name);
        headRow.appendChild(th);
      });

      thead.appendChild(headRow);

      const tbody = document.createElement("tbody");

      normalizedRows.forEach((row) => {
        const tr = document.createElement("tr");

        columns.forEach((name, index) => {
          const td = document.createElement("td");
          const value = row[index];

          td.textContent = value == null
            ? ""
            : String(value);

          tr.appendChild(td);
        });

        tbody.appendChild(tr);
      });

      table.append(thead, tbody);
      $("resultTableContainer").appendChild(table);

      chartDebug("图表分支执行结束", {
        chartPanelHidden: $("chartPanel").hidden,
        chartContainerChildCount: chartContainer.childElementCount,
        resultTableContainerChildCount:
          $("resultTableContainer").childElementCount,
        containerWidth: chartContainer.clientWidth,
        containerHeight: chartContainer.clientHeight
      });

    } else if (columns.length) {
      chartDebug("未满足图表渲染条件，进入表格回退分支", {
        conditions: chartRenderConditions,
        columns,
        rowCount: normalizedRows.length,
        recommendation
      });
      // 表格回退分支同样先显示面板，再执行渲染。
      $("chartPanel").hidden = false;

      $("chartTitle").textContent =
        recommendation && recommendation.title
          ? recommendation.title
          : "查询结果";

      window.ChatBIChart.render(chartContainer, {
        chart_type: "table",
        columns,
        rows: normalizedRows
      });

      chartDebug("表格回退分支执行结束", {
        chartPanelHidden: $("chartPanel").hidden,
        containerChildCount: chartContainer.childElementCount
      });

    } else {
      chartDebug("没有可展示的数据列，显示空结果", {
        columns,
        rowCount: normalizedRows.length
      });
      window.ChatBIChart.render(chartContainer, {
        chart_type: "table",
        columns: [],
        rows: []
      });

      $("chartPanel").hidden = true;
    }
  }

  // =========================================================
  // 四、会话列表
  // =========================================================

  async function refreshSessions() {
    const response = await fetch(API + "/sessions");

    if (!response.ok) {
      throw new Error("读取历史会话失败，HTTP " + response.status);
    }

    const data = await response.json();
    const list = $("sessionList");

    list.replaceChildren();

    const items = Array.isArray(data.items)
      ? data.items
      : [];

    // 以服务端会话标题为准，同步当前会话标题。
    const currentSession = items.find(
      (item) => item.session_id === state.sessionId
    );

    if (currentSession) {
      $("currentSessionTitle").textContent =
        currentSession.title || "新会话";
    }

    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "session-empty";
      empty.textContent = "暂无历史会话";
      list.appendChild(empty);
      return;
    }

    items.forEach((session) => {
      const button = document.createElement("button");

      button.type = "button";

      button.className =
        "session-item" +
        (
          session.session_id === state.sessionId
            ? " active"
            : ""
        );

      button.textContent = session.title || "新会话";
      button.title = session.session_id;
      button.disabled = state.busy;

      button.addEventListener("click", () => {
        openSession(session.session_id).catch((error) => {
          showError(error.message);
        });
      });

      list.appendChild(button);
    });
  }

  // =========================================================
  // 五、创建会话
  // =========================================================

  async function createSession() {
    const response = await fetch(API + "/sessions", {
      method: "POST"
    });

    if (!response.ok) {
      throw new Error(
        "创建会话失败，HTTP " + response.status
      );
    }

    const session = await response.json();

    if (!session.session_id) {
      throw new Error("创建会话成功，但响应中缺少 session_id");
    }

    state.sessionId = session.session_id;

    localStorage.setItem(
      "chatbi_session_id",
      state.sessionId
    );

    $("currentSessionTitle").textContent =
      session.title || "新会话";

    resetHistory("新会话已创建，请输入第一个数据问题。");
    resetResultPanels();
    resetProgress();

    await refreshSessions();

    $("deleteSessionButton").disabled = state.busy;
  }

  // =========================================================
  // 六、打开历史会话
  // =========================================================

  async function openSession(sessionId) {
    if (state.busy) {
      return;
    }

    setBusy(true);
    clearError();

    try {
      const response = await fetch(
        API + "/sessions/" + encodeURIComponent(sessionId)
      );

      /*
       * 只有 404 才按会话不存在处理。
       * 其他 HTTP 错误不应清除原会话 ID。
       */
      if (response.status === 404) {
        state.sessionId = "";
        localStorage.removeItem("chatbi_session_id");

        await createSession();
        return;
      }

      if (!response.ok) {
        throw new Error(
          "读取会话详情失败，HTTP " + response.status
        );
      }

      const conversation = await response.json();

      if (!conversation.session_id) {
        throw new Error("会话详情响应缺少 session_id");
      }

      state.sessionId = conversation.session_id;

      localStorage.setItem(
        "chatbi_session_id",
        state.sessionId
      );

      $("currentSessionTitle").textContent =
        conversation.title || "会话";

      resetHistory();

      const turns = Array.isArray(conversation.turns)
        ? conversation.turns
        : [];

      turns.forEach((turn) => {
        addHistoryMessage(
          "user",
          turn.question,
          "第 " + turn.turn_id + " 轮"
        );

        const responseData = buildTurnResponse(turn);

        const analysis =
          responseData.analysis || {};

        let assistantText;

        if (turn.error) {
          assistantText = "处理失败：" + turn.error;

        } else if (turn.status === "pending") {
          assistantText = "本轮仍在处理中";

        } else {
          assistantText =
            analysis.content ||
            analysis.summary ||
            (
              turn.status === "failed"
                ? "本轮处理失败"
                : "查询已完成"
            );
        }

        const assistant = addHistoryMessage(
          "assistant",
          assistantText,
          "意图 " +
            (turn.intent || "-") +
            (
              turn.rewritten_question
                ? " · 改写问题：" + turn.rewritten_question
                : ""
            )
        );

        assistant.dataset.turnId = String(
          turn.turn_id || ""
        );
      });

      // 仅恢复最后一轮结果面板，不逐轮重建历史图表实例。
      const last = turns.length
        ? turns[turns.length - 1]
        : null;

      if (last) {
        restoreResult(buildTurnResponse(last));
      } else {
        resetResultPanels();
      }

      resetProgress();

      await refreshSessions();

    } finally {
      setBusy(false);
    }
  }

  // =========================================================
  // 七、SSE 数据解析
  // =========================================================

  /**
   * 解析一个完整 SSE frame。
   *
   * 同时支持：
   * event: status
   * data: {"message":"处理中"}
   *
   * 以及：
   * data: {"type":"status","message":"处理中"}
   */
  function parseSseFrame(frame, onEvent) {
    let eventName = "message";
    const dataLines = [];

    frame.split(/\r?\n/).forEach((line) => {
      if (!line || line.startsWith(":")) {
        return;
      }

      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();

      } else if (line.startsWith("data:")) {
        let value = line.slice(5);

        if (value.startsWith(" ")) {
          value = value.slice(1);
        }

        dataLines.push(value);
      }
    });

    if (dataLines.length) {
      onEvent(eventName, dataLines.join("\n"));
    }
  }

  function getServerErrorMessage(response, bodyText) {
    if (bodyText) {
      try {
        const data = JSON.parse(bodyText);

        return (
          data.message ||
          data.detail ||
          data.error ||
          "请求失败，HTTP " + response.status
        );
      } catch (_) {
        return bodyText.slice(0, 300);
      }
    }

    return "请求失败，HTTP " + response.status;
  }

  // =========================================================
  // 八、过期会话恢复
  // =========================================================

  /**
   * 清除本地失效会话并创建新会话。
   *
   * 这里只恢复会话状态，不自动重新提交原问题，
   * 避免因请求结果不确定而重复执行查询。
   */
  async function recoverExpiredSession() {
    state.sessionId = "";
    localStorage.removeItem("chatbi_session_id");

    await createSession();

    showError(
      "原会话已过期或不存在，系统已创建新会话，请重新提交刚才的问题。"
    );
  }

  // =========================================================
  // 九、多轮对话 SSE 请求
  // =========================================================

  async function sendQuestion(question) {
    if (state.busy || !question) {
      return;
    }

    setBusy(true);
    clearError();

    let assistantMessage = null;
    let status = null;
    let reader = null;

    try {
      // 没有当前会话时先创建会话。
      if (!state.sessionId) {
        await createSession();
      }

      addHistoryMessage(
        "user",
        question,
        "本轮提问"
      );

      assistantMessage = addHistoryMessage(
        "assistant",
        "正在连接工作流…",
        ""
      );

      status = assistantMessage.querySelector("p");

      $("questionInput").value = "";

      $("progressList").replaceChildren();
      $("statusText").textContent = "正在处理";

      resetResultPanels();

      const response = await fetch(
        API + "/chat/conversation/stream",
        {
          method: "POST",

          headers: {
            "Content-Type": "application/json",
            "Accept": "text/event-stream"
          },

          body: JSON.stringify({
            question,
            session_id: state.sessionId,
            execute: true,
            do_validate: true,
            analysis_enabled: true,
            chart_enabled: true,
            result_limit: Number(
              $("resultLimit").value || 100
            )
          })
        }
      );

      if (!response.ok) {
        const bodyText = await response.text();

        throw new Error(
          getServerErrorMessage(response, bodyText)
        );
      }

      if (!response.body) {
        throw new Error("浏览器不支持读取流式响应");
      }

      reader = response.body.getReader();

      const decoder = new TextDecoder();

      let buffer = "";
      let completed = null;

      // 处理单个 SSE 事件。
      function handleSseEvent(eventName, raw) {
        if (raw === "[DONE]") {
          return;
        }

        let event;

        try {
          event = JSON.parse(raw);
        } catch (_) {
          throw new Error("无法解析服务器返回的 SSE 数据");
        }

        if (!event || typeof event !== "object") {
          return;
        }

        const eventType = event.type || eventName;

        if (eventType === "session") {
          if (event.session_id) {
            state.sessionId = event.session_id;

            localStorage.setItem(
              "chatbi_session_id",
              state.sessionId
            );
          }

        } else if (
          eventType === "status" ||
          eventType === "start"
        ) {
          const message =
            event.message ||
            event.node ||
            (
              eventType === "start"
                ? "开始处理"
                : "处理中…"
            );

          status.textContent = message;
          $("statusText").textContent = message;

          if (eventType === "status") {
            const li = document.createElement("li");
            li.textContent = message;
            $("progressList").appendChild(li);
          }

        } else if (eventType === "complete") {
          completed =
            event.data &&
            typeof event.data === "object"
              ? event.data
              : event;

        } else if (eventType === "error") {
          throw new Error(
            event.message ||
            event.detail ||
            "工作流执行失败"
          );
        }
      }

      // 持续读取 SSE 流。
      while (true) {
        const chunk = await reader.read();

        if (chunk.done) {
          break;
        }

        buffer += decoder.decode(
          chunk.value,
          { stream: true }
        );

        let boundary;

        while (
          (boundary = /\r?\n\r?\n/.exec(buffer)) !== null
        ) {
          const frame = buffer.slice(
            0,
            boundary.index
          );

          buffer = buffer.slice(
            boundary.index + boundary[0].length
          );

          parseSseFrame(frame, handleSseEvent);
        }
      }

      // 刷新 TextDecoder 内部缓冲区。
      buffer += decoder.decode();

      // 处理最后一个没有空行结束的 SSE frame。
      if (buffer.trim()) {
        parseSseFrame(buffer, handleSseEvent);
      }

      if (!completed) {
        throw new Error(
          "流式响应结束，但未收到 complete 结果"
        );
      }

      // 展示最终结果。
      const analysis = completed.analysis || {};

      status.textContent =
        analysis.content ||
        analysis.summary ||
        (
          completed.success
            ? "查询完成"
            : "查询未成功"
        );

      const note = assistantMessage.querySelector("small");

      note.textContent =
        "意图 " +
        (completed.intent || "-") +
        " · 第 " +
        (completed.turn_id || "-") +
        " 轮" +
        (
          completed.rewritten_question
            ? " · 改写问题：" + completed.rewritten_question
            : ""
        );

      note.hidden = false;

      $("statusText").textContent =
        completed.success
          ? "查询完成"
          : "查询未成功";

      chartDebug("收到 SSE complete，准备恢复结果", {
        intent: completed.intent,
        turnId: completed.turn_id,
        success: completed.success,
        chartStatus: completed.chart_status,
        chartRecommendationSuccess:
          completed.chart_recommendation
            ? completed.chart_recommendation.success
            : undefined,
        chartRecommendationSource:
          completed.chart_recommendation
            ? completed.chart_recommendation.source
            : undefined,
        chart: completed.chart_recommendation
          ? completed.chart_recommendation.chart
          : completed.chart,
        execution: completed.execution
          ? {
            success: completed.execution.success,
            columns: completed.execution.columns,
            rowCount: Array.isArray(completed.execution.rows)
              ? completed.execution.rows.length
              : undefined
          }
          : undefined
      });

      restoreResult(completed);

      if (!completed.success && completed.error) {
        showError(completed.error);
      }

      await refreshSessions();

    } catch (error) {
      $("statusText").textContent = "请求失败";

      if (status) {
        status.textContent =
          "本轮处理失败：" + error.message;
      }

      if (assistantMessage) {
        const note = assistantMessage.querySelector("small");

        note.textContent = "本轮未正常完成";
        note.hidden = false;
      }

      const isExpiredSession =
        error.message &&
        (
          error.message.includes("会话不存在或已过期") ||
          error.message.includes("请创建新会话")
        );

      if (isExpiredSession) {
        try {
          await recoverExpiredSession();
        } catch (recoverError) {
          showError(recoverError.message);
        }
      } else {
        showError(error.message);
      }

      // 请求失败后同步会话列表。
      try {
        await refreshSessions();
      } catch (_) {
        // 保留原始请求错误或会话恢复错误。
      }

    } finally {
      if (reader) {
        try {
          await reader.cancel();
        } catch (_) {
          // 流已经结束时忽略取消异常。
        }
      }

      setBusy(false);
    }
  }

  // =========================================================
  // 十、页面事件绑定
  // =========================================================

  $("queryForm").addEventListener("submit", (event) => {
    event.preventDefault();

    sendQuestion(
      $("questionInput").value.trim()
    );
  });

  // 新建会话。
  $("newSessionButton").addEventListener(
    "click",
    async () => {
      if (state.busy) {
        return;
      }

      setBusy(true);
      clearError();

      try {
        await createSession();

      } catch (error) {
        showError(error.message);

      } finally {
        setBusy(false);
      }
    }
  );

  // 删除当前会话。
  $("deleteSessionButton").addEventListener(
    "click",
    async () => {
      if (
        state.busy ||
        !state.sessionId ||
        !window.confirm("确定删除当前会话及其历史记录？")
      ) {
        return;
      }

      setBusy(true);
      clearError();

      try {
        const response = await fetch(
          API + "/sessions/" +
          encodeURIComponent(state.sessionId),
          {
            method: "DELETE"
          }
        );

        if (!response.ok) {
          throw new Error(
            "删除会话失败，HTTP " + response.status
          );
        }

        state.sessionId = "";

        localStorage.removeItem("chatbi_session_id");

        await createSession();

      } catch (error) {
        showError(error.message);

      } finally {
        setBusy(false);
      }
    }
  );

  // =========================================================
  // 十一、页面初始化
  // =========================================================

  (async function init() {
    try {
      if (state.sessionId) {
        await openSession(state.sessionId);
      } else {
        await refreshSessions();
      }

    } catch (error) {
      showError(error.message);
    }
  })();

})();
