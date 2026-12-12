"""The deterministic semester-wide hierarchical mastery model (numpy only)."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import astuple, dataclass
from datetime import datetime, timedelta, timezone
from functools import cached_property

CHINA = timezone(timedelta(hours=8))
LEGACY_REFERENCE_DIFFICULTY = 3.1
LEGACY_MASTERY_FORMULA_VERSION = "mastery-v3-hierarchical-logistic-local-neutral-v1"
TIER_LABELS = {"stable": "较稳定", "unsteady": "还不稳", "weak": "明显薄弱", "insufficient": "证据不足"}


@dataclass(frozen=True)
class MasteryParameters:
    formula_version: str = "mastery-v4-representative-difficulty-evidence-tiers"
    sigma_theta: float = 1.0
    sigma_kc: float = 1.5
    sigma_section: float = 0.75
    sigma_chapter: float = 0.75
    sigma_item: float = 1.0
    reference_difficulty: float = LEGACY_REFERENCE_DIFFICULTY
    tau_theta: float = 0.0
    tau_kc: float = 0.0
    slip: float = 0.0
    stable_threshold: float = 0.75
    weak_threshold: float = 0.60
    confidence: float = 0.80
    conflict_discount: float = 0.4
    confirmed_success_discount: float = 0.05

    def __post_init__(self):
        if any(v <= 0 for v in (self.sigma_theta, self.sigma_kc, self.sigma_section, self.sigma_chapter, self.sigma_item)):
            raise ValueError("mastery prior deviations must be positive")
        if self.tau_theta < 0 or self.tau_kc < 0 or not 0 <= self.slip < 1 - self.stable_threshold:
            raise ValueError("invalid mastery time/slip parameters")
        if not 0 < self.conflict_discount <= 1:
            raise ValueError("conflict_discount must be in (0, 1]")
        if not 0 < self.confirmed_success_discount <= 1:
            raise ValueError("confirmed_success_discount must be in (0, 1]")

    @cached_property
    def version(self):
        return json.dumps(astuple(self), separators=(",", ":"))

    @cached_property
    def fit_parameters(self):
        return astuple(self)

    @property
    def varies_by_week(self) -> bool:
        return self.tau_theta > 0 or self.tau_kc > 0

    def prediction_week(self, as_of: datetime) -> int | None:
        """The requested week matters to a prediction only with time variation."""
        return week_of(as_of) if self.varies_by_week else None


def week_of(value: datetime) -> int:
    day = value.astimezone(CHINA).date()
    return (day.toordinal() - day.weekday()) // 7


def lineage(node, parent):
    result = [node]
    while parent.get(result[-1]) and parent[result[-1]] not in result:
        result.append(parent[result[-1]])
    return result


def method_observations(observations):
    """Select method evidence without rewriting the original point outcomes.

    An activity made apparently perfect by removing a local failure is neutral:
    it neither discounts earlier successes nor confirms/discards earlier errors.
    The projection is idempotent for prepared, exam and published-training inputs.
    """
    neutral, failures, kept = set(), set(), []
    def identity(o, key):
        return (o["student"], key, str(o["activity"]), o.get("occurred_at", o.get("week")))
    for o in observations:
        for key in o.get("neutral_targets", ()):
            neutral.add(identity(o, key))
        if o.get("learning_impact") == "local" and o["y"] < 1:
            neutral.update(identity(o, key) for key in o["links"])
            continue
        kept.append(o)
        if o["y"] < 1:
            failures.update(identity(o, key) for key in o["links"])
    result = []
    neutral -= failures
    for o in kept:
        keys = sorted(key for key in o["links"] if identity(o, key) in neutral)
        if keys or o.get("neutral_targets"):
            o = {**o, "neutral_targets": keys}
        result.append(o)
    return result


def _conflict_weights(observations, discount, *, confirmed_success_discount):
    if all(isinstance(o.get("occurred_at"), datetime) for o in observations):
        def order_key(o):
            return (o["occurred_at"], str(o["activity"]))
    else:
        def order_key(o):
            return (o["week"], str(o["activity"]))
    activities = defaultdict(dict)
    neutral = set()
    for o in observations:
        current = order_key(o)
        for key in o["links"]:
            by_activity = activities[o["student"], key]
            by_activity[current] = by_activity.get(current, True) and o["y"] == 1
            if key in o.get("neutral_targets", ()):
                neutral.add((o["student"], key, current))
    later_counts = {}
    for key, by_activity in activities.items():
        successful = failed = 0
        confirmed = newer_successful = False
        counts = {}
        for activity in sorted(by_activity, reverse=True):
            counts[activity] = (successful, failed, confirmed)
            full = by_activity[activity]
            if full and (key[0], key[1], activity) in neutral:
                continue
            if full:
                successful += 1
                # Later errors do not resurrect previously discounted failures.
                confirmed = confirmed or newer_successful
            else:
                failed += 1
            newer_successful = full
        later_counts[key] = counts
    weights = []
    for o in observations:
        current, own = order_key(o), o["y"] == 1
        weight = 0.0
        for key, share in o["links"].items():
            successful, failed, confirmed = later_counts[o["student"], key][current]
            if own:
                factor = discount ** failed
            elif confirmed:
                factor = discount * confirmed_success_discount ** (successful - 1)
            else:
                factor = discount ** successful
            weight += share * factor
        weights.append(weight)
    return weights


def build_exam_observations(rows, resolver, session_times):
    """Consume the integration layer's eligible, teacher-authoritative projection."""
    observations = {}
    resolved_keys = {}
    times = {}

    def target_keys(value):
        text = str(value or "")
        if text not in resolved_keys:
            resolved_keys[text] = tuple(target.stable_key for target in resolver.resolve(text))
        return resolved_keys[text]

    def add(item, y, links, learning_impact=None):
        total = sum(links.values())
        if total <= 0:
            return
        identity = (student, item)
        observations[identity] = dict(student=student, item=item, qkey=(session, question),
            activity=("exam", session), session=session, source="exam", occurred_at=occurred,
            week=week, d=difficulty, observed_difficulty=difficulty if assessment.get("part_difficulty") else None,
            y=min(max(float(y), 0), 1),
            links={k: v / total for k, v in sorted(links.items())},
            **({"learning_impact": learning_impact} if learning_impact in {"local", "method", "unknown"} else {}))

    for row in rows:
        assessment = row.get("assessment") or {}
        session_id = int(row.get("session_id") or 0)
        if assessment.get("eligible") is False:
            continue
        if session_id not in times:
            occurred = session_times.get(session_id) or session_times.get(str(session_id))
            if occurred is None:
                times[session_id] = None
            else:
                if isinstance(occurred, str):
                    occurred = datetime.fromisoformat(occurred.replace("Z", "+00:00"))
                if occurred.tzinfo is None:
                    occurred = occurred.replace(tzinfo=CHINA)
                times[session_id] = occurred, week_of(occurred)
        if times[session_id] is None:
            continue
        occurred, week = times[session_id]
        session, student, question = int(row["session_id"]), str(row["student_id"]), str(row["question_id"])
        difficulty = float(assessment.get("part_difficulty") or 5.5)
        points = row.get("point_observations")
        if isinstance(points, list) and points:
            by_point = defaultdict(list)
            for point in points:
                by_point[point["point_id"]].append(point)
            for point_id, linked in by_point.items():
                links = defaultdict(float)
                for point in linked:
                    for key in target_keys(point["stable_key"]):
                        links[key] += float(point["weight"])
                add((session, question, point_id), linked[0]["achieved"], links, linked[0].get("learning_impact"))
            continue
        if assessment.get("point_observations_available"):
            # Available-but-inapplicable points are not missing point data.
            continue
        score, full = row.get("score_awarded"), row.get("full_score")
        if score is None or full is None or float(full) <= 0:
            continue
        contributions = row.get("target_contributions")
        if contributions:
            for key, (part_score, part_full) in contributions.items():
                if float(part_full) <= 0:
                    continue
                for target in target_keys(key):
                    add((session, question, "t:" + target), part_score / part_full, {target: 1})
            continue
        targets = {t for k in (row.get("question_tags") or {}).get("knowledge_point", []) for t in target_keys(k)}
        add((session, question), float(score) / float(full), {t: 1 for t in targets})
    return list(observations.values())


