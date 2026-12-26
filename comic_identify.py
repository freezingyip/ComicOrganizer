#!/usr/bin/env python3
"""Identify a comic using its own scanned or embedded copyright pages.

No filename or parent-folder text is used as title or volume evidence. An
unclear or absent copyright page is returned as unidentified for manual review.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
import zipfile

import comic_backend
import comic_ocr

_ORIGINAL = comic_ocr.ORIGINAL_LABEL
_DISALLOWED = re.compile(r'(?:https?://|www\.|電子書城|电子书城|版權所有|版权所有|出版日期|出版發行|發行所|出版社|ISBN|©|^譯者|^译者|^原作|^漫畫|^漫画|^作者|^角色原案)', re.I)
_IMPRINT = re.compile(r'^(?:青年館)$|\bComics\b.*\bSeries$', re.I)
_PUBLICATION_DATE = re.compile(r'(?:出版日期|出版年月|發行日期|上線日期|上线日期)\s*[：:/／]?\s*\d{4}')
_COPYRIGHT_MARKER = re.compile(r'ISBN|版權所有|版权所有|©', re.I)
_TEXT_TITLE = re.compile(r'^\s*(?:書名|书名|作品名|中文書名|中文书名|譯名|译名)\s*[：:/／]\s*')
_TEXT_VOLUME = re.compile(r'^\s*(?:卷號|卷号|卷數|卷数)\s*[：:/／]\s*(\d{1,4})\s*$')
_ISBN = re.compile(r'\bISBN(?:-1[03])?\s*[：:]?\s*([\d -]{9,22}[\dX])', re.I)


def _rows(lines):
    """Combine Vision boxes on a printed row while retaining their geometry."""
    groups = []
    for item in lines:
        text = str(item.get('text', '')).strip()
        if not text or not all(isinstance(item.get(k), (int, float)) for k in ('x', 'y', 'width', 'height')):
            continue
        best = None
        for group in reversed(groups):
            last = group[-1]
            cy = item['y'] + item['height'] / 2
            ly = last['y'] + last['height'] / 2
            gap = item['x'] - (last['x'] + last['width'])
            if abs(cy - ly) <= .5 * min(item['height'], last['height']) and -.005 <= gap <= .08:
                best = group
                break
        if best is None:
            groups.append([item])
        else:
            best.append(item)
    rows = []
    for group in groups:
        ordered = sorted(group, key=lambda x: x['x'])
        x = min(i['x'] for i in group)
        y = min(i['y'] for i in group)
        rows.append({'text': comic_ocr.cleanup(' '.join(i['text'] for i in ordered)), 'x': x, 'y': y,
                     'width': max(i['x'] + i['width'] for i in group) - x,
                     'height': max(i['y'] + i['height'] for i in group) - y})
    return sorted(rows, key=lambda x: (-x['y'], x['x']))


def _title_volume(lines, *, allow_author_anchor=False):
    rows = _rows(lines)
    original = next((i for i, row in enumerate(rows) if _ORIGINAL.match(row['text'])), None)
    # Local works can print the numbered title directly above the author.
    local = original is None and allow_author_anchor
    if local:
        original = next((i for i, row in enumerate(rows)
                         if re.match(r'^作者\s*[：:]\s*\S', row['text'])), None)
    if original is None or original == 0:
        return '', None
    anchor = rows[original]
    selected = []
    below = anchor
    for row in reversed(rows[max(0, original - 3):original]):
        t = row['text']
        # Titles normally sit adjacent to the original-name line. Avoid
        # including publisher branding, IDs, dates, or unrelated columns.
        dy = row['y'] - below['y']
        if dy <= 0 or dy > 2.4 * max(row['height'], below['height']) or abs(row['x'] - anchor['x']) > .16:
            break
        if _IMPRINT.search(t):
            break
        if _DISALLOWED.search(t) or re.fullmatch(r'[A-Z]{1,5}\d+[A-Z\d -]*', t, re.I) or re.fullmatch(r'\d{4}年.*', t):
            break
        selected.insert(0, t)
        below = row
    if not selected:
        return '', None
    # Preserve multi-line subtitles, and strip only a single, explicit volume
    # marker from the last line. Never use the file name as evidence.
    selected[-1], volume = _split_volume(selected[-1])
    title = comic_ocr.cleanup(' '.join(x for x in selected if x))
    if local and (not volume or volume == '0'):
        return '', None
    if len(title) < 2 or re.fullmatch(r'[-–—\d\s]+', title) or _DISALLOWED.search(title):
        return '', None
    return title, volume


def _split_volume(title):
    normalized = unicodedata.normalize('NFKC', title)
    volume = None
    mid = list(re.finditer(r'[（(]\s*(\d{1,4})\s*[）)]', title))
    if len(mid) == 1:
        m = mid[0]
        volume = str(int(m.group(1)))
        title = (title[:m.start()] + ' ' + title[m.end():]).strip()
    else:
        end = re.search(r'(?:\b[Vv]ol(?:ume)?\.?\s*)?(\d{1,4})\s*[卷巻集冊]?\s*$', normalized)
        if end:
            volume = str(int(end.group(1)))
            title = normalized[:end.start()].rstrip(' \t-–—')
    return title, volume


def _title_above_volume(lines):
    """Read a title above a standalone volume on a Japanese-title colophon.

    Some publishers list the localized title and volume at the top, put the
    credits below, and print a separate 日文書名 label farther down. Only
    consider a nearby sequence directly above a volume and before the credits;
    caller also requires publisher and multiple credited creators.
    """
    rows = _rows(lines)
    japanese = next((i for i, r in enumerate(rows)
                     if re.match(r'^\s*日文書名\s*[：:]?\s*$', r['text'])), None)
    if japanese is None:
        return '', None
    role = re.compile(r'^\s*(?:原作|漫畫|漫画|作畫|作画|作者|角色原案)\s*[：:/／]')
    first_credit = next((i for i, r in enumerate(rows[:japanese]) if role.match(r['text'])), None)
    if first_credit is None:
        return '', None
    numbers = [i for i, r in enumerate(rows[:first_credit])
               if re.fullmatch(r'\d{1,4}', r['text']) and 0 < first_credit - i <= 3]
    if len(numbers) != 1:
        return '', None
    index = numbers[0]
    if index == 0:
        return '', None
    selected = []
    below = rows[index]
    for row in reversed(rows[max(0, index - 3):index]):
        t = row['text']
        dy = row['y'] - below['y']
        # Typical title lines are tightly set; do not include logos or IDs.
        if dy <= 0 or dy > 3.5 * max(row['height'], below['height']):
            break
        if _DISALLOWED.search(t) or re.search(r'(?:\d{4}年|初版|發行)', t):
            break
        if not re.search(r'[\u3040-\u30ff\u3400-\u9fff]', t):
            break
        selected.insert(0, t)
        below = row
    title = comic_ocr.cleanup(' '.join(selected))
    return (title, str(int(rows[index]['text']))) if len(title) >= 4 else ('', None)


def _comparable_title(title):
    # Space, case and width vary in typesetting; preserve all meaningful title
    # characters (including subtitles) to avoid merging unrelated series.
    return ''.join(c for c in unicodedata.normalize('NFKC', title).casefold() if not c.isspace())


def _subtitle_disagrees(lines, title):
    """Flag a shared Latin subtitle marker with contradictory CJK glyphs.

    Do not replace either reading or assume the original and translated title
    are interchangeable: the user can inspect the colophon and decide.
    """
    marker = re.compile(r"(?i)\b([A-Za-z]{3,})\s+([\u3400-\u9fff])(?=\s*[-–—\d]|$)")
    translated = {key.upper(): char for key, char in marker.findall(title)}
    if not translated:
        return False
    for row in _rows(lines):
        if not _ORIGINAL.match(row['text']):
            continue
        original = {key.upper(): char for key, char in marker.findall(row['text'])}
        if any(key in original and original[key] != char for key, char in translated.items()):
            return True
    return False


def identify_colophon(pages):
    """Pick a single copyright page; don't combine evidence across pages."""
    candidates = []
    for page in pages:
        seen = []
        for p in page.get('passes', []):
            if p.get('error'):
                continue
            lines = p.get('lines', [])
            fields = comic_ocr._page_fields(lines)
            all_text = ' '.join(str(line.get('text', '')) for line in lines)
            # Digital editions can omit the publisher line. Confirm the page
            # independently of the brand used to suggest the publisher.
            dated_credits = bool(fields['authors'] and _PUBLICATION_DATE.search(all_text)
                                 and _COPYRIGHT_MARKER.search(all_text))
            local_credits = bool(dated_credits and fields['publishers'])
            title, volume = _title_volume(lines, allow_author_anchor=local_credits)
            if not title and (fields['publishers'] or dated_credits) and len(fields['authors']) >= 2:
                title, volume = _title_above_volume(lines)
            # Require publication evidence on the same page as the title.
            copyright_indicator = bool(re.search(r'ISBN|版權所有|版权所有|©|原作|漫畫|漫画|作者|監修', all_text, re.I))
            if title and ((fields['publishers'] and copyright_indicator) or dated_credits):
                seen.append({'title': title, 'volume': volume, 'fields': fields, 'subtitle_conflict': _subtitle_disagrees(lines, title)})
        if not seen:
            continue
        title_keys = {_comparable_title(i['title']) for i in seen}
        volumes = {i['volume'] for i in seen if i['volume'] is not None}
        if len(title_keys) != 1 or len(volumes) > 1 or any(i['subtitle_conflict'] for i in seen):
            candidates.append({'conflict': True, 'page': page, 'seen': seen})
            continue
        candidates.append({'conflict': False, 'page': page, 'seen': seen})
    if not candidates:
        return {'identified': False, 'confidence': 'none', 'title': '', 'volume': None,
                'authors': [], 'publisher': '', 'evidence_page': None,
                'warnings': ['未能從版權頁確認系列；請手動核對。']}
    if any(x['conflict'] for x in candidates):
        return {'identified': False, 'confidence': 'uncertain', 'title': '', 'volume': None,
                'authors': [], 'publisher': '', 'evidence_page': None,
                'warnings': ['版權頁書名或原名辨識有歧義；請手動核對系列。']}
    titles = {_comparable_title(x['seen'][0]['title']) for x in candidates}
    volumes = {x['seen'][0]['volume'] for x in candidates if x['seen'][0]['volume'] is not None}
    if len(titles) != 1 or len(volumes) > 1:
        return {'identified': False, 'confidence': 'uncertain', 'title': '', 'volume': None,
                'authors': [], 'publisher': '', 'evidence_page': None,
                'warnings': ['找到多個不一致的版權頁；請手動核對系列。']}
    chosen = candidates[0]
    entry = chosen['seen'][0]
    page = chosen['page']
    meta, warnings = comic_ocr.parse_pages([page])
    # This page's general metadata parser may return just the final line of a
    # wrapped title; use only the complete geometry-aware title above.
    warnings = [w for w in warnings if not w.startswith('書名辨識結果不一致') and not w.startswith('未能確認書名')]
    return {'identified': True, 'confidence': 'high', 'title': entry['title'], 'volume': entry['volume'],
            **_author_evidence(meta), 'publisher': meta['publisher'], 'evidence_page': page.get('label'),
            'warnings': warnings}


