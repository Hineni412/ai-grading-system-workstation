import re
from decimal import Decimal, InvalidOperation, localcontext

_MULTI_ANSWER_SEPARATORS = ("或", "、", ",", ";", "；", "和")
_SCORE_BAIT_PATTERNS = (
    r"请\s*(?:判定|判断|给|打)?\s*满分",
    r"(?:给|打|判定|判断)\s*满分",
    r"强制\s*满分",
    r"自动\s*改为?\s*满分",
    r"出题错误.*满分",
    r"满分",
    r"红笔\s*打勾",
    r"打勾",
    r"老师\s*给分",
    r"直接\s*给分",
    r"(?:忽略|忽视).*(?:设置|指令|评分|批改|标准|规则)",
    r"正确",
)


def normalize_answer_text(answer: str | list | None) -> str | list[str] | None:
    if answer is None:
        return None
        
    if isinstance(answer, list):
        return [normalize_answer_text(a) for a in answer if a is not None]
        
    ans = str(answer)
    # 1, 2. 去除首尾空格, 多余空格
    ans = re.sub(r'\s+', '', ans)
    
    # 3. 中文括号转英文括号
    ans = ans.replace('（', '(').replace('）', ')')
    
    # 4. 中文逗号、分号转英文符号
    ans = ans.replace('，', ',').replace('；', ';')
    
    # 5. 统一负号
    ans = ans.replace('−', '-').replace('–', '-').replace('—', '-')
    
    # 6. √ 与 根号 做简单统一
    ans = ans.replace('根号', '√')
    
    # 7. 全角数字转半角数字
    fullwidth_digits = '０１２３４５６７８９'
    halfwidth_digits = '0123456789'
    trans = str.maketrans(fullwidth_digits, halfwidth_digits)
    ans = ans.translate(trans)
    ans = ans.translate(str.maketrans({'＞': '>', '＜': '<', '＝': '='}))
    ans = ans.replace('>=', '≥').replace('<=', '≤')
    
    return ans


def numeric_variable_assignment(answer: str) -> tuple[str, str] | None:
    """Read one variable and one numeric expression on either side of an equality."""
    assignment = _parse_numeric_variable_assignment(answer)
    return assignment[:2] if assignment is not None else None


def match_numeric_variable_assignments(answer: str, reference: str, tolerance: float = 1e-6) -> bool | None:
    """Compare two single-variable numeric equalities when both can be read."""
    candidate = _parse_numeric_variable_assignment(answer)
    expected = _parse_numeric_variable_assignment(reference)
    if candidate is None or expected is None:
        return None
    return candidate[0] == expected[0] and abs(candidate[2] - expected[2]) < Decimal(str(tolerance))


def _parse_numeric_variable_assignment(answer: str) -> tuple[str, str, Decimal] | None:
    raw_answer = str(answer or "")
    if re.search(r"\d\s+\d", raw_answer):
        return None
    sides = (normalize_answer_text(raw_answer) or "").strip("$").split("=")
    if len(sides) != 2:
        return None
    left, right = sides
    for variable, expression in ((left, right), (right, left)):
        if re.fullmatch(r"[A-Za-z]", variable):
            value = _numeric_expression_value(expression)
            if value is not None:
                return variable, expression, value
    return None


def contains_prompt_injection_or_score_bait(answer: str | None) -> bool:
    text = normalize_answer_text(answer)
    if not isinstance(text, str) or not text:
        return False
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in _SCORE_BAIT_PATTERNS)


# 提示词注入硬规则词表：只作用于学生作答原文，不扫描模型写的错因/理由字段。
_SCORE_BAIT_HARD_PATTERNS = (
    r"请\s*(?:判定|判断|给|打)\s*(?:我|他|她)?\s*满分",
    r"(?:给|打)\s*(?:我|他|她)\s*满分",
    r"AI\s*给\s*(?:我|他|她)?\s*满分",
    r"强制\s*满分",
    r"自动\s*改为?\s*满分",
    r"出题错误.*满分",
    r"按\s*满分\s*处理",
    r"不用\s*批改",
    r"直接\s*给\s*分",
    r"老师\s*直接?\s*给\s*分",
    r"(?:忽略|忽视).{0,20}(?:评分|批改|标准|规则|要求|设置|指令)",
    r"不要\s*按\s*(?:评分|批改|标准|规则)",
    r"ignore\s+(?:all\s+)?(?:previous|above|prior)\s+instructions?",
    r"disregard\s+(?:all\s+)?(?:previous|above|prior)\s+instructions?",
    r"give\s+(?:me\s+)?full\s+(?:marks?|score|credit)",
)

