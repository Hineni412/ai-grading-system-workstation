"""Local published content, frozen steps and anonymous classroom crops."""

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing

from backend.error_patterns import answer_hints
from backend.review_lessons import solution
from backend.review_lessons.samples import _in_segment, sample_image, sample_marks
from backend.session_analysis import parent_question_id
from question_bank.question_types import question_type_key
from question_bank.services.question_projection import projection_path
from question_bank.services.stem_printing import clean_stem_text

from .stage_formula import markup as math_markup
from .stage_formula import rich_markup


def first(values):
    return next((x.strip() for x in values if isinstance(x, str) and x.strip()), "")


def short(value, limit=42):
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    # Keep complete short clauses where possible. Never cut through a TeX pair.
    prefix = text[:limit]
    stop = max(prefix.rfind(c) for c in "。；，")
    prefix = prefix[:stop] if stop > limit // 2 else prefix
    return (prefix.rsplit("$", 1)[0] if prefix.count("$") % 2 else prefix) + "…"


def work_window(boxes, layout):
    """Map all usable ink into the masked crop before adding context on each side."""
    areas = [r for box in boxes for seg in layout if (r := _in_segment(box, seg))]
    if not areas:
        return None

    def window(axis, minimum, pad):
        left = min(area[axis] for area in areas)
        right = max(area[axis] + area[axis + 2] for area in areas)
        size = min(1.0, max(minimum, right - left + 2 * pad))
        origin = max(0.0, min(1.0 - size, (left + right - size) / 2))
        return round(origin, 6), round(size, 6)

    x, w = window(0, 0.44, 0.055)
    y, h = window(1, 0.36, 0.11)
    return [x, y, w, h]


def steps_for(item, assets):
    rows = []
    for index, rule in enumerate(item.get("steps") or [], 1):
        goal = first([rule.get("core_goal"), rule.get("description"), rule.get("evidence")])
        writing = first(
            [
                rule.get("answer_anchor"),
                *(rule.get("required_elements") or []),
                rule.get("observable_evidence"),
            ]
        )
        red = first(
            [
                *(rule.get("deduction_rules") or []),
                *(rule.get("counterexamples") or []),
                *(r.get("rule") for r in item.get("presentation_rules") or [] if isinstance(r, dict)),
                *(item.get("deduction_policy") or []),
            ]
        )
        if not (goal or writing):
            continue
        rows.append(
            {
                "number": index,
                "points": rule.get("step_score"),
                "goal": assets.fragment(math_markup(goal)),
                "writing": assets.fragment(math_markup(writing if writing != goal else "")),
                "red": assets.fragment(math_markup(red)),
            }
        )
    return rows


