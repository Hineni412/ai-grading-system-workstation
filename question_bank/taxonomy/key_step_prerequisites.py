"""北师大版数学关键步骤的先修图。教材顺序约束方向，绝不由共现推断失分。"""
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
import json

from .curriculum_catalog import load_curriculum_catalog, stable_key_teaching_position as position

_PREFIX = "sk_bnu24_math_"
_RULES = Path(__file__).with_name("catalogs") / "key_step_prerequisites.json"


def validate_prerequisites(graph):
    """同节内允许显式的基础操作先于综合操作，其他边严格按册、章、节递增。"""
    visiting, verified = set(), set()

    def reaches_seven(key):
        if key in visiting:
            raise ValueError(f"先修关系成环 {key}")
        if key in verified:
            return True
        here = position(key)
        if not here or not key.startswith("sk_"):
            raise ValueError(f"无效技能 {key}")
        visiting.add(key)
        reachable = here[0] <= 2
        for parent in graph[key]:
            if parent not in graph or not position(parent) or position(parent) > here:
                raise ValueError(f"先修步骤缺失或晚于当前步骤 {parent} -> {key}")
            reachable |= reaches_seven(parent)
        visiting.remove(key)
        if not reachable:
            raise ValueError(f"无法追溯到七年级 {key}")
        verified.add(key)
        return True

    for key in graph:
        reaches_seven(key)


@lru_cache(maxsize=1)
def catalog():
    raw = json.loads(_RULES.read_text(encoding="utf-8"))
    names = {_PREFIX + code: row[0] for code, row in raw.items()}
    graph = {_PREFIX + code: tuple(_PREFIX + parent for parent in row[1:])
             for code, row in raw.items()}
    validate_prerequisites(graph)
    chapters = {(volume["order"], chapter["order"]): chapter["title"].split(" ", 1)[-1]
                for volume in load_curriculum_catalog()["volumes"]
                for chapter in volume["chapters"]}
    return names, graph, chapters


# 扩展词条的标识按发布版本生成。只在同一教材小节内核对词条名，绝不匹配学生作答。
# 每行依次为小节、必须同时出现的概念、对应的公共先修步骤。
_SECTION_RULES = (
    ("g7_upper_2_4", ("平方", "非负"), ("g7_upper_2_4_201", "g7_upper_2_1_206")),
    ("g7_upper_3_1", ("折扣", "百分率"), ("g7_upper_3_1_201", "g7_upper_2_3_201")),
    ("g7_upper_3_1", ("总量", "等份"), ("g7_upper_2_3_202", "g7_upper_3_1_201")),
    ("g7_upper_4_3", ("多边形", "周长"), ("g7_upper_4_1_201",)),
    ("g7_upper_5_3", ("路程", "历时"), ("g7_upper_2_3_202", "g7_upper_3_1_201")),
    ("g7_upper_5_3", ("到达时刻", "出发时刻"), ("g7_upper_2_2_202", "g7_upper_3_1_201")),
    ("g7_lower_2_2", ("共线", "平行"), ("g7_upper_4_1_972", "g7_lower_2_2_101")),
    ("g7_lower_6_3", ("代数关系", "不变"), ("g7_lower_6_3_101", "g7_upper_3_2_203")),
    ("g8_upper_5_1", ("联立", "方程组"), ("g8_upper_5_1_201", "g7_upper_5_1_201")),
    ("g8_lower_1_1", ("正多边形", "内角"), ("g7_upper_4_3_201", "g7_lower_4_1_101")),
    ("g8_lower_2_2", ("几何位置", "参数范围"), ("g8_upper_3_2_203", "g8_lower_2_2_903", "g8_lower_2_2_901")),
    ("g8_lower_2_4", ("解集", "整数"), ("g8_lower_2_4_901", "g8_lower_2_2_902")),
    ("g8_lower_3_2", ("旋转", "坐标"), ("g8_lower_3_2_901", "g8_lower_3_2_902", "g8_upper_3_2_201")),
    ("g8_lower_4_3", ("十字相乘",), ("g7_lower_1_2_203", "g7_upper_3_2_201")),
    ("g8_lower_6_2", ("对角相等", "平行四边形"), ("g8_upper_7_3_201", "g8_lower_6_2_901", "g7_lower_2_1_101")),
    ("g9_upper_1_4", ("正方形", "直角"), ("g9_upper_1_2_901", "g9_upper_1_3_901")),
    ("g9_upper_2_2", ("换元", "结构"), ("g7_upper_3_1_203", "g7_upper_3_1_204", "g9_upper_2_2_971")),
    ("g9_upper_2_3", ("两根", "方程"), ("g9_upper_2_3_901", "g9_upper_2_2_902")),
    ("g9_upper_2_4", ("筛选", "根"), ("g9_upper_2_2_981", "g7_upper_5_3_203")),
)


