"""隔离对照专用。每个小问单独计数，原始动作名、步骤号和笔迹不进入快照。"""

import re
from collections import Counter


class OperationDiagnostics:
    def __init__(self, originals, plan, part):
        self._outcomes = {}
        self._resolved = {}
        self._counts = Counter()
        choices = plan.choices_for(part) if plan else {}
        self._counts["offered"] = len({key for key, _ in choices.values()})
        self._counts["added"] = int(bool(plan and plan.extra_part and plan.extra_part == part))
        for pos, raw in enumerate(originals if isinstance(originals, list) else ()):
            if not isinstance(raw, dict) or not isinstance(raw.get("ops"), list):
                continue
            for i, code in enumerate(raw["ops"]):
                if not isinstance(code, str) or not code.lstrip().startswith("错"):
                    continue
                if raw.get("carried_error_from") or raw.get("achievement") != "none":
                    self._counts["carried" if raw.get("carried_error_from") else "not_lost"] += 1
                    continue
                self._outcomes[pos, i] = "limit" if i >= 12 else "missing_evidence"
                action = code.strip()[1:].lstrip(":： ").strip()
                if re.fullmatch(r"[a-zA-Z]\d*", action):
                    self._counts["coded"] += 1
                if action in choices:
                    self._counts["in_scope"] += 1

    def mark(self, pos, i, reason, key=None, aspect=None):
        if (pos, i) in self._outcomes:
            self._outcomes[pos, i] = reason
            if key:
                self._resolved[pos, i] = key, aspect

    def snapshot(self, steps, *, skip=None):
        # 以最终归并结果为准。同一动作重复提名不多计，矛盾时不报采信。
        independent = set()
        for step in steps:
            for field in ("operation_checks", "aspect_checks"):
                for check in step.get(field, ()):
                    if check["state"] == "independent":
                        independent.add((check["stable_key"], check.get("aspect")))
        outcomes, seen = Counter(), set()
        for pos, reason in self._outcomes.items():
            if skip:
                reason = skip
            elif pos in self._resolved:
                action = self._resolved[pos]
                if action not in independent:
                    reason = "conflict"
                elif action in seen:
                    reason = "duplicate"
                else:
                    reason = "aspect_only" if action[1] else "accepted"
                    seen.add(action)
            outcomes[reason] += 1
        return {
            "skip": skip,
            **{k: self._counts[k] for k in ("offered", "added", "coded", "in_scope", "carried", "not_lost")},
            "proposed": len(self._outcomes), "outcomes": dict(outcomes),
            "local_only": sum(not aspect for _, aspect in independent - seen),
        }
