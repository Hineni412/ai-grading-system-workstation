"""选择、填空作答的本地统计与只读题库参考。"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from backend.scan_grading.answer_normalizer import normalize_answer_text
from backend.error_causes import (
    CAUSE_KIND_CATEGORIES,
)

CAUSE_CATEGORY_UNANSWERED = "未作答"

_CATEGORY_TO_KIND = {
    category: kind for kind, categories in CAUSE_KIND_CATEGORIES.items()
    for category in categories
}


def kind_for_category(category: str | None) -> str | None:
    return _CATEGORY_TO_KIND.get(str(category or ""))


def _parent_qid(question_id: str) -> str:
    from backend.session_analysis import parent_question_id

    return parent_question_id(question_id)

CHOICE_TYPES = {"choice", "single_choice", "multiple_choice", "选择题", "单选题", "多选题"}
FILL_TYPES = {"fill_blank", "fill_in_blank", "填空题"}

_OPTION_MARKER = re.compile(
    r"(?:^|[\s（(\[{；;，,])\s*([A-F])\s*[.、．)）:：]")
_ANSWER_BLOCK = re.compile(r"[【\[]?\s*答案\s*[】\]]?\s*[:：]?\s*([A-F])")
_LETTER_ONLY = re.compile(r"^[A-F]{1,6}$")
_LETTER_AFTER_HINT = re.compile(r"(?:选|答|填|涂|是|为)\S{0,4}?([A-F])\b", re.IGNORECASE)
_STANDALONE_LETTER = re.compile(r"(?<![A-Za-z0-9])([A-F])(?![A-Za-z0-9])")


def parse_option_letters(question_text: str | None) -> list[str]:
    """从题干中解析选项字母（A./A、/A)/A：等写法），按出现顺序去重。"""
    if not question_text:
        return []
    letters: list[str] = []
    for match in _OPTION_MARKER.finditer(str(question_text)):
        letter = match.group(1)
        if letter not in letters:
            letters.append(letter)
    return letters


def extract_canonical_option(answer_text: str | None) -> str:
    """从题库 answer_text 的“【答案】X”中提取正确选项字母。"""
    match = _ANSWER_BLOCK.search(str(answer_text or ""))
    return match.group(1) if match else ""


def normalize_option_answer(value: Any) -> str:
    """把识别到的学生选项规整为字母串（"b"→"B"、"AC"→"AC" 去重排序）。"""
    text = str(value or "").strip().upper()
    if not text:
        return ""
    if _LETTER_ONLY.fullmatch(text):
        return "".join(sorted(set(text)))
    match = _LETTER_AFTER_HINT.search(text)
    if match:
        return match.group(1)
    standalone = _STANDALONE_LETTER.findall(text)
    if len(standalone) == 1:
        return standalone[0]
    return ""


def normalize_wrong_answer(value: Any) -> str:
    """仅折叠确定等价的数字与记号。保留单位、变量及区间边界。"""
    from fractions import Fraction

    raw = str(value or "").strip().replace("－", "-").replace("／", "/")
    text = str(normalize_answer_text(raw) or "")
    text = text.replace("½", "1/2").replace("²", "^2").replace("³", "^3")
    text = re.sub(r"\\(?:d|t)?frac\{(-?\d+)\}\{(\d+)\}", r"\1/\2", text)
    if len(text) < 80 and re.fullmatch(r"[+-]?(?:[0-9]+(?:/[0-9]+|[.][0-9]+)?|[.][0-9]+)", text):
        try:
            return str(Fraction(text))
        except (ZeroDivisionError, ValueError):
            pass
    return text


_BLANK_ANSWER_TEXTS = frozenset({
    "", "blank", "empty", "unanswered", "空白", "未作答",
    "unclear", "illegible", "unreadable", "unknown", "无法辨认", "看不清", "不清楚",
})


def is_blank_answer(text: Any) -> bool:
    """空白、作废或无法辨认的标记；其余非空写法一律算有作答。"""
    return str(text or "").strip().casefold() in _BLANK_ANSWER_TEXTS




# ---------------------------------------------------------------------------
# 题库关联与读取
# ---------------------------------------------------------------------------

def session_bank_context(
    question_bank_path: Path | None, session_id: int, *, include_related: bool = True,
) -> dict[str, dict[str, Any]]:
    """{本场父级题号: {"bank_id", "bank_ids", "linked"}}。

    - bank_id：本题在题库的确认关联；bank_ids：含判重副本与同题其他场次
      关联的完整家族集合。
    - linked：{(其他场次id, 对方父级题号)}。
    - include_related=False 仅投影本场确认关联，不读取同题副本资料。
    """
    path = Path(question_bank_path) if question_bank_path else None
    if path is None or not path.is_file():
        return {}
    try:
        connection = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True,
            isolation_level=None, timeout=5.0,
        )
    except (OSError, sqlite3.Error):
        return {}
    try:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "grading_question_links" not in tables:
            return {}
        own = connection.execute(
            "SELECT source_question_id, bank_question_id FROM grading_question_links"
            " WHERE CAST(grading_session_id AS INTEGER)=? AND status='confirmed'"
            " AND bank_question_id IS NOT NULL",
            (int(session_id),),
        ).fetchall()
        if not own:
            return {}
        own_parent: dict[int, set[str]] = {}
        for source_qid, bank_id in own:
            own_parent.setdefault(int(bank_id), set()).add(_parent_qid(str(source_qid)))
        out: dict[str, dict[str, Any]] = {}
        for own_bank, parents in own_parent.items():
            for parent in parents:
                bucket = out.setdefault(parent, {"bank_id": own_bank, "bank_ids": set(), "linked": set()})
                bucket["bank_ids"].add(own_bank)
        if not include_related:
            return out

        graph: dict[int, set[int]] = {}
        if "question_duplicate_links" in tables and "questions" in tables:
            for qid, dup_of in connection.execute(
                "SELECT question_id, duplicate_of_question_id FROM question_duplicate_links WHERE match_kind='exact'"
            ):
                graph.setdefault(int(qid), set()).add(int(dup_of))
                graph.setdefault(int(dup_of), set()).add(int(qid))
        candidate_ids = set(own_parent)
        frontier = list(candidate_ids)
        while frontier:
            for linked_id in graph.get(frontier.pop(), ()):
                if linked_id not in candidate_ids:
                    candidate_ids.add(linked_id)
                    frontier.append(linked_id)
        identities = {}
        if graph:
            from question_bank.services.duplicate_analysis_copy_service import (
                exact_identity_map,
            )
            # The existing connection stays read-only; no index repair here.
            connection.row_factory = sqlite3.Row
            identities = exact_identity_map(connection, data_root=path.parent.parent,
                question_ids=sorted(candidate_ids), persist=False)
            connection.row_factory = None
        families: dict[int, set[int]] = {}
        for bank_id in own_parent:
            family = {bank_id}
            key = identities.get(bank_id)
            if key:
                family.update(qid for qid, other_key in identities.items() if key == other_key)
            families[bank_id] = family
        all_ids = sorted({bid for family in families.values() for bid in family})
        marks = ",".join("?" * len(all_ids))
        others = connection.execute(
            f"SELECT grading_session_id, source_question_id, bank_question_id"
            f" FROM grading_question_links WHERE status='confirmed' AND bank_question_id IN ({marks})",
            all_ids,
        ).fetchall()
        for own_bank, parents in own_parent.items():
            family = families[own_bank]
            for parent in parents:
                out[parent]["bank_ids"].update(family)
        for other_sid, source_qid, bank_id in others:
            if int(other_sid) == int(session_id):
                continue
            bank_id = int(bank_id)
            other_parent = _parent_qid(str(source_qid))
            for own_bank, parents in own_parent.items():
                if bank_id in families[own_bank]:
                    for parent in parents:
                        bucket = out[parent]
                        bucket["linked"].add((int(other_sid), other_parent))
                        bucket["bank_ids"].add(bank_id)
        return out
    except sqlite3.Error:
        return {}
    finally:
        connection.close()


def session_primary_types(
    question_bank_path: Path | None, session_id: int,
) -> dict[str, str]:
    """{本场父级题号: 题库主题型名}；仅本场确认关联，读取失败返回 {}。"""
    path = Path(question_bank_path) if question_bank_path else None
    if path is None or not path.is_file():
        return {}
    try:
        connection = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True,
            isolation_level=None, timeout=5.0,
        )
    except (OSError, sqlite3.Error):
        return {}
    try:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "grading_question_links" not in tables or "question_tags" not in tables:
            return {}
        own = connection.execute(
            "SELECT source_question_id, bank_question_id FROM grading_question_links"
            " WHERE CAST(grading_session_id AS INTEGER)=? AND status='confirmed'"
            " AND bank_question_id IS NOT NULL",
            (int(session_id),),
        ).fetchall()
        if not own:
            return {}
        bank_ids = sorted({int(bank_id) for _, bank_id in own})
        marks = ",".join("?" * len(bank_ids))
        from question_bank.question_types import is_type_key
        candidates: dict[int, list[str]] = {}
        for qid, tag_value, _row_id in connection.execute(
            "SELECT question_id, tag_value, id FROM question_tags"
            f" WHERE tag_type='knowledge_point' AND question_id IN ({marks})"
            " ORDER BY tag_value, id",
            bank_ids,
        ):
            if is_type_key(tag_value):
                candidates.setdefault(int(qid), []).append(str(tag_value))
        if not candidates:
            return {}
        from question_bank.current_knowledge import (
            CurrentKnowledgeResolver,
            CurrentKnowledgeUnavailable,
        )
        try:
            resolver = CurrentKnowledgeResolver.from_active_database(path)
        except (CurrentKnowledgeUnavailable, OSError, TypeError, ValueError):
            return {}
        names: dict[int, str] = {}
        for qid, values in candidates.items():
            for value in values:
                node = resolver.node(value)
                if node is None:
                    continue
                name = re.sub(
                    r"^题型[·・：:]\s*", "",
                    re.split(r"[｜|]", str(node.display_name))[-1].strip(),
                )
                if name:
                    names[qid] = name
                    break
        out: dict[str, str] = {}
        for source_qid, bank_id in own:
            name = names.get(int(bank_id))
            if name:
                out.setdefault(_parent_qid(str(source_qid)), name)
        return out
    except sqlite3.Error:
        return {}
    finally:
        connection.close()


def session_bank_map(
    question_bank_path: Path | None, session_id: int,
) -> dict[str, int]:
    """{本场父级题号: 题库 question_id}；仅本场确认关联。"""
    return {
        parent: int(ctx["bank_id"])
        for parent, ctx in session_bank_context(question_bank_path, session_id, include_related=False).items()
    }


def answer_hints(path: Path | None, ids: Iterable[int]) -> dict:
    """只读本题已生成的预设选项/错答。无预设时不补请求。"""
    from contextlib import closing
    from question_bank.services.error_pattern_service import list_patterns, preferred_active_patterns

    if not path or not Path(path).is_file():
        return {}
    try:
        with closing(sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            bank = list_patterns(conn, ids, statuses=("confirmed", "candidate"))
    except (OSError, sqlite3.Error):
        return {}
    result = {}
    for qid, entries in bank.items():
        reference = [row for row in entries if row.get("source") in {"ai_predicted", "teacher_edit"}]
        for row in preferred_active_patterns(reference):
            kind = row.get("trigger_kind")
            if kind not in {"option", "wrong_answer"}:
                continue
            key = (normalize_option_answer if kind == "option" else normalize_wrong_answer)(row.get("trigger_value"))
            hint = row.get("explanation") or row.get("pattern")
            if key and hint:
                result.setdefault(qid, {}).setdefault(key, hint)
    return result
