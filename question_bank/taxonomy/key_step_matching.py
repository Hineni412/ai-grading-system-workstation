"""按试题的数学任务选择解题步骤。只生成候选，不能作为学生做过某一步的证据。"""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path

from .key_step_aspects import ASPECTS, match_aspect
from .key_step_prerequisites import catalog, release_prerequisites, section_concepts

_PREFIX = "sk_bnu24_math_"
_CUES = Path(__file__).with_name("catalogs") / "key_step_cues.json"
# 公开编号是数字，发布版还会生成字母数字混合的尾码。完整匹配后仍须在本版词表内。
_KEY = re.compile(r"(?<![a-z0-9_])sk_bnu24_math_g[789]_(?:upper|lower)_\d+_\d+_[a-z0-9]+(?![a-z0-9_])")
_LIMIT = 8
# 阅卷时的动作简称。只在已选出的小问范围内消歧，不用来反向扩大候选表。
_ACTION_ALIASES = {
    _PREFIX + code: re.compile(pattern) for code, pattern in (
        ("g7_lower_2_1_201", "作高|作.*垂线|过.*作垂直"),
        ("g7_lower_4_1_102", "底高求面积|割补求面积|面积公式"),
        ("g7_lower_6_3_101", "(列|写|建立|确定|求出).*关系式"),
        ("g8_upper_4_3_204", "求[纵横]?截距|求.*轴交点|求与.*轴的交点"),
        ("g8_upper_4_3_208", "代入点|代点|代入坐标|代入.*求参|求直线参数"),
        ("g8_upper_4_4_201", "(列|写|建立|构建|确定|求).*一次函数|一次函数建模"),
        ("g8_upper_4_4_204", "联立求交点|令函数值相等"),
        ("g8_upper_5_2_201", "代入.*消去|代入法消元"),
    )
}
# 同一上层步骤有多种解法或对象，缺少相应条件时不能凭先修关系选中其中一种。
_REQUIRE_CONTEXT = {_PREFIX + code for code in (
    "g7_upper_5_2_201", "g7_upper_3_2_202",  # 去分母、去括号
    "g7_lower_5_2_102", "g7_lower_5_2_103",  # 垂直平分线、角平分线
    "g8_lower_2_1_901", "g8_lower_2_1_971",  # 同乘除负数、正数
    "g9_upper_2_2_901", "g9_upper_2_2_902", "g9_upper_2_2_903",  # 配方、因式分解、公式
)}
# 这些是同题中常一起核对的动作，不是额外先修，更不继承答题状态。
# 两个线索必须来自同一小问；不沿着组合规则再次扩展。
_COMPANIONS = (
    ("g8_upper_5_2_981", "g8_upper_5_2_201", "g8_upper_5_2_203"),  # 代入消元后回代
    ("g8_upper_5_2_981", "g8_upper_5_2_202", "g8_upper_5_2_203"),  # 加减消元后回代
    ("g8_upper_5_2_981", "g7_upper_5_3_201", "g8_upper_5_3_201"),  # 方程组设元后列关系
    ("g8_upper_5_2_981", "g7_upper_5_2_201", "g8_upper_5_2_204"),  # 含分母的方程组整理
    ("g8_upper_4_4_201", "g8_upper_4_4_203", "g8_upper_4_4_204"),  # 比较两种方案的临界点
    ("g8_upper_1_1_102", "g7_lower_4_1_203", "g8_upper_1_1_105"),  # 面积等式与勾股
    ("g8_upper_6_3_203", "g7_upper_6_2_971", "g8_upper_6_3_202"),  # 样本比例与总体估计
)


