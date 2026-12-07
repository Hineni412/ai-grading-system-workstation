from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# 题干开头的分值标记，如“（12分）”。高分值是解答题的可靠信号。
_LEADING_SCORE_RE = re.compile(r"^\s*[（(]\s*(\d+)\s*分\s*[)）]")
# 规范小问标记：（1）（2）成对出现才算小问；括号数字候选由
# _is_subq_marker_context 按上下文排除公式下标、指数、分数、函数参数
# 和图表/编号引用。
_SUBQ_CANDIDATE_RE = re.compile(r"[（(]\s*(\d{1,2})\s*[)）]")
_MATERIAL_START_RE = re.compile(
    r"【(?:阅读材料|阅读理解|背景材料|问题情境)】|阅读(?:下面|下列|以下)?的?(?:材料|理解)"
)
_MATERIAL_TASK_RE = re.compile(
    r"(?:解答|回答|解决|完成)\s*(?:下列|以下|下面)\s*(?:问题|题目|各题|任务)\s*[:：]?"
)

# 括号数字前紧邻这些字符时属于编号或引用，不是小问：
# 图(1) 表(1) 式(1) 项(1) 空(1) 例(1) 号(1) 题(1) 问(1) 组(1) 班(1) 章(1) 节(1) 卷(1) 款(1)
_CJK_REF_PREFIX_CHARS = "图表式项空例号题问班组章节卷款"


def _is_subq_marker_context(text: str, start: int, end: int) -> bool:
    """区分真实小问编号与公式下标、指数、分数、函数参数和图表引用。"""
    # 只跨越行内空白，不把上一行末尾的字母吞成下一小问的公式前缀。
    prefix = text[:start].rstrip(" \t\u3000")
    suffix = text[end:].lstrip(" \t\u3000")
    prev = prefix[-1:] if prefix else ""
    nxt = suffix[:1]
    if (prev and prev in "/0123456789√∛∜") or nxt == "/":
        # (1)/(2) 分数写法，以及 2(1) 这类系数紧邻。
        return False
    if prev == "_":
        # S_(1) 是下标；____（2）这类 2 个及以上下划线是填空后的真小问。
        run = 0
        cursor = len(prefix) - 1
        while cursor >= 0 and text[cursor] == "_":
            run += 1
            cursor -= 1
        if run < 2:
            return False
    elif (prev and prev in "^{") or (prev.isascii() and prev.isalpha()):
        # x^(1)、x^{(1)} 上标，f(1)、sin(1) 函数参数。
        return False
    if prev and prev in _CJK_REF_PREFIX_CHARS:
        # 图(1)、式(1)、题(1) 等图表或编号引用。
        return False
    if (nxt and nxt in "班组题式问") or text[end : end + 2] == "年级":
        # (1)班、(1)组、(1)年级、(1)题 是编号引用；(1)式、(1)问 是公式/小问引用。
        return False
    return True


def subq_mark_labels(
    text: object, *, max_label: int = 19, include_material: bool = False,
) -> tuple[str, ...]:
    """按出现顺序返回去重后的真实小问编号（已过上下文过滤）。"""
    value = str(text or "")
    if not include_material:
        material = _MATERIAL_START_RE.search(value)
        task = _MATERIAL_TASK_RE.search(value, material.end()) if material else None
        # Only a leading reading passage can introduce a new task scope.
        # A passage inside an existing numbered task must not hide that task.
        if task and not any(
            _is_subq_marker_context(value, match.start(), match.end())
            for match in _SUBQ_CANDIDATE_RE.finditer(value, 0, material.start())
        ):
            value = value[task.end():]
    labels: list[str] = []
    for match in _SUBQ_CANDIDATE_RE.finditer(value):
        if not _is_subq_marker_context(value, match.start(), match.end()):
            continue
        number = int(match.group(1))
        if 1 <= number <= max_label:
            label = str(number)
            if label not in labels:
                labels.append(label)
    return tuple(labels)


@dataclass(frozen=True, slots=True)
class SourceQuestionTask:
    label: str
    text: str
    response_mode: str = ""
    answer_count: int | None = None


