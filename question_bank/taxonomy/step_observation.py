"""Identify the action actually shown, independently of scores or prerequisite edges."""
from functools import lru_cache
import re

from question_bank.taxonomy.key_step_matching import StepIndex, public_index
from question_bank.taxonomy.linked_operations import GEOMETRY, observed_work


@lru_cache(maxsize=2)
def release_step_index(resolver):
    if resolver is None:
        return public_index()
    labels = {node.stable_key: node.display_name for node in resolver.nodes if node.stable_key.startswith("sk_")}
    return StepIndex(labels) if labels else public_index()


def shows_action(index, key, evidence):
    """An answer, a rubric paraphrase or an inferred missing step is insufficient."""
    text = str(evidence or "").strip()
    if not text or key not in index.names or re.search(
            r"作答体现|评分要求|未(?:写|列|见|展示|给出|作答)|看不清|不确定|无法判断|"
            r"推测|可能|疑似|仅(?:有|写|给出)?(?:结果|答案|结论)|沿用前|跳步", text):
        return False
    if key == GEOMETRY:
        return observed_work(key, text)
    return index.match_action(text, (key,)) == key
