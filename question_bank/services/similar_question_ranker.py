"""The adopted original B ranker for the teacher's similar-question list.

Fixed skill-aware rules plus BM25/RRF; independent of duplicate detection and
student practice eligibility. The experiment remains an independent oracle.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import statistics
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from question_bank.recommendation.target_matching import part_facets, target_index
from question_bank.question_types import is_type_key
from question_bank.services.similarity_service import strip_leading_score
from question_bank.solution_evidence.knowledge_links import load_point_links
from question_bank.solution_evidence.part_assessments import load_profiles

WEIGHTS = {"type": .42, "skill": .42, "knowledge": .15, "method": .12, "model": .08,
           "special_type": .07, "thought": .04, "ability": .03, "demand": .09}
RRF_K = 20
RRF_RULE_WEIGHT = .7
RRF_WINDOW = 80
RULE_THRESHOLD = .25
WORDING_ONLY_WEIGHT = .55
IMAGE = re.compile(r"\[\[IMAGE:.*?\]\]", re.I | re.S)
OPERATIONS = {
    "proof": r"证明|求证|说明理由|推理依据",
    "calculation": r"计算|运算|求值|化简|解方程|解不等式",
    "parameter": r"参数|取值范围|取值条件",
    "graph": r"作图|画出|描点|绘制",
    "construction": r"辅助线|构造|作垂线|作平行线",
    "modelling": r"建立.*模型|列方程|列出方程|实际问题|函数关系式",
    "recognition": r"判断|判定|识别|辨别|定义|概念",
}


def clean_text(text: object) -> str:
    value = IMAGE.sub("", str(text or ""))
    value = re.sub(r"^\s*(?:第\s*)?\d+\s*[.、．]\s*", "", value)
    value = strip_leading_score(value)
    value = unicodedata.normalize("NFC", value).lower()
    value = value.translate(str.maketrans({"（": "(", "）": ")", "−": "-", "﹣": "-", "＝": "=", "＋": "+"}))
    return re.sub(r"\s+", "", value)


def grams(text: str) -> frozenset[str]:
    return frozenset(text[i:i + 3] for i in range(max(1, len(text) - 2))) if text else frozenset()


def tokens(text: str) -> list[str]:
    result = []
    for segment in re.findall(r"[\u3400-\u9fff]+|[a-zA-Z]+|\d+(?:\.\d+)?|[+\-*/=<>≤≥≠×÷√^²³(){}]", clean_text(text)):
        if re.fullmatch(r"[\u3400-\u9fff]+", segment):
            if len(segment) == 1:
                result.append(segment)
            for width in (2, 3):
                result.extend(segment[i:i + width] for i in range(len(segment) - width + 1))
        else:
            result.append(segment)
    return result


def dice(a: frozenset[str], b: frozenset[str]) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a or b else 0.0


def smooth_difficulty(a: float | None, b: float | None) -> float:
    return .55 + .45 * math.exp(-abs(a - b) / 2) if a is not None and b is not None else 1.0


def _final_score(semantic: float, wording: float, difficulty: float) -> float:
    return max(.88 * semantic + .12 * wording, WORDING_ONLY_WEIGHT * wording) * difficulty


@dataclass(frozen=True)
class SimilarityPart:
    skills: frozenset[str]
    topics: frozenset[str]
    mode: str
    operations: frozenset[str]
    outputs: frozenset[str] = frozenset()
    difficulty: float | None = None


@dataclass(frozen=True)
class SimilarityQuestion:
    qid: int
    text: str
    difficulty: float | None
    tags: dict[str, frozenset[str]]
    parts: tuple[SimilarityPart, ...] = ()
    text_grams: frozenset[str] = field(init=False)

    def __post_init__(self):
        # Stored candidates already have their wording overlap from the index.
        object.__setattr__(self, "text_grams", grams(clean_text(self.text)) if self.text else frozenset())


WEIGHTED_TAGS = ("type", "skill", "method", "model", "special_type", "thought", "ability")
_NO_TAGS: frozenset[str] = frozenset()


class SimilarityRules:
    def __init__(self, idf):
        self.idf = idf

    def weighted_dice(self, a: SimilarityQuestion, b: SimilarityQuestion, dimension: str) -> float:
        left, right = a.tags.get(dimension, _NO_TAGS), b.tags.get(dimension, _NO_TAGS)
        weights = self.idf[dimension]
        if not left and not right:
            return 0.0
        total = sum(weights[t] for t in left) + sum(weights[t] for t in right)
        return 2 * sum(self.idf[dimension].get(t, 1) for t in left & right) / total if total else 0.0

    @staticmethod
    def demand_score(a: SimilarityQuestion, b: SimilarityQuestion) -> float:
        if not a.parts or not b.parts:
            return 0.0
        matrix = []
        for left in a.parts:
            row = []
            for right in b.parts:
                shared = left.skills & right.skills or left.topics & right.topics
                if not shared:
                    row.append(0.)
                    continue
                mode = 1. if left.mode and left.mode == right.mode else .35
                ops = dice(left.operations, right.operations)
                row.append(mode * (.5 + .5 * ops) if left.operations or right.operations else mode)
            matrix.append(row)
        return .5 * (statistics.mean(max(row) for row in matrix)
                     + statistics.mean(max(row[j] for row in matrix) for j in range(len(b.parts))))

    def _semantic_components(self, a: SimilarityQuestion, b: SimilarityQuestion) -> tuple[dict[str, float], float]:
        scores = {dim: self.weighted_dice(a, b, dim) for dim in self.idf}
        scores["knowledge"] = max(
            dice(a.tags.get("topic", frozenset()), b.tags.get("topic", frozenset())),
            .5 * dice(a.tags.get("section", frozenset()), b.tags.get("section", frozenset())),
            .15 * dice(a.tags.get("chapter", frozenset()), b.tags.get("chapter", frozenset())),
        )
        scores["demand"] = self.demand_score(a, b)
        active = {"skill", "knowledge"}
        active.update(dim for dim in self.idf if a.tags.get(dim) or b.tags.get(dim))
        if a.parts and b.parts:
            active.add("demand")
        semantic = sum(WEIGHTS[d] * scores[d] for d in active) / sum(WEIGHTS[d] for d in active)
        return scores, semantic

    def components(self, a: SimilarityQuestion, b: SimilarityQuestion, *, wording: float | None = None) -> dict[str, float]:
        scores, semantic = self._semantic_components(a, b)
        if wording is None:
            wording = dice(a.text_grams, b.text_grams)
        scores["wording"] = wording
        scores["semantic"] = semantic
        scores["difficulty"] = smooth_difficulty(a.difficulty, b.difficulty)
        scores["final"] = _final_score(semantic, wording, scores["difficulty"])
        return scores


class SimilarQuestionIndex(SimilarityRules):
    """Reusable in-memory corpus. Requests do not mutate the prepared index."""

    def __init__(self, questions: list[SimilarityQuestion]):
        import numpy as np

        self.questions = questions
        self.positions = {q.qid: i for i, q in enumerate(questions)}
        self.idf = {}
        for dimension in WEIGHTED_TAGS:
            count = Counter(v for q in questions for v in q.tags.get(dimension, ()))
            self.idf[dimension] = {v: 1 + math.log((len(questions) + 1) / (df + 1)) for v, df in count.items()}
        documents = [Counter(tokens(q.text)) for q in questions]
        lengths = np.array([sum(d.values()) for d in documents], dtype=float)
        avg = max(1., float(lengths.mean())) if documents else 1.
        postings = defaultdict(list)
        for i, document in enumerate(documents):
            for term, tf in document.items():
                postings[term].append((i, tf))
        self.postings = {}
        for term, rows in postings.items():
            pos = np.array([i for i, _ in rows], dtype=np.intp)
            tf = np.array([tf for _, tf in rows], dtype=float)
            idf = math.log(1 + (len(questions) - len(rows) + .5) / (len(rows) + .5))
            weights = idf * tf * 2.2 / (tf + 1.2 * (.25 + .75 * lengths[pos] / avg))
            self.postings[term] = pos, weights

    def bm25(self, target: SimilarityQuestion) -> dict[int, float]:
        import numpy as np

        score = np.zeros(len(self.questions))
        for token in set(tokens(target.text)):
            if token in self.postings:
                pos, weights = self.postings[token]
                score[pos] += weights
        return {q.qid: float(score[i]) for i, q in enumerate(self.questions) if q.qid != target.qid and score[i] > 0}

    @staticmethod
    def ordered(scores: dict[int, float], minimum: float = 0.) -> list[int]:
        return sorted((q for q in scores if scores[q] >= minimum), key=lambda q: (-scores[q], q))

    def rank(self, qid: int, limit: int = 6) -> list[tuple[int, float]]:
        target = self.questions[self.positions[qid]]
        rules = {q.qid: self.components(target, q)["final"] for q in self.questions if q.qid != qid}
        return fuse_rankings(rules, self.bm25(target), limit)


def fuse_rankings(rules, lexical_scores, limit):
    ordered = SimilarQuestionIndex.ordered(rules, RULE_THRESHOLD)
    lexical = SimilarQuestionIndex.ordered(lexical_scores)[:RRF_WINDOW]
    allowed = set(ordered)
    fused = {q: RRF_RULE_WEIGHT / (RRF_K + i) for i, q in enumerate(ordered[:RRF_WINDOW], 1)}
    for i, q in enumerate(lexical, 1):
        if q in allowed:
            fused[q] = fused.get(q, 0) + (1 - RRF_RULE_WEIGHT) / (RRF_K + i)
    # Constant scaling preserves the frozen B ordering. This is a ranking
    # score in [0, 1], not a probability of two questions being identical.
    return [(q, min(1., fused[q] * (RRF_K + 1))) for q in SimilarQuestionIndex.ordered(fused)[:limit]]


def build_similarity_questions(rows, public_tags, resolver, *, db_path, connection,
                               data_root) -> list[SimilarityQuestion]:
    """The SimilarityQuestion projection without the BM25/postings index."""
    ids = [int(row["id"]) for row in rows]
    index = target_index(resolver) if resolver is not None else {}
    profiles = load_profiles(db_path, ids, connection=connection, data_root=data_root) if resolver is not None else {}
    links = load_point_links(db_path, [p["evidence_version_id"] for p in profiles.values()],
                             resolver.release_id, connection=connection) if resolver is not None else {}
    questions = []
    for row in rows:
        qid = int(row["id"])
        tags = defaultdict(set)
        for tag in public_tags.get(qid, []):
            kind, value = tag["tag_type"], tag["tag_value"]
            if kind in {"knowledge_point", "skill"}:
                for identity in resolver.resolve(value) if resolver is not None else ():
                    key = identity.stable_key
                    tags["type" if is_type_key(key) else "skill" if key.startswith("sk_") else "topic"].add(key)
                    anchor = index.get(key, {})
                    for dim in ("section", "chapter"):
                        if anchor.get(dim):
                            tags[dim].add(anchor[dim])
            elif kind != "prerequisite":
                tags[kind].add(value)
        profile = profiles.get(qid, {})
        parts = []
        if profile.get("available"):
            evidence = profile["evidence"]
            part_difficulty = {p["part_id"]: p.get("difficulty") for p in profile.get("parts", [])}
            facets = part_facets(evidence, links.get(profile["evidence_version_id"], {}), resolver, index, list(tags["topic"]))
            for part, facet in zip(evidence.get("parts", []), facets):
                description = "；".join(str(point.get(name) or "") for point in part.get("evidence_points", [])
                                       for name in ("target", "observable_evidence", "justification"))
                parts.append(SimilarityPart(frozenset(facet["skill_keys"]), frozenset(facet["topic_keys"]),
                                            str(part.get("response_mode") or ""),
                                            frozenset(k for k, pattern in OPERATIONS.items() if re.search(pattern, description)),
                                            frozenset(k for k in ("长度", "面积", "体积", "角度", "取值范围", "最值", "概率", "函数表达式")
                                                      if any(k in str(p.get("target") or "") for p in part.get("evidence_points", []))),
                                            part_difficulty.get(part.get("part_id"))))
        try:
            difficulty = float(row["difficulty"])
            if not math.isfinite(difficulty):
                difficulty = None
        except (TypeError, ValueError):
            difficulty = None
        questions.append(SimilarityQuestion(qid, row["question_text"] or "", difficulty,
                                            {k: frozenset(v) for k, v in tags.items()}, tuple(parts)))
    return questions

# Pre-tokenized postings use ASCII hex to keep mathematical symbols, whitespace and
# Chinese substrings distinct. FTS5 maintains document frequencies on insert/delete.
_CONTENTLESS_DELETE = sqlite3.sqlite_version_info >= (3, 43, 0)
_POSTINGS_OPTIONS = "tokenize='ascii'" + (", content='', contentless_delete=1" if _CONTENTLESS_DELETE else "")
_SIMILARITY_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS similarity_state (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, document_count INTEGER NOT NULL, token_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS similarity_question (
    question_id INTEGER PRIMARY KEY, version INTEGER NOT NULL, difficulty REAL,
    tags TEXT NOT NULL, parts TEXT NOT NULL, gram_count INTEGER NOT NULL, token_count INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS similarity_postings USING fts5(terms, {_POSTINGS_OPTIONS});
CREATE VIRTUAL TABLE IF NOT EXISTS similarity_vocab USING fts5vocab(similarity_postings, 'row');
CREATE VIRTUAL TABLE IF NOT EXISTS similarity_instances USING fts5vocab(similarity_postings, 'instance');
"""


