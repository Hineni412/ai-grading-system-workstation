"""固定结果的重复说明。仅识别完整短句，不从解释中抽取或推断正确答案。"""
from __future__ import annotations

import re
import unicodedata


def repeats_choice(text: str, answer: str, *, excluded: bool = False) -> bool:
    if not re.fullmatch(r"[A-F]", answer):
        return False
    text = "".join(unicodedata.normalize("NFKC", text).split())
    if excluded:
        # 反例中出现正确项可能是规则冲突，必须保留给教师核对。
        options = re.fullmatch(r"(?:不接受|作答为|选择?|选项)?([A-F](?:[,、或][A-F])*)[。.]?", text)
        return bool(options and answer not in options[1])
    choice = re.fullmatch(r"(?:作答为?|答案为?)?(?:仅|只)?(?:选择?|选出)?(?:选项)?([A-F])[。.]?", text)
    return bool(choice and choice[1] == answer)


def repeats_numeric_equivalence(text: str, answer: str) -> bool:
    if not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", answer):
        return False
    match = re.fullmatch(
        r"与(-?[0-9]+(?:\.[0-9]+)?)(?:数值)?相等的(?:数值)?写法均可(?:接受)?(?:，不要求书写过程)?。?",
        text.strip(),
    )
    return bool(match and match[1] == answer)
