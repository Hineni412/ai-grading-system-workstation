"""Synthetic math model for isolated test stores only."""
import json
import re


class MathModel:
    profile = "数学模型替身 · 0 元"

    def __init__(self):
        self.calls = []

    def send(self, phase, messages, attempt_id, cancelled):
        self.calls.append((phase, messages))
        text = messages[1]["content"]
        if isinstance(text, list):
            text = text[0]["text"]
        if phase == "question":
            data = json.loads(text.split("<board_data>\n")[1].split("\n</board_data>")[0])
            kind = data["params"]["type"]
            n = 2 + sum(1 for stage, _ in self.calls if stage == "question")
            value = n ** 2 + 2
            stem = f"已知函数 $y=x^2-{2*n}x+m$ 的最小值为 2，求 $m$ 的值。"
            answer = str(value)
            options = []
            if kind in ("单选", "多选"):
                options = [{"label": label, "text": str(value + delta)} for label, delta in zip("ABCD", [-4,-2,0,2])]
                answer = "C"
                if kind == "多选":
                    stem += " 选出所有正确结论。"
                    options[-1]["text"] = f"对称轴为 $x={n}$"
                    answer = "CD"
            if kind == "判断":
                stem = stem.replace("求 $m$ 的值。", f"则 $m={value}$。判断正误。")
                answer = "正确"
            if kind == "填空":
                stem = stem.replace("求 $m$ 的值。", "$m=$____。")
            result = dict(type=kind, stem=stem, options=options, answer=answer, knowledgePoints=["二次函数的最值"],
                          explanation=f"配方得到 $y=(x-{n})^2+m-{n*n}$（3分）。令 $m-{n*n}=2$，解得 $m={value}$（3分）。")
        elif phase in ("figure_stem", "figure_explanation"):
            data = json.loads(text.split("<board_data>\n")[1].split("\n</board_data>")[0])
            q = data["question"]
            n = int(re.search(r"-(\d+)x", q["stem"])[1]) // 2
            assert (data["target"] == "stem") == ("answer" not in q)
            spec = data.get("previous_spec") or dict(
                version=1, kind="coordinate", view={"x": [-1, n+4], "y": [-1, 10]},
                axes={"x": {"label": "x", "step": 1}, "y": {"label": "y", "step": 2}},
                points=[{"id": "P", "at": [n, 2], "label": ""}],
                items=[{"type": "function", "expr": f"(x-{n})^2+2"}])
            if phase == "figure_explanation":
                spec["points"][0]["label"] = f"({n}, 2)"
                spec["items"].append({"type": "polyline", "points": [[n, 0], "P", [0, 2]], "style": "dashed"})
            if '"标出顶点"' in text:
                spec["points"][0]["label"] = "P"
            result = dict(spec=spec, assumptions=[], summary="二次函数的图象")
        elif phase == "blind_verify":
            data = json.loads(text.split("\n")[1])
            assert set(data) == {"question"} and set(data["question"]) == {"type", "stem", "options"}
            n = int(re.search(r"-(\d+)x", data["question"]["stem"])[1]) // 2
            answer = {"单选":"C", "多选":"CD", "判断":"正确"}.get(data["question"]["type"], str(n*n+2))
            result = dict(blindSteps="配方求最值", blindAnswer=answer, wellPosed=True, scopeClean=True,
                          diagnosis="")
        elif phase == "analysis":
            q = json.loads(text)
            ans, exp = q["answer_text"].split("\n", 1)
            n = int(re.search(r"-(\d+)x", q["question_text"])[1]) // 2
            goal = "用配方法求出最小值，再反求常数项。"
            step = f"配成完全平方后，能说明为何还要减去 ${n*n}$。"
            observed = q.get("training_context", {}).get("observed_error", "")
            if "漏减" in observed:
                goal = "配方时抵消补入的常数，保持等式成立。"
            elif "符号" in observed:
                goal = "通过平方项取零判断顶点横坐标的符号。"
                step = f"能从 $x-{n}=0$ 得到 $x={n}$，说明符号的由来。"
            elif "自变量" in observed:
                goal = "说明函数最小值及对应的自变量取值。"
                step = f"能完整说明当 $x={n}$ 时函数最小值为 $2$。"
            reasons = {"A": "可能把最小值也变号，误将补入的常数减去 $2$。",
                       "B": "可能只算出补入的常数，遗漏了最小值 $2$。",
                       "D": "可能重复加了两次最小值 $2$。"}
            training = dict(training_goal=goal, mastery_criteria=[step, f"能由 $m-{n*n}=2$ 求出 $m={n*n+2}$。"],
                            distractors=[dict(label=k, reason=reasons[k]) for k in q.get("distractor_labels", [])])
            point = dict(evidence_point_id="point-1", step_index=1, target="配方后抵消补入的常数",
                         justification="二次函数的最值", answer_anchor=ans, observable_evidence=ans,
                         depends_on=[], fine_term_links=[], equivalent_rules=[], counterexamples=[])
            part = dict(part_id="part-1", label="", canonical_answer=ans, full_answer=exp, accepted_forms=[],
                        response_mode="process_required" if q["question_type"]=="解答题" else "exact_objective",
                        proof_obligations=[], visual_requirements=[], deduction_policy=["代入最值核对参数"],
                        allow_alternative_methods=True, evidence_points=[point])
            feature = dict(part_id="part-1", part_label="", solo=2, reasoning=1, computation=1, context=0,
                           context_kind="无情境", hidden=0, cases=0, param_dynamic=1, trap=0, knowledge=1,
                           evidence="先配方，再由最小值求参数")
            result = dict(tags=dict(method_tags=["配方法"], ability_tags=[], thought_tags=[], math_model_tags=[],
                                    special_type_tags=[], part_features=[feature], reason="由顶点式反求参数"), parts=[part])
            if "training_context" in q:
                result["training"] = training
        else:
            assert phase == "links"
            offered = json.loads(text)["candidates"]
            term = next(t for t in offered if "二次函数" in t and t.endswith("的最值"))
            result = {"links": [{"evidence_point_id": "point-1", "term": term, "role": "direct"}]}
        return json.dumps(result, ensure_ascii=False), {"input_tokens": 20, "output_tokens": 30, "cost": 0}