def sigmoid(value):
    if not isinstance(value, (int, float)):
        import numpy as np

        if not isinstance(value, np.floating):
            return 1 / (1 + np.exp(-np.clip(value, -700, 700)))
    return 1 / (1 + math.exp(-min(max(float(value), -700), 700)))


def classify(mean, sd, parameters=MasteryParameters()):
    """Legacy tier used by the established difficulty and loss filters."""
    def probability_below(threshold):
        q = threshold / (1 - parameters.slip)
        cut = math.log(q / (1 - q))
        if sd <= 1e-12:
            return float(mean < cut)
        return 0.5 * (1 + math.erf((cut - mean) / sd / math.sqrt(2)))
    stable_below = probability_below(parameters.stable_threshold)
    if 1 - stable_below >= parameters.confidence:
        return "stable"
    if probability_below(parameters.weak_threshold) >= parameters.confidence:
        return "weak"
    if stable_below >= parameters.confidence:
        return "unsteady"
    return "insufficient"


def classify_evidence(value, interval_low, reference_difficulty, *, observations, full_correct,
                      failed_activities, correct_streak):
    reference = f"常考难度 {reference_difficulty:.1f}"
    losses = observations - full_correct
    if not observations:
        return "insufficient", f"{reference}，暂无有效作答"
    if not losses:
        if interval_low >= .70 or (observations >= 2 and value >= .80):
            return "stable", f"{reference}，暂未出错，结合整体水平较稳定"
        return "insufficient", f"{reference}，暂未出错，证据还不足以确认稳定"

    evidence = f"{reference}，本学期 {losses} 处失分"
    if correct_streak >= 2:
        if value >= .75:
            return "stable", f"{evidence}，最近连续 {correct_streak} 次活动全对"
        return "unsteady", f"{evidence}，最近连续全对，常考题把握仍不足 75%"
    if losses == 1 and correct_streak == 1 and interval_low >= .75:
        return "stable", f"{evidence}，最近一次活动全对，常考题把握已稳定"

    if failed_activities >= 2 or (losses >= 2 and not correct_streak):
        evidence += "且最近仍错" if not correct_streak else "，尚未连续全对"
        if value < .65 or (full_correct * 2 <= observations and not correct_streak):
            return "weak", evidence
        return "unsteady", evidence
    if value < .55:
        return "weak", f"{evidence}，常考题预计做对率低于 55%"
    if value < .75:
        return "unsteady", f"{evidence}，常考题把握还不稳"
    return "insufficient", f"{evidence}，还需作答确认是否补牢"