def _author_evidence(metadata):
    alternatives = metadata['author_candidates']
    disputed_roles = {author['role'] for author in alternatives}
    authors = [author for author in metadata['authors'] if author['role'] not in disputed_roles]
    if not any(author['role'] == '原作' for author in authors):
        # On editions using 作者 + 漫畫, place the writer first.
        authors.sort(key=lambda author: author['role'] != '作者')
    return {'authors': authors, 'author_candidates': alternatives}


def _credit_passes(page):
    """Require strong layout-independent evidence before retaining partial metadata."""
    passes = []
    for p in page.get('passes', []):
        if p.get('error'):
            continue
        lines = p.get('lines', [])
        fields = comic_ocr._page_fields(lines)
        texts = comic_ocr._coalesce_lines(lines)
        copyright_line = any(_COPYRIGHT_MARKER.search(text) for text in texts)
        original_name = any(_ORIGINAL.match(text) for text in texts)
        publication_date = any(_PUBLICATION_DATE.search(text) for text in texts)
        explicit_publisher = fields['publishers'] and not fields['publisher_via_distribution']
        if explicit_publisher and copyright_line and publication_date and (fields['authors'] or original_name):
            passes.append(p)
    return passes


def _independent_credits(page):
    passes = _credit_passes(page)
    if not passes:
        return {}
    meta, warnings = comic_ocr.parse_pages([{**page, 'passes': passes}])
    # Preserve a field only when the eligible passes agree on it.
    publisher = meta['publisher'] if not any(w.startswith('出版社辨識結果不一致') for w in warnings) else ''
    evidence = _author_evidence(meta)
    if not evidence['authors'] and not evidence['author_candidates'] and not publisher:
        return {}
    return {'credits_verified': True, **evidence, 'publisher': publisher,
            'evidence_page': page.get('label')}


