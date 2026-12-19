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
from .linked_operations import FORMULA, GEOMETRY, READ_POINT, SEGMENT, TOTAL, coordinate_action

_PREFIX = "sk_bnu24_math_"
_CUES = Path(__file__).with_name("catalogs") / "key_step_cues.json"
# 公开编号是数字，发布版还会生成字母数字混合的尾码。完整匹配后仍须在本版词表内。
_KEY = re.compile(r"(?<![a-z0-9_])sk_bnu24_math_g[789]_(?:upper|lower)_\d+_\d+_[a-z0-9]+(?![a-z0-9_])")
_LIMIT = 8
_EXACT_ACTIONS = {
    "线段和差列式": SEGMENT, "用乘法公式化简根式": FORMULA, "乘法公式化简根式": FORMULA,
    "汇总各项求值": TOTAL, "汇总实数运算的中间结果": TOTAL, "合并各项中间结果求值": TOTAL,
    "根式提取平方因子": _PREFIX + "g8_upper_2_3_102",
}
# 同一组名词可以描述互逆推理。先确认明确给出的方向，再在该方向内比对动作。
_DIRECTIONS = (
    ("g8_lower_6_1_903", "g8_lower_6_2_903", "平行四边形", "对角线.*?平分"),
    ("g9_upper_1_2_902", "g9_upper_1_2_905", "菱形", "对角线.*?垂直"),
    ("g9_upper_1_3_902", "g9_upper_1_3_904", "矩形", "对角线.*?相等"),
    ("g9_lower_3_3_902", "g9_lower_3_3_903", "切线", "垂直"),
)


def _opposite(text):
    excluded = set()
    for prop, test, shape, condition in _DIRECTIONS:
        if shape not in text:
            continue
        if re.search(rf"{shape}.{{0,14}}{condition}", text):
            excluded.add(_PREFIX + test)
        elif re.search(rf"(?:判定?|证明|求证|证得|推出|故|所以|可得).{{0,8}}{shape}", text):
            excluded.add(_PREFIX + prop)
    return excluded

# 阅卷时的动作简称。只在已选出的小问范围内消歧，不用来反向扩大候选表。
_ACTION_ALIASES = {
    _PREFIX + code: re.compile(pattern) for code, pattern in (
        ("g7_upper_4_2_202", "角平分线.*(?:半角|等角)|由角平分线定义求角"),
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
    if "平方差" in text and any("方差" in group for group in groups):
        text = text.replace("平方差", "平方之差")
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
        excluded = _opposite(text)
        for key in self._rules if candidates is None else candidates:
            if key in excluded:
                continue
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

    def linked_hints(self, keys, goals, reasons):
        """只在已关联的本问步骤内核对题解。额外的提示不能单独用于识别作答。"""
        allowed = self.names.keys() & set(keys)
        if not allowed:
            return set(), set()

        def hits(texts):
            return {key for text in texts for key, weight in self._hits(text, allowed)
                    if key in allowed and weight >= 3}

        target = hits(goals)
        goal = "，".join(goals)
        # 本问已有直接关联时，允许目标使用定理简称或将对象、所求分开表述。
        if "圆周角定理" in goal:
            target.add(_PREFIX + "g9_lower_3_1_904")
        if "扇形" in goal and "面积" in goal:
            target.add(_PREFIX + "g7_upper_4_3_202")
        if "全等" in goal and any(re.search("对应[边角].*相等", s) for s in reasons):
            target.add(_PREFIX + "g7_lower_4_2_101")
        if "线段" in goal and "比较" in goal and re.search(r"[A-Z]{2}\s*[=＝]\s*[A-Z]{2}", goal):
            target.add(_PREFIX + "g7_lower_4_3_202")
        return target & allowed, hits(reasons)

    def match_action(self, action: str, candidates: tuple[str, ...]) -> str | None:
        """动作必须直接命中本问词条。不能靠先修补位、编号或同分时的词表顺序认定。"""
        if _PREFIX in action or not action.strip():
            return None
        action = _normal(action).replace("带入", "代入").replace("做垂线", "作垂线")
        if (coordinate := coordinate_action(action)) is not None:
            return coordinate if coordinate and coordinate in candidates else None
        if "坐标" in action:
            candidates = tuple(k for k in candidates if k not in (READ_POINT, GEOMETRY))
        if exact := _EXACT_ACTIONS.get(action):
            return exact if exact in candidates else None
        if action in {"全等", "相似", "等腰三角形", "平行线", "计算", "判别式", "角平分线", "中垂线", "垂直平分线"}:
            return None
        excluded = set()
        if re.search("中垂线|垂直平分线|角平分线", action):
            if re.search("等距|距离相等|垂距|性质|判定|定义|半角|等角|求角", action):
                excluded.add("g7_lower_5_2_201")
            elif re.search("作|画|尺规|连线|圆弧", action):
                excluded.update(("g7_lower_5_2_102", "g7_lower_5_2_103"))
            if re.search("定义|半角", action) and "证明" not in action:
                excluded.add("g8_upper_7_3_203")
        if "全等" in action and re.search("由全等|全等的性质|全等.*对应[边角]|隐含条件|公共[边角]", action):
            excluded.add("g7_lower_4_3_101")
        if "去括号" in action and re.search("根式|√|分子", action):
            excluded.add("g7_upper_3_2_202")
        if "求根公式" in action and "判别式" in action and "参数" not in action:
            excluded.add("g9_upper_2_2_904")
        if "样本" in action and "总体" in action:
            excluded.add("g7_lower_3_2_101")
        if "方程组" in action:
            excluded.add("g7_upper_5_1_202")
            if "交点" in action and "联立" not in action:
                excluded.add("g8_upper_4_4_204")
        elif "方程" in action and "代入" in action:
            excluded.add("g8_upper_5_1_204")
        if "反比例" in action or "双曲线" in action:
            excluded.add("g8_upper_4_4_204")
        if "平行" in action and re.search("截|线段.*比|第三边.*比", action):
            excluded.add("g9_upper_3_1_901")
        if re.search("判.*相似|证明.*相似|三(?:组|对)?(?:对应)?边.*比例", action):
            excluded.add("g9_upper_3_1_901")
        if re.search("已知.*相似|由相似", action):
            excluded.update(("g9_upper_3_2_901", "g9_upper_3_2_902"))
        if excluded:
            blocked = {_PREFIX + code for code in excluded}
            candidates = tuple(k for k in candidates if k not in blocked)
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

    def select(self, evidence: Iterable[tuple[str, int, str]], *, direct_only=False) -> tuple[str, ...]:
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
        if direct_only:
            return tuple(sorted(best, key=best.get, reverse=True)[:_LIMIT])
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
            # 同题出现直角边辨认和勾股列式时，锐角互余可作候选，不是找斜边的前提。
            if len(best) < 4 and {_PREFIX + "g8_upper_1_1_101", _PREFIX + "g8_upper_1_1_102"} <= context:
                angle = _PREFIX + "g7_lower_4_1_101"
                if angle in self.names:
                    best.setdefault(angle, 5)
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
