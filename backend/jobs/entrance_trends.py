"""Single-request trend generation with a durable no-resend receipt."""
from __future__ import annotations

from pathlib import Path

from question_bank.atomic_files import write_json_atomic
from question_bank.services.entrance_trend_contract import TrendInvalid, validate_trend_analysis
from question_bank.services.entrance_trends import load_request, now, report_path, state_path


def run_entrance_trends(*, context, data_root: Path, ai_service_factory) -> dict:
    request_id = str(context.payload.get("request_id") or "")
    state = load_request(data_root, request_id)
    path = state_path(data_root, request_id)
    if state.get("confirmed") is not True:
        raise TrendInvalid("本次趋势分析尚未确认，不调用模型")
    if state["status"] == "completed":
        return dict(state["result"])
    if state["status"] in {"sending", "outcome_unknown", "invalid"}:
        if state["status"] == "sending":
            state["status"] = "outcome_unknown"
            write_json_atomic(path, state)
        raise TrendInvalid("本次请求已有发送记录或无效返回，不会自动追加请求；原有报告仍保留")
    context.raise_if_cancelled()
    if state["status"] != "received":
        gateway = ai_service_factory()
        if str(gateway.model) != state["preview"]["model"] or getattr(gateway, "mock_mode", False):
            raise TrendInvalid("内容生成模型已变化或不可用，请重新查看范围后确认")
        context.raise_if_cancelled()
        state.update(status="sending", job_id=int(context.job_id), sent_at=now())
        write_json_atomic(path, state)
        context.report(0.25, "分析三年考法", "正在发送本次已确认资料；最多一次模型请求。")
        try:
            response = gateway.analyze_entrance_trends(state["model_input"])
        except Exception:
            state.update(status="outcome_unknown", finished_at=now())
            write_json_atomic(path, state)
            raise TrendInvalid("模型请求失败或结果未明，不自动重发；已保存的旧报告不变") from None
        state.update(status="received", response=response)
        write_json_atomic(path, state)
    context.report(0.8, "核对题目依据", "核对年份、题号、小问、引用文字与教学章节。")
    try:
        analysis = validate_trend_analysis(state["response"], state["model_input"])
    except Exception as exc:
        state.update(status="invalid", finished_at=now())
        write_json_atomic(path, state)
        reason = str(exc) if isinstance(exc, TrendInvalid) else "返回结构不符合报告要求"
        raise TrendInvalid(f"本次返回未通过依据核对：{reason}。不追加模型请求，原报告保留") from None
    report = {"id": request_id, "created_at": now(), "source_revision": state["revision"],
              "model": state["preview"]["model"], "statistics": state["statistics"],
              "analysis": analysis, "input_scope": state["model_input"]["input_scope"]}
    # Only a fully checked response replaces the current report. The complete
    # input and returned evidence remain in this request's receipt.
    write_json_atomic(report_path(data_root), report)
    result = {"outcome": "completed", "report_id": request_id, "model_calls": 1}
    state.update(status="completed", result=result, finished_at=now())
    write_json_atomic(path, state)
    context.report(1.0, "趋势报告已保存", "重新打开直接读取；切换学期不会调用模型。")
    return result
