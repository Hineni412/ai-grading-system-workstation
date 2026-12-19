"""北师大版数学关键步骤的先修图。教材顺序约束方向，绝不由共现推断失分。"""
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
import json

from .curriculum_catalog import load_curriculum_catalog, stable_key_teaching_position as position

_PREFIX = "sk_bnu24_math_"
_RULES = Path(__file__).with_name("catalogs") / "key_step_prerequisites.json"
# 可直接读图、定义或举反例，不能为了连到七年级而补一条无关的边。
_ROOTS = {_PREFIX + code for code in (
    "g8_upper_1_1_101", "g8_upper_3_1_201", "g8_upper_7_2_202",
    "g8_lower_3_2_101", "g8_lower_6_2_902", "g8_lower_6_2_cd1ea0cfb4238",
    "g9_upper_1_3_902", "g9_upper_1_3_904", "g9_upper_1_4_901",
    "g9_upper_2_2_981", "g9_upper_3_1_973", "g9_upper_3_3_901",
)}


def validate_prerequisites(graph):
    """同节内允许显式的基础操作先于综合操作，其他边严格按册、章、节递增。"""
    visiting, verified = set(), set()

    def reaches_base(key):
        if key in visiting:
            raise ValueError(f"先修关系成环 {key}")
        if key in verified:
            return True
        here = position(key)
        if not here or not key.startswith("sk_"):
            raise ValueError(f"无效技能 {key}")
        visiting.add(key)
        reachable = here[0] <= 2 or key in _ROOTS
        if len(set(graph[key])) != len(graph[key]):
            raise ValueError(f"先修重复 {key}")
        for parent in graph[key]:
            if parent not in graph or not position(parent) or position(parent) > here:
                raise ValueError(f"先修步骤缺失或晚于当前步骤 {parent} -> {key}")
            reachable |= reaches_base(parent)
        visiting.remove(key)
        if not reachable:
            raise ValueError(f"无法追溯到已审定的基础步骤 {key}")
        verified.add(key)
        return True

    for key in graph:
        reaches_base(key)


@lru_cache(maxsize=1)
def contextual_prerequisites():
    """另列有条件的步骤和替代解法。仅供核对适用条件，不参与默认补位或计次。"""
    raw = json.loads(_RULES.with_name("key_step_context.json").read_text(encoding="utf-8"))
    return {_PREFIX + code: tuple((_PREFIX + parent, kind, note) for parent, kind, note in rows)
            for code, rows in raw.items()}


@lru_cache(maxsize=1)
def catalog():
    raw = json.loads(_RULES.read_text(encoding="utf-8"))
    names = {_PREFIX + code: row[0] for code, row in raw.items()}
    graph = {_PREFIX + code: tuple(_PREFIX + parent for parent in row[1:])
             for code, row in raw.items()}
    validate_prerequisites(graph)
    combined = graph.copy()
    for key, rows in contextual_prerequisites().items():
        if any(kind not in {"conditional", "alternative"} or not note for _, kind, note in rows):
            raise ValueError(f"先修适用条件不完整 {key}")
        combined[key] += tuple(parent for parent, _, _ in rows)
    validate_prerequisites(combined)
    chapters = {(volume["order"], chapter["order"]): chapter["title"].split(" ", 1)[-1]
                for volume in load_curriculum_catalog()["volumes"]
                for chapter in volume["chapters"]}
    return names, graph, chapters


# 扩展词条的标识按发布版本生成。只在同一教材小节内核对词条名，绝不匹配学生作答。
# 同一小节的历史异号词条按概念找回公共编号，以共用一份已审定的先修。
_SECTION_RULES = (
    ("g7_upper_2_4_c31184414016d", ("平方", "非负")),
    ("g7_upper_3_1_c4f0c29dd61c4", ("折扣", "百分率")),
    ("g7_upper_3_1_c490cecc00076", ("总量", "等份")),
    ("g7_upper_4_3_c0eedea3eff82", ("多边形", "周长")),
    ("g7_upper_5_3_ca7b387160a0b", ("路程", "历时")),
    ("g7_upper_5_3_c28ebc1336a33", ("到达时刻", "出发时刻")),
    ("g7_lower_2_2_ca2b8ebe07e48", ("共线", "平行")),
    ("g7_lower_6_3_cb545024a1adf", ("代数关系", "不变")),
    ("g8_upper_5_1_c381a24b4278c", ("联立", "方程组")),
    ("g8_lower_1_1_c9cd5cd4969b5", ("正多边形", "内角")),
    ("g8_lower_2_2_c7e119b44532d", ("几何位置", "参数范围")),
    ("g8_lower_2_4_c20557680d108", ("解集", "整数")),
    ("g8_lower_3_2_c035598ff3fa8", ("旋转", "坐标")),
    ("g8_lower_4_3_c0f45a3611d3a", ("十字相乘",)),
    ("g8_lower_6_2_cd1ea0cfb4238", ("对角相等", "平行四边形")),
    ("g9_upper_1_4_ca8462f8f2048", ("正方形", "直角")),
    ("g9_upper_2_2_c506312464190", ("换元", "结构")),
    ("g9_upper_2_3_cc21f3ad07bdf", ("两根", "方程")),
    ("g9_upper_2_4_ca77a15ec80e6", ("筛选", "根")),
)


def _section_rule(key, name):
    section = key.removeprefix(_PREFIX).rsplit("_", 1)[0]
    matches = [(concepts, _PREFIX + code) for code, concepts in _SECTION_RULES
               if code.rsplit("_", 1)[0] == section and all(concept in name for concept in concepts)]
    return matches[0] if len(matches) == 1 else None


def section_concepts(key, name):
    """扩展步骤只使用在本小节能唯一对应的一组概念。"""
    rule = _section_rule(key, name)
    return rule[0] if rule else ()


def _section_bases(key, name):
    rule = _section_rule(key, name)
    return catalog()[1][rule[1]] if rule else None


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
    """先按稳定标识，再按小节和名称查先修。只在有相应辅助关联时补入条件与可选解法。"""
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
    # 仅显式关联的条件或解法可以回到该题的排查链。历史辅助标签不恢复已移除的边。
    related = {parent for parent, _, _ in contextual_prerequisites().get(key, ())}
    extras = sorted(related.intersection(supporting))
    return tuple(dict.fromkeys((*extras, *bases)))


def release_prerequisites(active):
    """接受发布版的标识和名称映射，也兼容只有标识的旧版词表。"""
    labels = active if isinstance(active, Mapping) else {}
    graph = {key: prerequisites(key, name=labels.get(key, ""))
             for key in active if key.startswith(_PREFIX) and position(key)}
    validate_prerequisites({**catalog()[1], **graph})
    return {key: tuple(p for p in parents if p in graph) for key, parents in graph.items()}


def describe(key):
    names, _, chapters = catalog()
    volume, chapter, _ = position(key) or (0, 0, 0)
    return names.get(key, "历史关键步骤"), volume, chapters.get((volume, chapter), "综合应用")
