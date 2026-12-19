"""One projection for the embedded stage, fullscreen lessons and offline HTML."""

import base64
import json
import re
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image

from backend.reporting.analysis_report_exporter import _report_math_assets

from .presentation_assets import PresentationAssets
from .stage_formula import rich_markup
from .stage_materials import crop
from .store import LessonError
from .variants import selected_variant_content

_ASSETS = Path(__file__).with_name("assets") / "v4"


@lru_cache(maxsize=2)
def _template(private):
    def read(name):
        return (_ASSETS / name).read_text(encoding="utf-8")

    scripts = ["scenes.js", "player.js", "controls.js"]
    if private:
        scripts.insert(0, "audience.js")
    return (
        read("shell.html")
        .replace("<!--math-->", _report_math_assets())
        .replace("/*stage*/", read("stage.css"))
        .replace("/*player*/", "\n".join(read(name) for name in scripts))
    )


def variant_ids(deck):
    return list(
        dict.fromkeys(
            v
            for card in deck["cards"].values()
            for item in card["items"]
            if (teaching := item.get("teaching"))
            and teaching["included"]
            and teaching["plugins"]["variants"]
            for v in teaching["variantIds"]
        )
    )


def _variants(options, content, assets):
    for option in options:
        data = content.get(str(option["id"]))
        if not data:
            continue
        yield {
            "id": option["id"],
            "match": assets.text(option["match"]),
            "stem": assets.fragment(rich_markup(data["stem_html"]), data["assets"]),
            "answer": assets.fragment(rich_markup(data["answer_html"]), data["assets"]),
        }


def materials(source, qid, bank_path, root):
    for card in source["cards"].values():
        if any(item["id"] == qid for item in card["items"]):
            options = card.get("variant_candidates", [])
            assets = PresentationAssets(source["classroom"])
            content = selected_variant_content(source, bank_path, root, ids=[v["id"] for v in options])
            return {"variants": list(_variants(options, content, assets)), "images": assets.images}
    raise LessonError("本题已不在讲评范围中。", status=404)


def _thumbnail(src, box):
    # Work only on the already masked, re-encoded JPEG. Keep native proportions.
    with Image.open(BytesIO(base64.b64decode(src.split(",", 1)[1]))) as image:
        x, y, w, h = box or (0, 0, 1, 1)
        region = image.crop(
            (x * image.width, y * image.height, (x + w) * image.width, (y + h) * image.height)
        )
        region.thumbnail((640, 640), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        region.save(buffer, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def sample_preview(source, qid, key, media):
    stage = source.get("stage") or {}
    for sample in stage.get("pools", {}).get(qid, []):
        if sample["id"] == key:
            assets = PresentationAssets(source["classroom"])
            view = crop(media, stage["sid"], sample, assets)
            if view:
                return {
                    "src": _thumbnail(assets.images[view["image"]], view["workBox"]),
                    "workBox": view["workBox"],
                }
            return {"src": None, "workBox": None}
    raise LessonError("当前题目没有这份样本。", status=404)


def _project(q, item, card, pool, context):
    config = item["teaching"]
    plugins = config["plugins"]
    if not plugins["steps"]:
        q["steps"] = []
    if not plugins["clue"]:
        for key in ("hidden", "model", "method", "prerequisite"):
            q[key] = ""
    if not plugins["reference"]:
        q["reference"] = None
    q.update(
        diagnosis=plugins["diagnosis"],
        chart=plugins["chart"] and q["objective"],
        variants=[],
        countdown=config["countdown"],
    )
    if plugins["variants"]:
        options = {v["id"]: v for v in card.get("variant_candidates", [])}
        ordered = [options[k] for k in config["variantIds"] if k in options]
        q["variants"] = list(_variants(ordered, context["variants"], context["assets"]))
    if plugins["paper"]:
        by_id = {s["id"]: s for s in pool}
        for key in config["sampleIds"]:
            if key not in by_id:
                continue
            view = crop(context["media"], context["sid"], by_id[key], context["assets"])
            if view:
                q["contrast" if "sample" in q else "sample"] = view
        q["compare"] = config["displayMode"] == "compare" and "contrast" in q
    return q


def project(deck, media, variants, private, *, start=None, page="diagnosis", cancel=lambda: None):
    stage = deck.get("stage")
    if not stage:
        raise LessonError("当前草稿缺少学情快照，请先同步成绩。", status=409)
    assets = PresentationAssets(deck["classroom"])
    context = {"assets": assets, "media": media, "sid": stage["sid"], "variants": variants}
    questions = {q["id"]: dict(q, order=i) for i, q in enumerate(stage["questions"])}
    selected = []
    for block in deck["views"][deck["view"]]:
        for cid in block["cards"]:
            card = deck["cards"][cid]
            for item in card["items"]:
                qid = item["id"]
                if item["teaching"]["included"] and qid in questions:
                    cancel()
                    selected.append(
                        _project(questions[qid], item, card, stage["pools"].get(qid, []), context)
                    )
    if not selected:
        raise LessonError("请至少勾选一道有成绩的题目。")
    payload = {key: stage[key] for key in ("sid", "overview", "topics", "praise", "imported")}
    payload.update(
        questions=selected,
        private=private,
        scope=stage["scope"] if private else "课堂讲评",
        view=deck["view"],
        opening=deck["settings"]["opening"],
        start=start,
        page=page,
    )
    if private:
        payload.update(audience=stage["audience"], groups=stage["groups"])
    else:
        # No editor model, sample IDs, profile maps or group membership can enter the share JSON.
        payload["groups"] = [{"count": group["count"]} for group in stage["groups"]]
        payload["overview"] = {k: v for k, v in stage["overview"].items() if k != "classes"}
    used = set(re.findall(r"image-[0-9a-f]{24}", json.dumps(payload)))
    payload["images"] = {k: v for k, v in (stage["images"] | assets.images).items() if k in used}
    return payload


def render_stage(deck, media, variants, mode, **options):
    private = mode == "classroom"
    payload = project(deck, media, variants, private, **options)
    if not private:
        # Scan the readable payload, excluding binary data and content hashes.
        text = json.dumps({k: v for k, v in payload.items() if k != "images"}, ensure_ascii=False)
        identities = deck["classroom"]
        if any(
            value in text
            for field in ("redact", "codes")
            for value in identities.get(field, [])
            if value and (not value.isdigit() or len(value) >= 5)
        ):
            raise LessonError("分享内容未通过隐私检查，已停止导出。")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    html = _template(private).replace("<!--payload-->", data.replace("<", r"\u003c"))
    return html, len(payload["questions"]), len(payload["images"])