def _original_titles(rows):
    originals = set()
    for row in rows:
        if match := _ORIGINAL.match(row):
            title = row[match.end():].strip().rstrip('）)')
            if title:
                originals.add(_comparable_title(_split_volume(title)[0] or title))
    return originals


def _isbns(rows):
    values = set()
    for row in rows:
        for match in _ISBN.finditer(unicodedata.normalize('NFKC', row)):
            value = re.sub(r'[ -]', '', match[1]).upper()
            if re.fullmatch(r'(?:\d{9}[\dX]|\d{13})', value):
                values.add(value)
    return values


def _same_colophon(rows, fields, image, image_page, marked):
    titles = set()
    volumes = set()
    for row in rows:
        if label := _TEXT_TITLE.match(row):
            printed = row[label.end():]
            title, volume = _split_volume(printed)
            if title or printed:
                titles.add(_comparable_title(title or printed))
            if volume:
                volumes.add(volume)
        if label := _TEXT_VOLUME.fullmatch(unicodedata.normalize('NFKC', row)):
            volumes.add(str(int(label[1])))
    image_title = _comparable_title(image.get('title', ''))
    if image_title and titles and titles != {image_title}:
        return False
    if image.get('volume') and volumes and volumes != {image['volume']}:
        return False
    originals = _original_titles(rows)
    isbns = _isbns(rows)
    passes = [p for p in image_page.get('passes', []) if not p.get('error')]
    image_originals = set()
    image_isbns = set()
    publishers = set()
    for p in passes:
        lines = p.get('lines', [])
        printed_rows = comic_ocr._coalesce_lines(lines)
        image_originals.update(_original_titles(printed_rows))
        image_isbns.update(_isbns(printed_rows))
        printed = comic_ocr._page_fields(lines)
        if not printed['publisher_via_distribution']:
            publishers.update(_comparable_title(name) for name in printed['publishers'])
    if originals and image_originals and originals.isdisjoint(image_originals):
        return False
    if isbns and image_isbns and isbns.isdisjoint(image_isbns):
        return False
    text_publishers = set() if fields['publisher_via_distribution'] else {
        _comparable_title(name) for name in fields['publishers']
    }
    if publishers and text_publishers and publishers.isdisjoint(text_publishers):
        return False
    return (marked or bool(image_title and image_title in titles)
            or bool(originals & image_originals) or bool(isbns & image_isbns))


