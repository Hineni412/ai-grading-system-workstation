"""具体错因的展示映射，保留原分组和原始成员。学生与作答编号不送模型。"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

from backend.cause_quality import generic_cause, introduces_notation
from backend.llm.structured_output import STRING, STRINGS, array_of, object_schema, strict_format

RELATIONS = ("equivalent", "partial", "theme_only", "distinct", "uncertain")
DETAIL_PROMPT = """再判断具体错因关系。观察全部 examples，按数学操作、错误机制和纠正方法判断，忽略字母、情境、语序。先找同义词，再逐条核对表现。
equivalent=全部同义，partial=只有部分同义或需拆分不同错法，theme_only=只能一起讲，distinct=独立错因，uncertain=证据不足。已有后续结果但没写步骤、没做完、算错必须分开；只知道终值不符不可推测算法。标准、备选词看定义和排除条件；旧主题是参考，不要求同名。locked的原名不可改，仍可被其他项引用。
links每项有target、positions、new_detail。target优先引用同类标准、备选或其他H编号，也可引用本批不改名的P编号，禁止互指或串联。positions是当前项examples从1开始的整数序号字符串数组。全部同义用一个链接覆盖所有序号；部分同义只列确实匹配的表现，剩余保留原名。拆分后没有对应词条的独立错法可用空target和4至30字new_detail提议具体名称，其余new_detail为空。不得新增题号、算式、人名。每个序号最多一次。其他关系links为空。
例：漏乘2和系数应为2却写成1可统一为完全平方交叉项系数错误。完全遗漏交叉项与交叉项变号只能共享教学主题；一组同时有这两种表现时按序号拆分。不要为了命中现有词条而牺牲区别。
仅返回 JSON 对象，assignments 数组每项含 id、theme、relation、links。"""


def response_format():
    link = object_schema(target=STRING, positions=STRINGS, new_detail=STRING)
    assignment = object_schema(id=STRING, theme=STRING, relation={"type": "string", "enum": list(RELATIONS)},
                               links=array_of(link))
    return strict_format("teaching_causes", assignments=array_of(assignment))


def example_key(text):
    return hashlib.sha256(str(text or "").strip().encode()).hexdigest()


def detail_for(entry, description):
    """仅凭原表现定位建议，展示顺序和学生筛选都不改变归属。"""
    return (entry.get("detail") or
            ((entry.get("variants") or {}).get(example_key(description)) or {}).get("detail"))


def bound_term(item):
    return item.group.get("standard_cause_id") or item.group.get("reserve_cause_id")


def attach_terms(items, standards):
    for item in items:
        term = (standards.get(item.group["standard_cause_id"]) if item.group.get("standard_cause_id")
                else item.group.get("reserve_term"))
        if (term and term.get("id") == bound_term(item) and term.get("name") == item.reason
                and term.get("category") == item.category):
            item.term = term


def _in_scope(item, ref, positions):
    """原题步骤范围优先；旧场用冻结判定点匹配。不将相同 S1 编号当作跨题证据。"""
    code = bound_term(ref)
    if not code:
        return True
    if not ref.term:
        return False
    allowed = item.allowed_steps.get(code)
    targets = set(ref.term.get("targets") or ())
    for number in positions:
        scopes = item.example_scopes.get(item.examples[number]) or []
        if not scopes:
            return False
        for step, keys in scopes:
            if allowed is not None:
                if allowed and step not in allowed:
                    return False
            elif targets:
                if "*" not in targets and not targets.intersection(keys):
                    return False
            elif not ref.skills.intersection(keys):
                return False
    return True


_RESULT = re.compile("结果错误|终值错误|结果不符|数值不符|答案错误|原因不明|无法判断|待核对|证据不足"
                     "|(?:结果|终值|答案).{0,8}(?:不能|无法|未能).{0,10}(?:推出|说明|判断|确定)")
_LOCAL = re.compile("本[题问]|[上下前后]一?[题问]|第[一二三四五六七八九十]+[题问段]|(?:开头|末步|首步|最后一步)")
_CONTEXT = ("距离|路程|绳长|滑动", "时间|时段", "速度|速率", "单价|总价|费用|利润|成本", "方案|车辆|车数",
            "电量|用电|电费", "面积", "体积", "周长")
_OPERATIONS = ("回代|代回", "消元|两式相[加减]", "移项", "去括号", "完全平方|交叉项|中间项", "平方差", "有理化")
_MECHANISMS = ("漏项|遗漏.*项|漏.*(?:交叉|中间)项", "符号|变号|负号|正负", "系数|漏乘[二2]|两倍|倍数")
_SHOW = re.compile("未展示|未写|没写|没有写|省略|缺少.*过程|过程.*缺失|缺.*依据")
_STOP = re.compile("未完成|中断|未继续|没有求|未求|未解|未回代|停在")


def _signals(text, patterns):
    return {i for i, p in enumerate(patterns) if re.search(p, text)}


def _consistent(name, target, examples, partial):
    if generic_cause(target) or _RESULT.search(target) or introduces_notation("", target):
        return False
    if not partial and (generic_cause(name) or _RESULT.search(name)):
        return False
    if _LOCAL.search(target) or ("或" in target and target != name):
        return False
    for example in examples:
        # 混合分组逐条判断，不能把父名称中的另一种偏差带到这条表现上。
        basis = example if partial else name
        if _signals(target, _CONTEXT) - _signals(name + " " + example, _CONTEXT):
            return False
        if _RESULT.search(basis) and not _signals(basis, _MECHANISMS):
            return False
        matched = False
        for patterns in (_OPERATIONS, _MECHANISMS):
            stated, wanted = _signals(basis, patterns), _signals(target, patterns)
            observed = _signals(example, patterns)
            if observed and wanted and observed.isdisjoint(wanted):
                return False
            if not partial and (stated - wanted or wanted - (stated | observed)):
                return False
            if partial and wanted - observed:
                if patterns is _MECHANISMS or wanted - _signals(name, patterns):
                    return False
            if partial and patterns is _MECHANISMS and observed - wanted:
                return False
            matched |= bool(observed & wanted)
        if partial and not matched:
            terms = (set(example) & set(target)) - set("错误问题结果计算时未有的了和或与不")
            if len(terms) < 3:
                return False
        if any(bool(p.search(basis)) != bool(p.search(target)) for p in (_SHOW, _STOP)):
            return False
    return True


def _equation_omission(item, ref, examples, theme):
    """原名可能只有算式。仅限消元前倍乘方程，逐条要求有漏乘证据。"""
    if (theme != "消元操作错误" or not re.fullmatch("消元前?方程倍乘漏项", ref.reason)
            or not ref.group.get("standard_cause_id") or "方程组" not in (item.operation + item.primary_type)
            or not re.search(r"(?:式|方程).{0,6}(?:乘|倍)", item.reason)
            or generic_cause(item.reason) or _RESULT.search(item.reason)):
        return False
    return all(re.search(r"(?:漏乘|只乘|未.{0,7}乘|没.{0,7}乘|未.{0,7}倍)", text)
               and re.search("仍|同乘|同步|同时|漏乘|只乘|左边|右边|一项", text)
               and not re.search("去分母|去括号|相加|相减|加减|符号|未完成|未展示", item.reason + text)
               for text in examples)


def _candidate(item, indexes, link, targets, partial, score, theme):
    target = link.get("target")
    name = link.get("new_detail")
    if not isinstance(target, str) or not isinstance(name, str):
        return None
    examples = [item.examples[i] for i in indexes]
    if not all(examples) or any(x in item.disputed for x in examples):
        return None
    if not target:
        # 拆出的新名称须指出原名没有、且表现确实提到的区别，防止再造一条同义词。
        added = set(name) - set(item.reason) - set("错误问题结果计算时未有的了和或与不")
        if (not partial or not 4 <= len(name) <= 30 or not re.fullmatch(r"[一-鿿、（）]+", name)
                or len(added) < 2 or any(added.isdisjoint(text) for text in examples)
                or any(name == ref.reason for ref, _ in targets.values())
                or not _consistent(item.reason, name, examples, True)):
            return None
        return {"detail": name, "kind": "candidate"}
    if name or target not in targets:
        return None
    ref, entry = targets[target]
    if (item is ref or ref.qtype == "choice" or not ref.complete() or not ref.examples or ref.disputed
            or ref.group.get("teacher_edited") or ref.group.get("catalog_rejected") or not score(item, ref)
            or entry.get("detail") or entry.get("variants") or not _in_scope(item, ref, indexes)
            or not (_consistent(item.reason, ref.reason, examples, partial)
                    or _equation_omission(item, ref, examples, theme))):
        return None
    if bound_term(ref):
        kind = "standard" if ref.group.get("standard_cause_id") else "reserve"
        return {"detail": ref.reason, "kind": kind, "term_id": bound_term(ref)}
    return {"detail": ref.reason, "kind": "candidate"}

def resolve_detail(item, row, targets, score):
    """任何无效链接都不能改变成员。局部未命中仍沿用原名，不能自动升级为标准词。"""
    relation, links = row.get("relation"), row.get("links")
    if relation not in RELATIONS or not isinstance(links, list):
        return {}
    if relation not in ("equivalent", "partial"):
        return {"relation": relation} if not links else {}
    if item.protected or item.qtype == "choice" or not item.complete() or not item.examples:
        return {}
    partial = relation == "partial"
    if not links or (partial and len(item.examples) < 2) or (not partial and len(links) != 1):
        return {}
    numbers = {str(i + 1): i for i in range(len(item.examples))}
    seen = set()
    mapped = {}
    for link in links:
        positions = link.get("positions") if isinstance(link, dict) else None
        if not isinstance(positions, list) or not positions:
            return {}
        if any(not isinstance(p, str) or p not in numbers for p in positions):
            return {}
        if len(set(positions)) != len(positions) or seen.intersection(positions):
            return {}
        seen.update(positions)
        indexes = [numbers[p] for p in positions]
        # 部分匹配逐条核对，即使模型把不同步骤的表现放在同一链接中也不整段套用。
        portions = [[i] for i in indexes] if partial else [indexes]
        for portion in portions:
            choice = _candidate(item, portion, link, targets, partial, score, row["theme"])
            if choice and choice["detail"] != item.reason:
                for index in portion:
                    mapped[example_key(item.examples[index])] = choice
    if not mapped or (not partial and seen != set(numbers)):
        return {}
    first = next(iter(mapped.values()))
    if len(mapped) == len(numbers) and all(v == first for v in mapped.values()):
        if partial:
            return {}  # 不能用部分相同来绕过整组校验
        return {"relation": relation, "detail": first["detail"], "detail_kind": first["kind"],
                **({"suggested_term_id": first["term_id"]} if first.get("term_id") else {})}
    return {"relation": "partial", "variants": mapped}


def combine(raw, inputs, selected, *, compatible, score, titles):
    rows = raw.get("assignments") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return {}
    keys = Counter(row.get("id") for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str))
    valid, result = {}, {}
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("id", "theme")):
            continue
        code = row["id"]
        item = inputs.get(code)
        if not item or keys[code] != 1:
            continue
        theme = row["theme"].strip()
        if not compatible(item, theme):
            continue
        valid[code] = row
        result[item.key] = {"theme": theme, "category": item.category, "digest": item.digest, "source": "ai",
                            "teaching_id": titles.get(theme, (None,))[0]}
    # 已绑定词条原名不变，模型给它的改名建议无效，仍可作参照。普通候选不得互指或串联。
    roots = {code: (inputs[code], result[inputs[code].key]) for code, row in valid.items()
             if bound_term(inputs[code]) or
             (row.get("links") == [] and row.get("relation") in ("theme_only", "distinct"))}
    for code, row in valid.items():
        item = inputs[code]
        info = result[item.key]
        peers = {k: v for k, v in roots.items() if v[1]["theme"] == info["theme"]}
        # 已审词条的适用范围按定义和原步骤校验，历史手写主题并非标准标识。
        history = {k: (v, e) for k, (v, e) in selected.items()
                   if bound_term(v) or e.get("theme") in (None, "", info["theme"]) or not e.get("teaching_id")}
        info.update(resolve_detail(item, row, {**history, **peers}, score))
    return result
