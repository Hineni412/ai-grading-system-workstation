"""Shared Shenzhen reference eligibility and report, using saved question evidence.

No model calls, no writes, and no student evidence or mastery changes. Ranking
scores from the similar-question search are deliberately not eligibility scores.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Mapping

if TYPE_CHECKING:
    from question_bank.services.similar_question_ranker import SimilarQuestionIndex, SimilarityQuestion

YEAR_DECAY = .8
MAX_DIFFICULTY_GAP = 2.0
TIER_A_DIFFICULTY_GAP = 1.5
USED_GROUP_LIMIT = 3
RULE_VERSION = "sz-reference-v2"


def _answer_form(question_type: object) -> str:
    text = str(question_type or "")
    if "选择" in text:
        return "选择"
    if "填空" in text:
        return "填空"
    return "解答" if text else ""


def is_entrance_paper(paper: Mapping) -> bool:
    kind = str(paper.get("exam_type") or "")
    title = str(paper.get("title") or "")
    return ("中考" in kind or "中考" in title) and not re.search("模拟|模考|适应性|一模|二模|三模", kind + title)


def is_shenzhen_paper(paper: Mapping) -> bool:
    return "深圳" in str(paper.get("city") or "") or "深圳" in str(paper.get("title") or "")


def exam_year(paper: Mapping) -> dict:
    saved = str(paper.get("year") or "").strip()
    if paper.get("year_confirmed") and re.fullmatch(r"20\d{2}", saved):
        return {"year": int(saved), "status": "confirmed", "reason": "教师确认"}
    title = str(paper.get("title") or "")
    filename = str(paper.get("source_file") or paper.get("_source_file") or "").replace("\\", "/").rsplit("/", 1)[-1]

    def years(text: str) -> set[int]:
        # School-year ranges and compilation dates are not exam years.
        text = re.sub(r"20\d{2}\s*[—–\-/至]\s*20\d{2}\s*学年", "", text)
        text = re.sub(r"20\d{2}\s*年?\s*(?:整理|汇编|更新|收集|学年)", "", text)
        return {int(y) for y in re.findall(r"(?<!\d)(20\d{2})(?!\d)", text)}

    titled, named = years(title), years(filename)
    found = titled | named
    if re.fullmatch(r"20\d{2}", saved):
        found.add(int(saved))
    if len(found) > 1:
        return {"year": None, "status": "conflict", "reason": "年份冲突：" + "、".join(map(str, sorted(found)))}
    if len(found) == 1:
        return {"year": next(iter(found)), "status": "inferred", "reason": "根据试卷标题、文件名及已有年份识别"}
    return {"year": None, "status": "missing", "reason": "考试年份待核对"}


def _part_matches(left, right) -> bool:
    if not left.topics or not right.topics or not left.topics.issubset(right.topics):
        return False
    if left.skills and right.skills and not left.skills & right.skills:
        return False
    if not left.mode or left.mode != right.mode:
        return False
    if not left.operations or not right.operations or left.operations != right.operations:
        return False
    # Explicit mathematical outputs prevent e.g. length/area or range/value
    # questions from matching just because they share a chapter and a method.
    if left.outputs or right.outputs:
        return bool(left.outputs) and left.outputs == right.outputs
    return True


def pair_eligibility(index: SimilarQuestionIndex, candidate: SimilarityQuestion,
                     reference: SimilarityQuestion) -> tuple[bool, str]:
    if not candidate.parts or not reference.parts:
        return False, "缺少可用小问判定资料"
    if candidate.difficulty is None or reference.difficulty is None:
        return False, "难度资料待核对"
    if abs(candidate.difficulty - reference.difficulty) > MAX_DIFFICULTY_GAP:
        return False, "与参考题难度差超过 2 级"
    # Every candidate part must have a reference counterpart; a matching first
    # part cannot admit an unrelated or harder later part.
    for part in candidate.parts:
        if not part.operations or not part.mode:
            return False, "小问作答任务资料待核对"
        counterparts = [other for other in reference.parts if _part_matches(part, other)]
        if not counterparts:
            return False, "存在考查任务或作答要求不对应的小问"
        if part.difficulty is None or not any(other.difficulty is not None and
                abs(part.difficulty - other.difficulty) <= MAX_DIFFICULTY_GAP for other in counterparts):
            return False, "小问难度不对应或资料待核对"
    for dimension in ("type", "method", "model"):
        a, b = candidate.tags.get(dimension, frozenset()), reference.tags.get(dimension, frozenset())
        if a and b and not a & b:
            return False, "具体题型、关键方法或模型不同"
    return True, f"全部 {len(candidate.parts)} 个小问的直接知识、任务、作答要求与难度符合参考"


@dataclass
class ExamReferences:
    papers: dict[int, dict]
    members: dict[int, set[int]]
    rows: dict[int, dict]
    index: SimilarQuestionIndex | None
    aliases: dict[int, int] = field(default_factory=dict)
    numbers: dict[tuple[int, int], str] = field(default_factory=dict)
    originals: set[int] = field(default_factory=set)
    groups: list[dict] = field(default_factory=list)
    # Per-question tier inputs: {qid: {"knowledge","sections","form","difficulty"}}
    # covering used-group reference questions and other-region entrance
    # candidates; supplied by the read service from the skill snapshot.
    tier_data: dict[int, dict] = field(default_factory=dict)
    _results: dict[int, dict] = field(default_factory=dict)
    _tiers: dict[int, dict] | None = field(default=None, init=False)

    def __post_init__(self):
        self.by_question = {q.qid: q for q in self.index.questions} if self.index else {}
        self.sources = defaultdict(set)
        seen = {}
        for pid, paper in self.papers.items():
            for qid in self.members.get(pid, ()):
                self.sources[qid].add(pid)
            if is_entrance_paper(paper) and is_shenzhen_paper(paper):
                self.originals.update(self.members.get(pid, ()))
            if not paper.get("is_exam_reference") or not is_entrance_paper(paper) or not is_shenzhen_paper(paper):
                continue
            qids = self.members.get(pid, set())
            year_info = exam_year(paper)
            # A re-upload of the same canonical question set contributes once.
            identity = tuple(sorted(qids)) if qids else ("empty", pid)
            if identity in seen:
                seen[identity]["paper_ids"].append(pid)
                continue
            group = {"id": pid, "title": paper.get("title") or "未命名试卷", "paper_ids": [pid],
                     "year": year_info["year"], "year_status": year_info["status"],
                     "year_reason": year_info["reason"],
                     "is_recall": "回忆" in str(paper.get("title") or ""),
                     "question_ids": sorted(qids), "weight": None, "used": False,
                     "unused_reason": None}
            self.groups.append(group)
            seen[identity] = group
        known = [g for g in self.groups if g["year"] is not None]
        known.sort(key=lambda g: (-int(g["year"]), g["id"]))
        used = known[:USED_GROUP_LIMIT]
        used_ids = {g["id"] for g in used}
        newest = used[0]["year"] if used else None
        for group in self.groups:
            if group["id"] in used_ids:
                group["used"] = True
                group["weight"] = round(YEAR_DECAY ** (int(newest) - int(group["year"])), 6)
            else:
                group["unused_reason"] = ("年份待核对" if group["year"] is None
                                          else "未纳入分析")
        self.groups.sort(key=lambda p: (-(p["year"] or 0), p["id"]))

    @property
    def used_groups(self) -> list[dict]:
        return [g for g in self.groups if g.get("used")]

    def summary(self) -> dict:
        papers = [{k: v for k, v in p.items() if k != "question_ids"}
                  for p in self.groups]
        return {"active": bool(self.used_groups), "paper_count": len(self.used_groups),
                "papers": papers,
                "used_paper_count": len(self.used_groups),
                "rule_version": RULE_VERSION, "year_decay": YEAR_DECAY,
                "pending_year_count": sum(p["year"] is None for p in self.groups)}

    def _position_labels(self) -> dict[tuple[int, int], tuple[str, str]]:
        """(paper_id, qid) -> (position key "form|ordinal", label "解答第5题").

        Ordinals count each question's slot within its answer form in the
        paper, ordered by question number.
        """
        cached = getattr(self, "_labels", None)
        if cached is not None:
            return cached
        labels: dict[tuple[int, int], tuple[str, str]] = {}
        for group in self.groups:
            forms: dict[str, list[tuple[float, int]]] = defaultdict(list)
            for qid in group["question_ids"]:
                form = _answer_form((self.tier_data.get(qid) or {}).get("form"))
                raw = self.numbers.get((group["id"], qid), "")
                try:
                    number = float(str(raw).strip() or "0")
                except ValueError:
                    number = 0.0
                forms[form].append((number, qid))
            for form, items in forms.items():
                items.sort(key=lambda item: (item[0], item[1]))
                for ordinal, (_, qid) in enumerate(items, start=1):
                    labels[(group["id"], qid)] = (
                        f"{form}|{ordinal}", f"{form}第{ordinal}题")
        self._labels = labels
        return labels

    def _tier_index(self) -> dict[int, dict]:
        """Best correspondence tier per other-region entrance candidate.

        Computed once per cached instance from the snapshot tier data the
        read service attached. Reference matches keep their tier with the
        reason and position label used by badges and the report.
        """
        if self._tiers is not None:
            return self._tiers
        tiers: dict[int, dict] = {}
        counts: dict[int, dict[str, int]] = defaultdict(
            lambda: {"A": 0, "B": 0, "C": 0})
        labels = self._position_labels()
        other_region = {qid for pid, paper in self.papers.items()
                        if is_entrance_paper(paper) and not is_shenzhen_paper(paper)
                        for qid in self.members.get(pid, ())}
        references = [(group, rid)
                      for group in self.used_groups
                      for rid in group["question_ids"]]
        rank = {"A": 0, "B": 1, "C": 2}
        for qid in other_region:
            candidate = self.tier_data.get(qid)
            if not candidate or not candidate["knowledge"]:
                continue
            best: str | None = None
            matches: list[dict] = []
            for group, rid in references:
                reference = self.tier_data.get(rid)
                if not reference or not reference["knowledge"]:
                    continue
                shared = bool(candidate["knowledge"] & reference["knowledge"])
                shared_sections = bool(candidate["sections"] & reference["sections"])
                gap = None
                if (candidate["difficulty"] is not None
                        and reference["difficulty"] is not None):
                    gap = abs(float(candidate["difficulty"])
                              - float(reference["difficulty"]))
                tier = None
                reason = ""
                key, label = labels.get((group["id"], rid), ("", ""))
                if (shared and candidate["form"] == reference["form"]
                        and candidate["form"]
                        and gap is not None and gap <= TIER_A_DIFFICULTY_GAP):
                    tier, reason = "A", "直接知识点相同、作答形式相同、难度差 ≤1.5"
                elif shared and (gap is None or gap <= MAX_DIFFICULTY_GAP):
                    tier = "B"
                    reason = "直接知识点相同" + ("" if gap is not None else "，难度待核对")
                elif shared_sections:
                    tier, reason = "C", "同一教材小节"
                if tier is None:
                    continue
                if best is None or rank[tier] < rank[best]:
                    best, matches = tier, []
                if tier == best:
                    counts[rid][tier] += 1
                    matches.append({
                        "paper_id": group["id"], "paper_title": group["title"],
                        "year": group["year"], "question_id": rid,
                        "question_number": self.numbers.get(
                            (group["id"], rid),
                            str((self.rows.get(rid) or {}).get("question_number") or "")),
                        "position": label, "tier": tier, "reason": reason,
                        "weight": group["weight"]})
            if best is not None:
                tiers[qid] = {"tier": best, "matches": matches}
        self._tiers = tiers
        self._tier_reference_counts = counts
        return tiers

    def reference_tier_counts(self) -> dict[int, dict[str, int]]:
        self._tier_index()
        return dict(self._tier_reference_counts)

    def tier_of(self, question_id: int) -> dict | None:
        """The candidate's best tier bundle, or None when no tier applies."""
        return self._tier_index().get(self.aliases.get(question_id, question_id))

    def assess(self, qid: int) -> dict:
        qid = self.aliases.get(qid, qid)
        if qid in self._results:
            return self._results[qid]
        result = self._assess(qid)
        self._results[qid] = result
        return result

    def _assess(self, qid: int) -> dict:
        base = {"status": "ordinary", "reason": "普通题沿用原选题规则", "matches": [],
                "reference_count": len(self.groups), "matched_paper_count": 0, "recent_weight": 0.}
        sources = [self.papers[p] for p in self.sources.get(qid, ())]
        if qid in self.originals:
            return {**base, "status": "reference", "reason": "深圳参考原题，不进入日常自动候选"}
        if not any(is_entrance_paper(p) for p in sources):
            return base
        if not self.groups:
            return {**base, "status": "unconfigured", "reason": "尚未星标深圳中考参考卷"}
        if not any(p.get("city") or p.get("province") not in (None, "", "广东", "广东省") for p in sources):
            return {**base, "status": "pending", "reason": "命题地区待核对"}
        candidate = self.by_question.get(qid)
        usable = candidate is not None and candidate.parts and candidate.difficulty is not None
        matches, reasons = [], []
        labels = self._position_labels()
        for group in self.used_groups if usable else ():
            passed = []
            for rid in group["question_ids"]:
                reference = self.by_question.get(rid)
                if reference is None:
                    continue
                ok, reason = pair_eligibility(self.index, candidate, reference)
                reasons.append(reason)
                if ok:
                    passed.append({"paper_id": group["id"], "paper_title": group["title"],
                                   "year": group["year"], "question_id": rid,
                                   "question_number": self.numbers.get((group["id"], rid), str(self.rows[rid].get("question_number") or "")),
                                   "position": labels.get((group["id"], rid), ("", ""))[1],
                                   "tier": None,
                                   "reason": reason, "weight": group["weight"]})
            matches.extend(passed)
        if matches:
            matched = {m["paper_id"] for m in matches}
            return {**base, "status": "matched", "reason": "符合深圳参考", "matches": matches,
                    "matched_paper_count": len(matched),
                    "recent_weight": round(sum(p["weight"] or 0. for p in self.groups if p["id"] in matched), 6)}
        tier_info = self.tier_of(qid)
        if tier_info is not None:
            tier_matches = tier_info["matches"]
            first = tier_matches[0]
            if tier_info["tier"] == "A":
                matched = {m["paper_id"] for m in tier_matches}
                return {**base, "status": "matched", "matches": tier_matches,
                        "reason": (f"同位同考：与深圳 {first['year']} 年{first['position']}"
                                   f"{first['reason']}"),
                        "matched_paper_count": len(matched),
                        "recent_weight": round(sum(p["weight"] or 0. for p in self.groups
                                                   if p["id"] in matched), 6)}
            name = "同考点" if tier_info["tier"] == "B" else "同小节"
            return {**base, "status": "unmatched", "matches": tier_matches,
                    "reason": f"{name}：与深圳 {first['year']} 年{first['position']}{first['reason']}（仅供浏览）"}
        if not usable:
            return {**base, "status": "pending", "reason": "题目判定资料或难度待核对"}
        pending = not reasons or all("资料" in reason for reason in reasons)
        return {**base, "status": "pending" if pending else "unmatched",
                "reason": "参考资料待补齐" if pending else "未达到参考要求：" + next((r for r in reasons if "资料" not in r), reasons[0])}


def automatic_candidate(result: Mapping) -> bool:
    return result.get("status") in {"ordinary", "matched", "unconfigured"}


def reference_priority(candidate: Mapping) -> tuple:
    ref = candidate.get("exam_reference") or {}
    return (-int(ref.get("matched_paper_count") or 0), -float(ref.get("recent_weight") or 0.))