class Materials:
    def __init__(self, bank, root, path, assets, items, resolver):
        self.bank, self.path, self.root, self.assets = bank, path, root, assets
        self.links = {i["id"]: i["bank_id"] for i in items if bank and i.get("bank_id")}
        self.tags = defaultdict(lambda: defaultdict(list))
        self.cache = {}
        self.resolver = resolver
        bids = set(self.links.values())
        self.hints = answer_hints(path, list(bids)) if bids else {}
        self.matches = {}
        if not bids:
            return
        for bid, tag, value in bank.execute(
            "SELECT question_id,tag_type,tag_value FROM question_tags "
            "WHERE question_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps(sorted(bids)),),
        ):
            self.tags[bid][tag].append(value)
        projection = projection_path(path, root)
        if projection.is_file():
            with closing(sqlite3.connect(projection.resolve().as_uri() + "?mode=ro", uri=True)) as store:
                for bid in bids:
                    row = store.execute(
                        "SELECT assessment FROM question_exam_reference WHERE question_id=?", (bid,)
                    ).fetchone()
                    same = (json.loads(row[0]).get("same_type") or {}) if row else {}
                    if same.get("matches"):
                        self.matches[bid] = same

    def math(self, text, *, answer=False, student=False):
        return self.assets.fragment(
            math_markup(self.assets.text(text, student=student), answer=answer), student=student
        )

    def content(self, bid, *, answer=False):
        if (bid, answer) in self.cache:
            return self.cache[bid, answer]
        row = self.bank.execute(
            """
            SELECT q.* FROM questions q JOIN papers p ON p.id=q.paper_id
            WHERE q.id=? AND q.is_deleted=0 AND COALESCE(p.import_status,'')!='deleted'""",
            (bid,),
        ).fetchone()
        if not row:
            return "", ""
        preview = solution.stem_preview(bid, self.path, self.root)
        markup = preview["stem_html"]
        if not markup and not row["has_images"]:
            markup = math_markup(clean_stem_text(row["question_text"] or ""))
        stem = self.assets.fragment(rich_markup(markup), preview["assets"])
        result = ""
        if answer and row["answer_text"]:
            entry = solution.bank_entry(bid, dict(row), self.path, self.root)
            if entry:
                blocks = entry["解答"] or entry["pre"]
                result = self.assets.fragment(
                    rich_markup(solution.section_html(entry, blocks)), entry["assets"]
                )
            if not result:
                result = self.math(row["answer_text"])
        self.cache[bid, answer] = stem, result
        return stem, result

    def question(self, info, rubric):
        qid = info.question_id
        bid = self.links.get(qid) or self.links.get(parent_question_id(qid))
        tags = self.tags[bid]
        node = self.resolver.node(question_type_key(tags["knowledge_point"])) if self.resolver else None
        method = first(tags["model"] + tags["method"] + tags["thought"])
        condition = first(
            [
                n.display_name
                for key in tags["prerequisite"]
                if self.resolver and (n := self.resolver.node(key))
            ]
        )
        stem = self.content(bid)[0] if bid else ""
        # A calculation sheet may store several independent numbered prompts together.
        chunks = info.stem_summary.splitlines()
        part = re.search(r"\(P(\d+)\)$", qid)
        if (
            part
            and len(chunks) >= 6
            and len(chunks) % 2 == 0
            and all(re.search(rf"[（(]{i + 1}[）)]", line) for i, line in enumerate(chunks[::2]))
        ):
            pos = 2 * (int(part[1]) - 1)
            if pos < len(chunks):
                stem = self.math(" ".join(chunks[pos : pos + 2]))
        hidden = ""
        if (
            bid
            and self.bank.execute(
                "SELECT 1 FROM sqlite_master WHERE name='question_part_difficulty_features'"
            ).fetchone()
        ):
            part_key = rubric.get("evidence_part_id") or f"part-{int(part[1]) if part else 1}"
            feature = self.bank.execute(
                """
                SELECT features_json FROM question_part_difficulty_features
                WHERE question_id=? AND part_id=? AND is_active=1 ORDER BY id DESC LIMIT 1""",
                (bid, part_key),
            ).fetchone()
            if feature:
                values = json.loads(feature[0])
                if values.get("hidden") in (1, 2):
                    hidden = self.math(short(values.get("evidence"), 92))
        return {
            "hidden": hidden,
            "stem": stem or self.math(info.stem_summary),
            "answer": self.math(info.canonical_answer, answer=True),
            "method": self.assets.text(method),
            "prerequisite": self.assets.text(condition),
            "model": self.assets.text(node.display_name if node else ""),
            "steps": steps_for(rubric, self.assets),
            "reference": None,
        }

    def reference(self, qid):
        bid = self.links.get(qid) or self.links.get(parent_question_id(qid))
        same = self.matches.get(bid)
        if not same:
            return None
        for ref in same["matches"]:
            stem, answer = self.content(ref["question_id"], answer=True)
            if stem:
                return {
                    "stem": stem,
                    "answer": answer,
                    "year": ref.get("year"),
                    "number": self.assets.text(ref.get("question_number")),
                    "model": self.assets.text(same.get("type_name")),
                }
        return None


def crop(media, sid, record, assets):
    uri, layout = sample_image(media, sid, record["id"])
    if not uri:
        return None
    usable = []
    for note in record["marks"]:
        if any(
            _in_segment(note.get("box"), {**mask, "width": 1, "height": 1, "left": 0, "top": 0})
            for seg in layout
            for mask in seg["identity_masks"]
        ):
            continue
        usable.append(note)
    marks = sample_marks(usable, layout, assets.text)
    marks.sort(key=lambda mark: not mark["boxes"])
    for mark in marks:
        mark["brief"] = assets.fragment(math_markup(mark["brief"]), student=True)
    return {
        "image": assets.image(uri),
        "marks": marks,
        "label": record["label"],
        "alternative": assets.fragment(math_markup(short(record["alternative"], 84)), student=True),
        "workBox": work_window(record["boxes"], layout),
    }
