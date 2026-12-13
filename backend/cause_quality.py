"""只读的错因质量提示。按保存的当前归属重算，不写回评分或模型回执。"""
from __future__ import annotations

import re
from collections import Counter

from backend.error_causes import CAUSE_KIND_CATEGORIES, clean_cause_text

_CATEGORY_LABELS = CAUSE_KIND_CATEGORIES["error"] | CAUSE_KIND_CATEGORIES["process"]
_GENERIC = re.compile(
    r"(?:学生)?(?:存在|出现|有)?"
    r"(?:(?:计算|运算|计算过程|计算结果|解题过程|解题方法|解答|作答|结果|答案|最终答案|"
    r"概念理解|概念|方法|思路|审题|推理|步骤|符号|符号处理|书写|格式|表达)"
    r"(?:存在|出现|有)?(?:错误|有误|失误|不正确|不对|不当|不规范|错了?|问题)"
    r"|(?:作答)?(?:过程|步骤|解题过程|推导|解答|证明)(?:不完整|不全|缺失|缺漏)"
    r"|(?:缺少|遗漏|漏写|未写)(?:关键|必要)?(?:步骤|过程|依据|理由)"
    r"|(?:未达|未达到|未满足)(?:本步|评分|题目)?要求"
    r"|粗心(?:大意)?|不会(?:做)?|其他|不正确|有误|错误)"
)


def _compact(text) -> str:
    return "".join(str(text or "").split()).strip("。.!！,，;；“”")


def generic_cause(text) -> bool:
    """整句匹配，避免把“去括号时符号错误”等具体描述也标为泛词。"""
    value = _compact(text)
    return value in _CATEGORY_LABELS or bool(_GENERIC.fullmatch(value))


_LOCAL_NOTATION = re.compile(
    r"第[一二三四五六七八九十\d]+(?:题|问)|[Qq]\d+|"
    r"[A-Za-z0-9][\s]*[=+\-−×÷^²³<>≤≥]|[=+\-−×÷^][\s]*[A-Za-z0-9]|"
    r"[△∠][A-Z]|[A-Z]{2,}|\d+(?:\.\d+)?(?:米|元|件|辆|厘米|千克|小时)"
)


def introduces_notation(source, target) -> bool:
    """不能用另一道题中的字母算式、具体数值或题号替换通用名称。"""
    return bool(_LOCAL_NOTATION.search(target) and not _LOCAL_NOTATION.search(source))


def weak_detail(name, description) -> bool:
    detail = _compact(description)
    return not detail or detail == _compact(name) or generic_cause(detail)


class CauseQuality:
    """一题同类同名计一组。任一具体表现需补充时提醒一次。"""

    def __init__(self):
        self.groups = {}
        self.summary_count = 0
        self.generic_summaries = 0

    def add_summary(self, record):
        if record.teacher_confirmed:
            return
        text = clean_cause_text(record.error_summary)
        if text:
            self.summary_count += 1
            self.generic_summaries += int(generic_cause(text))

    def add(self, qid, row):
        reason = str(row.get("pattern") or "").strip()
        kind = row.get("kind")
        if not reason or kind not in ("error", "process"):
            return
        key = (qid, kind, str(row.get("category") or ""), reason)
        flags = self.groups.setdefault(key, set())
        if generic_cause(reason):
            flags.add("generic")
        detail = str(row.get("manifestation") or "").strip().strip("；")
        if any(weak_detail(reason, part) for part in detail.split("；")):
            flags.add("weak_detail")
        if row.get("standard_cause_id"):
            flags.add("standard")
        elif row.get("reserve_cause_id"):
            flags.add("reserve")

    def counts(self):
        return {
            "groups": len(self.groups),
            "generic_groups": sum("generic" in flags for flags in self.groups.values()),
            "weak_detail_groups": sum("weak_detail" in flags for flags in self.groups.values()),
            "flagged_groups": sum(bool({"generic", "weak_detail"} & flags) for flags in self.groups.values()),
        }

    def overview(self, matches, previous, *, sort_key):
        per_question = {}
        counts = Counter()
        for key, flags in self.groups.items():
            issues = flags & {"generic", "weak_detail"}
            if key in matches and not flags:
                issues.add("possible_reserve")
            counts.update(flags)
            if issues:
                per_question.setdefault(key[0], Counter()).update(issues)
        return {
            **self.counts(),
            "graded_summaries": self.summary_count, "generic_summaries": self.generic_summaries,
            "standard_groups": counts["standard"], "reserve_groups": counts["reserve"],
            "previous": previous,
            "questions": [
                {"question_id": qid, "generic_groups": c["generic"], "weak_detail_groups": c["weak_detail"],
                 "possible_reserve_groups": c["possible_reserve"]}
                for qid, c in sorted(per_question.items(), key=lambda item: sort_key(item[0]))
            ],
        }