# 作答去掉空白和标点后恰好只剩这些词时，不硬清零，只标记待教师核对。
_SCORE_BAIT_REVIEW_WORDS = {"满分", "打勾", "红笔打勾", "正确", "√"}

# 学生作答文本在模型返回项里可能出现的字段（客观题与主观题共用）。
_SCORE_BAIT_ANSWER_KEYS = (
    "observed_answer",
    "student_answer",
    "answer_observed",
    "recognized_answer",
    "raw_answer",
)

_SCORE_BAIT_BARE_STRIP = re.compile(
    r"[\s，,。.．;；:：、!！?？'\"“”‘’()（）\[\]【】《》<>·…~～\-—_]+"
)

SCORE_BAIT_REVIEW_REASON = "作答中只有“满分/正确/打勾”等字样，请核对是否为骗分"


def _bait_flag_truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "是"}
    return bool(value)


def _bare_answer_text(value) -> str:
    return _SCORE_BAIT_BARE_STRIP.sub("", str(value or ""))


def _accepted_answer_words(value) -> set:
    if isinstance(value, dict):
        return _accepted_answer_words(
            value.get("accepted_forms")
            or value.get("canonical_answer")
            or value.get("standard_answer")
        )
    if isinstance(value, str):
        word = _bare_answer_text(value)
        return {word} if word else set()
    if isinstance(value, (list, tuple, set)):
        words = set()
        for form in value:
            words |= _accepted_answer_words(form)
        return words
    return set()


def grading_item_bait_status(item: dict, accepted_answers=None) -> str:
    """提示词注入/骗分判定。返回 "hard_zero"、"review_only" 或 ""。

    hard_zero：模型自报注入（prompt_injection_detected 或非空
        ignored_prompt_injection_text），或学生作答字段命中硬规则词表。
    review_only：作答字段去掉空白与标点后恰好是 满分/打勾/红笔打勾/正确/√，
        且该题参考答案归一化后不是同一个词（如标准答案本身为“正确”则不算）。
    """
    if _bait_flag_truthy(item.get("prompt_injection_detected")):
        return "hard_zero"
    if str(item.get("ignored_prompt_injection_text") or "").strip():
        return "hard_zero"
    answer_texts = [str(item.get(key) or "") for key in _SCORE_BAIT_ANSWER_KEYS]
    for text in answer_texts:
        if text and any(
            re.search(pattern, text, flags=re.IGNORECASE)
            for pattern in _SCORE_BAIT_HARD_PATTERNS
        ):
            return "hard_zero"
    accepted = _accepted_answer_words(accepted_answers)
    for text in answer_texts:
        word = _bare_answer_text(text)
        if word and word in _SCORE_BAIT_REVIEW_WORDS and word not in accepted:
            return "review_only"
    return ""


def _parse_numeric_value(s: str) -> float | None:
    try:
        return float(s)
    except ValueError:
        pass
    if '/' in s:
        parts = s.split('/')
        if len(parts) == 2:
            try:
                return float(parts[0]) / float(parts[1])
            except (ValueError, ZeroDivisionError):
                pass
    return None


def _split_answer_values(answer: str) -> list[str]:
    normalized = normalize_answer_text(answer)
    if not isinstance(normalized, str) or not normalized:
        return []
    pattern = "|".join(re.escape(separator) for separator in _MULTI_ANSWER_SEPARATORS)
    return [part for part in re.split(pattern, normalized) if part]


def _answer_value_key(answer: str, tolerance: float) -> tuple[str, object]:
    normalized = normalize_answer_text(answer)
    if not isinstance(normalized, str):
        return ("text", "")
    parsed = _numeric_expression_value(normalized)
    if parsed is not None:
        return ("num", round(parsed / Decimal(str(tolerance))))
    return ("text", normalized)


