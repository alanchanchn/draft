
(function (global) {
    "use strict";

    const CHART_DEBUG = true;

    /**
     * 图表诊断日志
     */
    function chartDebug(label, data) {
        if (!CHART_DEBUG || !global.console) {
            return;
        }

        if (typeof data === "undefined") {
            console.log("[ChatBI 图表组件] " + label);
        } else {
            console.log("[ChatBI 图表组件] " + label, data);
        }
    }

    /**
     * 根据 DOM 容器获取 ECharts 实例
     */
    function getChartInstance(container) {
        if (!global.echarts || !container) {
            return null;
        }

        return global.echarts.getInstanceByDom(container);
    }

    /**
     * 释放指定容器中的 ECharts 实例
     */
    function disposeChart(container) {
        const instance = getChartInstance(container);

        if (instance) {
            instance.dispose();

            chartDebug("已释放原有图表实例", {
                containerId: container.id
            });
        }
    }

    /**
     * 渲染数据表格
     */
    function renderTable(container, data) {
        const wrapper = document.createElement("div");
        wrapper.className = "table-wrap";

        const table = document.createElement("table");
        table.className = "result-table";

        const thead = document.createElement("thead");
        const headerRow = document.createElement("tr");

        (data.columns || []).forEach(function (name) {
            const th = document.createElement("th");
            th.textContent = String(name);
            headerRow.appendChild(th);
        });

        thead.appendChild(headerRow);
        table.appendChild(thead);

        const tbody = document.createElement("tbody");

        (data.rows || []).forEach(function (row) {
            const tr = document.createElement("tr");

            (row || []).forEach(function (value) {
                const td = document.createElement("td");

                td.textContent = value == null
                    ? ""
                    : String(value);

                tr.appendChild(td);
            });

            tbody.appendChild(tr);
        });

        table.appendChild(tbody);
        wrapper.appendChild(table);

        container.replaceChildren(wrapper);

        chartDebug("表格渲染完成", {
            columns: data.columns || [],
            rowCount: (data.rows || []).length
        });
    }

    /**
     * 构建 ECharts 配置
     */
    function buildOption(data) {
        const chartType = data.chart_type || "bar";

        const base = {
            title: {
                text: data.title || "查询结果",
                left: "center"
            },

            tooltip: {
                trigger: chartType === "pie"
                    ? "item"
                    : "axis"
            },

            grid: {
                left: 60,
                right: 30,
                top: 70,
                bottom: 70,
                containLabel: true
            }
        };

        // 饼图
        if (chartType === "pie") {
            return Object.assign(base, {
                tooltip: {
                    trigger: "item",
                    formatter: "{b}: {c} ({d}%)"
                },

                legend: {
                    bottom: 8
                },

                series: [{
                    type: "pie",
                    radius: "58%",
                    data: data.series_data || []
                }]
            });
        }

        // 折线图或柱状图
        const type = chartType === "line"
            ? "line"
            : "bar";

        return Object.assign(base, {
            xAxis: {
                type: "category",
                name: data.x_axis || "",
                data: data.x_data || [],

                axisLabel: {
                    rotate: (data.x_data || []).length > 8
                        ? 35
                        : 0
                }
            },

            yAxis: {
                type: "value",
                name: data.y_axis || ""
            },

            series: [{
                name: data.y_axis || "数值",
                type: type,
                data: data.y_data || [],
                smooth: type === "line",
                showSymbol: type === "line"
            }]
        });
    }

    /**
     * 渲染图表
     */
    function render(container, data) {
        if (!container || !data) {
            chartDebug("渲染参数无效", {
                hasContainer: !!container,
                hasData: !!data
            });
            return {
                success: false,
                reason: "渲染参数无效"
            };
        }

        chartDebug("render() 开始", {
            chartType: data.chart_type,
            title: data.title,
            xAxis: data.x_axis,
            yAxis: data.y_axis,
            xData: data.x_data,
            yData: data.y_data,
            seriesData: data.series_data,
            containerId: container.id,
            clientWidth: container.clientWidth,
            clientHeight: container.clientHeight
        });

        // 释放当前容器已有的图表实例。
        disposeChart(container);

        // 表格模式不依赖 ECharts 容器尺寸。
        if (data.chart_type === "table") {
            renderTable(container, data);
            return {
                success: true,
                chartType: "table"
            };
        }

        // 检查 ECharts 是否加载。
        if (!global.echarts) {
            container.textContent =
                "ECharts 未加载，请检查网络或静态资源配置。";
            chartDebug("ECharts 未加载");
            return {
                success: false,
                reason: "ECharts 未加载"
            };
        }

        // 非表格模式先清理容器。
        container.replaceChildren();

        // 使用实际布局矩形检查容器尺寸。
        const rect = container.getBoundingClientRect();
        const width = rect.width;
        const height = rect.height;

        chartDebug("ECharts 初始化前容器尺寸", {
            width,
            height,
            clientWidth: container.clientWidth,
            clientHeight: container.clientHeight,
            offsetWidth: container.offsetWidth,
            offsetHeight: container.offsetHeight,
            containerId: container.id
        });

        if (width <= 0 || height <= 0) {
            container.textContent =
                "图表容器尺寸无效，请检查页面布局。";
            console.error(
                "[ChatBI 图表组件] 图表容器尺寸无效",
                { width, height, containerId: container.id }
            );
            return {
                success: false,
                reason: "图表容器尺寸无效",
                width,
                height
            };
        }

        let chart = null;

        try {
            chart = global.echarts.init(container);
            const option = buildOption(data);

            chartDebug("ECharts 配置生成完成", {
                chartType: data.chart_type,
                option
            });

            chart.setOption(option, true);
            chart.resize();

            chartDebug("ECharts 图表渲染完成", {
                chartType: data.chart_type,
                width: container.clientWidth,
                height: container.clientHeight,
                series: option.series,
                instanceAvailable: !!getChartInstance(container)
            });

            return {
                success: true,
                chartType: data.chart_type,
                width: container.clientWidth,
                height: container.clientHeight
            };
        } catch (error) {
            if (chart) {
                chart.dispose();
            }

            console.error(
                "[ChatBI 图表组件] ECharts 渲染失败",
                error
            );

            container.textContent =
                "图表渲染失败：" + error.message;
            throw error;
        }
    }

    /**
     * 渲染 Markdown 分析内容
     */
    function renderAnalysis(container, markdown) {
        if (!container) {
            return;
        }

        if (
            typeof markdown !== "string" ||
            !markdown.trim()
        ) {
            container.replaceChildren();
            return;
        }

        // marked 负责 Markdown 解析，DOMPurify 负责过滤不安全 HTML。
        if (!global.marked || !global.DOMPurify) {
            const fallback = document.createElement("p");

            fallback.className = "analysis-render-fallback";
            fallback.textContent = markdown;

            container.replaceChildren(fallback);
            return;
        }

        const html = global.marked.parse(markdown, {
            gfm: true,
            breaks: false
        });

        const safeHtml = global.DOMPurify.sanitize(html, {
            USE_PROFILES: {
                html: true
            }
        });

        container.innerHTML = safeHtml;
    }

    /**
     * 浏览器窗口尺寸变化时，调整所有图表实例。
     */
    global.addEventListener("resize", function () {
        if (!global.echarts) {
            return;
        }

        document.querySelectorAll(".chart-container").forEach(
            function (container) {
                const chart = getChartInstance(container);

                if (chart) {
                    chart.resize();
                }
            }
        );
    });

    /**
     * 对外公开接口
     */
    global.ChatBIChart = {
        buildOption: buildOption,
        render: render,
        renderAnalysis: renderAnalysis
    };

    chartDebug("chart-common.js 已加载");

})(window);