def _posting(prefix, value):
    return prefix + value.encode("utf-8").hex()


def _feature_terms(question):
    for dim in (*WEIGHTED_TAGS, "topic"):
        for tag in question.tags.get(dim, ()):
            yield _posting("t", dim + "\0" + tag)
    for part in question.parts:
        for skill in part.skills:
            yield _posting("s", skill)
        for topic in part.topics:
            yield _posting("p", topic)


def needs_postings_compaction(store: sqlite3.Connection) -> bool:
    return _CONTENTLESS_DELETE and store.execute(
        "SELECT 1 FROM sqlite_master WHERE name='similarity_postings_content'"
    ).fetchone() is not None


def rewrite_postings(store: sqlite3.Connection, *, stored_terms: bool) -> None:
    """Rewrite postings in the projection's upgrade transaction, preserving token positions."""
    store.execute(f"CREATE VIRTUAL TABLE similarity_postings_compact USING fts5(terms, {_POSTINGS_OPTIONS})")
    if stored_terms:
        source = "SELECT rowid,terms FROM similarity_postings"
    else:
        # The extra NULL term preserves documents that have no tokens.
        source = """
            SELECT doc, COALESCE(group_concat(term,' '),'') FROM (
                SELECT doc,offset,term FROM similarity_instances
                UNION ALL SELECT rowid,-1,NULL FROM similarity_postings
                ORDER BY doc,offset
            ) GROUP BY doc
        """
    store.execute("INSERT INTO similarity_postings_compact(rowid,terms) " + source)
    store.execute("DROP TABLE similarity_postings")
    store.execute("ALTER TABLE similarity_postings_compact RENAME TO similarity_postings")