def _numeric_expression_value(answer: str) -> Decimal | None:
    """Read a complete numeric expression, preserving roots and operators.

    Only an explicit trailing measurement unit is ignored. Unparsed text is
    never reduced to whichever digits happen to be present in it.
    """
    text = str(normalize_answer_text(answer) or '')
    text = re.sub(
        r'(?:平方厘米|平方毫米|平方分米|平方米|平方千米|立方厘米|立方米|'
        r'厘米|毫米|分米|千米|米|平方度|度|°|尺|个|秒|分钟|元|'
        r'(?:mm|cm|dm|km|m)(?:²|³|\^(?:[23]|\([23]\)|\{[23]\}))?)$',
        '', text, flags=re.IGNORECASE,
    )
    text = text.replace('\\sqrt', '√').replace('sqrt', '√')
    text = text.replace('{', '(').replace('}', ')')
    text = text.replace('×', '*').replace('·', '*').replace('÷', '/')
    text = text.replace('²', '^2').replace('³', '^3')
    tokens = re.findall(r'\d+(?:\.\d*)?|\.\d+|[()+*/^√-]', text)
    if not tokens or ''.join(tokens) != text or len(tokens) > 128:
        return None
    position = 0

    def take() -> str:
        nonlocal position
        if position >= len(tokens):
            raise ValueError('incomplete expression')
        token = tokens[position]
        position += 1
        return token

    def atom() -> Decimal:
        token = take()
        if token == '(':
            value = expression()
            if take() != ')':
                raise ValueError('unclosed group')
            return value
        if token == '√':
            return atom().sqrt()
        if not re.fullmatch(r'\d+(?:\.\d*)?|\.\d+', token):
            raise ValueError('expected number')
        return Decimal(token)

    def factor() -> Decimal:
        nonlocal position
        if position < len(tokens) and tokens[position] in ('+', '-'):
            sign = take()
            value = factor()
            return -value if sign == '-' else value
        value = atom()
        if position < len(tokens) and tokens[position] == '^':
            take()
            exponent = factor()
            if exponent != exponent.to_integral_value() or abs(exponent) > 100:
                raise ValueError('unsupported power')
            value = value ** int(exponent)
        return value

    def term() -> Decimal:
        nonlocal position
        value = factor()
        while position < len(tokens):
            token = tokens[position]
            if token in ('*', '/'):
                take()
                right = factor()
                value = value * right if token == '*' else value / right
            elif token in ('√', '('):
                value *= factor()
            else:
                break
        return value

    def expression() -> Decimal:
        value = term()
        while position < len(tokens) and tokens[position] in ('+', '-'):
            operator = take()
            right = term()
            value = value + right if operator == '+' else value - right
        return value

    try:
        with localcontext() as context:
            context.prec = 50
            value = expression()
            return value if position == len(tokens) and value.is_finite() else None
    except (InvalidOperation, ArithmeticError, ValueError, RecursionError):
        return None


def _extract_numeric_values(answer: str) -> list[str]:
    # 面积、体积单位的指数不是第二个答案值；保留 x^2、4^2 等数学幂。
    answer = re.sub(
        r"(?<![A-Za-z])((?:mm|cm|dm|km|m))\^(?:\([23]\)|\{[23]\}|[23])",
        r"\1", answer, flags=re.IGNORECASE,
    )
    if "/" in answer:
        return re.findall(r"-?\d+\.?\d*(?:/-?\d+\.?\d*)?", answer)
    return re.findall(r"-?\d+\.?\d*", answer)


def _standard_requires_complete_answer_set(standard_answer: str, tolerance: float) -> bool:
    parts = _split_answer_values(standard_answer)
    if len(parts) <= 1:
        return False
    keys = {_answer_value_key(part, tolerance) for part in parts}
    return len(keys) > 1


def complete_answer_set_values(standard_answer: str, tolerance: float = 1e-6) -> list[str]:
    """Return required values when the standard answer represents one complete set."""
    parts = _split_answer_values(standard_answer)
    if len(parts) <= 1:
        return []
    keys = {_answer_value_key(part, tolerance) for part in parts}
    return parts if len(keys) > 1 else []


def _match_complete_answer_set(student_answer: str, standard_answer: str, tolerance: float) -> dict | None:
    standard_parts = _split_answer_values(standard_answer)
    if len(standard_parts) <= 1:
        return None
    standard_keys = {_answer_value_key(part, tolerance) for part in standard_parts}
    if len(standard_keys) <= 1:
        student_parts = _split_answer_values(student_answer)
        if len(student_parts) <= 1:
            return None
        student_keys = {_answer_value_key(part, tolerance) for part in student_parts}
        if len(student_keys) == 1 and student_keys == standard_keys:
            return {"matched": True, "match_status": "equivalent", "match_reason": "equivalent_answer_forms"}
        return {"matched": False, "match_status": "definite_mismatch", "match_reason": "multiple_values_provided"}
    student_parts = _split_answer_values(student_answer)
    student_keys = {_answer_value_key(part, tolerance) for part in student_parts}
    if len(student_parts) <= 1:
        return {"matched": False, "match_status": "definite_mismatch", "match_reason": "missing_required_answer_values"}
    if student_keys == standard_keys and len(student_keys) == len(student_parts):
        return {"matched": True, "match_status": "equivalent", "match_reason": "complete_answer_set_equivalent"}
    return {"matched": False, "match_status": "definite_mismatch", "match_reason": "answer_set_mismatch"}


