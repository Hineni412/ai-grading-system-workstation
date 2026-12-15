"""Deterministic, bounded whole-paper search. Bit positions never cross a roster boundary."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations, pairwise
from time import perf_counter_ns
from typing import NamedTuple

import numpy as np

from question_bank.recommendation.personalized import (
    _candidate_training_keys,
    _is_written_question,
    _practice_literal,
    _practice_template,
    _reprint_texts,
    paper_similarity_allowed,
    paper_task_duplicates,
)
from question_bank.recommendation.recommendation_engine import normalize_question_text

BEAM_WIDTH = 128
STARTS = 6
PAIR_WIDTH = 48


class Coverage(NamedTuple):
    fit: int = 0
    avoidable: int = 0
    steps: int = 0
    core: int = 0
    stretch: int = 0
    quality: int = 0

    def merge(self, other):
        return Coverage(self.fit | other.fit, self.avoidable | other.avoidable,
                        self.steps | other.steps, self.core | other.core,
                        self.stretch | other.stretch, self.quality + other.quality)

    def counts(self):
        return {"covered_count": self.fit.bit_count(), "avoidable_loss_count": self.avoidable.bit_count(),
                "step_count": self.steps.bit_count(), "core_count": self.core.bit_count(),
                "buffer_count": (self.fit & ~self.core).bit_count()}


def _rank(c, mode):
    t, v, h = c.fit.bit_count(), c.avoidable.bit_count(), c.steps.bit_count()
    if mode == "reduce_loss":
        return v, t, h, c.quality
    if mode == "stretch":
        return c.stretch.bit_count(), t, v, h, c.quality
    if mode == "balanced":
        return t, v, h, c.quality
    return t, h, v, c.quality


def _protected(results):
    # M is the best feasible total found. Never spend a place just for quality.
    anchor = max(results, key=lambda row: _rank(row[1], "consolidate"))
    t, h, v, _ = _rank(anchor[1], "consolidate")
    better = [row for row in results if row[1].fit.bit_count() >= t - 1
              and row[1].steps.bit_count() >= h and row[1].avoidable.bit_count() > v]
    return max(better, key=lambda row: _rank(row[1], "reduce_loss"), default=anchor)


def _members(bits):
    while bits:
        low = bits & -bits
        yield low.bit_length() - 1
        bits ^= low


def _conflicts(rows, skills):
    """Index identities and bound matching characters before the authoritative pair checks."""
    identities = defaultdict(int)
    by_key = defaultdict(int)
    reprints = defaultdict(int)
    masks = [0] * len(rows)
    templates, stems, literals = [], [], []
    symbols = {}

    def fingerprint(text):
        # One bit per occurrence, so intersection size is an upper bound on
        # SequenceMatcher's matched characters, even when letters repeat.
        norm = normalize_question_text(text)
        bits = 0
        for char, count in Counter(norm).items():
            for pos in range(count):
                bits |= 1 << symbols.setdefault((char, pos), len(symbols))
        return len(norm), bits

    for i, q in enumerate(rows):
        bit = 1 << i
        for name in ("practice_identity", "text_identity", "duplicate_identity"):
            value = q.get(name, q["question_id"] if name == "duplicate_identity" else None)
            if value or name == "duplicate_identity":
                masks[i] |= identities[name, value]
                identities[name, value] |= bit

        text = str(q.get("question_text") or "")
        template = _practice_template(text)
        length, chars = fingerprint(template)
        long_solution = len(q.get("solution_template") or "") >= 40
        templates.append((template, length, chars, long_solution))
        literal = _practice_literal(text)
        answer = _practice_literal(str(q.get("solution_observable") or ""))
        literals.append((literal, answer) if len(literal) >= 80 and len(answer) >= 60 else None)
        possible = 0
        for key in set(q.get("stable_keys", ())).union(map(str, skills[i])):
            possible |= by_key[key]
            by_key[key] |= bit
        check = 0
        for j in _members(possible & ~masks[i]):
            other, size, shared, other_long = templates[j]
            compare = min(len(template), len(other)) >= 12 or (long_solution and other_long)
            if ((len(template) >= 8 and template == other)
                    or (literals[i] and literals[i] == literals[j])
                    or (compare and length and size and 20 * (chars & shared).bit_count() >= 9 * (length + size))):
                check |= 1 << j

        # Reprints can cross skills. Use the same literal lengths as _same_reprint.
        stem, solution = _reprint_texts(q)
        if min(len(stem), len(solution)) >= 20:
            size, signature = fingerprint(stem)
            stems.append((size, signature, len(solution)))
            for previous, group in reprints.items():
                if min(previous, len(stem)) < .9 * max(previous, len(stem)):
                    continue
                for j in _members(group & ~check & ~masks[i]):
                    other_size, other_sig, answer_size = stems[j]
                    if (min(answer_size, len(solution)) >= .8 * max(answer_size, len(solution))
                            and 40 * (signature & other_sig).bit_count() >= 19 * (size + other_size)):
                        check |= 1 << j
            reprints[len(stem)] |= bit
        else:
            stems.append(None)

        for j in _members(check):
            # SequenceMatcher can be asymmetric. Both the beam and final
            # difficulty order must be safe, including against fixed questions.
            other = rows[j]
            if (not paper_similarity_allowed(q, (other,)) or paper_task_duplicates(q, (other,))
                    or not paper_similarity_allowed(other, (q,)) or paper_task_duplicates(other, (q,))):
                masks[i] |= 1 << j
        for j in _members(masks[i]):
            masks[j] |= bit
    return masks


def _compress(indices, skills, written, values, conflicts, quota, slots):
    """A replacement must cover every mask and introduce no new incompatibility.

    Keep enough non-dominated substitutes for a paper that can use several
    questions from the same group. The fixed basket has already been filtered.
    """
    groups = defaultdict(list)
    for i in indices:
        groups[skills[i], written[i]].append(i)
    keep = set()
    for (keys, _), group in groups.items():
        required = min(quota, slots) if keys else slots
        retained = []
        for i in sorted(group, key=lambda j: (values[j].quality, sum(x.bit_count() for x in values[j][:5])),
                        reverse=True):
            item = values[i]
            substitutes = 0
            for j in retained:
                if conflicts[j] & ~conflicts[i] & ~(1 << i):
                    continue
                other = values[j]
                if (item.fit & ~other.fit or item.avoidable & ~other.avoidable or item.steps & ~other.steps
                        or item.core & ~other.core or item.stretch & ~other.stretch):
                    continue
                substitutes += 1
                if substitutes >= required:
                    break
            if substitutes < required:
                retained.append(i)
                keep.add(i)
    return [i for i in indices if i in keep]


@dataclass
class _Problem:
    ids: list
    values: list
    levels: list
    conflicts: list
    skill_masks: list
    quota_blocks: list
    written: int
    written_left: int
    initial: Coverage
    fixed_counts: tuple
    single_excluded: int | None
    slots: int
    limit: int
    mode: str
    words: np.ndarray
    quality: np.ndarray
    conflict_ns: int


def _prepare(choices, descriptors, basket, rules, mode):
    fixed = list(dict.fromkeys(basket))
    slots = max(0, rules["question_count"] - len(fixed))
    limit = rules["max_questions_per_skill"]
    initial = Coverage()
    for i in fixed:
        initial = initial.merge(choices.get(i, Coverage()))
    fixed_set = set(fixed)
    keys = fixed + ([i for i in choices if i not in fixed_set and i in descriptors] if slots else [])
    rows = [descriptors[i] for i in keys]
    values = [choices.get(i, Coverage()) for i in keys]
    skills = [_candidate_training_keys(q) for q in rows]
    written = [_is_written_question(q) for q in rows]
    used = Counter(k for group in skills[:len(fixed)] for k in group)
    written_left = rules["max_written_questions"] - sum(written[:len(fixed)])
    start = perf_counter_ns()
    conflicts = _conflicts(rows, skills)
    conflict_ns = perf_counter_ns() - start
    fixed_mask = (1 << len(fixed)) - 1
    eligible = [i for i in range(len(fixed), len(rows))
                if not conflicts[i] & fixed_mask and (not written[i] or written_left > 0)
                and all(used[k] < limit for k in skills[i])]
    kept = _compress(eligible, skills, written, values, conflicts, limit, slots)
    kept.sort(key=lambda i: _rank(values[i], mode), reverse=True)
    remap = {old: 1 << i for i, old in enumerate(kept)}
    # Extra substitutes at quota > 1 must not crowd the original single-skill
    # incumbent out of the beam. Reuse the same candidate indices in both runs.
    single_excluded = None
    if limit > 1 and all(n <= 1 for n in used.values()):
        single = _compress(eligible, skills, written, values, conflicts, 1, slots)
        single_excluded = sum(remap[i] for i in set(kept).difference(single))
    blocks = [(1 << i) | sum(remap.get(j, 0) for j in _members(conflicts[old]))
              for i, old in enumerate(kept)]
    skill_bits = {}
    quota_blocks = []
    masks = []
    for i, old in enumerate(kept):
        mask = 0
        for k in skills[old]:
            if k not in skill_bits:
                skill_bits[k] = len(quota_blocks)
                quota_blocks.append(0)
            index = skill_bits[k]
            mask |= 1 << index
            quota_blocks[index] |= 1 << i
        masks.append(mask)
    fixed_counts = tuple(sum(1 << i for k, i in skill_bits.items() if used[k] >= count)
                         for count in range(1, min(limit, len(fixed)) + 1))
    items = [values[i] for i in kept]
    width = max(1, max((mask.bit_length() + 63) // 64 for v in [initial, *items] for mask in v[:5]))
    words = np.zeros((5, width, len(kept)), dtype=np.uint64)
    for i, item in enumerate(items):
        for field, mask in enumerate(item[:5]):
            for w in range(width):
                words[field, w, i] = (mask >> (64 * w)) & 0xffffffffffffffff
    return _Problem([keys[i] for i in kept], items, [rows[i]["difficulty"] for i in kept],
                    blocks, masks, quota_blocks, sum(remap[i] for i in kept if written[i]),
                    written_left, initial, fixed_counts, single_excluded, slots, limit, mode, words,
                    np.array([x.quality for x in items], dtype=np.int64), conflict_ns)


# Most rosters span only one or two 64-bit words. Sum limbs in a wider
# accumulator so counts cannot wrap for multi-class rosters.
def _popcount(array):
    if hasattr(np, "bitwise_count"):
        return np.bitwise_count(array)
    return np.unpackbits(array[..., None].view(np.uint8), axis=-1).sum(axis=-1, dtype=np.uint8)


class _State(NamedTuple):
    used: int
    blocked: int
    written_left: int
    counts: tuple
    total: Coverage


def _words(states, width):
    return np.frombuffer(b"".join(
        mask.to_bytes(width * 8, "little")
        for state in states for mask in state.total[:5]
    ), dtype="<u8").reshape(len(states), 5, width).transpose(1, 2, 0)


def _union_counts(left, right):
    # Broadcasting gives the cardinality of every parent/choice union.
    counts = _popcount(left[0, :, None] | right[0])
    if len(left) > 3:
        counts = counts.astype(np.int32)
    for a, b in zip(left[1:], right[1:]):
        counts += _popcount(a[:, None] | b)
    return counts


_ORDERS = {"consolidate": (0, 2, 1), "balanced": (0, 1, 2),
           "reduce_loss": (1, 0, 2), "stretch": (4, 0, 1, 2)}


class _Search:
    def __init__(self, problem, limit):
        self.p = p = problem
        self.n = len(p.ids)
        self.width = p.words.shape[1]
        self.order = _ORDERS[p.mode]
        self.bits = [1 << i for i in range(self.n)]
        self.blocks = p.conflicts.copy()
        self.limit = limit
        counts = p.fixed_counts[:limit] + (0,) * max(0, limit - len(p.fixed_counts))
        # A single-skill quota is just another pairwise incompatibility.
        if limit == 1:
            for i, skills in enumerate(p.skill_masks):
                self.blocks[i] |= self.skill_block(skills)
        blocked = self.skill_block(counts[-1])
        if limit == 1 and p.single_excluded:
            blocked |= p.single_excluded
        self.empty = _State(0, blocked, p.written_left, counts, p.initial)
        width = min(self.n, PAIR_WIDTH)
        self.pairs = np.triu(np.ones((width, width), dtype=bool), k=1)
        self.quality_scale = 2 * max(abs(int(x)) for x in p.quality) + 1
        self.indices = np.arange(self.n)
        groups = {}
        self.groups = np.array([groups.setdefault((p.skill_masks[i], bool(self.bits[i] & p.written)), len(groups))
                                for i in range(self.n)], dtype=np.uint64)
        union = p.initial
        for v in p.values:
            union = union.merge(v)
        self.maximum = [x.bit_count() for x in union[:5]]
        self.prefix = {(): self.empty}
        self.local_optima = set()

    def skill_block(self, skills):
        mask = 0
        for k in _members(skills):
            mask |= self.p.quota_blocks[k]
        return mask

    def extend(self, state, i):
        used, blocked, left, counts, total = state
        bit = self.bits[i]
        blocked |= self.blocks[i]
        if self.p.written & bit:
            left -= 1
            if not left:
                blocked |= self.p.written
        if self.limit > 1:
            skills = self.p.skill_masks[i]
            blocked |= self.skill_block(counts[-2] & skills)
            counts = (counts[0] | skills, *(b | (a & skills) for a, b in pairwise(counts)))
        return _State(used | bit, blocked, left, counts, total.merge(self.p.values[i]))

    def state(self, ids):
        if ids not in self.prefix:
            self.prefix[ids] = self.extend(self.state(ids[:-1]), ids[-1])
        return self.prefix[ids]

    def legal_matrix(self, states):
        size = (self.n + 7) // 8
        data = b"".join(s.blocked.to_bytes(size, "little") for s in states)
        return np.unpackbits(np.frombuffer(data, dtype=np.uint8).reshape(-1, size),
                             count=self.n, axis=1, bitorder="little") == 0

    def expand(self, level):
        # Cut first on the primary dimension. Once coverage saturates,
        # skip its popcounts and break the large tie on the next signal.
        words = _words(level, self.width)
        first = self.order[0]
        legal = self.legal_matrix(level)
        if not legal.any():
            return []
        primary = None
        if any(s.total[first].bit_count() < self.maximum[first] for s in level):
            primary = _union_counts(words[first], self.p.words[first])
            primary[~legal] = 0
        qualities = np.array([s.total.quality for s in level])
        chosen = {}
        signatures = set()
        orders = ((_ORDERS["balanced"], BEAM_WIDTH // 2), (self.order, BEAM_WIDTH)) if (
            self.p.mode == "consolidate") else ((self.order, BEAM_WIDTH),)
        width = min(BEAM_WIDTH, legal.size)
        shared = None
        if primary is not None:
            bound = np.partition(primary.astype(np.int32, copy=False), -width, axis=None)[-width]
            hits = np.flatnonzero((primary >= bound) & legal)
            if len(hits) < 4096:
                # Both objectives share the first cut, including every tie.
                shared = width, bound, hits
        for order, cutoff in orders:
            if shared is None:
                second = order[1]
                scores = _union_counts(words[second], self.p.words[second])
                if primary is not None:
                    scores = primary.astype(np.int32) * (64 * self.width + 1) + scores
                scores[~legal] = 0
                rest = order[2:]
            else:
                scores, rest = primary, order[1:]
            while True:
                if shared is not None and width == shared[0]:
                    _, bound, hits = shared
                else:
                    bound = np.partition(scores.astype(np.int32, copy=False), -width, axis=None)[-width]
                    hits = np.flatnonzero((scores >= bound) & legal)
                parents, items = np.divmod(hits, self.n)
                keys = [scores.ravel()[hits].astype(np.int32)]
                for dim in rest:
                    keys.append(self.edge_counts(words, dim, parents, items))
                keys.append(qualities[parents] + self.p.quality[items])
                ranking = np.lexsort(tuple(-v for v in reversed(keys)))
                for index in ranking:
                    i = items[index]
                    parent = level[parents[index]]
                    used = parent.used | self.bits[i]
                    if used in chosen:
                        continue
                    child = self.extend(parent, i)
                    # Equal coverage can still have different future legal moves.
                    signature = (child.total[:5], child.blocked, child.written_left, child.counts)
                    if signature not in signatures:
                        signatures.add(signature)
                        chosen[used] = child
                    if len(chosen) >= cutoff:
                        break
                if len(chosen) >= cutoff or bound == 0 or width == scores.size:
                    break
                width = min(scores.size, max(width * 2, len(items) + 1))
        return list(chosen.values())

    def edge_counts(self, words, dim, rows, items, seconds=None):
        def count(a, b):
            bits = a[rows] | b[items]
            if seconds is not None:
                bits |= b[seconds]
            return _popcount(bits)
        left, right = words[dim], self.p.words[dim]
        result = count(left[0], right[0]).astype(np.int32)
        for a, b in zip(left[1:], right[1:]):
            result += count(a, b)
        return result

    def beam(self, initial=()):
        level = [self.state(initial)]
        for _ in range(len(initial), self.p.slots):
            children = self.expand(level)
            if not children:
                break
            level = children
        return [(tuple(sorted(_members(s.used), key=self.p.ids.__getitem__)), s.total) for s in level]

    def pair_moves(self, states, words, legal, counts, order, floor):
        p = self.p
        for dim in order[1:]:
            counts[dim] = _union_counts(words[dim], p.words[dim])
        width = min(PAIR_WIDTH, self.n)
        scores = self.pack(counts, order)
        if floor:
            ok = (counts[0] >= floor[0]) & (counts[2] >= floor[1])
            scores[~ok] = 0
        scores[~legal] = -1
        # Append the stable candidate order before partitioning, so a tie
        # on the 48th move has exactly the former stable sort semantics.
        scores *= self.n + 1
        scores -= self.indices
        row_indices = np.arange(len(states))[:, None]
        if self.n > width:
            cutoff = np.partition(scores, -width)[:, -width, None]
            top = np.flatnonzero(scores >= cutoff).reshape(-1, width) % self.n
            keys = scores[row_indices, top]
            moves = top[row_indices, np.argsort(-keys)]
        else:
            moves = np.argsort(-scores)
        valid = legal[row_indices, moves]
        if self.n > width:
            # Equal masks imply equal fingerprints. A collision triggers
            # exact comparison, never rejection based only on a hash.
            hashes = self.groups[moves]
            for dim in order:
                for a, b in zip(words[dim], p.words[dim]):
                    hashes = hashes * np.uint64(1000003) + (a[:, None] | b[moves])
            ordered = np.sort(hashes, axis=1)
            duplicates = np.any(ordered[:, 1:] == ordered[:, :-1], axis=1) & (legal.sum(axis=1) > width)
            for row in np.flatnonzero(duplicates):
                seen = set()
                for i in np.argsort(-scores[row]):
                    if not legal[row, i]:
                        break
                    signature = (self.groups[i], states[row].total.merge(p.values[i])[:5])
                    if signature in seen:
                        continue
                    moves[row, len(seen)] = i
                    seen.add(signature)
                    if len(seen) == width:
                        break
                valid[row, len(seen):] = False
        return moves, valid

    def pack(self, counts, order):
        # Integer mixed radix retains lexicographic priority. Python ints
        # handle unusually large rosters that would overflow a signed word.
        base = self.width * 64 + 1
        scale = self.quality_scale
        bound = base ** len(order) * scale * (self.n + 1)
        dtype = np.int64 if bound < 2**63 else object
        result = counts[order[0]].astype(dtype)
        for dim in order[1:]:
            result *= base
            result += counts[dim]
        return (result + 1) * scale + self.p.quality

    def best_swap(self, ids, total, size, floor):
        p = self.p
        keeps = list(combinations(ids, len(ids) - size))
        states = [self.state(k) for k in keeps]
        words = _words(states, self.width)
        legal = self.legal_matrix(states)
        order = _ORDERS["reduce_loss"] if floor else self.order
        primary = order[0]
        needed = total[primary].bit_count()
        first = _union_counts(words[primary], p.words[primary])
        if size == 1:
            # No pairwise dependencies remain. Maximise each dimension in
            # turn on the surviving edges, avoiding a full sort or packed score.
            viable = legal & (first >= needed)
            if not viable.any():
                return None
            signals = {primary: first}
            if floor:
                for dim, minimum in zip((0, 2), floor):
                    signals[dim] = _union_counts(words[dim], p.words[dim])
                    viable &= signals[dim] >= minimum
            for dim in order:
                counts = signals[dim] if dim in signals else _union_counts(words[dim], p.words[dim])
                counts[~viable] = 0
                viable &= counts == counts.max()
            rows, items = np.divmod(np.flatnonzero(viable), self.n)
            if not len(items):
                return None
            quality = np.array([s.total.quality for s in states])[rows] + p.quality[items]
            best = quality.argmax()
            row, i = rows[best], items[best]
            result = states[row].total.merge(p.values[i])
            mode = "reduce_loss" if floor else p.mode
            if _rank(result, mode) > _rank(total, mode):
                return (*keeps[row], i), result
            return None
        first = first.astype(np.int32)
        first[~legal] = -1
        # Even without incompatibilities, two moves can gain at most
        # the sum of their separate gains, capped by the roster union.
        base = np.array([s.total[primary].bit_count() for s in states], dtype=np.int32)
        if np.all(2 * first.max(axis=1) - base < needed):
            return None
        counts = {primary: first}
        moves, valid = self.pair_moves(states, words, legal, counts, order, floor)
        indices = np.arange(len(states))[:, None]
        gains = first[indices, moves]
        # A contiguous outer sum is cheaper than gathering both triangular
        # halves. Invalid moves are sorted to the end of each row.
        hit = gains[:, :, None] + gains[:, None, :] >= (needed + base)[:, None, None]
        hit &= self.pairs
        hit &= valid[:, None, :]
        bounds = {}
        if needed == self.maximum[primary]:
            bounds[order[1]] = total[order[1]].bit_count()
        if floor:
            bounds[0] = max(bounds.get(0, 0), floor[0])
            bounds[2] = floor[1]
        for dim, minimum in bounds.items():
            base = np.array([s.total[dim].bit_count() for s in states], dtype=np.int32)
            gains = counts[dim][indices, moves].astype(np.int32)
            hit &= gains[:, :, None] + gains[:, None, :] >= (minimum + base)[:, None, None]
        planes, right = np.divmod(np.flatnonzero(hit), moves.shape[1])
        rows, left = np.divmod(planes, moves.shape[1])
        items = moves[rows, left]
        seconds = moves[rows, right]

        if not rows.size:
            return None
        # Prune a losing prefix before counting less important signals.
        better = np.zeros(len(rows), dtype=bool)
        scores = []
        for dim in order:
            count = self.edge_counts(words, dim, rows, items, seconds)
            old = total[dim].bit_count()
            viable = better | (count >= old)
            if floor and dim in (0, 2):
                viable &= count >= floor[dim // 2]
            if not viable.any():
                return None
            better |= count > old
            scores.append(count)
            if not viable.all():
                rows, items, better = rows[viable], items[viable], better[viable]
                seconds = seconds[viable]
                scores = [score[viable] for score in scores]
        quality = np.array([s.total.quality for s in states])[rows] + p.quality[items]
        quality += p.quality[seconds]
        promising = np.flatnonzero(better | (quality > total.quality))
        if not promising.size:
            return None
        rank = np.lexsort(tuple(-score[promising].astype(np.int64, copy=False)
                                for score in reversed([*scores, quality])))
        for pos in promising[rank]:
            row, i = rows[pos], items[pos]
            candidate = (*keeps[row], i)
            j = seconds[pos]
            if self.extend(states[row], i).blocked & self.bits[j]:
                continue
            candidate = (*candidate, j)
            return candidate, self.state(candidate).total
        return None

    def improve(self, seed, floor=None):
        for _ in range(6):
            signature = (self.state(seed[0]).used, floor)
            if signature in self.local_optima:
                break
            move = self.best_swap(*seed, 1, floor)
            if move is None and len(seed[0]) >= 2:
                move = self.best_swap(*seed, 2, floor)
            if not move:
                self.local_optima.add(signature)
                break
            seed = move
        return seed

    def solve(self, incumbent=None):
        mode = self.p.mode
        terminal = self.beam()
        if incumbent:
            terminal += self.beam(incumbent[0]) + [incumbent]
        length = max(len(ids) for ids, _ in terminal)
        terminal = [r for r in terminal if len(r[0]) == length]
        if not length:
            return terminal[0]
        terminal.sort(key=lambda r: _rank(r[1], mode), reverse=True)
        seeds = {}
        if incumbent and len(incumbent[0]) == length:
            seeds[incumbent[1][:5]] = incumbent
        if mode == "consolidate":
            alternate = max(terminal, key=lambda r: _rank(r[1], "balanced"))
            seeds.setdefault(alternate[1][:5], alternate)
        for row in terminal:
            seeds.setdefault(row[1][:5], row)
            if len(seeds) >= STARTS:
                break
        terminal += [self.improve(seed) for seed in seeds.values()]
        anchor = max(terminal, key=lambda r: _rank(r[1], mode))
        if mode != "consolidate":
            return anchor
        t, h, _, _ = _rank(anchor[1], mode)
        terminal.append(self.improve(anchor, (t - 1, h)))
        return _protected(terminal)


def _solve(problem):
    p = problem
    if not p.ids or not p.slots:
        return [], p.initial.counts()
    incumbent = None
    if p.single_excluded is not None:
        incumbent = _Search(p, 1).solve()
    ids, _ = _Search(p, p.limit).solve(incumbent)
    total = p.initial
    additions = []
    for i in sorted(ids, key=lambda j: (p.levels[j], p.ids[j])):
        item = p.values[i]
        additions.append({"question_id": p.ids[i], "marginal_count": (item.fit & ~total.fit).bit_count()})
        total = total.merge(item)
    return additions, total.counts()


def optimize_paper(choices, descriptors, basket, rules, mode):
    """Keep fixed basket questions. Return only additions, with gains in display order."""
    return _solve(_prepare(choices, descriptors, basket, rules, mode))