def _epub_text_credits(source, password, image=None, image_page=None):
    """Read a small set of local XHTML pages without rendering or fetching resources."""
    if Path(source).suffix.lower() != '.epub':
        return {}
    pwd = password.encode('utf-8') if password else None
    candidates = []
    with zipfile.ZipFile(source) as archive:
        try:
            _, spine = comic_backend.epub_documents(archive, pwd)
        except comic_backend._EPUB_PARSE_ERRORS:
            return {}
        for name in dict.fromkeys(spine[-comic_backend.OCR_PAGE_LIMIT:]):
            if not name or not name.lower().endswith(('.html', '.xhtml', '.htm')):
                continue
            try:
                document = comic_backend.epub_xml(archive, name, pwd)
            except comic_backend._EPUB_PARSE_ERRORS:
                continue
            body = document.find('.//{*}body')
            if body is None:
                continue
            text = []
            skip = {'script', 'style', 'svg', 'template'}
            blocks = {'address', 'article', 'br', 'div', 'h1', 'h2', 'h3', 'li', 'p', 'section', 'td', 'tr'}

            def visible(node):
                tag = node.tag.rsplit('}', 1)[-1]
                if tag in skip or 'hidden' in node.attrib:
                    return
                if tag in blocks:
                    text.append('\n')
                text.append(node.text or '')
                for child in node:
                    visible(child)
                    text.append(child.tail or '')
                if tag in blocks:
                    text.append('\n')

            try:
                visible(body)
            except RecursionError:
                continue
            rows = [comic_ocr.cleanup(row) for row in ''.join(text).splitlines()]
            rows = [row for row in rows if row]
            if not rows or len(rows) > 160 or sum(map(len, rows)) > 5000:
                continue
            fields = comic_ocr._page_fields([{'text': row} for row in rows])
            marked = any('colophon' in node.get('{http://www.idpf.org/2007/ops}type', '').split()
                         or node.get('role') == 'doc-colophon' for node in body.iter())
            has_print_evidence = any(_COPYRIGHT_MARKER.search(row) for row in rows) and any(
                _PUBLICATION_DATE.search(row) for row in rows
            )
            if not fields['authors'] or not (has_print_evidence or
                    (marked and fields['publishers'] and not fields['publisher_via_distribution'])):
                continue
            if image is not None and not _same_colophon(rows, fields, image, image_page or {}, marked):
                continue
            page = {'label': Path(name).name, 'passes': [{'lines': [{'text': row} for row in rows]}]}
            meta, warnings = comic_ocr.parse_pages([page])
            publisher = meta['publisher'] if not any(w.startswith('出版社辨識結果不一致') for w in warnings) else ''
            candidates.append({'credits_verified': True, **_author_evidence(meta), 'publisher': publisher,
                               'evidence_page': page['label'], 'evidence_text': '\n'.join(rows)})
    return candidates[0] if len(candidates) == 1 else {}