def lbfgs(objective, initial, iterations=600, memory=10):
    """Evaluate each trial once; calculate its gradient only when accepted."""
    import numpy as np

    x = initial.copy()
    value, gradient = objective(x)
    grad = gradient()
    history = []
    for _ in range(iterations):
        if np.max(np.abs(grad), initial=0) < 1e-6:
            break
        q, alphas = grad.copy(), []
        for s, y, ys, _scale in reversed(history):
            alpha = (s @ q) / ys
            alphas.append(alpha)
            q -= alpha * y
        if history:
            q *= history[-1][3]
        for (s, y, ys, _scale), alpha in zip(history, reversed(alphas)):
            q += s * (alpha - (y @ q) / ys)
        direction, step = -q, 1.0
        slope = grad @ direction
        if slope >= 0:
            direction, history = -grad, []
            slope = grad @ direction
        for _ in range(40):
            candidate = x + step * direction
            new_value, gradient = objective(candidate)
            if new_value <= value + 1e-4 * step * slope:
                new_grad = gradient()
                break
            step *= 0.5
        else:
            break
        if new_value >= value and step < 1.0:
            break
        s, y = candidate - x, new_grad - grad
        ys = y @ s
        if ys > 1e-12:
            history = (history + [(s, y, ys, (s @ y) / (y @ y))])[-memory:]
        x, value, grad = candidate, new_value, new_grad
    return x