def maintain_similarity(store, bank, db_path, data_root, marker, *, writes=()):
    """Publish changed visible questions and their exact ranking inputs atomically."""
    from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
    from question_bank.services.question_projection import covered_question_ids
    from question_bank.services.question_read_service import _load_page_tags

    if not store.execute("SELECT 1 FROM sqlite_master WHERE name='similarity_state'").fetchone():
        store.executescript('BEGIN;\n' + _SIMILARITY_SCHEMA)
    saved = store.execute("SELECT source,document_count,token_count FROM similarity_state WHERE id=1").fetchone()
    if saved and saved[0] == marker:
        return
    old = json.loads(saved[0]) if saved else None
    new = json.loads(marker)
    rebuild = not old or old[0] != new[0] or old[1] > new[1] or old[2:] != new[2:]
    selected = covered_question_ids(writes, old[1], new[1]) if writes and not rebuild else None
    source_scope = ' AND q.id IN (SELECT value FROM json_each(?))' if selected is not None else ''
    stored_scope = ' WHERE question_id IN (SELECT value FROM json_each(?))' if selected is not None else ''
    parameters = (json.dumps(sorted(selected[0])),) if selected is not None else ()
    versions = dict(bank.execute("""
        SELECT q.id, COALESCE(v.version, 0) FROM questions q
        LEFT JOIN papers p ON p.id=q.paper_id LEFT JOIN question_versions v ON v.question_id=q.id
        WHERE COALESCE(q.is_deleted, 0)=0 AND COALESCE(p.import_status, '') <> 'deleted'
    """ + source_scope, parameters))
    existing = {qid: (version, tokens) for qid, version, tokens in store.execute(
        "SELECT question_id,version,token_count FROM similarity_question" + stored_scope, parameters)}
    changed = [qid for qid, version in versions.items() if rebuild or existing.get(qid, (None, 0))[0] != version]
    removed = existing.keys() - versions.keys()
    try:
        resolver = CurrentKnowledgeResolver.from_connection(bank) if changed else None
    except CurrentKnowledgeUnavailable:
        resolver = None
    document_count, token_count = saved[1:] if selected is not None else (0, 0)
    with store:
        for qid in [*removed, *changed]:
            if qid in existing:
                store.execute("DELETE FROM similarity_postings WHERE rowid=?", (qid,))
                token_count -= existing[qid][1]
            else:
                document_count += 1
        document_count -= len(removed)
        store.executemany("DELETE FROM similarity_question WHERE question_id=?", ((qid,) for qid in removed))
        for start in range(0, len(changed), 500):
            batch = changed[start:start + 500]
            rows = bank.execute("SELECT id, question_text, difficulty FROM questions "
                                "WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(batch),)).fetchall()
            public_tags = _load_page_tags(bank, batch, current_knowledge=resolver)
            questions = build_similarity_questions(rows, public_tags, resolver, db_path=db_path,
                                                   connection=bank, data_root=data_root)
            for question in questions:
                words = tokens(question.text)
                token_count += len(words)
                postings = [*set(_feature_terms(question)), *(_posting("g", g) for g in question.text_grams),
                            *(_posting("w", word) for word in words)]
                tags = {dim: sorted(values) for dim, values in question.tags.items()
                        if dim in (*WEIGHTED_TAGS, "topic", "section", "chapter")}
                parts = [[sorted(p.skills), sorted(p.topics), p.mode, sorted(p.operations)] for p in question.parts]
                store.execute("INSERT OR REPLACE INTO similarity_question VALUES (?,?,?,?,?,?,?)",
                              (question.qid, versions[question.qid], question.difficulty, json.dumps(tags),
                               json.dumps(parts), len(question.text_grams), len(words)))
                store.execute("INSERT INTO similarity_postings(rowid,terms) VALUES (?,?)",
                              (question.qid, " ".join(postings)))
        if selected is None:
            document_count, token_count = store.execute(
                "SELECT COUNT(*),COALESCE(SUM(token_count),0) FROM similarity_question").fetchone()
        store.execute("INSERT OR REPLACE INTO similarity_state VALUES (1,?,?,?)",
                      (marker, document_count, token_count))


def _stored_question(row):
    tags = {key: frozenset(values) for key, values in json.loads(row["tags"]).items()}
    parts = tuple(SimilarityPart(frozenset(skills), frozenset(topics), mode, frozenset(ops))
                  for skills, topics, mode, ops in json.loads(row["parts"]))
    return SimilarityQuestion(row["question_id"], "", row["difficulty"], tags, parts)


def rank_stored(bank, question_id, text, limit):
    """Only a shared feature or wording gram can give a nonzero rule score."""
    from question_bank.services.question_projection import display_source, display_source_matches
    from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable

    state = None
    if bank.execute("SELECT 1 FROM proj.sqlite_master WHERE name='similarity_state'").fetchone():
        state = bank.execute(
            "SELECT source,document_count,token_count FROM proj.similarity_state WHERE id=1"
        ).fetchone()
    if state is None or not display_source_matches(state[0], display_source(bank)):
        raise QuestionBankSnapshotUnavailable("相似题索引尚未整理，请先完成题库资料维护。")
    target_row = bank.execute("SELECT * FROM proj.similarity_question WHERE question_id=?", (question_id,)).fetchone()
    if target_row is None:
        return []
    target = _stored_question(target_row)
    grams_count = target_row["gram_count"]
    wanted = {*_feature_terms(target), *(_posting("g", g) for g in grams(clean_text(text)))}
    n, length_sum = state[1:]
    idf = {dim: {} for dim in WEIGHTED_TAGS}
    for term, df in bank.execute("SELECT term,doc FROM proj.similarity_vocab WHERE term >= 't' AND term < 'u'"):
        dim, tag = bytes.fromhex(term[1:]).decode("utf-8").split("\0", 1)
        if dim in idf:
            idf[dim][tag] = 1 + math.log((n + 1) / (df + 1))
    rules = SimilarityRules(idf)
    scores = {}
    reasons = {}
    # Within this one query the target and IDF are fixed. Exact tag and part
    # matches share the semantic calculation, never the wording or difficulty.
    features: dict[tuple[str, str], tuple[float, frozenset[str]]] = {}
    # Without a shared indexed feature, the section/chapter contribution plus
    # the wording blend stays below .25 even for identical wording. Keep these
    # candidates only when the wording-only branch could reach the threshold.
    for row in bank.execute("""
        SELECT q.*, m.shared_grams FROM (
            SELECT i.doc, SUM(substr(i.term,1,1)='g') AS shared_grams,
                   MAX(substr(i.term,1,1)<>'g') AS shared_feature
            FROM json_each(?) wanted
            CROSS JOIN proj.similarity_instances i ON i.term=wanted.value
            WHERE i.doc <> ? GROUP BY i.doc
        ) m JOIN proj.similarity_question q ON q.question_id=m.doc
        WHERE m.shared_feature OR ? * (2.0 * m.shared_grams / (q.gram_count + ?)) >= ?
    """, (json.dumps(sorted(wanted)), question_id, WORDING_ONLY_WEIGHT, grams_count, RULE_THRESHOLD)):
        key = row["tags"], row["parts"]
        shared = features.get(key)
        if shared is None:
            candidate = _stored_question(row)
            _, semantic = rules._semantic_components(target, candidate)
            types = candidate.tags.get("type", _NO_TAGS)
            if len(features) < 256 and len(key[0]) + len(key[1]) <= 4096:
                features[key] = semantic, types
        else:
            semantic, types = shared
        total = grams_count + row["gram_count"]
        wording = 2 * row["shared_grams"] / total if total else 0.0
        score = _final_score(semantic, wording, smooth_difficulty(target.difficulty, row["difficulty"]))
        if score >= RULE_THRESHOLD:
            scores[row["question_id"]] = score
            reasons[row["question_id"]] = (wording, types)
    if not scores:
        return []
    # BM25's top 80 is over the entire visible corpus, including questions that
    # fail the semantic rule threshold. Use the same per-token accumulation order.
    avg = max(1., length_sum / n)
    lexical = defaultdict(float)
    for word in set(tokens(text)):
        postings = bank.execute("""
            SELECT i.doc, COUNT(*) AS tf, q.token_count FROM proj.similarity_instances i
            JOIN proj.similarity_question q ON q.question_id=i.doc WHERE i.term=? GROUP BY i.doc
        """, (_posting("w", word),)).fetchall()
        weight = math.log(1 + (n - len(postings) + .5) / (len(postings) + .5))
        for qid, tf, length in postings:
            if qid != question_id:
                lexical[qid] += weight * tf * 2.2 / (tf + 1.2 * (.25 + .75 * length / avg))
    target_types = target.tags.get("type", frozenset())
    return [(qid, score, *reasons[qid], target_types) for qid, score in fuse_rankings(scores, lexical, limit)]