def _read_epub_credits(source, password, image=None, image_page=None):
    try:
        return _epub_text_credits(source, password, image, image_page)
    except (OSError, zipfile.BadZipFile):
        return {}


def _merge_epub_credits(result, embedded):
    if not embedded:
        return
    image_credits = result.get('authors', []) + result.get('author_candidates', [])
    text_credits = embedded['authors'] + embedded['author_candidates']
    roles = comic_ocr.ROLE_ORDER
    author_roles = roles if any(c['role'] == '原作' for c in image_credits + text_credits) else ('作者', '漫畫', '角色原案')
    settled = []
    alternatives = []
    for role in author_roles:
        # Equal readings can differ in Unicode width or OCR-added spaces.
        values = {}
        for credit in image_credits + text_credits:
            if credit['role'] == role:
                values.setdefault(_comparable_title(credit['name']), credit)
        disputed = any(c['role'] == role for c in result.get('author_candidates', []) + embedded['author_candidates'])
        if disputed or len(values) > 1:
            alternatives.extend(values.values())
        else:
            settled.extend(values.values())
    # Do not duplicate a creator whose generic text label repeats a specific
    # credit. Keep disputed or genuinely additional names for review.
    specific = {_comparable_title(c['name']) for c in settled if c['role'] != '作者'}
    settled = [c for c in settled if c['role'] != '作者' or not {
        _comparable_title(name) for name in re.split(r'[×／/]', c['name'])
    }.issubset(specific)]
    publisher = result.get('publisher') or embedded['publisher']
    if (settled == result.get('authors', []) and alternatives == result.get('author_candidates', [])
            and publisher == result.get('publisher')):
        return
    result.update(authors=settled, author_candidates=alternatives, publisher=publisher,
                  evidence_text=embedded['evidence_text'])
    if settled or alternatives:
        result['warnings'] = [w for w in result['warnings'] if not w.startswith('未能確認作者')]
    if publisher:
        result['warnings'] = [w for w in result['warnings'] if not w.startswith('未能確認出版社')]
    result['warnings'].append('已比對 EPUB 的圖片與文字版權頁。')


