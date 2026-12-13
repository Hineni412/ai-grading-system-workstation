"""历史整理入口。默认只预览，输入为已判断的错因及原分组引用，不传答卷。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from backend.cause_catalog import read_catalog, validate_catalog
from backend.cause_quality import generic_cause, weak_detail
from backend.error_patterns import kind_for_category, session_bank_context
from backend.session_analysis import parent_question_id


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _eligible(state, *, only_reserves=False):
    if (state or {}).get("read_error"):
        raise ValueError("错因状态无法读取")
    for qid, entry in ((state or {}).get("cause_analysis") or {}).get("questions", {}).items():
        if entry.get("failed") or entry.get("needs_update") or entry.get("last_generation_failed"):
            continue
        rows = (state.get("error_records", {}).get(qid) or {}).get("records") or []
        saved_input = entry.get("input") or {}
        source_digest = None
        members = saved_input.get("evidence_students")
        for group in (entry.get("result") or {}).get("groups", []):
            if only_reserves and not group.get("reserve_cause_id"):
                continue
            if (group.get("kind") not in ("process", "error") or group.get("teacher_edited")
                    or group.get("standard_cause_id") or group.get("catalog_rejected")
                    or not group.get("evidence_ids") or not group.get("manifestations")
                    or kind_for_category(group.get("category")) != group["kind"]):
                continue
            matching = [row for row in rows if row.get("pattern") == group["reason"]
                        and row.get("kind") == group["kind"] and row.get("category") == group["category"]]
            if not matching:
                continue
            if isinstance(members, dict):
                expected = {str(key).split(".")[0] for key in group["evidence_ids"]}
                actual = {(row.get("evidence_id"), row.get("student_id")) for row in matching}
                if (any(not members.get(key) for key in expected)
                        or actual != {(key, student) for key in expected for student in members[key]}):
                    continue
            source_digest = source_digest or _digest(saved_input)
            digest = _digest([entry.get("generated_at"), source_digest, group, matching])
            yield qid, digest, group, matching


def review_inventory(store, session_ids, bank_path: Path, *, include_reserves=False) -> dict:
    """按原处的已保存分组列出候选。只有题库已确认且判重后不同的题才累计跨题支持。"""
    from backend.cause_themes import teaching_mapping

    inventory = {}
    for sid in sorted(set(session_ids)):
        context = session_bank_context(bank_path, sid)
        state = store.load(sid)
        teaching = teaching_mapping(state or {})
        for qid, digest, group, rows in _eligible(state):
            if group.get("reserve_cause_id") and not include_reserves:
                continue
            ids = context.get(parent_question_id(qid), {}).get("bank_ids", ())
            proposal = teaching.get((qid, group["category"], group["reason"])) or {}
            inventory[sid, qid, digest] = {
                "category": group["category"], "reason": group["reason"],
                "teaching_theme": proposal.get("theme"),
                "detail_candidate": proposal.get("detail") or group["reason"],
                "suggested_term_id": proposal.get("suggested_term_id"),
                "variant_candidates": proposal.get("variants") or {},
                "student_count": len({row["student_id"] for row in rows}),
                "bank_family": min(ids) if ids else None,
                **({"reserve_cause_id": group["reserve_cause_id"]} if group.get("reserve_cause_id") else {}),
            }
    return inventory


def _enough_support(evidence):
    return len({sid for sid, _ in evidence}) >= 2 and len({family for _, family in evidence}) >= 2


def reserve_candidates(store, session_id: int, rubric: dict) -> dict[str, list[dict]]:
    """考后按其他场次已审分组的冻结判定点召回。推断的范围只用于建议。"""
    from types import SimpleNamespace

    from backend.cause_catalog import candidates_for_item
    from backend.config_generation.contract import iter_effective_rubric_item_refs
    from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
    from question_bank.solution_evidence.evidence_snapshot import load_snapshot, resolved_direct_keys

    folder = getattr(store, "state_dir", None)
    if not folder or not rubric:
        return {}
    uploads = folder.parent.parent / "config" / "uploaded"
    current = (load_snapshot(uploads, session_id) or {}).get("questions") or {}
    if not current:
        return {}
    terms, targets, ambiguous = {}, defaultdict(set), set()
    for path in sorted(folder.glob("*.json")):
        if not path.stem.isdigit() or int(path.stem) == session_id:
            continue
        sid = int(path.stem)
        state = store.load(sid) or {}
        prior = None
        for qid, _, group, rows in ReserveMatches._overview_groups(state, only_reserves=True):
            term = group.get("reserve_term")
            code = group["reserve_cause_id"]
            if (not isinstance(term, dict) or term.get("id") != code or term.get("name") != group["reason"]
                    or term.get("category") != group["category"] or not _specific(group["reason"])
                    or terms.setdefault(code, term) != term):
                ambiguous.add(code)
                continue
            if term.get("targets"):
                targets[code].update(term["targets"])
                continue
            if prior is None:
                prior = (load_snapshot(uploads, sid) or {}).get("questions") or {}
            question = prior.get(parent_question_id(qid)) or {}
            version = question.get("source_evidence_version_id")
            if not version or not question.get("usable"):
                continue
            points = [pid for row in rows if str(row.get("evidence_version_id")) == str(version)
                      for pid in row.get("evidence_point_ids") or []]
            targets[code].update(resolved_direct_keys(question, points))
    catalog = validate_catalog([{**term, "targets": sorted(targets[code])} for code, term in terms.items()
                                if targets[code] and code not in ambiguous])
    if not catalog:
        return {}
    choices = {}
    for qid, parent, question, _ in iter_effective_rubric_item_refs(rubric):
        frozen = current.get(parent) or {}
        if (not frozen.get("usable") or not question.get("source_evidence_version_id")
                or str(question["source_evidence_version_id"]) != str(frozen.get("source_evidence_version_id"))):
            continue
        steps = rubric_scoring_unit_steps(rubric, qid)
        keys = {str(step["step_id"]): resolved_direct_keys(frozen, step.get("evidence_point_ids") or [])
                for step in steps if step.get("step_id")}
        item = SimpleNamespace(cause_step_targets=keys, step_targets=keys, tags={})
        matches = candidates_for_item(item, catalog)
        if matches:
            choices[qid] = matches
    return choices


def _specific(text):
    value = str(text or "").strip()
    return bool(value and not generic_cause(value) and not any(
        marker in value for marker in ("原因未明", "原因不明", "证据不足", "待核对", "看不清", "无法判断", "无法确定")))


def _supported_observation(entry, group):
    """只建议可回查的整组。只有结果、沿用前错、待辨认或无有效笔迹时不猜。"""
    if entry.get("origin") in {"pattern_library", "option_map"} or not _specific(group["reason"]):
        return False
    result = entry["result"]
    members = set(group["evidence_ids"])
    parents = {key.split(".")[0] for key in members}
    disputed = set(result.get("uncertain_ids") or [])
    for other in result.get("groups", []):
        if other.get("kind") in {"review", "carry_forward", "response_state"}:
            disputed.update(other.get("evidence_ids") or [])
    for issue in result.get("review_issues") or []:
        disputed.update(issue.get("evidence_ids") or [])
    if (members | parents) & disputed:
        return False
    covered = set()
    for item in group["manifestations"]:
        if not _specific(item.get("description")) or weak_detail(group["reason"], item.get("description")):
            return False
        covered.update(item.get("evidence_ids") or [])
    source = entry.get("input") or {}
    if covered != members or not isinstance(source.get("evidence_students"), dict):
        return False
    for term in source.get("reserve_causes") or []:
        if (term.get("category") == group["category"] and term.get("step_ids")
                and group["reason"] in (term["name"], *term.get("aliases", []))):
            allowed = {step.get("id") for item in source.get("evidence") or []
                       for step in item.get("failed_steps") or [] if step.get("step_id") in term["step_ids"]}
            if not members <= allowed:
                return False
    supported = set()
    for item in source.get("evidence") or []:
        if item.get("teacher_confirmed") or item.get("answer_state") in {
            "blank", "uncertain", "discarded_only", "blank_or_no_valid_work",
        }:
            continue
        steps = item.get("failed_steps") or []
        work = item.get("evidence_steps")
        if (not steps and isinstance(work, list)
                and any(_specific(s) and s != item.get("student_answer") for s in work)):
            supported.add(item["id"])
        for step in steps:
            if (step.get("achievement") == "none" and not step.get("carried_error_from")
                    and str(step.get("student_evidence") or "").strip() and _specific(step.get("missing_or_error"))):
                supported.add(step.get("id"))
    return members <= supported


class ReserveMatches:
    """按已审核名称或别名收集线索。只保留分组引用，读取顺序不影响跨场匹配。"""

    def __init__(self):
        self.labels = defaultdict(set)
        self.observations = []

    def register(self, group):
        term = group.get("reserve_term") or {}
        if (not isinstance(term, dict) or term.get("id") != group.get("reserve_cause_id")
                or term.get("name") != group["reason"] or term.get("category") != group["category"]
                or not _specific(group["reason"]) or not isinstance(term.get("aliases", []), list)):
            return
        for name in [term["name"], *term.get("aliases", [])]:
            if isinstance(name, str):
                self.labels[group["category"], name].add(term["id"])

    def consider(self, ref, entry, group, proposal):
        if (group.get("reserve_cause_id") or proposal.get("variants")
                or not _supported_observation(entry, group)):
            return
        key = (ref[1], group["kind"], group["category"], group["reason"])
        self.observations.append((ref, key, proposal))

    def matches(self):
        for ref, key, proposal in self.observations:
            codes = set(self.labels.get(key[2:], ()))
            if proposal.get("detail_kind") == "reserve":
                suggested = proposal.get("suggested_term_id")
                active = self.labels.get((key[2], proposal.get("detail")), ())
                if suggested not in active:
                    continue
                codes.update(active)
            if len(codes) == 1:
                yield ref, key, next(iter(codes))

    @staticmethod
    def _overview_groups(state, *, only_reserves):
        # 页面上的线索允许缺失，不能因旧记录残缺挡住原错因。审核入口仍严格校验。
        try:
            yield from _eligible(state, only_reserves=only_reserves)
        except (KeyError, AttributeError, TypeError, ValueError):
            return

    def add_prior(self, state):
        for _, _, group, _ in self._overview_groups(state, only_reserves=True):
            self.register(group)

    def current_keys(self, sid, state):
        from backend.cause_themes import teaching_mapping

        if not self.labels:
            return set()
        self.observations.clear()
        mapping = teaching_mapping(state)
        for qid, digest, group, _ in self._overview_groups(state, only_reserves=False):
            proposal = mapping.get((qid, group["category"], group["reason"])) or {}
            if ((group["category"], group["reason"]) not in self.labels
                    and proposal.get("detail_kind") != "reserve"):
                continue
            try:
                self.consider((sid, qid, digest), state["cause_analysis"]["questions"][qid], group, proposal)
            except (KeyError, AttributeError, TypeError, ValueError):
                continue
        return {key for _, key, _ in self.matches()}


def reserve_inventory(store, session_ids, bank_path: Path, *, include_pending=True) -> dict:
    """由场次原位汇总备选词表，撤销、重批或教师修订后不再累计原证据。

    refs 已确认归入备选。pending_refs 只供逐组复核，可单独传给 curate。
    待审线索不计入已确认场次、题数或转正门槛，不自动发布。
    """
    from backend.cause_themes import teaching_mapping

    inventory = {}
    support = defaultdict(set)
    possible = defaultdict(set)
    matcher = ReserveMatches()
    families = {}

    def add_support(target, code, sid, qid):
        if sid not in families:
            families[sid] = {parent: min(ctx["bank_ids"]) for parent, ctx in
                             session_bank_context(bank_path, sid).items() if ctx.get("bank_ids")}
        family = families[sid].get(parent_question_id(qid))
        if family is not None:
            target[code].add((sid, family))

    for sid in sorted(set(session_ids)):
        state = store.load(sid) or {}
        teaching = teaching_mapping(state) if include_pending else {}
        for qid, digest, group, _rows in _eligible(state, only_reserves=not include_pending):
            if not group.get("reserve_cause_id"):
                proposal = teaching.get((qid, group["category"], group["reason"])) or {}
                matcher.consider((sid, qid, digest), state["cause_analysis"]["questions"][qid], group, proposal)
                continue
            code = group["reserve_cause_id"]
            term = group["reserve_term"]
            bucket = inventory.setdefault(code, {"term": term, "refs": [], "source_groups": 0})
            if (bucket["term"] != term or term["id"] != code
                    or term["name"] != group["reason"] or term["category"] != group["category"]):
                raise ValueError("备选错因的编号、名称或定义不一致")
            bucket["refs"].append((sid, qid, digest))
            bucket["source_groups"] += len(group.get("reserve_digests") or [digest])
            add_support(support, code, sid, qid)
            if include_pending:
                matcher.register(group)
                bucket.setdefault("pending_refs", [])
    for ref, _, code in matcher.matches():
        inventory[code]["pending_refs"].append(ref)
        add_support(possible, code, ref[0], ref[1])
    for code, bucket in inventory.items():
        bucket["session_count"] = len({ref[0] for ref in bucket["refs"]})
        bucket["question_count"] = len({family for _, family in support[code]})
        bucket["ready_for_review"] = _enough_support(support[code])
        if include_pending:
            bucket["pending_session_count"] = len({ref[0] for ref in bucket["pending_refs"]})
            bucket["would_qualify_if_confirmed"] = (
                not bucket["ready_for_review"] and _enough_support(support[code] | possible[code]))
    return inventory


def _catalog_snapshot(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return read_catalog(conn)


def _merge_groups(groups):
    kept, by_id = [], {}
    for group in groups:
        code = group.get("standard_cause_id") or group.get("reserve_cause_id")
        if not code or code not in by_id:
            kept.append(group)
            if code:
                by_id[code] = group
            continue
        target = by_id[code]
        for field in ("evidence_ids", "step_ids", "review_digests", "reserve_digests"):
            if field in group or field in target:
                target[field] = sorted(set(target.get(field, [])) | set(group.get(field, [])))
        target["manifestations"].extend(group["manifestations"])
    return kept


def _materialize(state, sid, reviews, catalog, reserves):
    """只改组名、编号和对应行的标签。具体表现、步骤、学生、分数和原证据原样保留。"""
    pending = {key: value for key, value in reviews.items() if key[0] == sid}
    questions = (state.get("cause_analysis") or {}).get("questions", {})
    themes = (state.get("cause_themes") or {}).get("patterns", {})
    touched = set()
    for qid, entry in questions.items():
        for group in (entry.get("result") or {}).get("groups", []):
            reserve_id = group.get("reserve_cause_id")
            current_id = reserve_id or group.get("standard_cause_id")
            if group.get("teacher_edited") or not (current_id or group.get("catalog_rejected")):
                continue
            for digest in group.get("reserve_digests" if reserve_id else "review_digests", []):
                ref = (sid, qid, digest)
                if ref in pending and pending[ref] == current_id and (not reserve_id or reserve_id in reserves):
                    del pending[ref]
    for qid, digest, group, rows in list(_eligible(state)):
        ref = (sid, qid, digest)
        if ref not in pending:
            continue
        code = pending.pop(ref)
        touched.add(qid)
        if code is None:
            # 拒绝的是入标准库的提议，原错因仍然是本题的有效观察。
            if group.get("reserve_cause_id"):
                raise ValueError("已归并的备选不能按未审核的分组驳回")
            group["review_digests"] = [digest]
            group["catalog_rejected"] = True
            continue
        row = reserves.get(code) or catalog[code]
        if row["category"] != group["category"]:
            raise ValueError("不能用标准词条跨大类覆盖原判定")
        old, name = group["reason"], row["name"]
        if old in themes and name not in themes:
            themes[name] = dict(themes[old])
        if code in reserves:
            if group.get("reserve_cause_id"):
                raise ValueError("备选分组已经关联，不重复归并")
            fields = {"reserve_cause_id": code, "pattern_status": "candidate"}
            group.update(reserve_term=row, reserve_digests=[digest])
        else:
            fields = {"standard_cause_id": code, "pattern_status": "existing"}
            for key in ("reserve_term", "reserve_cause_id", "reserve_digests"):
                group.pop(key, None)
            group["review_digests"] = [digest]
        group.update(reason=name, **fields)
        for item in rows:
            item.pop("reserve_cause_id", None)
            item.update(pattern=name, **fields)
    if pending:
        raise ValueError("待审分组已变化、无有效归属或教师已修改，请重新核对")
    for qid in touched:
        result = questions[qid]["result"]
        result["groups"] = _merge_groups(result["groups"])
        pairs = [(g.get("kind"), g.get("category"), g.get("reason")) for g in result["groups"]]
        if len(set(pairs)) != len(pairs):
            raise ValueError("合并后与未审核或教师编辑的分组同名，请单独判断")
    return len(touched)


def _write_catalog(path, before, catalog, reviews):
    from question_bank.database.schema import connect

    with connect(path, update_read_models=False) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if read_catalog(conn) != before:
            raise ValueError("审核期间标准词表发生变化")
        for code, row in catalog.items():
            if row == before.get(code):
                continue
            conn.execute("""
                INSERT INTO standard_causes(cause_id,category,name,definition,exclusions,aliases_json,targets_json)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(cause_id) DO UPDATE SET name=excluded.name,definition=excluded.definition,
                exclusions=excluded.exclusions,aliases_json=excluded.aliases_json,targets_json=excluded.targets_json
            """, (code, row["category"], row["name"], row["definition"], row["exclusions"],
                  json.dumps(row["aliases"], ensure_ascii=False), json.dumps(row["targets"], ensure_ascii=False)))
        for ref, code in reviews.items():
            old = conn.execute("""SELECT cause_id FROM cause_group_reviews
                WHERE session_id=? AND question_ref=? AND group_digest=?""", ref).fetchone()
            if old is not None and old[0] != code:
                raise ValueError("相同证据已有不同的审核结论")
            if old is None:
                conn.execute("""INSERT INTO cause_group_reviews
                    (session_id,question_ref,group_digest,cause_id,decision) VALUES (?,?,?,?,?)""",
                    (*ref, code, "link" if code else "reject"))


def _reserve_terms(store, bank_path, sessions, proposals, catalog, decisions):
    """同一编号共享一个定义。转正时审核整组，不能留下同编号的两种状态。"""
    requested = validate_catalog(proposals, allow_unscoped=True)
    if requested.keys() & catalog.keys():
        raise ValueError("同一编号不能同时作标准和备选")
    if requested.keys() - set(decisions.values()):
        raise ValueError("备选词条必须有对应的原分组")
    scope = set(sessions)
    if getattr(store, "state_dir", None):
        scope.update(int(p.stem) for p in store.state_dir.glob("*.json") if p.stem.isdigit())
    prior = reserve_inventory(store, scope, bank_path, include_pending=False)
    terms = dict(requested)
    for code, bucket in prior.items():
        term = bucket["term"]
        if code in requested and requested[code] != term:
            raise ValueError("已有备选编号不能改作其他定义")
        linked = {decisions.get(ref) for ref in bucket["refs"]}
        if code in catalog:
            if linked != {code} or catalog[code]["category"] != term["category"]:
                raise ValueError("备选转正须带上该编号的所有有效证据且保持大类一致")
            continue
        if len(linked) == 1 and linked <= catalog.keys() and code not in decisions.values():
            # 整个备选并入另一条已有标准。
            continue
        terms[code] = term
    validate_catalog([*catalog.values(), *terms.values()], allow_unscoped=True)
    return terms, len(requested.keys() - prior.keys())


def curate(store, bank_path: Path, *, standards: list[dict], decisions: dict,
           reserves=(), teacher_confirmed_ids=(), apply: bool = False) -> dict:
    """decisions 用 review_inventory 的键，值为标准或备选编号。省略留原题，None 明确驳回。

    备选按场次原子保存，跨场读取由 reserve_inventory 汇总，批改仅召回题库已发布标准。
    转正时把备选定义放入 standards，连同该词条的 refs 和新增证据一起审核。

    先预检全部场次，再提交词表与审核记录，最后逐场原子保存。中途失败可用同一批
    输入重试；不会重判学生或重新请求模型。旧数据库升级前也可只读预演。
    """
    before = _catalog_snapshot(bank_path)
    changes = validate_catalog(standards)
    for code, row in changes.items():
        previous = before.get(code)
        if previous:
            if previous["category"] != row["category"]:
                raise ValueError("稳定编号不能换大类")
            row["aliases"] = sorted(
                (set(row["aliases"]) | set(previous["aliases"]) | {previous["name"]}) - {row["name"]})
    catalog = validate_catalog(list({**before, **changes}.values()))
    sessions = sorted({key[0] for key in decisions})
    reserve_terms, new_reserves = _reserve_terms(store, bank_path, sessions, reserves, catalog, decisions)
    standard_reviews = {ref: code for ref, code in decisions.items() if code not in reserve_terms}
    inventory = review_inventory(store, sessions, bank_path, include_reserves=True)
    support = defaultdict(set)
    for ref, code in standard_reviews.items():
        if code is not None and code not in catalog:
            raise ValueError("审核指向不存在的标准编号")
        family = inventory.get(ref, {}).get("bank_family")
        if family is not None:
            support[code].add((ref[0], family))
    for code in changes.keys() - before.keys() - set(teacher_confirmed_ids):
        if not _enough_support(support[code]):
            raise ValueError("新增标准须经教师确认，或有至少两场不同题目的已审核证据")
    counts = {"new_standards": len(changes.keys() - before.keys()),
              "updated_standards": sum(before[k] != changes[k] for k in changes.keys() & before.keys()),
              "links": sum(value is not None for value in standard_reviews.values()),
              "new_reserves": new_reserves,
              "reserve_links": len(decisions) - len(standard_reviews),
              "rejected": sum(value is None for value in decisions.values()),
              "changed_questions": 0, "saved_sessions": [], "pending_sessions": []}
    for sid in sessions:
        counts["changed_questions"] += _materialize(store.load(sid) or {}, sid, decisions, catalog, reserve_terms)
    if not apply:
        return counts
    from backend.class_analysis import _save_lock

    with _save_lock:
        if standard_reviews or changes:
            _write_catalog(bank_path, before, catalog, standard_reviews)
        for sid in sessions:
            try:
                state = store.load(sid) or {}
                if _materialize(state, sid, decisions, catalog, reserve_terms):
                    store.save(sid, **{k: state[k] for k in ("cause_analysis", "error_records", "cause_themes")
                                      if k in state})
                    counts["saved_sessions"].append(sid)
            except (OSError, ValueError):
                counts["pending_sessions"].append(sid)
    return counts
