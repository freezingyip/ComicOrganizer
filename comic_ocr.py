#!/usr/bin/env python3
"""Local macOS Vision OCR for candidate comic copyright pages.

Usage: python3 comic_ocr.py image1.jpg [image2.png ...]
Output: JSON with pages, metadata and warnings. `pages` retains image paths and
both language passes, including confidence and normalized bounding boxes.
This module performs no networking. Build vision_ocr alongside this file to
avoid requiring Xcode command line tools on the destination machine.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unicodedata

ROOT = Path(__file__).resolve().parent
ORIGINAL_LABEL = re.compile(r"^\s*[(（]?\s*(?:原名|原著名|原書名|原书名)\s*[：:]")
ROLE_ORDER = ("原作", "漫畫", "角色原案", "作者")
# Vision may split widely spaced role characters into separate boxes.
# Accept the spaces inserted when the boxes are joined on the same row.
ROLE_PREFIX = r"[\s■□●▪◆◇・]*"
ROLE_LABELS = r"角\s*色\s*(?:原\s*案|設\s*計)|原\s*作|漫\s*[畫画]|作\s*[畫画]|[作著]\s*者"
ROLE_PATTERN = re.compile(rf"^{ROLE_PREFIX}({ROLE_LABELS})(?:\s*[：:/／]\s*|\s+)(.+?)\s*$")
COMBINED_ORIGINAL_LABEL = re.compile(
    rf"((?:^|[：:/／]){ROLE_PREFIX})分\s*[鏡镜]\s*[・･•·‧／/&＆、，,＋+及與与]\s*原\s*作(?=\s*[：:/／]|\s+)"
)
# A colophon may combine credits on one line, such as
# 「作者：原作：鳥山 明／漫畫：とよたろう」. Split only on a slash
# followed by a recognized role label, not slashes within imprint names.
NESTED_ROLE_SPLIT = re.compile(rf"\s*[/／]\s*(?=(?:{ROLE_LABELS})\s*[：:])")
PUBLISHER_LABELS = r"發\s*行\s*所|发\s*行\s*所|出版\s*發行|出版\s*发行|出版者|出版\s*社"
PUBLISHER_PATTERN = re.compile(rf"^{ROLE_PREFIX}(?:(?:{PUBLISHER_LABELS})(?:\s*[：:/／]\s*|\s+)|出版\s*[：:/／]\s*)(\S.*?)\s*$")
# Keep the legacy 發行： spelling as a fallback. This line can describe a
# distributor, so it must not override an explicitly labeled publisher.
DISTRIBUTOR_PATTERN = re.compile(rf"^{ROLE_PREFIX}(?:發行|发行)\s*[：:]\s*(\S.*?)\s*$")
PUBLISHERS = (("台灣角川", ("台灣角川", "台湾角川", "角川")), ("東立", ("東立", "东立")),
              ("長鴻", ("長鴻", "长鸿")), ("青文", ("青文",)),
              ("尖端", ("尖端",)), ("知翎文化", ("知翎",)),
              ("未來數位", ("未來數位", "未来数位")))
# Strong branding hints in the electronic book's own copyright page. These
# are weaker than an explicitly labelled publisher and must be disclosed.
PUBLISHER_BRANDS = (("東立", ("東立電子書城", "东立电子书城", "ebook.tongli.com.tw")),)


def helper_path() -> Path:
    bundled = ROOT / "vision_ocr"
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return bundled
    source = ROOT / "vision_ocr.swift"
    if not source.is_file():
        raise RuntimeError("找不到文字辨識程式 vision_ocr.swift")
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()[:12]
    target = Path(tempfile.gettempdir()) / f"comic-vision-ocr-{fingerprint}"
    if target.is_file() and os.access(target, os.X_OK):
        return target
    # Compiling uses a private module cache; it doesn't require access to the
    # user's home directory and supports environments with a restricted cache.
    with tempfile.TemporaryDirectory(prefix="comic-vision-build-") as tmp:
        built = Path(tmp) / "vision_ocr"
        proc = subprocess.run(["/usr/bin/swiftc", "-module-cache-path", str(Path(tmp) / "cache"),
                               "-O", str(source), "-o", str(built)],
                              text=True, capture_output=True)
        if proc.returncode:
            raise RuntimeError("無法編譯本機文字辨識程式：" + proc.stderr.strip())
        os.replace(built, target)
    return target


def cleanup(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", s)).strip(" \t：:・,，。")


def publisher_name(s: str) -> str:
    if re.match(r"^(?:(?:西元|民國)\s*)?[0-9０-９]{2,4}\s*[年./／-]", s):
        return ""
    for short, terms in PUBLISHERS:
        if any(term in s for term in terms):
            return short
    # Do not guess from copyright / source publisher credits. Only an explicit
    # publisher-labelled line reaches here.
    return re.sub(r"(?:股份有限公司|有限公司|出版社|出版公司|出版事業|出版)$", "", s).strip()


def _line_groups(lines: list[dict]) -> list[list[dict]]:
    """Join OCR fragments only when their boxes are on the same printed row.

    Colophons often put a label and value in separate columns. Use bounding-box
    midpoints and a limited horizontal gap, not adjacency in reading order:
    the next item in reading order may instead belong to another row.
    """
    groups: list[list[dict]] = []
    for item in lines:
        text = item.get("text", "").strip()
        if not text:
            continue
        if not all(isinstance(item.get(k), (int, float)) for k in ("x", "y", "width", "height")):
            groups.append([item])
            continue
        x, y, h = item["x"], item["y"], item["height"]
        center = y + h / 2
        best = None
        for group in reversed(groups):
            last = group[-1]
            if not all(isinstance(last.get(k), (int, float)) for k in ("x", "y", "width", "height")):
                continue
            last_h = last["height"]
            last_center = last["y"] + last_h / 2
            gap = x - (last["x"] + last["width"])
            if abs(center - last_center) <= 0.5 * min(h, last_h) and -0.005 <= gap <= 0.08:
                best = group
                break
        if best is None:
            groups.append([item])
        else:
            best.append(item)
    return [sorted(group, key=lambda item: item.get("x", 0)) for group in groups]


def _coalesce_lines(lines: list[dict]) -> list[str]:
    return [cleanup(" ".join(item["text"].strip() for item in row)) for row in _line_groups(lines)]


def _creator_entries(text: str) -> list[tuple[str, str]]:
    """Extract labeled creators without treating wrapper labels as a name."""
    # A single credit can combine the storyboard and original creator.
    # Normalize the role before splitting so an internal slash stays in the label.
    text = COMBINED_ORIGINAL_LABEL.sub(r"\g<1>原作", text)
    parts = NESTED_ROLE_SPLIT.split(text)
    if not parts:
        return []
    first = ROLE_PATTERN.match(parts[0])
    if first and re.sub(r"\s+", "", first[1]) in ("作者", "著者") and ROLE_PATTERN.match(first[2]):
        # The leading 作者 is a wrapper, not an additional creator.
        parts[0] = first[2]
    entries = []
    for part in parts:
        match = ROLE_PATTERN.match(part)
        if not match:
            continue
        raw_role = re.sub(r"\s+", "", match[1])
        role = {"漫画":"漫畫", "作畫":"漫畫", "作画":"漫畫", "角色設計":"角色原案", "著者":"作者"}.get(raw_role, raw_role)
        name = cleanup(match[2])
        # Imprint details are not part of the original creator's name.
        if role == "原作":
            name = re.sub(r"\s*[（(][^）)]*(?:ノベル|文庫|クリエイティ|[Ss][Bb]クリエイティ|\bGA\b)[^）)]*[）)]\s*$", "", name).strip()
        # Vision may introduce word spacing within a CJK ideographic name.
        name = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", name)
        if name:
            entries.append((role, name))
    return entries


def _page_fields(lines: list[dict]) -> dict:
    texts = _coalesce_lines(lines)
    authors = {}
    publishers = []
    distributors = []
    title = ""
    for i, text in enumerate(texts):
        for role, name in _creator_entries(text):
            authors.setdefault(role, name)
        published = PUBLISHER_PATTERN.match(text)
        distributed = DISTRIBUTOR_PATTERN.match(text)
        if published or distributed:
            val = publisher_name(cleanup((published or distributed)[1]))
            if val:
                (publishers if published else distributors).append(val)
        # Usually a printed book title appears immediately above 原名/原著名.
        if not title and ORIGINAL_LABEL.match(text) and i:
            candidate = texts[i-1]
            if len(candidate) > 1 and not re.search(r"(?:https?://|www\.|電子書城|版權|出版|日期)", candidate, re.I):
                title = cleanup(re.sub(r"\s*(?:Vol\.?\s*)?\d+\s*$", "", candidate, flags=re.I))
    # Some colophons center a publisher label on one line and the company
    # directly underneath. Pair only geometrically adjacent, aligned boxes;
    # requiring a company / publisher indicator avoids assigning a nearby
    # individual or printer as the publisher.
    labels = {"出版發行", "出版发行", "發行所", "发行所", "出版社", "出版者"}
    rectangles = [item for item in lines if all(isinstance(item.get(k), (int, float)) for k in ("x", "y", "width", "height"))]
    for label in rectangles:
        raw = re.sub(r"[\s■□●▪◆◇・：:/／]", "", label.get("text", ""))
        if raw not in labels:
            continue
        candidates = []
        for item in rectangles:
            if item is label:
                continue
            value = cleanup(item.get("text", ""))
            if not value or not (re.search(r"公司|出版社|出版公司|書局|书局", value) or any(term in value for _, terms in PUBLISHERS for term in terms)):
                continue
            gap = label["y"] - (item["y"] + item["height"])
            overlap = min(label["x"] + label["width"], item["x"] + item["width"]) - max(label["x"], item["x"])
            if -0.2 * min(label["height"], item["height"]) <= gap <= 0.75 * max(label["height"], item["height"]) and overlap >= 0.5 * min(label["width"], item["width"]):
                candidates.append((abs(gap), value))
        if candidates:
            val = publisher_name(min(candidates)[1])
            if val and val not in publishers:
                publishers.append(val)
    branded_publishers = []
    # Avoid treating an unrelated ad or Japanese rights-holder as the local
    # publisher. Only consider the branding when the page also contains
    # copyright-page evidence. Explicit publisher labels always take priority.
    is_colophon = bool(authors) or any(re.search(r"(?:ISBN|版權所有|版权所有)", text, re.I) for text in texts)
    if is_colophon:
        for publisher, markers in PUBLISHER_BRANDS:
            if any(marker.casefold() in text.casefold() for marker in markers for text in texts):
                branded_publishers.append(publisher)
    return {"title": title, "authors": authors, "publishers": publishers or distributors,
            "publisher_via_distribution": bool(distributors) and not publishers,
            "branded_publishers": branded_publishers}


def parse_pages(pages: list[dict]) -> tuple[dict, list[str]]:
    """Collect metadata conservatively: ambiguity is surfaced, never hidden."""
    # Prefer pages with explicit author or publisher labels, not cover art or
    # a stray source-publisher credit elsewhere in an EPUB.
    candidates = []
    errors = []
    for page in pages:
        passes = page.get("passes", [])
        for p in passes:
            if p.get("error"):
                errors.append(f"{Path(page['path']).name} ({p.get('language')}): {p['error']}")
                continue
            fields = _page_fields(p.get("lines", []))
            if fields["authors"] or fields["publishers"] or fields["branded_publishers"]:
                # A page with an explicit local publisher and creator credits is
                # stronger evidence than promotional covers or marketing pages.
                # Never discard weaker evidence: unrelated conflicts are shown.
                fields["priority"] = 2 if fields["publishers"] else (1 if fields["title"] or fields["branded_publishers"] else 0)
                candidates.append(fields)
    metadata = {"title": "", "authors": [], "author_candidates": [], "publisher": ""}
    warnings = []
    if not candidates:
        warnings.append("沒有找到可辨識的版權頁欄位，請查看頁面並手動輸入。")
    # zh-Hant pass precedes ja-JP on each page. Values remain transparent
    # when multiple pages or passes disagree.
    def is_romanized_extension(authoritative, alternative):
        """Weaker source adds a Latin spelling after the same CJK name.

        No transliteration is guessed and the value used is never altered: we
        only recognize an exact CJK prefix and a Latin-only suffix. This is not
        applied to two equally authoritative pages or genuinely different names.
        """
        if not re.fullmatch(r"[\u3400-\u9fff]+", authoritative):
            return False
        prefix = re.escape(authoritative)
        return bool(re.fullmatch(prefix + r"\s+[A-Za-z][A-Za-z .'-]*", alternative))

    def select(values, label, *, creator=False):
        # Each item is (value, evidence strength). Choose strongest first,
        # keeping any conflicting values visible in the warning.
        present = [(v, rank) for v, rank in values if v]
        if not present:
            return ""
        best = max(rank for _, rank in present)
        chosen = next(v for v, rank in present if rank == best)
        other = []
        for value, rank in present:
            if value == chosen:
                continue
            if creator and rank < best and is_romanized_extension(chosen, value):
                continue
            if value not in other:
                other.append(value)
        if other:
            warnings.append(f"{label}辨識結果不一致：{' / '.join([chosen] + other)}，請確認。")
            if creator:
                metadata["author_candidates"].extend(
                    {"role": label, "name": value} for value in [chosen] + other
                )
        return chosen
    metadata["title"] = select([(c["title"], c["priority"]) for c in candidates], "書名")
    explicit_publishers = [(p, c["priority"]) for c in candidates if not c["publisher_via_distribution"] for p in c["publishers"]]
    distribution_publishers = [(p, c["priority"]) for c in candidates if c["publisher_via_distribution"] for p in c["publishers"]]
    branded_publishers = [(p, c["priority"]) for c in candidates for p in c["branded_publishers"]]
    metadata["publisher"] = select(explicit_publishers or distribution_publishers, "出版社")
    if metadata["publisher"]:
        metadata["publisher_evidence"] = "explicit" if explicit_publishers else "distribution"
    if not metadata["publisher"] and branded_publishers:
        metadata["publisher"] = select(branded_publishers, "出版社")
        metadata["publisher_evidence"] = "brand"
        warnings.append("出版社根據版權頁上的電子書品牌推測，請確認。")
    elif metadata["publisher"] and any(p != metadata["publisher"] for p, _ in branded_publishers):
        warnings.append("版權頁中的出版社與電子書品牌不一致，請確認。")
    for role in ROLE_ORDER:
        val = select([(c["authors"].get(role, ""), c["priority"]) for c in candidates], role, creator=True)
        if val:
            metadata["authors"].append({"role": role, "name": val})
    # Some pages repeat the same explicit credits under a generic 作者 label.
    # Suppress it only when every component matches an already labeled creator;
    # leave genuinely new names and ambiguous lines visible for user review.
    specific = {a["name"] for a in metadata["authors"] if a["role"] != "作者"}
    def redundant_generic(entry):
        if entry["role"] != "作者" or not specific:
            return False
        names = [cleanup(n) for n in re.split(r"\s*[×／/]\s*", entry["name"]) if cleanup(n)]
        return bool(names) and all(n in specific for n in names)
    metadata["authors"] = [a for a in metadata["authors"] if not redundant_generic(a)]
    for label, present in (("書名", metadata["title"]), ("作者", metadata["authors"] or metadata["author_candidates"]), ("出版社", metadata["publisher"])):
        if not present:
            warnings.append(f"未能確認{label}，請手動確認。")
    if errors:
        warnings.extend(errors)
    return metadata, warnings


def refine_creators(page: dict) -> None:
    """Retry small, low-confidence credit lines on the confirmed colophon."""
    def has_box(line):
        return all(isinstance(line.get(k), (int, float)) for k in ("x", "y", "height", "width"))

    credit_value = re.compile(r"^([^：:]+)[：:]\s*(\S.*?)\s*$")
    pending = []
    for recognition in page.get("passes", []):
        for row in _line_groups(recognition.get("lines", [])):
            if not all(has_box(line) for line in row):
                continue
            entries = _creator_entries(" ".join(line["text"].strip() for line in row))
            if len(entries) != 1:
                continue
            fields = [line for line in row if credit_value.fullmatch(line["text"].strip())]
            if len(fields) != 1:
                continue
            field = fields[0]
            if 0 < field.get("confidence", 1) < 0.5 and 0 < field["height"] <= 0.035:
                pending.append((row, field, entries[0][0]))
    if not pending:
        return
    boxes = [line for row, _, _ in pending for line in row]
    left = max(0, min(line["x"] for line in boxes) - 0.025)
    bottom = max(0, min(line["y"] for line in boxes) - 0.01)
    right = min(1, max(line["x"] + line["width"] for line in boxes) + 0.035)
    top = min(1, max(line["y"] + line["height"] for line in boxes) + 0.01)
    width, height = right - left, top - bottom
    if not (0 < width <= 0.8 and 0 < height <= 0.35):
        return
    try:
        proc = subprocess.run([str(helper_path()), "--credit-region",
                               *map(str, (left, bottom, width, height)), page["path"]],
                              capture_output=True, text=True, timeout=10, check=True)
        retry_lines = json.loads(proc.stdout)[0]["passes"][0]["lines"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        return

    for row, field, role in pending:
        label = credit_value.fullmatch(field["text"].strip())[1]
        values = {}
        for line in retry_lines:
            if not has_box(line) or line.get("confidence", 0) < 0.5:
                continue
            refined = credit_value.fullmatch(line["text"].strip())
            if not refined:
                continue
            label_matches = cleanup(refined[1]) == cleanup(label)
            if not label_matches and [r for r, _ in _creator_entries(line["text"])] != [role]:
                continue
            x = left + line["x"] * width
            y = bottom + (line["y"] + line["height"] / 2) * height
            if abs(y - (field["y"] + field["height"] / 2)) > 0.45 * field["height"]:
                continue
            if not row[0]["x"] - 0.012 <= x <= field["x"] + 0.025:
                continue
            values[refined[2]] = max(line["confidence"], values.get(refined[2], 0))
        if len(values) == 1:
            value, confidence = next(iter(values.items()))
            field.update(text=f"{label}：{value}", confidence=confidence)


def recognize(image_paths: list[str]) -> dict:
    if not image_paths:
        raise ValueError("請提供至少一張版權頁圖片")
    paths = [str(Path(p).resolve()) for p in image_paths]
    for path in paths:
        if not Path(path).is_file():
            raise FileNotFoundError(path)
    proc = subprocess.run([str(helper_path()), *paths], capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError("本機文字辨識失敗：" + proc.stderr.strip())
    pages = json.loads(proc.stdout)
    metadata, warnings = parse_pages(pages)
    return {"pages": pages, "metadata": metadata, "warnings": warnings}


def main() -> int:
    parser = argparse.ArgumentParser(description="本機辨識漫畫版權頁")
    parser.add_argument("images", nargs="+", help="版權頁候選圖片路徑")
    args = parser.parse_args()
    try:
        print(json.dumps(recognize(args.images), ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
