"""Validated WeduBoard figures. Only canonical server-rendered stem pixels enter the solver."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .weduboard import RULES, compact, messages, requires_figure, safe_text, verify

ENGINE = Path(__file__).parent / "weduboard" / "figure"
PROMPT = json.loads((ENGINE / "prompt.json").read_text("utf8"))
REVISION = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(ENGINE.glob("*"))
                          if p.suffix in {".ts", ".mjs", ".json"})).hexdigest()
LABEL = {"stem": "题干图", "explanation": "解析图"}
PREFIX = "question_bank/extracted_images/ai_figures"


class FigureError(ValueError):
    pass


def relative(sha):
    if not re.fullmatch("[0-9a-f]{64}", sha):
        raise FigureError("配图标识无效")
    return f"{PREFIX}/{sha}.png"


def location(root, sha):
    root = Path(root).resolve()
    path = (root / relative(sha)).resolve()
    if not path.is_relative_to(root / PREFIX):
        raise FigureError("配图路径无效")
    return path


def pixels(root, sha):
    try:
        path = location(root, sha)
        if path.stat().st_size <= 4_000_000:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == sha:
                return data
    except OSError:
        pass
    raise FigureError("配图缺失或已改变，请重新绘图")


def store(root, data):
    sha = hashlib.sha256(data).hexdigest()
    path = location(root, sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
        try:
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    pixels(root, sha)
    return sha


def image(root, q):
    item = q.get("figures", {}).get("stem")
    if item:
        return "data:image/png;base64," + base64.b64encode(pixels(root, item["sha"])).decode("ascii")


def ensure_ready(root, q):
    figures = q.get("figures", {})
    if requires_figure(q) and "stem" not in figures:
        raise FigureError("需要题干图，请先补图或修订题面")
    if q.get("figureErrors"):
        raise FigureError("配图未通过，请先重新绘制或修订配图要求")
    for item in figures.values():
        pixels(root, item["sha"])


def solve(root, q):
    ensure_ready(root, q)
    return verify(q, image(root, q))


def request(q, target, settings, parent=None, reference=None):
    fields = ["type", "stem", "options"]
    if target == "explanation":
        fields.extend(["answer", "explanation", "knowledgePoints"])
    question = {k: q[k] for k in fields}
    body = dict(target=target, subject="数学", grade=settings["grade"], question=question,
                figure_conditions=settings.get("figure_conditions", ""))
    hint = ""
    if target == "stem" and (parent or reference):
        if parent:
            body["parent_figure"] = parent["spec"]
        hint = PROMPT["parent"]
    previous = q.get("figures", {}).get(target)
    if not previous and target == "explanation" and settings.get("reuse_stem", True):
        previous = q.get("figures", {}).get("stem")
    if previous:
        body["previous_spec"] = previous["spec"]
    name = '题图（target = "stem"，学生可见）' if target == "stem" else '解析图（target = "explanation"，仅教师可见）'
    text = safe_text(compact(body)).replace("<", "\\u003c").replace(">", "\\u003e")
    user = f"请为下面这道题画{name}。{hint}\n<board_data>\n{text}\n</board_data>"
    instructions = settings.get("figure_instruction", "").strip()
    if instructions:
        t = safe_text(instructions).replace("<", "＜").replace(">", "＞")
        user += f"\n<teacher_instruction>\n{compact(t)}\n</teacher_instruction>"
    return messages(PROMPT["system"], user + "\n只输出 JSON。", reference)


def render(q, target, spec):
    given = "\n".join([q["stem"], *(opt["text"] for opt in q["options"])])
    payload = safe_text(compact(dict(target=target, givenText=given, spec=spec)))
    if not isinstance(spec, dict) or len(payload) > 60000:
        raise FigureError("缺少绘图描述或超出长度限制")
    node = shutil.which("node")
    if not node:
        raise FigureError("未安装本地数学绘图运行库")
    try:
        # No model content in args, logs, scripts or process environment.
        proc = subprocess.run([node, "--max-old-space-size=128", "run.mjs"], cwd=ENGINE,
                              input=payload.encode("utf8"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={k: v for k, v in os.environ.items() if k.upper() in
                                   {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "LOCALAPPDATA", "USERPROFILE"}},
                              timeout=12, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(proc.stdout)
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise FigureError("本地绘图失败，请检查 Node 和 Canvas 运行库或图形范围") from exc
    if result.get("errors"):
        raise FigureError("、".join(result["errors"])[:300])
    return result


def draw(call, root, q, target, settings, run_id, parent=None, repair=False, reference=None):
    original = request(q, target, settings, parent, reference)
    prompt = original
    for attempt in range(1 + int(repair)):
        raw = call("figure_" + target, prompt, attempt)
        try:
            safe_text(raw)
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError()
            if result.get("cannotDraw"):
                raise FigureError(str(result.get("reason") or "现有数学图元无法表达")[:200])
            rendered = render(q, target, result.get("spec"))
            png = base64.b64decode(rendered["png"], validate=True)
            notes = result.get("assumptions", [])
            if not isinstance(notes, list) or len(notes) > 8 or not all(isinstance(i, str) and len(i) <= 200 for i in notes):
                raise ValueError()
            return dict(sha=store(root, png), target=target, spec=rendered["spec"], run=run_id,
                        source="weduboard_math", upstream=RULES["commit"], renderer=REVISION,
                        summary=str(result.get("summary", ""))[:300], issues=rendered["issues"], assumptions=notes,
                        instruction=settings.get("figure_instruction", ""),
                        reference=(q.get("figures", {}).get(target) or parent or
                                   (q.get("figures", {}).get("stem") if target == "explanation"
                                    and settings.get("reuse_stem", True) else None) or {}).get("sha"))
        except (ValueError, OSError, RecursionError) as exc:
            reason = str(exc) if isinstance(exc, FigureError) else "绘图描述不符合要求"
            if attempt or not repair or "运行库" in reason:
                raise FigureError(reason) from None
            try:
                safe_text(raw)
            except ValueError:
                raise FigureError("绘图描述含不允许的内容") from None
            prompt = [*original, {"role": "assistant", "content": raw[:16000]},
                      {"role": "user", "content": f"请修正以下绘图错误，重新输出完整 JSON。\n{reason}"}]


def illustrate(call, root, draft, source, plan, run_id):
    settings = plan["params"]
    parent = source.get("figures", {}).get("stem") if settings.get("send_figure") else None
    need = requires_figure(draft)
    for target in LABEL:
        mode = settings.get(target + "_figure", "off")
        if target == "stem":
            auto = need or (not settings.get("figure_mode") and "坐标系中" in draft["stem"])
        elif settings.get("figure_mode") == "auto" and draft.get("needsExplanationFigure") is not None:
            auto = draft["needsExplanationFigure"]
        else:
            auto = bool(re.search(r"如图|下图|图中|辅助线|作[一条过]|连接[A-Z]{2}|垂足|延长线", draft["explanation"]))
        if mode == "off" or (mode == "auto" and not auto):
            continue
        try:
            reference = plan.get("image") if target == "stem" and not parent else None
            item = draw(call, root, draft, target, settings, run_id, parent if target == "stem" else None,
                        plan["repair"], reference)
            draft.setdefault("figures", {})[target] = item
        except FigureError as exc:
            draft.setdefault("figureErrors", {})[target] = str(exc)
    if need or settings.get("stem_figure") == "required":
        draft["needsFigure"] = True
    return draft