def _section_rule(key, name):
    section = key.removeprefix(_PREFIX).rsplit("_", 1)[0]
    matches = [(concepts, targets) for part, concepts, targets in _SECTION_RULES
               if part == section and all(concept in name for concept in concepts)]
    return matches[0] if len(matches) == 1 else None


def section_concepts(key, name):
    """扩展步骤只使用在本小节能唯一对应的一组概念。"""
    rule = _section_rule(key, name)
    return rule[0] if rule else ()


def _section_bases(key, name):
    rule = _section_rule(key, name)
    return tuple(_PREFIX + code for code in rule[1]) if rule else None


# 无法唯一匹配的旧版本仍沿用所在单元的基础操作。七上起始单元没有更早的先修。
_UNIT_BASES = {
    1: (None, None, "g7_upper_2_4_201", None, "g7_upper_3_1_201", None),
    2: ("g7_upper_2_4_201", "g7_upper_4_2_202", "g7_upper_6_2_971", "g7_upper_4_1_201", "g7_upper_4_1_201", "g7_upper_3_1_201"),
    3: ("g7_lower_4_1_101", "g7_upper_2_4_201", "g7_upper_2_1_203", "g7_lower_6_3_101", "g7_upper_5_2_101", "g7_lower_3_2_101", "g7_lower_2_2_101", "g7_upper_3_1_202"),
    4: ("g7_lower_4_1_101", "g7_upper_2_1_207", "g8_upper_3_3_201", "g7_lower_1_2_202", "g7_lower_1_4_201", "g7_lower_4_3_101"),
    5: ("g8_lower_6_1_901", "g8_upper_5_2_204", "g7_lower_4_2_101", "g9_upper_3_1_901", "g8_upper_4_3_206", "g7_lower_3_3_101"),
    6: ("g9_upper_3_1_901", "g7_lower_6_3_101", "g7_lower_4_1_101"),
}


def prerequisites(key, supporting=(), *, name=""):
    """先按稳定标识，再按小节和名称查先修。快照只补充严格跨章、跨册的技能。"""
    _, graph, _ = catalog()
    here = position(key)
    if not here or not key.startswith("sk_"):
        return ()
    bases = graph.get(key)
    if bases is None and name:
        bases = _section_bases(key, name)
    if bases is None:
        volume, chapter, _ = here
        units = _UNIT_BASES.get(volume, ())
        anchor = units[chapter - 1] if 1 <= chapter <= len(units) else None
        bases = (_PREFIX + anchor,) if anchor else ()
        if not bases and volume > 2:
            bases = (_PREFIX + "g7_upper_3_1_201",)
    extras = sorted(parent for parent in supporting
                    if parent.startswith("sk_") and (prior := position(parent))
                    and prior[:2] < here[:2])
    return tuple(dict.fromkeys((*extras, *bases)))


def release_prerequisites(active):
    """接受发布版的标识和名称映射，也兼容只有标识的旧版词表。"""
    labels = active if isinstance(active, Mapping) else {}
    graph = {key: prerequisites(key, name=labels.get(key, ""))
             for key in active if key.startswith(_PREFIX) and position(key)}
    validate_prerequisites({**catalog()[1], **graph})
    return graph


def describe(key):
    names, _, chapters = catalog()
    volume, chapter, _ = position(key) or (0, 0, 0)
    return names.get(key, key), volume, chapters.get((volume, chapter), "综合应用")
