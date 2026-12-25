
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第一阶段基础语义层知识配置验收。

执行方式（在 ChatBI 项目根目录）：
    PYTHONPATH=. python tests/validate_semantic_foundation_config.py

验证范围：
    knowledge/metric/
    knowledge/dimension/
    knowledge/term/

本脚本只检查第一阶段要求的八个配置文件，
不扫描、不要求 combination/ 和 graph/ 下的配置。
"""

import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print(
        "缺少 PyYAML 依赖。请在项目使用的 Python/虚拟环境中执行：\n"
        "    python -m pip install PyYAML",
        file=sys.stderr,
    )
    raise SystemExit(2)


# ============================================================
# 一、统一路径配置
# ============================================================

try:
    from config.paths import KNOWLEDGE_DIR
except ImportError as exc:
    print(
        "无法从 config.paths 导入 KNOWLEDGE_DIR。\n"
        "请检查项目根目录、模块引用配置及第十篇规定的统一路径管理方式。\n"
        f"详细信息：{exc}",
        file=sys.stderr,
    )
    raise SystemExit(2)


ROOT = Path(KNOWLEDGE_DIR)


# ============================================================
# 二、第一阶段必需配置文件
# ============================================================

REQUIRED_FILES = (
    Path("metric/project.yaml"),
    Path("metric/user.yaml"),
    Path("dimension/role.yaml"),
    Path("dimension/department.yaml"),
    Path("dimension/project_roles.yaml"),
    Path("dimension/project_phase.yaml"),
    Path("term/common_terms.yaml"),
    Path("term/time_terms.yaml"),
)

DIMENSION_FILES = (
    Path("dimension/role.yaml"),
    Path("dimension/department.yaml"),
    Path("dimension/project_roles.yaml"),
    Path("dimension/project_phase.yaml"),
)


# ============================================================
# 三、验证状态
# ============================================================

results = []
documents = {}


def record(number: int, passed: bool, detail: str) -> None:
    """记录单项验收结果。"""
    results.append((number, passed, detail))


def load_required_documents() -> bool:
    """检查八个必需文件并加载 YAML。"""

    missing = [
        relative
        for relative in REQUIRED_FILES
        if not (ROOT / relative).is_file()
    ]

    if missing:
        record(
            1,
            False,
            "缺少必需文件：" + "；".join(str(item) for item in missing),
        )
        return False

    parse_errors = []

    for relative in REQUIRED_FILES:
        file_path = ROOT / relative

        try:
            with file_path.open("r", encoding="utf-8") as file:
                data = yaml.safe_load(file)

            if not isinstance(data, dict):
                raise ValueError("YAML 顶层必须是 mapping")

            documents[relative] = data

        except Exception as exc:
            parse_errors.append(
                f"{relative}: {type(exc).__name__}: {exc}"
            )

    if parse_errors:
        record(
            1,
            False,
            "YAML 解析失败：" + "；".join(parse_errors),
        )
        return False

    record(
        1,
        True,
        f"八个必需配置文件全部存在且 YAML 解析成功（{len(documents)}/8）",
    )

    return True


def get_list(relative: Path, key: str, standard: int):
    """读取指定文件中的列表配置。"""

    data = documents.get(relative)

    if data is None:
        return None

    value = data.get(key)

    if not isinstance(value, list):
        record(
            standard,
            False,
            f"{relative} 的 {key} 必须是列表",
        )
        return None

    return value


def find_unique_metric(
    items,
    metric_name: str,
    relative: Path,
):
    """检查指定指标是否唯一存在。"""

    matches = [
        item
        for item in items
        if isinstance(item, dict)
        and item.get("name") == metric_name
    ]

    if len(matches) != 1:
        record(
            2,
            False,
            f"{relative} 中 {metric_name!r} 应唯一存在，"
            f"实际找到 {len(matches)} 项",
        )
        return None

    return matches[0]


def normalized_text(value):
    """规范化 YAML 字符串，避免块标量尾部换行影响比较。"""

    return value.strip() if isinstance(value, str) else value


# ============================================================
# 四、验收标准检查
# ============================================================

def check_metrics():
    """标准 2：指标配置容器及指标唯一性。"""

    project_relative = Path("metric/project.yaml")
    user_relative = Path("metric/user.yaml")

    project_metrics = get_list(
        project_relative,
        "metrics",
        2,
    )

    user_metrics = get_list(
        user_relative,
        "metrics",
        2,
    )

    project = None
    user = None

    if project_metrics is not None:
        project = find_unique_metric(
            project_metrics,
            "project_count",
            project_relative,
        )

    if user_metrics is not None:
        user = find_unique_metric(
            user_metrics,
            "user_count",
            user_relative,
        )

    passed = (
        project_metrics is not None
        and user_metrics is not None
        and project is not None
        and user is not None
    )

    record(
        2,
        passed,
        (
            "project.yaml 和 user.yaml 均包含 metrics 列表；"
            "project_count、user_count 各唯一存在"
            if passed
            else "指标容器结构或目标指标唯一性检查未通过"
        ),
    )

    return project, user


def check_project_metric(project):
    """标准 3：项目指标表达式及默认时间字段。"""

    if project is None:
        record(
            3,
            False,
            "无法检查：project_count 未通过前置检查",
        )
        return {}

    sql_ok = (
        normalized_text(project.get("sql_template"))
        == "COUNT(DISTINCT {id_field})"
        and project.get("id_field") == "tsfid"
    )

    time_fields = project.get("time_fields")

    fields_ok = (
        isinstance(time_fields, dict)
        and bool(time_fields)
    )

    default_field = project.get("default_time_field")

    default_ok = (
        fields_ok
        and isinstance(default_field, str)
        and default_field in time_fields
    )

    passed = sql_ok and fields_ok and default_ok

    details = []

    if not sql_ok:
        details.append(
            "sql_template 必须为 COUNT(DISTINCT {id_field})，且 id_field 必须为 tsfid"
        )

    if not fields_ok:
        details.append(
            "time_fields 必须是非空 mapping"
        )
    elif not default_ok:
        details.append(
            "default_time_field 必须在 time_fields 中定义"
        )

    if passed:
        details.append(
            f"sql_template=COUNT(DISTINCT {{id_field}})，id_field=tsfid；"
            f"default_time_field={default_field!r} 已在 time_fields 中定义"
        )

    record(
        3,
        passed,
        "；".join(details),
    )

    return time_fields if fields_ok else {}


def check_user_metric(user):
    """标准 4：用户指标表达式、ID 字段及过滤条件。"""

    if user is None:
        record(
            4,
            False,
            "无法检查：user_count 未通过前置检查",
        )
        return

    sql_ok = (
        normalized_text(user.get("sql_template"))
        == "COUNT(DISTINCT {id_field})"
    )

    id_ok = (
        user.get("id_field") == "user_id"
    )

    default_where = user.get("default_where")

    where_ok = (
        isinstance(default_where, list)
        and "u.del_flag = '0'" in default_where
    )

    passed = sql_ok and id_ok and where_ok

    details = []

    if not sql_ok:
        details.append(
            "sql_template 必须为 COUNT(DISTINCT {id_field})"
        )

    if not id_ok:
        details.append(
            "id_field 必须为 user_id"
        )

    if not where_ok:
        details.append(
            "default_where 必须包含 u.del_flag = '0'"
        )

    if passed:
        details.append(
            "去重表达式、user_id 和有效用户过滤条件均符合要求"
        )

    record(
        4,
        passed,
        "；".join(details),
    )


def check_dimensions():
    """标准 5：四个维度文件的结构。"""

    dimension_errors = []

    for relative in DIMENSION_FILES:
        data = documents[relative]

        dimensions = data.get("dimensions")

        if not isinstance(dimensions, list) or not dimensions:
            dimension_errors.append(
                f"{relative} 的 dimensions 必须是非空列表"
            )
            continue

        for index, dimension in enumerate(dimensions):
            if (
                not isinstance(dimension, dict)
                or not isinstance(dimension.get("name"), str)
                or not dimension.get("name").strip()
            ):
                dimension_errors.append(
                    f"{relative} 的 dimensions[{index}] "
                    "必须是包含非空 name 的 mapping"
                )

    passed = not dimension_errors

    record(
        5,
        passed,
        (
            "四个指定维度文件均包含非空 dimensions 列表，"
            "所有维度对象均包含非空 name"
            if passed
            else "；".join(dimension_errors)
        ),
    )


def check_common_terms():
    """标准 6：普通术语配置。"""

    relative = Path("term/common_terms.yaml")

    common_terms = get_list(
        relative,
        "terms",
        6,
    )

    common_errors = []

    if common_terms is not None:

        if not common_terms:
            common_errors.append(
                "terms 必须是非空列表"
            )

        for index, item in enumerate(common_terms):
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("term"), str)
                or not item.get("term").strip()
            ):
                common_errors.append(
                    f"terms[{index}] 必须是包含非空 term 的 mapping"
                )

    passed = (
        common_terms is not None
        and bool(common_terms)
        and not common_errors
    )

    record(
        6,
        passed,
        (
            f"common_terms.yaml 使用独立 terms 列表，"
            f"共 {len(common_terms)} 项且每项均包含非空 term"
            if passed
            else "；".join(common_errors)
            or "common_terms.yaml 的 terms 结构不正确"
        ),
    )


def check_time_terms(time_fields):
    """标准 7：时间术语及其项目时间字段映射。"""

    time_relative = Path("term/time_terms.yaml")
    time_doc = documents[time_relative]

    time_terms = time_doc.get("terms")

    time_errors = []

    if not isinstance(time_terms, list) or not time_terms:
        time_errors.append(
            "terms 必须是非空列表"
        )
        time_terms = []

    for index, item in enumerate(time_terms):

        if not isinstance(item, dict):
            time_errors.append(
                f"terms[{index}] 必须是 mapping"
            )
            continue

        term_name = item.get("term")
        target = item.get("maps_to")

        if (
            not isinstance(term_name, str)
            or not term_name.strip()
        ):
            time_errors.append(
                f"terms[{index}] 缺少非空 term"
            )

        if (
            not isinstance(target, str)
            or not target.strip()
        ):
            time_errors.append(
                f"terms[{index}] 缺少非空 maps_to"
            )
        elif target not in time_fields:
            time_errors.append(
                f"术语 {term_name!r} 的 maps_to={target!r} "
                "不存在于 project_count.time_fields"
            )

    passed = (
        bool(time_terms)
        and not time_errors
    )

    record(
        7,
        passed,
        (
            f"{len(time_terms)} 个时间术语均包含 term、maps_to，"
            "且映射目标全部存在于 project_count.time_fields"
            if passed
            else "；".join(time_errors)
            or "时间术语列表结构不正确"
        ),
    )


def check_relative_time_terms():
    """标准 8：相对时间规则必须是独立的顶层非空列表。"""

    time_relative = Path("term/time_terms.yaml")
    time_doc = documents[time_relative]

    relative_terms = time_doc.get("relative_time_terms")

    relative_errors = []

    if (
        not isinstance(relative_terms, list)
        or not relative_terms
    ):
        relative_errors.append(
            "relative_time_terms 必须是独立的非空顶层列表"
        )
        relative_terms = []

    else:
        for index, rule in enumerate(relative_terms):
            if not isinstance(rule, dict):
                relative_errors.append(
                    f"relative_time_terms[{index}] 必须是 mapping"
                )

    if (
        "terms" not in time_doc
        or "relative_time_terms" not in time_doc
    ):
        relative_errors.append(
            "terms 与 relative_time_terms 必须是两个独立的顶层配置项"
        )

    passed = (
        bool(relative_terms)
        and not relative_errors
    )

    record(
        8,
        passed,
        (
            f"relative_time_terms 是独立的非空顶层列表，"
            f"共 {len(relative_terms)} 条规则；"
            "没有将其作为普通 terms 列表的子项"
            if passed
            else "；".join(relative_errors)
        ),
    )


def check_validation_scope():
    """标准 9：确认验证范围不包含后续阶段知识目录。"""

    # 本脚本只通过 REQUIRED_FILES 加载八个第一阶段配置文件，
    # 不使用 rglob，也不遍历 combination/ 和 graph/。
    record(
        9,
        True,
        "验证范围限定为 metric/、dimension/、term/ 下的八个必需文件；"
        "不扫描、不要求 combination/ 和 graph/ 配置",
    )


# ============================================================
# 五、主执行入口
# ============================================================

def main() -> int:

    if not ROOT.is_dir():
        print(
            f"知识目录不存在：{ROOT}",
            file=sys.stderr,
        )
        return 2

    print("第一阶段基础语义层配置验收")
    print(f"知识目录：{ROOT}")
    print("=" * 72)

    # 标准 1：文件存在性及 YAML 解析。
    if not load_required_documents():
        print("\n第一阶段知识配置验收失败：")

        for number, passed, detail in results:
            status = "PASS" if passed else "FAIL"
            print(
                f"[{status}] 验收标准 {number}：{detail}"
            )

        return 1

    # 标准 2：指标配置及唯一性。
    project, user = check_metrics()

    # 标准 3：项目指标。
    time_fields = check_project_metric(project)

    # 标准 4：用户指标。
    check_user_metric(user)

    # 标准 5：维度配置。
    check_dimensions()

    # 标准 6：普通术语。
    check_common_terms()

    # 标准 7：时间术语映射。
    check_time_terms(time_fields)

    # 标准 8：相对时间规则。
    check_relative_time_terms()

    # 标准 9：第一阶段验证范围。
    check_validation_scope()

    # ========================================================
    # 六、输出验收报告
    # ========================================================

    print("\n验收结果")
    print("=" * 72)

    for number, passed, detail in results:
        status = "PASS" if passed else "FAIL"

        print(
            f"[{status}] 验收标准 {number}：{detail}"
        )

    print("=" * 72)

    passed_count = sum(
        1 for _, passed, _ in results if passed
    )

    failed_count = sum(
        1 for _, passed, _ in results if not passed
    )

    project_time_field_count = len(time_fields)

    common_doc = documents.get(
        Path("term/common_terms.yaml"),
        {},
    )

    common_terms = common_doc.get("terms", [])

    if not isinstance(common_terms, list):
        common_terms = []

    time_doc = documents.get(
        Path("term/time_terms.yaml"),
        {},
    )

    time_terms = time_doc.get("terms", [])
    relative_terms = time_doc.get("relative_time_terms", [])

    if not isinstance(time_terms, list):
        time_terms = []

    if not isinstance(relative_terms, list):
        relative_terms = []

    print(f"必需 YAML 文件：{len(documents)}/8")
    print(f"项目时间字段：{project_time_field_count} 项")
    print(f"普通术语：{len(common_terms)} 项")
    print(f"时间术语：{len(time_terms)} 项")
    print(f"相对时间规则：{len(relative_terms)} 项")
    print(f"验收标准：{passed_count} 项通过，{failed_count} 项失败")

    if failed_count:
        print(
            f"\n验收结论：未通过，存在 {failed_count} 项不符合要求。",
            file=sys.stderr,
        )
        return 1

    print("\n验收结论：九项标准全部通过。")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
