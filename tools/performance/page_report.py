"""Anonymous measurements and comparisons for the desktop page workload."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from statistics import median

from backend.performance.metrics import RequestPerformanceRecord

SCHEMA = 1
PAGES = {
    "results": "成绩中心",
    "config": "考试配置",
    "workbench": "工作台",
    "grading": "考试批改",
}
ACTIONS = {
    "workbench-results": "最近考试 · 看成绩",
    "results-diagnosis": "打开试题诊断",
    "results-steps": "按关键步骤",
    "results-details": "切到成绩明细",
    "results-report": "打开 AI 整理",
    "config-jump": "大纲跳题",
    "config-expand": "展开目标题评分点",
    "grading-question": "打开单题复核",
}
PHASES = {"first": "首次", "return": "再次进入", "refresh": "刷新", **ACTIONS}
SEMESTER_OVERVIEW_SOURCES = {
    "calculate": "副本的学情发布修订号已变化，工作台在测量中现场计算学期掌握度。",
    "published": "副本已用正式流程发布学情，工作台在测量中读取已发布结果。",
}
MEMORY = {
    "backend_working_set_mib": "后端工作集",
    "backend_private_mib": "后端私有内存",
    "browser_js_heap_mib": "页面 JS 堆",
}


class RequestMetricsFile:
    """Use the existing API recorder in a separate, instrumented run."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, record: RequestPerformanceRecord) -> None:
        if record.route_template.startswith("/api/"):
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(asdict(record)) + "\n")


def apply_request_metrics(rows: list[dict], metrics_file: Path | None) -> None:
    metrics = {}
    if metrics_file is not None:
        with metrics_file.open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                metrics[record["request_id"]] = record
    traced = 0
    for row in rows:
        for request in row["api"]:
            record = metrics.get(request.pop("requestId", None))
            if record is None:
                continue
            request["path"] = record["route_template"]
            request["backend_ms"] = round(record["elapsed_ms"], 2)
            request["db_statements"] = record["db_statements_total"]
            request["db_selects"] = record["db_select_statements"]
            traced += 1
    if metrics_file is not None and not traced:
        raise RuntimeError("诊断运行未匹配到接口记录")


def summarize(report: dict) -> dict[tuple[str, str], dict]:
    summaries = {}
    for page in PAGES:
        for phase in PHASES:
            rows = [row for run in report["runs"] for row in run["operations"]
                    if row["page"] == page and row["phase"] == phase]
            if not rows:
                continue
            times = [row["ready_ms"] for row in rows]
            settled = [row["settled_ms"] for row in rows]
            summaries[page, phase] = {
                "samples": len(rows),
                "ready_ms": median(times),
                "range_ms": (min(times), max(times)),
                "settled_ms": median(settled),
                "settled_range_ms": (min(settled), max(settled)),
                "requests": median(len(row["api"]) for row in rows),
                "bytes": median(sum(request["bytes"] or 0 for request in row["api"]) for row in rows),
                "memory": {
                    key: {point: median(row[key][point] for row in rows)
                          for point in ("start", "peak", "end")}
                    for key in MEMORY
                },
            }
    return summaries


