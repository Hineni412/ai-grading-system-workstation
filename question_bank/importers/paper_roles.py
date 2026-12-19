
"""Recognise companion files before a list of numbered solutions becomes a paper."""
from __future__ import annotations

from pathlib import Path
import re
import unicodedata
from zipfile import ZipFile

from lxml import etree


def _sample(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        import fitz
        with fitz.open(path) as document:
            return "\n".join(document[i].get_text()[:12000] for i in range(min(2, len(document))))
    with ZipFile(path) as archive, archive.open("word/document.xml") as stream:
        # Stop at the first few paragraphs even on a book-sized teacher edition.
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        lines = []
        for _, p in etree.iterparse(stream, events=("end",), tag=ns+"p",
                                    no_network=True, resolve_entities=False, load_dtd=False):
            line = "".join(t.text or "" for t in p.iter(ns+"t")).strip()
            if line:
                lines.append(line[:800])
            p.clear()
            if len(lines) >= 100:
                break
        return "\n".join(lines)


def document_role(path: Path, title: str = "") -> str:
    try:
        sample = _sample(path)
    except Exception:
        # Let the actual parser report corrupt/encrypted/unsupported files.
        sample = ""
    return classify_text(sample, title or path.stem)


def contains_solutions(path: Path) -> bool:
    sample = _sample(path)
    return bool(re.search(r"【(?:答案|解析|详解)】|(?:^|\n)\s*(?:参考)?答案\s*[:：]?\s*(?:\n|$)", sample))


def classify_text(sample: str, title: str) -> str:
    lines = [re.sub(r"\s+", "", line) for line in unicodedata.normalize("NFKC", sample).splitlines() if line.strip()]
    head = "".join(lines)[:150]
    heading = lines[0][:80] if lines else ""
    title = re.sub(r"\s+", "", unicodedata.normalize("NFKC", title))
    question = re.compile(r"^(?:第?\d{1,3}[.、题]|第[一二三四五六七八九十]+题)")
    key = re.compile(r"(?:参考答案|答案(?:及解析|与解析|详解)?|参考解答|试题解析|解题过程)(?:及评分(?:标准|细则))?[:(（第\d\-页]*$")
    first = next((i for i, v in enumerate(lines) if question.match(v)), len(lines))
    headers = lines[:min(first, 5)]
    if any(re.search(r"(?:试题|试卷|习题|练习)(?:及|与|含|附|带|和)(?:参考)?答案", t) for t in (heading, title)):
        return "paper"
    if (re.match(r"^(?:参考)?答案(?:第|共|[:(]|$)", heading)
            or re.search(r"(?:参考答案|答案及解析|评分参考)$", heading)):
        return "answer"
    if heading.startswith("答案") and sample.count("…") > 5 and "题号" in sample:
        return "answer"
    # Inline solutions, or an answer section following the questions, belong to this paper.
    if first < len(lines) and (any("【答案】" in v or key.fullmatch(v) for v in lines[first+1:])
                               or "【答案】" in lines[first]):
        return "paper"
    if any(re.search(r"(?:答题卡|答题纸|答题卷)(?:第?\d*页?)?$", v) for v in headers):
        return "card"
    if any(re.search(r"(?:评分细则|评分标准|阅卷细则|评分说明)$", v) and "答案" not in v for v in headers):
        return "rubric"
    if any(key.search(v) and not re.search("请|填写|写在|试题和|选择正确", v) for v in headers):
        return "answer"
    if ("答案" in head[:45] and "题号" in head and
            ("答案" in head[head.find("答案")+2:] or sample.count("…") > 5)):
        return "answer"
    # A name alone is weak evidence; keep the teacher's option to import it.
    if re.search(r"(?:答案|参考解答|评分细则|评分标准|答题卡|答题纸|答题卷|试题解析)$", title):
        if re.search(r"答题[卡纸卷]$", title) and first == len(lines):
            return "card"
        if re.search(r"评分(?:细则|标准)$", title) and first == len(lines):
            return "rubric"
        numbered = [line for line in lines if question.match(line)]
        if key.search(title) and (not lines or "题号" in head or "解:" in head or sample.count("…") > 5
                                 or (numbered and all(re.fullmatch(r"\d+[.、][A-D0-9.,\-+]+", s) for s in numbered))):
            return "answer"
        return "unknown"
    return "paper"


def matching_stem(filename: str) -> str:
    base = re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", Path(filename).stem)).casefold()
    return re.sub(r"(?:参考答案|答案及解析|答案|参考解答|试卷|试题|题目|试题卷|学生版|教师版)+$", "", base)


ROLE_LABELS = {
    "answer": "独立答案，未单独生成题目",
    "card": "答题卡，已跳过",
    "rubric": "评分材料，未单独生成题目",
    "unknown": "文件用途不明确，暂未入库",
}