_SOURCE_HEADING_RE = re.compile(r"(?:^|\n)[ \t\u3000]*【([^】\r\n]{1,12})】")
_SOURCE_BLANK_RE = re.compile(r"_{2,}|＿{2,}|﹏{2,}|[（(][ \t\u3000]+[）)]|<u>\s*</u>")
_SOURCE_TASK_TRANSITION_RE = re.compile(rf"{_MATERIAL_TASK_RE.pattern}[\s。．.;；]*\Z")
_SOURCE_CONTEXT_TITLES = {"问题情境", "背景材料", "情境引入", "阅读材料", "阅读理解"}
_SOURCE_CIRCLES = "①②③④⑤⑥⑦⑧⑨⑩"
_COLLECTIVE_ANSWER_RE = re.compile(
    r"(?:其中|上述|以上|这些|下列|正确|错误|成立|真命题|假命题|符合条件|序号|个数)"
    r"[^。；;．\n]{0,45}(?:_{2,}|＿{2,}|﹏{2,}|[（(]\s*[）)]|<u>\s*</u>)"
)


def _source_task_mode(text: str) -> tuple[str, int | None]:
    cleaned = re.sub(r"(?:不需要|无需|不必|不用|不要求)(?:写出)?(?:证明|过程|推导)", "", text)
    blanks = len(_SOURCE_BLANK_RE.findall(text)) or None
    if re.search(r"证明|求证|说明(?:理由|原因)|(?:写出|写明|给出).{0,6}(?:过程|依据)|解答过程|计算过程", cleaned):
        return "process_required", blanks
    if re.search(r"画出|作出|作图|请画|请作|建立.{0,8}坐标系", cleaned):
        return "visual_construction", blanks
    if blanks or re.search(r"直接(?:写|填)|只(?:需|写).{0,8}答案|答案即可|不要求过程|无需过程|填表|填写表格", text):
        return "short_answer_points", blanks
    return "", None


def _source_numbered_spans(text: str) -> list[tuple[str, int, int]]:
    matches = [match for match in _SUBQ_CANDIDATE_RE.finditer(text)
               if _is_subq_marker_context(text, match.start(), match.end())]
    if not matches or len({match.group(1) for match in matches}) != len(matches):
        return []
    return [(match.group(1), match.start(), match.end()) for match in matches]


def _source_task_leaves(text: str, *, title: str = "") -> list[SourceQuestionTask]:
    numbered = _source_numbered_spans(text)
    parents = [(f"{title}（{label}）" if title else label,
                text[end:numbered[index + 1][1] if index + 1 < len(numbered) else len(text)])
               for index, (label, _, end) in enumerate(numbered)] if numbered else [(title, text)]
    tasks: list[SourceQuestionTask] = []
    for label, body in parents:
        children = [match for match in re.finditer(f"[{_SOURCE_CIRCLES}]", body)
                    if not body[body.rfind("\n", 0, match.start()) + 1:match.start()].strip()
                    or body[:match.start()].rstrip()[-1:] in "；;。．.：:,，"]
        ordered = children and [match.group() for match in children] == list(_SOURCE_CIRCLES[:len(children)])
        if ordered and len(children) > 1:
            # A list of statements can lead to one answer for the whole list.
            # Separate tasks with their own blanks or work requirements stay separate.
            statements = [body[left.end():right.start()] for left, right in zip(children, children[1:])]
            tail = body[children[-1].end():]
            has_options = len(explicit_choice_labels(tail)) >= 3
            single_blank = (len(_SOURCE_BLANK_RE.findall(body)) + len(re.findall(r"[（(][）)]", body)) == 1
                            and _COLLECTIVE_ANSWER_RE.search(tail))
            independent = any(_source_task_mode(statement)[0]
                              or re.match(r"\s*(?:请)?(?:求|解答|计算|判断|选择|填写|写出)", statement)
                              for statement in statements)
            if (has_options or single_blank) and not independent:
                mode = "exact_objective" if has_options else "short_answer_points"
                tasks.append(SourceQuestionTask(label, body.strip(), mode, 1))
                continue
        if ordered:
            prefix = body[:children[0].start()]
            for index, child in enumerate(children):
                child_text = prefix + body[child.end():children[index + 1].start() if index + 1 < len(children) else len(body)]
                mode, count = _source_task_mode(child_text)
                parent_label = f"（{label}）" if label.isdigit() else label
                tasks.append(SourceQuestionTask(parent_label + child.group(), child_text.strip(), mode, count))
        else:
            mode, count = _source_task_mode(body)
            tasks.append(SourceQuestionTask(label, body.strip(), mode, count))
    return tasks