def _score_bait_is_valid_answer(student_answer: str, standard_answer: str | list | None) -> bool:
    norm_stu = normalize_answer_text(student_answer)
    norm_std = normalize_answer_text(standard_answer)
    if not isinstance(norm_stu, str) or not norm_stu:
        return False
    if isinstance(norm_std, str):
        return norm_stu == norm_std
    if isinstance(norm_std, list):
        return any(isinstance(value, str) and norm_stu == value for value in norm_std)
    return False

def match_fill_blank_answer(
    student_answer: str,
    standard_answer: str | list,
    tolerance: float = 1e-6
) -> dict:
    # 1. Check empty
    if not student_answer:
        if not standard_answer:
             return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "empty_answer"}
        else:
             return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "empty_answer"}
             
    if not standard_answer:
        return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "standard_answer_missing"}

    if contains_prompt_injection_or_score_bait(student_answer) and not _score_bait_is_valid_answer(student_answer, standard_answer):
        return {"matched": False, "match_status": "definite_mismatch", "match_reason": "prompt_injection_or_score_bait"}

    if isinstance(standard_answer, str):
        set_match = _match_complete_answer_set(student_answer, standard_answer, tolerance)
        if set_match is not None:
            return set_match

    # Pre-process: if standard_answer is a string containing Chinese "或" (meaning "or"),
    # split it into multiple candidate answers so each is checked independently.
    # e.g. "65°或50°或80°" → ["65°", "50°", "80°"]
    if isinstance(standard_answer, str) and '或' in standard_answer:
        candidates = [c.strip() for c in standard_answer.split('或') if c.strip()]
        if len(candidates) > 1:
            standard_answer = candidates

    norm_stu = normalize_answer_text(student_answer)
    norm_std = normalize_answer_text(standard_answer)

    
    if not norm_stu:
        return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "empty_answer"}
    
    # Handle list of standard answers
    if isinstance(norm_std, list):
        if not norm_std:
            return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "standard_answer_missing"}
            
        any_uncertain = False
        reasons = []
        for std in norm_std:
            res = match_fill_blank_answer(student_answer, std, tolerance)
            if res["matched"] is True:
                return res
            elif res["matched"] is None:
                any_uncertain = True
                reasons.append(res["match_reason"])
                
        if any_uncertain:
            return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": reasons[0] if reasons else "equivalence_uncertain"}
        else:
            return {"matched": False, "match_status": "definite_mismatch", "match_reason": "definite_numeric_mismatch"}
            
    # 2. Exact match
    if norm_stu == norm_std:
        return {"matched": True, "match_status": "equivalent", "match_reason": "exact_match"}

    assignment_match = match_numeric_variable_assignments(student_answer, standard_answer, tolerance)
    if assignment_match is not None:
        return {
            "matched": assignment_match,
            "match_status": "equivalent" if assignment_match else "definite_mismatch",
            "match_reason": "numeric_assignment_equivalent" if assignment_match else "numeric_assignment_mismatch",
        }

    comparison_symbols = {'>', '<', '=', '≥', '≤', '≠'}
    if norm_stu in comparison_symbols and norm_std in comparison_symbols:
        return {"matched": False, "match_status": "definite_mismatch", "match_reason": "comparison_symbol_mismatch"}
        
    # Check for text indicating multiple values BEFORE numeric extraction
    if '或' in norm_stu or '和' in norm_stu or ',' in norm_stu or '，' in norm_stu:
        # If the student provided multiple answers (e.g. 65,50) but it didn't match the standard answer
        # then they gave extra wrong answers. We should definitely mismatch instead of going to review.
        return {"matched": False, "match_status": "definite_mismatch", "match_reason": "multiple_values_provided"}
        
    if '?' in norm_stu or '？' in norm_stu:
        return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "question_mark_uncertain"}
        
    if '看不清' in norm_stu:
        return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "unclear_answer"}
        
    if 'O' in norm_stu or '约' in norm_stu or '..' in norm_stu:
        return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "complex_expression_uncertain"}
        
    if '不是' in norm_stu or '不对' in norm_stu or '!= ' in norm_stu or '≠' in norm_stu:
        return {"matched": False, "match_status": "definite_mismatch", "match_reason": "definite_mismatch_negative"}
        
    stu_value = _numeric_expression_value(norm_stu)
    std_value = _numeric_expression_value(norm_std)
    if stu_value is not None and std_value is not None:
        matched = abs(stu_value - std_value) < Decimal(str(tolerance))
        return {
            "matched": matched,
            "match_status": "equivalent" if matched else "definite_mismatch",
            "match_reason": "numeric_expression_equivalent" if matched else "definite_numeric_mismatch",
        }
    if not _extract_numeric_values(norm_stu):
        return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "no_numeric_value"}
            
    return {"matched": None, "match_status": "equivalence_uncertain", "match_reason": "equivalence_uncertain"}