def _normal(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return (re.sub(r"\s+", "", text).replace("图像", "图象").replace("科学计数法", "科学记数法")
            .replace("30度", "30°").replace("∥", "平行").replace("△", "三角形")
            .replace("解方程组", "解二元一次方程组").replace("sqrt", "√"))


@lru_cache(maxsize=1)
def _public_cues():
    raw = json.loads(_CUES.read_text(encoding="utf-8"))
    cues = {_PREFIX + key: tuple(items) for key, items in raw.items()}
    if cues.keys() != catalog()[0].keys() or not all(cues.values()):
        raise ValueError("关键步骤名称和匹配词条必须一一对应")
    if not ASPECTS.keys() <= cues.keys():
        raise ValueError("细分动作必须挂在已有关键步骤上")
    if not _REQUIRE_CONTEXT <= cues.keys() or any(_PREFIX + k not in cues for row in _COMPANIONS for k in row):
        raise ValueError("关键步骤组合含有未知编号")
    return cues


def _matches(groups, text):
    # & 同一段共现，> 明确先后方向。例如“证明>平行”和“已知平行>角”。
    if len(groups) == 1 and len(groups[0]) == 1:
        return groups[0][0] in text
    if not all(group[0] in text for group in groups):
        return False
    for first, *_ in groups:
        start = text.find(first)
        while start >= 0:
            window = text[start:start + 48]
            if all(_in_order(group, window) for group in groups):
                return True
            start = text.find(first, start + 1)
    return False


def _in_order(words, text):
    offset = 0
    for word in words:
        found = text.find(word, offset)
        if found < 0:
            return False
        offset = found + len(word)
    return True


def _phrases(words):
    for word in words:
        groups = tuple(tuple(item.split(">")) for item in _normal(word).split("&"))
        if not all(all(group) for group in groups):
            raise ValueError(f"无效关键步骤提示词 {word}")
        yield groups, min(14, len(word) + word.count("&") + word.count(">"))


def _linear_work(phrases):
    """只补本小问实际要解的一次关系。正向代值、单纯读图不需要解方程。"""
    text = "；".join(phrases)
    if re.search(r"二次函数|二次方程|反比例|分式方程|不等式|根式方程", text):
        return False
    if re.search(r"解一元一次方程|反求自变量|不动点|两直线交点|已知.{0,12}费用.{0,8}求.{0,6}(?:用量|电量|里程|时间)", text):
        return True
    if not re.search(r"一次函数|直线|计费|电费|用电量|费用|车费|单价|路程|水费|话费", text):
        return False
    return bool(re.search(r"解得|反求|解方程|求出.{0,4}自变量|令.{0,5}函数值相等|联立|求.{0,5}交点", text))


class StepIndex:
    """公共词表常驻。指定发布版时只允许该版有效编号，保留公共描述和已审定别名。"""

    def __init__(self, labels: Mapping[str, str] | None = None):
        public, graph, _ = catalog()
        cues = _public_cues()
        self.names = dict(public)
        self.parents = graph
        if labels is not None:
            clean = {k: v.split("｜")[-1].removeprefix("技能·").strip()
                     for k, v in labels.items() if k.startswith(_PREFIX) and isinstance(v, str)}
            self.parents = release_prerequisites(clean)
            self.names = {k: public.get(k) or clean[k] for k in self.parents if public.get(k) or clean[k]}
        self._rules = {}
        for key in sorted(self.names):
            words = list(cues.get(key, ()))
            aliases = {_normal(self.names[key])}
            if labels is not None:
                alias = clean[key]
                if alias:
                    aliases.add(_normal(alias))
                if key not in public and (terms := section_concepts(key, alias)):
                    words.append("&".join(terms))
            self._rules[key] = (aliases, tuple(_phrases(words)))

    def _hits(self, text, candidates=None):
        for key in _KEY.findall(text):
            if key in self.names:
                yield key, 100
        text = _normal(_KEY.sub("，", text))
        if not text:
            return
        for key in self._rules if candidates is None else candidates:
            aliases, phrases = self._rules[key]
            if text in aliases:
                yield key, 80
                continue
            if any(name and name in text for name in aliases):
                yield key, 60
                continue
            value = max((weight for terms, weight in phrases if _matches(terms, text)), default=0)
            if value:
                yield key, value

    def match_action(self, action: str, candidates: tuple[str, ...]) -> str | None:
        """动作必须直接命中本问词条。不能靠先修补位、编号或同分时的词表顺序认定。"""
        if _PREFIX in action or not action.strip():
            return None
        action = _normal(action).replace("带入", "代入").replace("做垂线", "作垂线")
        hits = dict(self._hits(action, candidates))
        for key in candidates:
            if (alias := _ACTION_ALIASES.get(key)) and alias.search(action):
                hits[key] = max(hits.get(key, 0), 16)
        aspects = [key for key in candidates if match_aspect(key, action)]
        if len(aspects) == 1 and max(hits.values(), default=0) < 60:
            return aspects[0]
        if aspects:
            hits = {k: w for k, w in hits.items() if k in aspects or w >= 60}
        if not hits:
            return None
        high = max(hits.values())
        best = [k for k, w in hits.items() if w == high]
        return best[0] if len(best) == 1 else None

    def select(self, evidence: Iterable[tuple[str, int, str]]) -> tuple[str, ...]:
        """输入为小问、来源优先级、原文。各小问先保留最明确的任务，余位再考虑关联步骤。"""
        best = {}
        by_part = defaultdict(dict)
        contexts = defaultdict(set)
        tasks = defaultdict(set)
        matched = {}
        for part, priority, phrase in evidence:
            if not isinstance(phrase, str) or not phrase.strip():
                continue
            text = phrase.strip()
            if priority != 6:
                tasks[part].add(_normal(text))
            if text not in matched:
                matched[text] = tuple(self._hits(text))
            for key, weight in matched[text]:
                score = priority + weight
                best[key] = max(best.get(key, 0), score)
                contexts[part].add(key)
                if part and priority >= 10:
                    by_part[part][key] = max(by_part[part].get(key, 0), score)
        for part, phrases in tasks.items():
            if not _linear_work(sorted(phrases)):
                continue
            for code, weight in (("g7_upper_5_2_101", 24), ("g7_upper_5_2_202", 23)):
                key = _PREFIX + code
                if key in self.names:
                    best[key] = max(best.get(key, 0), weight)
                    if part:
                        by_part[part].setdefault(key, weight)
        for context in contexts.values():
            for first, second, companion in _COMPANIONS:
                if _PREFIX + first in context and _PREFIX + second in context and _PREFIX + companion in self.names:
                    best.setdefault(_PREFIX + companion, 5)
        # 按含有该目标的不同小问计数；同一段措辞在细则、解析和标签中重复不加权。
        frequency = Counter(key for candidates in by_part.values() for key in candidates)
        for key, count in frequency.items():
            best[key] += min(5, 2 * (count - 1))
        # 解析中点明、又在本题目标两层先修内的动作优先于仅凭章节推测的候选。
        for key, score in tuple(best.items()):
            if score < 16:
                continue
            parents = self.parents[key]
            related = set(parents)
            for parent in parents:
                related.update(self.parents.get(parent, ()))
            for prerequisite in related & best.keys():
                best[prerequisite] = max(best[prerequisite], 18)
        # 先按强证据选，不让重复八次的公共标签压过一个小问独有的数学任务。
        selected = {}

        def add(key):
            if len(selected) < _LIMIT and key in self.names:
                selected[key] = None

        ordered = sorted(best, key=best.get, reverse=True)
        for key in ordered:
            if best[key] >= 60:
                add(key)
        for candidates in by_part.values():
            if not selected.keys() & candidates.keys():
                add(max(candidates, key=candidates.get))
        for key in ordered:
            add(key)
        # 为不足四项的题补充直接先修，每个目标轮流选一个。互斥的方法须在题目中明示。
        for level in range(max((len(self.parents[k]) for k in ordered), default=0)):
            for key in ordered:
                if len(selected) >= 4:
                    return tuple(selected)
                parents = self.parents[key]
                if level >= len(parents):
                    continue
                parent = parents[level]
                if parent not in _REQUIRE_CONTEXT:
                    add(parent)
        return tuple(selected)


@lru_cache(maxsize=1)
def public_index():
    return StepIndex()