def source_question_tasks(text: object) -> tuple[SourceQuestionTask, ...]:
    """Read answerable source locations without using the reference solution."""
    value = str(text or "")
    material = _MATERIAL_START_RE.search(value)
    task_start = _MATERIAL_TASK_RE.search(value, material.end()) if material else None
    if task_start and not _source_numbered_spans(value[:material.start()]):
        value = value[task_start.end():]
    headings = list(_SOURCE_HEADING_RE.finditer(value))
    if not headings:
        tasks = _source_task_leaves(value) if value.strip() else []
        if len(tasks) == 1 and not tasks[0].label and not tasks[0].response_mode:
            return ()
        return tuple(tasks)
    tasks: list[SourceQuestionTask] = []
    prefix = value[:headings[0].start()]
    if _source_numbered_spans(prefix):
        tasks.extend(_source_task_leaves(prefix))
    for index, heading in enumerate(headings):
        title = heading.group(1).strip()
        body = value[heading.end():headings[index + 1].start() if index + 1 < len(headings) else len(value)]
        if title in _SOURCE_CONTEXT_TITLES:
            continue
        request_text = re.sub(r"(?:不需要|无需|不必|不用)证明", "", body)
        if index + 1 < len(headings):
            request_text = _SOURCE_TASK_TRANSITION_RE.sub("", request_text)
        if not _source_numbered_spans(body) and not _SOURCE_BLANK_RE.search(body) and not re.search(
            r"求|计算|证明|说明|写出|填写|画出|作出|作图|判断|回答|补全|完成|选择|找出", request_text
        ):
            continue
        tasks.extend(_source_task_leaves(body, title=title))
    labels = [task.label for task in tasks]
    return tuple(tasks) if len(labels) == len(set(labels)) else ()


def headed_task_labels(text: object) -> tuple[str, ...]:
    """Return source task paths only when standalone headings introduce them."""
    if not _SOURCE_HEADING_RE.search(str(text or "")):
        return ()
    return tuple(task.label for task in source_question_tasks(text))

# 分值达到该阈值时，即使题干含填空信号也按解答题处理。
_FULL_SOLUTION_SCORE_THRESHOLD = 6

# 题型封闭枚举：本检测器的全部合法输出，也是联合分析题型建议的唯一合法取值。
QUESTION_TYPES = (
    "选择题",
    "多选题",
    "填空题",
    "解答题",
)

ESSAY_SUBTYPE_TAG = "essay_subtype"
ESSAY_SUBTYPES = ("画图", "计算", "证明")