def render_report(report: dict) -> str:
    conditions = report["conditions"]
    inputs = conditions["inputs"]
    width, height = conditions["viewport"]
    exercise = (
        f"选定一场真实扫描考试，使用只读采集的临时副本。该场有 {inputs['students']} 位有成绩的学生、"
        f"{inputs['scoring_items']} 个评分项和 {inputs['session_details']} 条评分记录。"
        if "input_revision" in conditions else
        f"使用 {inputs['grading_sessions']} 场合成考试、{inputs['students']} 名学生和 "
        f"{inputs['session_details']} 条评分记录。"
    )
    if source := SEMESTER_OVERVIEW_SOURCES.get(conditions.get("semester_overview_source")):
        exercise += f"\n{source}"
    summary = summarize(report)
    lines = [
        "# 页面性能测量",
        "",
        f"运行标记 **{report['label']}**，模式 **{conditions['mode']}**。",
        f"源码版本为 `{report['code']['commit'][:12]}`，本轮测量范围内有 "
        f"{report['code']['changed_files']} 个未提交文件。",
        exercise,
        f"Chromium {conditions['chromium']}，"
        f"桌面视口 {width} × {height} CSS 像素，缩放系数 {conditions['device_scale']:g}。",
        "",
        "时间单位为毫秒。范围为各次测量的最小值至最大值，其他列取中位数。",
        "",
    ]
    if (target := report.get("target_ms")) is not None:
        passed = sum(row["settled_range_ms"][1] <= target for row in summary.values())
        lines.extend([f"请求稳定目标为 {target} 毫秒。{passed}/{len(summary)} 项的每次测量均达标。", ""])
    lines.extend([
        "| 页面 | 操作 | 次数 | 内容就绪 | 内容就绪范围 | 请求稳定 | 请求稳定范围 | 请求数 | API 响应 KiB |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for (page, phase), row in summary.items():
        low, high = row["range_ms"]
        first, last = row["settled_range_ms"]
        lines.append(f"| {PAGES[page]} | {PHASES[phase]} | {row['samples']} | {row['ready_ms']:g} | "
                     f"{low}–{high} | {row['settled_ms']:g} | {first}–{last} | {row['requests']:g} | {row['bytes']/1024:.1f} |")
    lines += [
        "",
        "内存单位为 MiB。每格依次为起始、采样峰值和结束占用的中位数。",
        "",
        "| 页面 | 操作 | " + " | ".join(MEMORY.values()) + " |",
        "|---|---|" + "---:|" * len(MEMORY),
    ]
    for (page, phase), row in summary.items():
        series = [" / ".join(f"{value:.1f}" for value in row["memory"][key].values()) for key in MEMORY]
        lines.append(f"| {PAGES[page]} | {PHASES[phase]} | " + " | ".join(series) + " |")

    screens = [
        (number, row) for number, run in enumerate(report["runs"], 1)
        for row in run["operations"] if row.get("visible_ms") is not None
    ]
    if screens:
        lines += [
            "",
            "浏览器从开始导航到当前考试名称和最近考试首行都绘制完成的耗时，单位为毫秒。"
            "完整应用单列接管后相同内容的绘制时间。启动浏览器单独计时。首次打开总耗时还包含测试窗口和测量环境的初始化。",
            "",
            "| 轮次 | 工作台 | 浏览器进程启动 | 导航至内容可见 | 导航至完整应用绘制 | 启动至内容可见 |",
            "|---:|---|---:|---:|---:|---:|",
        ]
        for number, row in screens:
            navigation = row["visible_ms"]
            total = row["before_navigation_ms"] + navigation if "before_navigation_ms" in row else "—"
            lines.append(f"| {number} | {PHASES[row['phase']]} | {row.get('browser_launch_ms', '—')} | "
                         f"{navigation} | {row.get('app_visible_ms') or '—'} | {total} |")

    exam_reads = [
        (number, row, request)
        for number, run in enumerate(report["runs"], 1)
        for row in run["operations"] for request in row["api"]
        if "exam_read_ms" in request
    ]
    if exam_reads:
        lines += [
            "",
            "考试数据从请求交给读取线程到文件读取和版本核对完成的耗时。请求总耗时还包括接口处理和传输。"
            "仅列出实际读取已保存数据的请求，按请求发起时所在页面归类。",
            "",
            "| 轮次 | 页面 | 操作 | 请求 | 读取毫秒 | 请求总毫秒 |",
            "|---:|---|---|---|---:|---:|",
        ]
        for number, row, request in exam_reads:
            lines.append(f"| {number} | {PAGES[row['page']]} | {PHASES[row['phase']]} | "
                         f"`{request['path']}` | {request['exam_read_ms']} | {request['ms']} |")

    slowest = {}
    for run in report["runs"]:
        for row in run["operations"]:
            key = (row["page"], row["phase"])
            for request in row["api"]:
                if not request["failed"] and (key not in slowest or request["ms"] > slowest[key]["ms"]):
                    slowest[key] = request
    lines += [
        "",
        "每项操作在各轮浏览器记录中耗时最长的一次 API 请求。",
        "",
        "| 页面 | 操作 | 请求 | 状态 | 请求毫秒 | 后端毫秒 | SQL 查询次数 | 响应 KiB |",
        "|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for page, phase in summary:
        request = slowest.get((page, phase))
        if request is None:
            continue
        lines.append(f"| {PAGES[page]} | {PHASES[phase]} | {request['method']} `{request['path']}` | "
                     f"{request['status']} | {request['ms']} | {request.get('backend_ms', '—')} | "
                     f"{request.get('db_selects', '—')} | {(request['bytes'] or 0)/1024:.1f} |")
    return "\n".join(lines) + "\n"


def render_comparison(before: dict, after: dict) -> str:
    if before["schema"] != SCHEMA or after["schema"] != SCHEMA:
        raise ValueError("报告版本不支持比较")
    if before["conditions"] != after["conditions"]:
        differing = sorted(key for key in before["conditions"].keys() | after["conditions"].keys()
                           if before["conditions"].get(key) != after["conditions"].get(key))
        raise ValueError(f"测量条件不同（{'、'.join(differing)}），请使用相同条件重测")
    left = summarize(before)
    right = summarize(after)
    if left.keys() != right.keys() or any(left[key]["samples"] != right[key]["samples"] for key in left):
        raise ValueError("报告内的操作或样本数量不同")
    lines = [
        "# 页面性能前后比较",
        "",
        f"比较 **{before['label']}** 与 **{after['label']}**，"
        f"源码版本为 `{before['code']['commit'][:12]}` → `{after['code']['commit'][:12]}`。",
        "两轮测量的源码相同，表格显示重复运行的波动。"
        if before["code"] == after["code"] else
        f"未提交改动摘要为 `{before['code']['changes_sha256'][:12]}` → `{after['code']['changes_sha256'][:12]}`。",
        "",
    ]
    if source := SEMESTER_OVERVIEW_SOURCES.get(after["conditions"].get("semester_overview_source")):
        lines.extend([source, ""])
    if (target := after.get("target_ms")) is not None:
        before_passed = sum(row["settled_range_ms"][1] <= target for row in left.values())
        after_passed = sum(row["settled_range_ms"][1] <= target for row in right.values())
        lines.extend([
            f"以 {target} 毫秒为请求稳定目标。各样本均达标的操作从 "
            f"{before_passed}/{len(left)} 项变为 {after_passed}/{len(right)} 项。", "",
        ])
    lines.extend([
        "表格比较中位数。内容就绪差值不超过 15 毫秒或原时间的 5% 时，记为接近。",
        "",
        "| 页面 | 操作 | 内容就绪（ms） | 波动范围（ms） | 变化 | 请求稳定（ms） | 请求数 | API 响应（KiB） |",
        "|---|---|---:|---:|---|---:|---:|---:|",
    ])
    for (page, phase), old in left.items():
        new = right[page, phase]
        delta = new["ready_ms"] - old["ready_ms"]
        change = "接近" if abs(delta) <= max(15, old["ready_ms"] * .05) else ("缩短" if delta < 0 else "增加")
        low1, high1 = old["range_ms"]
        low2, high2 = new["range_ms"]
        lines.append(f"| {PAGES[page]} | {PHASES[phase]} | {old['ready_ms']:g} → {new['ready_ms']:g} | "
                     f"{low1}–{high1} → {low2}–{high2} | {change} {delta:+g} ms | "
                     f"{old['settled_ms']:g} → {new['settled_ms']:g} | {old['requests']:g} → {new['requests']:g} | "
                     f"{old['bytes']/1024:.1f} → {new['bytes']/1024:.1f} |")
    lines += [
        "",
        "每轮采样峰值的中位数，单位为 MiB。",
        "",
        "| 页面 | 操作 | " + " | ".join(MEMORY.values()) + " |",
        "|---|---|" + "---:|" * len(MEMORY),
    ]
    for (page, phase), old in left.items():
        new = right[page, phase]
        peaks = [f"{old['memory'][key]['peak']:.1f} → {new['memory'][key]['peak']:.1f}" for key in MEMORY]
        lines.append(f"| {PAGES[page]} | {PHASES[phase]} | " + " | ".join(peaks) + " |")
    return "\n".join(lines) + "\n"
