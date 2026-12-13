"""教学主题的稳定编号、适用边界和请求候选。"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TeachingTerm:
    category: str
    title: str
    scope: str
    domains: tuple[str, ...]
    cue: str
    phase: str = "error"
    exclude: str = ""


CALC = "计算与化简"
CONCEPT = "概念理解"
CONDITION = "审题与条件"
METHOD = "方法与思路"
PROCESS = "过程与依据"
WRITTEN = "书写与规范"

SYSTEM = ("方程组",)
EQUATION = ("解方程", "方程组")
ALGEBRA = ("整式",)
ROOT = ("根式",)
GEOMETRY = ("几何",)
APPLICATION = ("应用",)
FUNCTION = ("函数",)
INEQUALITY = ("不等式",)
NUMBER = ("实数", "根式")

ELIMINATION_CUE = r"消元|配(?:平|系数)|倍乘|两式相[加减]|相加消去|相减消去"
BACK_CUE = r"回代|代回|另一[个]?未知|第二个未知|剩余未知"
SOLVE_CUE = r"一元(?:一次|二次)?(?:方程|式)|移项|系数化[为成]一|解出一个未知数"
RATIONALIZE_CUE = r"有理化|共轭|分母.*(?:同乘|根号|根式)"
ROOT_SIMPLIFY_CUE = r"最简根式|根号内.*(?:分解|提取|提出)|提(?:取|出).*(?:平方因子|根号)|根式化简|开方|根号内的平方因子"
ROOT_PRODUCT_CUE = r"根式(?:相乘|乘法|乘积|连乘)|乘.*(?:根式|根号)|(?:根式|根号).{0,5}相乘"
ROOT_QUOTIENT_CUE = r"根式(?:相除|除法|的商)|(?:根式|根号).{0,5}相除|根号内.*(?:商|相除)"
MODEL_CUE = r"等量关系|数量关系|关系列式|列方程|列出方程|费用式|设元|列式建模"
MODEL_SOLUTION_CUE = r"模型求解|列式后|列方程后|(?:已(?:经)?|正确)列.{0,8}(?:式|方程|等量关系)"
PROOF_CUE = r"证明|证[明出得成]|论证|推理链|几何结论"

# 已有编号、名称和大类长期沿用。新增条目表达可跨题复用的讲解目标。
TEACHING = {
    "eliminate": TeachingTerm(CALC, "消元操作错误", "配系数、倍乘或两式相加减消元时算错。",
                              SYSTEM, ELIMINATION_CUE),
    "solve": TeachingTerm(CALC, "一元方程求解错误", "已得到一元方程，移项、合并或系数化为一时算错。",
                           EQUATION, SOLVE_CUE),
    "back": TeachingTerm(CALC, "回代求值错误", "已得一个未知量，回代求另一未知量时用错式、值或算错。",
                          SYSTEM, BACK_CUE),
    "expand": TeachingTerm(CALC, "去括号错误", "分配括号外系数或负号时出错。乘法公式另归。",
                            ALGEBRA, r"去括号|分配律|括号外|负号.*括号"),
    "square": TeachingTerm(CALC, "完全平方展开错误", "完全平方的各项、符号或系数错误，包括交叉项。",
                            ALGEBRA, r"完全平方|交叉项|平方展开|平方.*中间项"),
    "difference": TeachingTerm(CALC, "平方差公式运用错误", "和与差相乘时错用平方差公式。有理化的同乘另归。",
                                ALGEBRA, r"平方差|共轭乘积|和与差相乘"),
    "denominator": TeachingTerm(CALC, "分母有理化错误", "错选有理化因子、分子分母未正确同乘或约分。",
                                 ROOT, RATIONALIZE_CUE, exclude=r"^(?!.*有理化)根式[乘除]法"),
    "roots": TeachingTerm(CALC, "根式化简错误", "开方或提出平方因子时算错。合并、乘除和有理化各有专门词条。",
                           ROOT, ROOT_SIMPLIFY_CUE, exclude=r"^根式[乘除]法|^(?:分母)?有理化"),
    "combine": TeachingTerm(CALC, "同类根式合并错误", "被开方数已相同，合并系数或符号时算错。",
                             ROOT, r"(?<![非不])同类根式|合并.*根式|根式.*系数",
                             exclude=r"(?:异类|不同类|非同类)根式"),
    "copy": TeachingTerm(CONDITION, "题设抄录错误", "转写题设或给定算式时抄错数值、符号或运算关系。",
                          (), r"抄[错写录漏]|漏抄|错抄|转抄|转写.*题[设意]|误抄"),
    "boundary": TeachingTerm(CONDITION, "取值边界判断错误", "错判不等式端点能否取到。",
                               INEQUALITY, r"端点|边界|等号.*(?:取|含)|[开闭]区间"),
    "model": TeachingTerm(METHOD, "数量关系列式错误", "已写等量关系，但对象、对应量或加减乘除关系不符题意。",
                           APPLICATION, MODEL_CUE, exclude=r"^(?:数量约束|不等式约束|方案比较)"),
    "show_eliminate": TeachingTerm(PROCESS, "消元过程书写不完整", "已有后续结果，省略配平、两式合成或消元所得方程。",
                                    SYSTEM, ELIMINATION_CUE, "omission"),
    "show_solve": TeachingTerm(PROCESS, "一元方程求解过程缺失", "已给出未知量值，省略一元方程的求解过程。",
                                EQUATION, SOLVE_CUE, "omission"),
    "show_back": TeachingTerm(PROCESS, "回代过程书写不完整", "两未知量值都已得出，省略回代或求第二个值的过程。",
                               SYSTEM, BACK_CUE, "omission"),
    "finish_system": TeachingTerm(PROCESS, "方程组求解未完成", "消元、求解或回代中断，尚未得到所求的一组值。",
                                   SYSTEM, r"方程组|" + ELIMINATION_CUE + "|" + BACK_CUE, "unfinished"),
    "right_angle": TeachingTerm(PROCESS, "直角条件缺少依据", "用了需要直角的性质，未交代直角或垂直如何成立。",
                                 GEOMETRY, r"直角|垂直|勾股", "basis"),

    "root_meaning": TeachingTerm(CONCEPT, "平方根与算术平方根混淆", "混淆平方根的两个符号与算术平方根的非负性。",
                                  ROOT, r"算术平方根|平方根.*(?:正负|两|非负)|开方.*(?:正负|两根)"),
    "root_absolute": TeachingTerm(CONCEPT, "平方开方漏判绝对值", "平方后开方应取绝对值，忽略原数的符号条件。",
                                   ROOT, r"平方(?:后|再)?开方|开方.*绝对值|绝对值.*开方|根号下.*平方"),
    "root_condition": TeachingTerm(CONDITION, "被开方数条件判断错误", "漏判偶次根式的非负条件，或分母根式须为正。",
                                    ROOT, r"被开方.*(?:条件|非负|范围)|根式.*(?:有意义|定义域)|分母根式"),
    "root_product": TeachingTerm(CALC, "根式乘法错误", "两个根式相乘时误用乘积性质或乘错因子。",
                                  ROOT, ROOT_PRODUCT_CUE, exclude=r"^根式除法"),
    "root_quotient": TeachingTerm(CALC, "根式除法错误", "根式相除时根号内外的商或除法性质处理错。",
                                   ROOT, ROOT_QUOTIENT_CUE, exclude=r"^根式乘法"),
    "unlike_roots": TeachingTerm(CALC, "异类根式误合并", "未化成同类就直接合并，或把化简后仍不同类的根式合并。",
                                  ROOT, r"异类根式|不同类|非同类|被开方数不同|不能合并.*根式"),
    "show_roots": TeachingTerm(PROCESS, "根式化简过程缺失", "已得化简结果，省略提出因子或合并等关键步骤。",
                                ROOT, ROOT_SIMPLIFY_CUE + r"|根式.*合并", "omission", r"^(?:分母)?有理化"),
    "finish_roots": TeachingTerm(PROCESS, "根式化简未完成", "已有开方、提取因子或合并的中间式，尚未化到要求的形式。",
                                  ROOT, ROOT_SIMPLIFY_CUE + r"|根式.*合并", "unfinished", r"^(?:分母)?有理化"),
    "show_rationalize": TeachingTerm(PROCESS, "分母有理化过程缺失", "分母已无根式，但省略同乘因子或约分的关键等式。",
                                      ROOT, RATIONALIZE_CUE, "omission"),
    "finish_rationalize": TeachingTerm(PROCESS, "分母有理化未完成", "有理化中断，写出的运算仍未消去分母根式。",
                                        ROOT, RATIONALIZE_CUE, "unfinished"),

    "pythagoras_relation": TeachingTerm(METHOD, "勾股关系式列错", "直角条件成立时，错把某条直角边当斜边，或把平方和等式列错。",
                                         GEOMETRY, r"勾股|斜边|直角边|三边平方关系"),
    "pythagoras_condition": TeachingTerm(CONCEPT, "勾股定理适用条件误判", "将勾股定理用到已知非直角的三角形。",
                                          GEOMETRY, r"勾股.*(?:直角|条件|适用)|直角.*(?:勾股|才能)|非直角"),
    "point_line_distance": TeachingTerm(CONDITION, "点到直线的距离辨认错误", "把斜线段或图中另一段长度当成点到直线的垂线段。",
                                          GEOMETRY, r"点到.*(?:直线|边|轴).*距离|垂线段|距离.*(?:斜|垂直)"),
    "geometry_link": TeachingTerm(PROCESS, "几何推论缺少中间关系", "已有给定条件和结论，漏写使某一步推理成立的中间关系。直角依据另归。",
                                   GEOMETRY, r"几何推论|中间关系|推理.*依据|结论.*依据|缺少.*(?:边角关系|推导依据)",
                                   "basis", r"^(?:直角|垂直).*依据"),
    "show_proof": TeachingTerm(PROCESS, "几何证明过程缺失", "已写所求结论，省略整段或主要证明过程。",
                                GEOMETRY, PROOF_CUE, "omission"),
    "finish_proof": TeachingTerm(PROCESS, "几何证明未完成", "已经着手推理，尚未推出需要证明的结论。",
                                  GEOMETRY, PROOF_CUE, "unfinished"),
    "quantity_read": TeachingTerm(CONDITION, "总量与分量含义混淆", "读错总量、单份量、组成部分或差额各自代表的量。",
                                   APPLICATION, r"总[量额价费人数]|分量|单价|差额|差量|剩余.*量|每份"),
    "model_limit": TeachingTerm(METHOD, "数量约束列式错误", "把上限、下限或比较限制转成不等式时，关系或方向写错。",
                                 ("应用", "不等式"), r"约束|上限|下限|至少|至多|不超过|不少于|不等式"),
    "compare_plan": TeachingTerm(METHOD, "方案比较口径错误", "不同方案未用同一条件、总量或同一适用区间比较。",
                                   APPLICATION, r"方案比较|比较.*方案|比较.*(?:总量|总价|费用)|划算|分段"),
    "app_domain": TeachingTerm(CONDITION, "实际取值限制判断错误", "求得数学范围后，漏判情境要求的整数、正数或可行取值。",
                                 ("应用", "不等式", "函数"), r"取整|整数|舍去|实际.*(?:范围|限制|意义)|可行取值"),
    "show_model": TeachingTerm(PROCESS, "数量关系列式过程缺失", "已有求解结果，未写出用于求解的等量关系或方程。",
                                 APPLICATION, MODEL_CUE, "omission"),
    "finish_model": TeachingTerm(PROCESS, "数量关系列式未完成", "已开始设量或写关系，尚未得到求解所需的等量关系。",
                                   APPLICATION, MODEL_CUE, "unfinished", MODEL_SOLUTION_CUE),
    "finish_model_solution": TeachingTerm(PROCESS, "数量模型求解未完成", "已列出可求解关系，计算中断，未得所求数量。方程组另归。",
                                            APPLICATION, MODEL_SOLUTION_CUE, "unfinished",
                                            r"^(?:未列[出成]|(?:数量关系(?:列式)?|列式)(?:未写出|未完成))"),
    "compare_basis": TeachingTerm(PROCESS, "方案选择缺少比较依据", "已作方案选择，未给出同口径的数值或相应条件作为依据。",
                                    APPLICATION, r"方案|比较.*(?:总量|总价|费用)|划算", "basis"),
    "finish_comparison": TeachingTerm(PROCESS, "方案比较未完成", "已有备选数值或适用范围，尚未通过比较给出选择结论。",
                                        APPLICATION, r"方案比较|比较方案|方案.*(?:选择|更优)|确定.*方案|(?:最省|最优)方案", "unfinished"),

    "graph_read": TeachingTerm(CONDITION, "图象坐标读取错误", "读取点的横纵坐标、轴上交点或刻度时读错。",
                                 FUNCTION, r"坐标|横轴|纵轴|图[象像].*读|读图|刻度|交点"),
    "function_parameter": TeachingTerm(CONCEPT, "函数系数含义混淆", "误解斜率、截距及它们和图象的对应意义。",
                                          FUNCTION, r"斜率|截距|一次项系数"),
    "graph_shift": TeachingTerm(CONCEPT, "图象平移方向错误", "把图象的左右或上下平移方向与坐标的变化关系颠倒。",
                                  FUNCTION, r"平移|坐标.*(?:左移|右移|上移|下移)"),
    "finish_function": TeachingTerm(PROCESS, "函数解析式求解未完成", "开始用点或系数条件求解析式，尚未得到完整的式子。",
                                      FUNCTION, r"解析式|待定系数|函数.*(?:表达式|关系式)", "unfinished"),
    "irrational_number": TeachingTerm(CONCEPT, "有理数与无理数辨认错误", "用能否写成整数之比等标准判断数的类别时出错。",
                                        NUMBER, r"[无有]理数|无限(?:非循环|循环)|整数之比"),
    "system_answer": TeachingTerm(WRITTEN, "方程组解成对书写不完整", "两未知量值已经给出，写解时未成对标明对应的值。",
                                    SYSTEM, r"成对|解集|有序|两个未知|两值|方程组.*解", "omission"),
    "substitute": TeachingTerm(CALC, "数值代入错误", "把题设已知数值代入已有式时错放、漏代或漏写负值的括号。",
                                 (), r"代[入值].*(?:错|漏|误|负|括号)|错代|代错|漏代", exclude=BACK_CUE),
}

BY_TITLE = {term.title: (key, term.category) for key, term in TEACHING.items()}
MAX_TEACHING_TERMS = 12
MAX_TEACHING_CHARS = 700

_DOMAIN_CUES = (
    ("方程组", r"方程组|二元一次|联立|" + ELIMINATION_CUE + "|" + BACK_CUE),
    ("解方程", r"解方程|一元二次|" + SOLVE_CUE),
    ("整式", r"完全平方|平方差|共轭乘积|括号|整式|多项式|同类项|因式|交叉项"),
    ("根式", r"根式|根号|开方|有理化|被开方|平方根"),
    ("几何", r"几何|证明|勾股|斜边|直角|垂直|三角形|平行线|四边形|线段|角度|图形面积|网格"),
    ("应用", r"应用|建模|方案|数量关系|等量关系|费用|单价|利润|成本|售价|预算|行程|速度|总价|价格"),
    ("函数", r"函数|解析式|斜率|截距|象限|图[象像]|坐标"),
    ("不等式", r"不等式|不等号|端点|取值范围|边界"),
    ("实数", r"实数|有理数|无理数|绝对值|数轴"),
)

_PHASE_CUES = (
    ("unfinished", r"未完成|中断|未继续|停(?:在|留|下)|未(?:求出|解出|算出|得出|推出|证出|化[至到成]|化简[至到成]|回代)"
                   r"|尚未(?:得到|给出|推出|求得)|没有(?:求出|解出|得出)"),
    ("omission", r"未展示|未(?:写|列)(?:出|明)?[^，。；]{0,12}(?:过程|步骤)|(?:缺少|省略)[^，。；]{0,12}(?:过程|步骤)"
                 r"|过程(?:缺失|书写不完整|不完整)|(?:只|仅)(?:写|给)(?:了|出)?(?:最终)?(?:答案|结果|结论|得数)"),
    ("basis", r"(?:依据|理由)(?:缺失|不足|不明|不充分)|(?:缺少|未交代|未说明|未给出)[^，。；]{0,12}(?:依据|理由)"
              r"|未(?:证明|说明|交代)[^，。；]{0,10}(?:直角|垂直)"),
)


def _matches(text, patterns):
    return {label for label, pattern in patterns if re.search(pattern, text)}


def _context(item):
    examples = " ".join(item.examples[:3])
    observed = _matches(item.reason + " " + examples, _DOMAIN_CUES)
    if item.operation:
        observed.add(item.operation)
    declared = _matches(item.primary_type, _DOMAIN_CUES)
    return examples, observed, declared


def _excluded(term, reason, phases):
    return ((phases and phases != {term.phase})
            or (term.exclude and re.search(term.exclude, reason)))


def term_relevance(item):
    """优先看本条的操作线索，题型只用于补充检索，归类仍由证据决定。"""
    examples, observed, declared = _context(item)
    phases = _matches(item.reason, _PHASE_CUES)
    scores = {}
    for key, term in TEACHING.items():
        if item.category != term.category or _excluded(term, item.reason, phases):
            continue
        if re.search(term.cue, item.reason):
            scores[key] = 4
        elif re.search(term.cue, examples):
            scores[key] = 3
        elif not observed.isdisjoint(term.domains):
            scores[key] = 2
        elif not declared.isdisjoint(term.domains):
            scores[key] = 1
    return scores


def ranked_terms(batch):
    scores = defaultdict(list)
    for item in batch:
        for key, score in term_relevance(item).items():
            scores[key].append(score)
    # 先按最强的证据，再按本批支持程度，题型相同的弱线索不会淹没具体错因。
    ranked = sorted((key for key in TEACHING if key in scores),
                    key=lambda key: (max(scores[key]), sum(scores[key])), reverse=True)
    return [TEACHING[key] for key in ranked[:MAX_TEACHING_TERMS]]


def fits_teaching_theme(item, theme):
    phases = _matches(item.reason, _PHASE_CUES)
    if theme not in BY_TITLE:
        proposed = _matches(theme, _PHASE_CUES)
        return not (phases and proposed and phases != proposed)

    term = TEACHING[BY_TITLE[theme][0]]
    if item.category != term.category or _excluded(term, item.reason, phases):
        return False
    examples, observed, declared = _context(item)
    evidence = observed | declared
    return (not term.domains or not evidence or not evidence.isdisjoint(term.domains)
            or bool(re.search(term.cue, item.reason + " " + examples)))