def stored_essay_subtypes(tags: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
    values = tags.get(ESSAY_SUBTYPE_TAG) or tags.get("special_type") or ()
    return tuple(subtype for subtype in ESSAY_SUBTYPES if subtype in values)


# None means this is not a section; an empty string is an unknown section
# that must clear the preceding section's hint.
_SECTION_PREFIX = re.compile(
    r"^(?:#{1,6}\s*)?(?:[一二三四五六七八九十百]+\s*[、.．:：]\s*"
    r"|第[一二三四五六七八九十百\d]+\s*(?:部分|篇|节)\s*[、.．:：]?\s*)"
)
_SECTION_NAMES = (
    (r"多项选择|多选|双选", "multi_choice"),
    (r"单项选择|单选|选择|选一选", "choice"),
    (r"填空|填一填", "fill_blank"),
    (r"证明|证一证", "proof"),
    (r"计算|算一算", "calculation"),
    (r"解答|简答|综合|作图|画一画|实践|探究", "comprehensive"),
)


def question_section_type(value: object) -> str | None:
    """Recognize a heading without mistaking a numbered question for one."""
    text = html.unescape(re.sub(r"<[^>]+>", "", str(value or ""))).strip()
    text = re.sub(r"\[\[IMAGE:.*?\]\]", "", text).strip()
    match = _SECTION_PREFIX.match(text)
    if match:
        name = text[match.end():]
    else:
        numeric = re.match(r"^\d+\s*[、.．]\s*", text)
        if numeric is None or not any(re.fullmatch("(?:" + pattern + r")题\s*(?:[（(][^（）()]{0,50}[）)])?\s*[:：]?", text[numeric.end():]) for pattern, _ in _SECTION_NAMES):
            return None
        name = text[numeric.end():]
    if len(text) > 100 or "\n" in text:
        return None
    for pattern, kind in _SECTION_NAMES:
        if re.match(pattern, name):
            return kind
    return ""


def explicit_choice_labels(value: object) -> set[str]:
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    text = text.translate({n: n - 0xFEE0 for n in range(0xFF01, 0xFF5F)})
    return {
        match.group(1).upper()
        for match in re.finditer(r"(?:^|[\s,，;；(【])([A-Da-d])\s*(?:[.、:)]|\s{2,})", text)
    }


def _stem_without_data_tables(value: str) -> str:
    def replace_table(match: re.Match[str]) -> str:
        table = match.group(0)
        if len(re.findall(r"<tr\b", table, re.I)) >= 2 or len(re.findall(r"<(?:td|th)\b", table, re.I)) >= 3:
            return " "
        return table
    return re.sub(r"<table\b[^>]*>.*?</table>", replace_table, value, flags=re.I | re.S)


class RepeatedQuestionNumberError(ValueError):
    """Section numbering cannot be mapped to a unique question/answer pair."""


def validate_section_numbering(text: object) -> None:
    """Reject repeated main numbers across sections before a mapper loses them."""
    seen: dict[int, int] = {}
    section = 0
    first_in_section = False
    highest_number = 0
    for line in str(text or "").splitlines():
        value = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
        if question_section_type(value) is not None:
            section += 1
            first_in_section = True
            continue
        match = re.match(
            r"^(?:\[\[IMAGE:.*?\]\]\s*)*(?P<ordinal>第\s*)?"
            r"(?P<number>\d{1,3})\s*(?(ordinal)[题題]|[.．、](?!\d))", value,
        )
        if match:
            number = int(match.group("number"))
            if first_in_section and number in seen and seen[number] != section:
                raise RepeatedQuestionNumberError("试卷各分节重复使用大题编号，无法可靠对应答案。请将整卷大题改为连续编号后重新上传。")
            if first_in_section or number > highest_number:
                seen.setdefault(number, section)
                highest_number = max(highest_number, number)
            first_in_section = False

# 兼容输入：归一前的旧六值子类题型 → （归一大类，子类标签值）。
_ESSAY_SUBTYPE_BY_LEGACY_TYPE = {
    "解答题（画图）": "画图",
    "解答题（计算）": "计算",
    "解答题（证明）": "证明",
}

# 子类识别规则（宁缺毋滥、猜就猜准）：
# 画图=强作图信号，优先级最高（带尺规作图的证明也算画图）；
# 证明=强说理信号；计算=开头直接计算指令；均不命中则不标注。
_DRAW_SUBTYPE_RE = re.compile(r"作图|画出|尺规|网格作图|绘制图形|在图中标出")
_PROOF_SUBTYPE_RE = re.compile(
    r"证明|求证|试说明|说明理由|理由如下|判定[^。；！？?\n]{0,24}是否"
)
# 计算只认开头指令式（允许题号、分值、小问标记等排版前缀），
# 题面中段的“计算/求解”等叙述不算信号，避免误伤。
_CALC_SUBTYPE_RE = re.compile(
    r"^\s*(?:\d+\s*[.．、]\s*)?"
    r"(?:[（(]\s*\d+\s*分\s*[)）]\s*)?"
    r"(?:[（(]\d+[)）]\s*)*"
    r"(?:计算|化简|求值|解方程|解不等式|解下列)"
)


def split_legacy_question_type(value: object) -> tuple[str | None, str | None]:
    """兼容输入：旧六值题型拆成归一后的四类题型与子类标签值。

    非旧子类值原样返回（子类为 None）；空输入返回 (None, None)。
    """

    text = str(value or "").strip()
    subtype = _ESSAY_SUBTYPE_BY_LEGACY_TYPE.get(text)
    if subtype is not None:
        return "解答题", subtype
    return (text or None), None


def detect_essay_subtype(question_text: object) -> str | None:
    """识别解答题子类：'画图' | '计算' | '证明' | None（未标注）。

    宁缺毋滥：只有强信号才打标，拿不准一律 None，留待人工或 AI 打标订正。
    """

    text = str(question_text or "")
    if not text.strip():
        return None
    if _DRAW_SUBTYPE_RE.search(text):
        return "画图"
    if _PROOF_SUBTYPE_RE.search(text):
        return "证明"
    if _CALC_SUBTYPE_RE.search(text):
        return "计算"
    return None


def _looks_like_full_solution(text: str) -> bool:
    """判断一道题是否明显是解答大题（用于压制填空误判）。

    docx 解析后解答题的作答下划线常变成 <u>　　</u>，全角空格被保留，
    会误触填空分支；分值与小问是更可靠的反向信号。
    """
    score_match = _LEADING_SCORE_RE.match(text)
    if score_match and int(score_match.group(1)) >= _FULL_SOLUTION_SCORE_THRESHOLD:
        return True
    marks = set(subq_mark_labels(text))
    return {"1", "2"} <= marks


def detect_question_type(question_text: str, current_type: str | None = None, *, section_type: str | None = None) -> str:
    """
    Robust junior high school math question type detector.
    Classifies a question into exactly one of:
      - 选择题 (Choice Questions)
      - 多选题 (Multi-Choice Questions)
      - 填空题 (Fill in the Blank)
      - 解答题 (Solution; 子类"画图/计算/证明"见 detect_essay_subtype)
    """
    # 0. If current type is already specified and is highly granular, keep it!
    val = str(current_type or "").strip()
    if val in QUESTION_TYPES:
        return val
    # 兼容输入：归一前的旧子类题型按大类"解答题"保留，子类由标签表达。
    if val in _ESSAY_SUBTYPE_BY_LEGACY_TYPE:
        return "解答题"

    hinted = question_type_from_rubric(section_type)
    if hinted:
        return hinted
    text = str(question_text or "")

    # 1. Check choice questions (选择题 / 多选题)
    # Check for option prefixes (e.g., A. B. C. D. or A、 B、 C、 D、 or (A) (B) (C) (D))
    is_choice = len(explicit_choice_labels(text)) >= 3

    if is_choice:
        if "多选" in text or "双选" in text:
            return "多选题"
        return "选择题"

    # 2. Check fill in the blank (填空题)
    text = _stem_without_data_tables(text)
    is_blank = False
    # Match standard underscore blanks: e.g. ___ or ______
    if re.search(r"_{2,}|＿+|﹏{2,}|<u\b[^>]*>.*?</u>", text, re.I | re.S):
        is_blank = True
    # Match empty parentheses: e.g. (  ) or （  ） or （　）(full-width space)
    elif re.search(r"[\(（]\s*[　\s]*\s*[\)）]", text):
        is_blank = True
    # 部分试卷用 ▲/△ 占位表示填空；△ABC 这类三角形记号不算。
    elif re.search(r"[▲△](?![A-Za-z])", text):
        is_blank = True
    # Match keyword "填空" or Chinese full-width space "　"
    elif "填空" in text or re.search(r"[\u00a0\u3000]{2,}", text):
        is_blank = True

    if is_blank:
        if _looks_like_full_solution(text):
            # 高分值或带 (1)(2) 小问的题是解答题，填空信号来自排版残留，跳过填空分支。
            is_blank = False
        else:
            return "填空题"

    # 3. 其余一律归"解答题"；画图/计算/证明子类由 detect_essay_subtype 打标签。
    return "解答题"


def detect_grading_question_type(question_text: str, *, section_type: str | None = None) -> str:
    """The exam enum is a projection of the same stem-only bank decision."""
    kind = detect_question_type(question_text, section_type=section_type)
    if kind in {"选择题", "多选题"}:
        return "choice"
    if kind == "填空题":
        return "fill_blank"
    if section_type == "calculation" and len(subq_mark_labels(question_text)) >= 2:
        return "comprehensive"
    if section_type in {"proof", "calculation"}:
        return section_type
    subtype = detect_essay_subtype(question_text)
    if subtype == "证明":
        return "proof"
    if subtype == "计算" and len(subq_mark_labels(question_text)) < 2:
        return "calculation"
    return "comprehensive"


# The bank stores the broad response form separately from essay subtype tags.
_RUBRIC_QUESTION_TYPE_MAP = {
    "choice": "选择题",
    "single_choice": "选择题",
    "multi_choice": "多选题",
    "fill_blank": "填空题",
    "calculation": "解答题",
    "proof": "解答题",
    "comprehensive": "解答题",
}


def question_type_from_rubric(value: object, *, include_subtype: bool = False) -> str | None:
    """Map a grading-rubric question type to the question-bank type enum."""
    kind = str(value or "").strip().casefold()
    subtype = {"proof": "证明", "calculation": "计算"}.get(kind) if include_subtype else None
    return f"解答题（{subtype}）" if subtype else _RUBRIC_QUESTION_TYPE_MAP.get(kind)