def identify(source, password=None, output=None, evidence_only=False):
    # The caller can retain previews in its own per-source temp directory for
    # the GUI. Without --output, clean up temporary images automatically.
    context = nullcontext(str(output)) if output else tempfile.TemporaryDirectory(prefix='comic-identify-')
    with context as tmp:
        info = comic_backend.preview(source, tmp, password=password, tail_only=True)
        preview_pages = info.get('pages', [])
        # OCR starts at the very last page and works backwards, checking at
        # most four. The first/cover page is included only for short books.
        checked = []
        def retained_pages():
            if not output:
                return []
            if not evidence_only:
                return preview_pages
            keep_paths = {p['path'] for p in checked}
            for page in preview_pages:
                if page['path'] not in keep_paths:
                    Path(page['path']).unlink(missing_ok=True)
            # Present pages in their normal reading order for the GUI.
            return [p for p in preview_pages if p['path'] in keep_paths]
        errors = []
        uncertain = []
        credit_pages = []
        for candidate in reversed(preview_pages):
            checked.append(candidate)
            try:
                result = comic_ocr.recognize([candidate['path']])
                page = result['pages'][0]
                page['label'] = candidate.get('label')
                identified = identify_colophon([page])
            except Exception as exc:
                errors.append(str(exc))
                continue
            if identified['identified']:
                comic_ocr.refine_creators(page)
                refined = identify_colophon([page])
                if refined['identified']:
                    identified = refined
                _merge_epub_credits(identified, _read_epub_credits(source, password, identified, page))
                if uncertain:
                    identified['warnings'].append('較後頁面有辨識歧義，請核對版權頁。')
                identified['preview_pages'] = retained_pages()
                identified['evidence_path'] = candidate['path'] if output else None
                identified['pages_checked'] = len(checked)
                identified['pages_available'] = len(preview_pages)
                identified['page_count'] = info.get('page_count')
                return identified
            if identified['confidence'] == 'uncertain':
                uncertain.extend(identified.get('warnings', []))
            if _credit_passes(page):
                credit_pages.append((page, candidate['path']))
            errors.extend(str(p.get('error')) for p in page.get('passes', []) if p.get('error'))
        result = {'identified': False, 'confidence': 'uncertain' if uncertain else 'none', 'title': '', 'volume': None,
                  'authors': [], 'publisher': '', 'evidence_page': None,
                  'warnings': ['未能從版權頁確認系列；請手動核對。']}
        if uncertain:
            result['warnings'].extend(dict.fromkeys(uncertain))
        if errors:
            result['warnings'].append('本機文字辨識錯誤：' + ' / '.join(dict.fromkeys(errors[:2])))
        result['preview_pages'] = retained_pages()
        result['evidence_path'] = None
        if len(credit_pages) == 1:
            page, path = credit_pages[0]
            comic_ocr.refine_creators(page)
            if credits := _independent_credits(page):
                credits['warnings'] = []
                _merge_epub_credits(credits, _read_epub_credits(source, password, credits, page))
                result['warnings'].extend(credits.pop('warnings'))
                result.update(credits)
                result['evidence_path'] = path if output else None
                result['warnings'].append('已讀取版權頁可確認的署名或出版社，請核對系列書名。')
        if not credit_pages:
            embedded = _read_epub_credits(source, password)
            if embedded:
                result.update(embedded)
                result['warnings'].append('已從 EPUB 的文字版權頁讀取署名，請核對系列書名。')
        result['pages_checked'] = len(checked)
        result['pages_available'] = len(preview_pages)
        result['page_count'] = info.get('page_count')
        # A failed OCR pass is not evidence that the page lacks a colophon.
        # Keep that case separate from successfully checking all candidates.
        result['fallback_eligible'] = bool(preview_pages) and (not errors or bool(result.get('evidence_text')))
        return result


def main():
    parser = argparse.ArgumentParser(description='在本機從版權頁辨識系列')
    parser.add_argument('source')
    parser.add_argument('--password')
    parser.add_argument('--output', help='保留版權頁預覽的資料夾')
    parser.add_argument('--evidence-only', action='store_true', help='只保留用作判斷的候選頁')
    args = parser.parse_args()
    try:
        result = identify(args.source, args.password, args.output, args.evidence_only)
        print(json.dumps({'ok': True, **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'identified': False, 'error': str(exc)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
