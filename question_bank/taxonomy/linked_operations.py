"""本问直接关联的附加依据。命中只能用于选词，不能证明学生做过该动作。"""
import re
import unicodedata

_PREFIX = "sk_bnu24_math_g8_upper_"
SEGMENT = _PREFIX + "1_1_106"
ABSOLUTE = _PREFIX + "2_1_105"
CUBE = _PREFIX + "2_2_104"
RADICALS = _PREFIX + "2_3_104"
RATIONALIZE = _PREFIX + "2_3_106"
FORMULA = _PREFIX + "2_3_107"
TOTAL = _PREFIX + "2_3_110"
GEOMETRY = _PREFIX + "3_2_101"
READ_POINT = _PREFIX + "3_2_201"
TRANSFER = _PREFIX + "7_2_971"
SPECIFIC_FORMULAS = {"sk_bnu24_math_g7_lower_1_3_201", "sk_bnu24_math_g7_lower_1_3_202"}

_SEGMENTS = re.compile(r"(?<![A-Z])([A-Z]{2})=([A-Z]{2})([+-])([A-Z]{2})(?![A-Z])")
_GEOMETRIC = re.compile(r"等腰|等距|垂足|勾股|直角三角形|折叠|翻折|投影|边长|到.{0,5}轴的?距离|"
                        r"对称|[A-Z]{2}(?:\^?2)?[=为]|[A-Z]{2}[⊥∥][A-Z]{2}")
_COORDINATE = re.compile(r"坐标|[xy]轴|半轴|轴上|[xy]=|\([^,()]{1,15},[^,()]{1,15}\)")
_SUM = re.compile(r"(?:^|[=,;:。→]|[\u4e00-\u9fff])[+-]?\d+(?:\.\d+)?(?:[+-]\d+(?:\.\d+)?)+"
                  r"=[+-]?\d+(?:\.\d+)?(?=$|[=,;。→]|[\u4e00-\u9fff])")
_CUBE = re.compile(r"∛|\(3\)√|立方根|开立方")


def positive(text):
    return not re.search("不得|不能|不可(?!能)|不应|错误|禁止|无需|不允许|不接受|未见|未写|仅有答案", text)


def _normalized(text):
    text = unicodedata.normalize("NFKC", text.replace("²", "^2")).replace("−", "-")
    text = re.sub(r"[\s$]|\\(?:left|right|quad|,)", "", text)
    return text.replace(r"\sqrt[3]", "∛").replace(r"\sqrt", "√")


def segment_equation(text):
    for result, left, sign, right in _SEGMENTS.findall(text):
        # 相加时结果是整段，相减时被减数是整段。三段须有三个端点且各出现两次。
        whole, a, b = (result, left, right) if sign == "+" else (left, result, right)
        if len(set(a)) == len(set(b)) == len(set(whole)) == 2 and set(a) ^ set(b) == set(whole):
            return True
    return False


def _like_roots(text):
    for expression in re.split(r"[=,;。\n]", text):
        roots = re.findall(r"√\(?\{?(\d+)", expression)
        if len(roots) > len(set(roots)) and re.search(r"[+-]", expression):
            return True
    return False


def geometry_work(text):
    """由长度、位置等条件推导坐标。单写点、横纵值或令轴上坐标为零均不够。"""
    text = _normalized(text)
    condition = _GEOMETRIC.search(text)
    return bool(condition and _COORDINATE.search(text, condition.start())
                and re.search(r"[A-Z]{2}(?:\^?2)?[=为]|[xy]=|[长距为=]\d|[+-]?\d+[+\-×/]\d+", text))