class MasteryModel:
    def __init__(self, parent, parameters=MasteryParameters(), *, ability_only=False, dynamic_nodes=None):
        self.parent = parent
        self.parameters = parameters
        self.ability_only = ability_only
        self.dynamic_nodes = (set(dynamic_nodes) if dynamic_nodes is not None else set(parent)-set(parent.values()))

    def sigma(self, node):
        depth = len(lineage(node, self.parent))
        return (self.parameters.sigma_chapter if depth == 1 else
                self.parameters.sigma_section if depth == 2 else self.parameters.sigma_kc)

    def _param(self, key, create, sigma):
        if key not in self.index and create:
            self.index[key] = len(self.prec)
            self.prec.append(1 / sigma**2)
        return self.index.get(key)

    def _state(self, key, week, create, cache=None):
        identity = key, week
        if cache is not None and identity in cache:
            return cache[identity]
        index = self.index.get(key)
        if index is None and create:
            sigma = self.parameters.sigma_theta if key[0] == "theta" else self.sigma(key[2])
            index = self._param(key, True, sigma)
        indices = [(index, 1.0)] if index is not None else []
        tau = self.parameters.tau_theta if key[0] == "theta" else self.parameters.tau_kc
        dynamic = key[0] == "theta" or key[2] in self.dynamic_nodes
        weeks = self.state_weeks.get(key, ())
        if tau > 0 and dynamic:
            for previous, current in zip(weeks, weeks[1:]):
                if current > week:
                    break
                delta = (*key, "delta", current)
                index = self.index.get(delta)
                if index is None and create:
                    index = self._param(delta, True, tau * math.sqrt(current - previous))
                if index is not None:
                    indices.append((index, 1.0))
        result = indices
        if cache is not None:
            cache[identity] = result
        return result

    def _entries(self, observation, create, *, lineages=None, states=None):
        entries = defaultdict(float)
        student, week = observation["student"], observation["week"]
        for i, c in self._state(("theta", student), week, create, states):
            entries[i] += c
        if not self.ability_only:
            for node, weight in observation["links"].items():
                for ancestor in lineages[node] if lineages is not None else lineage(node, self.parent):
                    for i, c in self._state(("a", student, ancestor), week, create, states):
                        entries[i] += weight * c
        for key, sigma, coefficient in [
            (("e", observation["item"]), self.parameters.sigma_item, -1),
            (("beta0",), 10, -1),
            (("beta1",), 10, -(observation["d"] - 5.5) / 4.5),
        ]:
            index = self._param(key, create, sigma)
            if index is not None:
                entries[index] += coefficient
        if observation.get("source") == "training":
            index = self._param(("gamma",), create, 1)
            if index is not None:
                entries[index] += 1
        return entries

    def fit(self, observations, *, iterations=600, laplace=True):
        import numpy as np

        self.observations = sorted(method_observations(observations), key=lambda o: (o["week"], str(o["activity"]), o["student"], str(o["item"])))
        self.weights = np.asarray(_conflict_weights(
            self.observations, self.parameters.conflict_discount,
            confirmed_success_discount=self.parameters.confirmed_success_discount))
        nodes = dict.fromkeys(node for o in self.observations for node in o["links"])
        lineages = {node: lineage(node, self.parent) for node in nodes}
        self.state_weeks = defaultdict(set)
        for o in self.observations:
            self.state_weeks[("theta", o["student"])].add(o["week"])
            for node in o["links"]:
                for ancestor in lineages[node]:
                    self.state_weeks[("a", o["student"], ancestor)].add(o["week"])
        self.state_weeks = {k: sorted(v) for k, v in self.state_weeks.items()}
        self.index, self.prec = {}, []
        states = {}
        self.rows = [self._entries(o, True, lineages=lineages, states=states) for o in self.observations]
        del states, lineages
        self._param(("beta0",), True, 10)
        self._param(("beta1",), True, 10)
        self.prec = np.array(self.prec)
        self.obs_index = np.array([r for r, row in enumerate(self.rows) for _ in row], dtype=int)
        self.par_index = np.array([i for row in self.rows for i in row], dtype=int)
        self.coef = np.array([c for row in self.rows for c in row.values()])
        self.y = np.array([o["y"] for o in self.observations])
        count = len(self.observations)

        def objective(x, slip):
            eta = np.bincount(self.obs_index, self.coef * x[self.par_index], minlength=count)
            q = sigmoid(eta) if slip else None
            if slip == 0:
                loss = np.sum(self.weights * (np.logaddexp(0, eta) - self.y * eta))
            else:
                p = (1 - slip) * q
                loss = -np.sum(self.weights * (self.y * (math.log1p(-slip) - np.logaddexp(0, -eta)) + (1 - self.y) * np.log1p(-p)))
            def gradient():
                residual = sigmoid(eta) - self.y if slip == 0 else (p - self.y) * (1 - q) / (1 - p)
                grad = np.bincount(self.par_index, self.coef * (self.weights * residual)[self.obs_index], minlength=len(x))
                return grad + self.prec*x
            return loss + 0.5 * np.sum(self.prec * x*x), gradient

        self.x = lbfgs(lambda x: objective(x, 0), np.zeros(len(self.prec)), iterations)
        if self.parameters.slip:
            self.x = lbfgs(lambda x: objective(x, self.parameters.slip), self.x, iterations)
        self.cov = {}
        self._mastery_states = {}
        if laplace:
            self._laplace()
        return self

    def _laplace(self):
        import numpy as np

        values = self.x.tolist()
        local_indices = defaultdict(list)
        by_student = defaultdict(list)
        for key, i in self.index.items():
            if key[0] in ("theta", "a"):
                local_indices[key[1]].append(i)
        for o, row, w in zip(self.observations, self.rows, self.weights):
            by_student[o["student"]].append((o, row, w))
        for student, local in local_indices.items():
            position = {i: j for j, i in enumerate(local)}
            hessian = np.diag(self.prec[local])
            patterns = {}
            coordinates, increments = [], []
            for o, row, w in by_student[student]:
                eta = 0.0
                for i, c in row.items():
                    eta += c * values[i]
                q = float(sigmoid(eta))
                s = self.parameters.slip
                p = (1-s)*q
                curvature = (1-s)*q*(1-q)**2/(1-p) - (p-o["y"])*s*q*(1-q)/(1-p)**2
                pattern = tuple((position[i], c) for i, c in row.items() if i in position)
                if pattern not in patterns:
                    indices, coefficients = zip(*pattern)
                    coefficients = np.asarray(coefficients, dtype=float)
                    columns = np.asarray(indices)
                    coordinates_for_pattern = (columns[:, None] * len(local) + columns).ravel()
                    patterns[pattern] = coordinates_for_pattern, np.outer(coefficients, coefficients).ravel()
                positions, outer = patterns[pattern]
                coordinates.append(positions)
                increments.append(w * curvature * outer)
            if coordinates:
                # add.at keeps each observation's addition order, including
                # the prior already in hessian, without copying a block per row.
                np.add.at(hessian.ravel(), np.concatenate(coordinates), np.concatenate(increments))
            self.cov[student] = position, np.linalg.inv(hessian)

    def mastery(self, student, node, week, *, reference_difficulty=None):
        if reference_difficulty is not None:
            mean, sd = self.mastery(student, node, week)
            shift = self.difficulty_slope * (reference_difficulty - self.parameters.reference_difficulty)
            return mean - shift, sd
        identity = student, node, week
        if identity in self._mastery_states:
            return self._mastery_states[identity]
        # An unobserved node is independent of the fitted parent state. Reuse
        # that state rather than multiplying the same covariance matrix for
        # every unobserved sibling in the semester catalogue.
        if not self.ability_only and ("a", student, node) not in self.index and node in self.parent:
            mean, parent_sd = self.mastery(student, self.parent[node], week)
            result = mean, math.sqrt(parent_sd**2 + self.sigma(node)**2)
            self._mastery_states[identity] = result
            return result
        keys = [("theta", student)]
        if not self.ability_only:
            keys += [("a", student, n) for n in lineage(node, self.parent)]
        mean, variance = 0.0, 0.0
        position, cov = self.cov.get(student, ({}, None))
        import numpy as np

        vector = np.zeros(len(position))
        for key in keys:
            indices = self._state(key, week, False)
            if not indices:
                variance += (self.parameters.sigma_theta if key[0] == "theta" else self.sigma(key[2]))**2
            for i, c in indices:
                mean += c*self.x[i]
                if i in position:
                    vector[position[i]] += c
            tau = self.parameters.tau_theta if key[0] == "theta" else self.parameters.tau_kc
            dynamic = key[0] == "theta" or key[2] in self.dynamic_nodes
            weeks = self.state_weeks.get(key, ())
            if weeks and dynamic and week > weeks[-1]:
                variance += tau**2 * (week-weeks[-1])
        if cov is not None:
            variance += float(vector @ cov @ vector)
        mean -= self.x[self.index[("beta0",)]] + self.x[self.index[("beta1",)]]*(self.parameters.reference_difficulty-5.5)/4.5
        result = mean, math.sqrt(max(variance, 0))
        self._mastery_states[identity] = result
        return result

    @property
    def difficulty_slope(self):
        """Logit change per difficulty level; requires a completed fit."""
        return float(self.x[self.index[("beta1",)]]) / 4.5

    def probability(self, student, node, week, *, reference_difficulty=None):
        mean, _sd = self.mastery(student, node, week, reference_difficulty=reference_difficulty)
        return float((1-self.parameters.slip)*sigmoid(mean))

    def overall_probability(self, student, week, difficulty):
        mean = sum(c * self.x[i] for i, c in self._state(("theta", student), week, False))
        mean -= self.x[self.index[("beta0",)]] + self.difficulty_slope * (difficulty - 5.5)
        return float((1 - self.parameters.slip) * sigmoid(mean))

    def estimate(self, student, node, week, reference_difficulty):
        mean, sd = self.mastery(student, node, week, reference_difficulty=reference_difficulty)
        scale = 1 - self.parameters.slip
        return {"value": float(scale * sigmoid(mean)), "logit_mean": mean, "logit_sd": sd,
                "interval_low": float(scale * sigmoid(mean - 1.2816 * sd)),
                "interval_high": float(scale * sigmoid(mean + 1.2816 * sd))}

    def predict(self, observation):
        eta = sum(c*self.x[i] for i, c in self._entries(observation, False).items())
        return float((1-self.parameters.slip)*sigmoid(eta))