def coordinate_action(text):
    """动作短名要说明方向。“坐标”本身不能指认读点或推导。"""
    if not re.search(r"坐标|读点|描点|横纵|纵横", text):
        return None
    if re.search(r"坐标.{0,4}(?:求|算|推|确定).{0,4}(?:距离|长度|边长|面积|几何)", text):
        return None
    derive = re.search(r"几何|折叠|翻折|投影|等腰|等距|边长|距离|垂足|勾股|长度|直角三角形", text)
    read = re.search(r"读点|读[取出]?.{0,5}坐标|描点|横纵|纵横|有序数对|坐标顺序", text)
    if derive and read:
        return ""
    if derive:
        return GEOMETRY
    return READ_POINT if read else None


def observed_work(key, ink):
    """核对本步笔迹是否展示这个动作。这里不使用判定点、解题依据或参考答案。"""
    text = _normalized(ink)
    if re.search("未写|未见|仅有答案|仅有结果|无法判断|沿用前|抄题|猜测|存疑", text):
        return False
    if key == GEOMETRY:
        return geometry_work(text)
    if key == SEGMENT:
        return segment_equation(text)
    if key == RATIONALIZE:
        text = re.sub(r"√\{(\d+)\}", r"√\1", text)
        return bool("√" in text and re.search(
            r"(?:分子分母同乘|/[\(\{]?√|\\frac\{[^}]+\}\{√|√\(\d+/).{1,60}=", text))
    if key == TOTAL:
        return bool(_SUM.search(text))
    if key == CUBE:
        return bool(_CUBE.search(text) and "=" in text)
    if key == ABSOLUTE:
        return bool(re.search(r"\|[^|]+\|=[^|=]+", text) and re.search(r"[<>]=?0|为[正负]|相反数", text))
    if key == RADICALS:
        return _like_roots(text) and "=" in text
    if key == TRANSFER:
        if "=" in text and re.search("均等于|都等于|同等于", text):
            return True
        # 两个独立的勾股等式不构成传递。须有共用的式子和进一步的等式。
        if text.count("=") < 3:
            return False
        terms = re.findall(r"[A-Za-z0-9^+*/()-]+", text)
        return len(set(terms)) < len(terms) and bool(re.search("所以|故|代换|传递|∴|⇒|即", text))
    return False


def supports_link(key, text):
    """只检查一个已关联判定点的正向描述，不拼接不同判定点的线索。"""
    if key not in {SEGMENT, ABSOLUTE, CUBE, RADICALS, RATIONALIZE, TOTAL, GEOMETRY, TRANSFER}:
        return False
    text = _normalized(text)
    if key == SEGMENT:
        return segment_equation(text) or bool(re.search("线段[的和加相之]*[和差减]|共线.{0,15}相加", text))
    if key == ABSOLUTE:
        return bool(re.search(r"\|[^|]+\||绝对值", text) and re.search(r"[<>]=?0|负数|正数|相反数|判号", text))
    if key == CUBE:
        return bool(_CUBE.search(text))
    if key == RADICALS:
        return _like_roots(text) or "同类根式" in text
    if key == RATIONALIZE:
        return "分母有理化" in text or "分子分母同乘" in text and "√" in text
    if key == TOTAL:
        return bool(_SUM.search(text) and ("√" in text or "代入" in text or "分项" in text))
    if key == GEOMETRY:
        return bool(_GEOMETRIC.search(text) and _COORDINATE.search(text))
    return "等量代换" in text or "等量传递" in text


def point_basis(point):
    return "\n".join(s for name in ("target", "observable_evidence", "answer_anchor", "justification")
                     if isinstance(s := point.get(name), str) and positive(s))


def rationalization_source(point, covered_points):
    """旧配置把有理化挂到合并末值时，仅接受同一原分段内已覆盖的唯一前置变形。"""
    deps = point.get("depends_on") or ()
    if len(deps) != 1 or not re.search("合并|汇总|最终结果", str(point.get("target") or "")):
        return None
    previous = covered_points.get(deps[0])
    if not previous or supports_link(RATIONALIZE, point_basis(point)):
        return None
    basis = point_basis(previous)
    if supports_link(RATIONALIZE, basis) and re.search(r"√|\\sqrt", basis):
        return deps[0]
    return None
