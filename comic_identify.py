#!/usr/bin/env python3
"""Identify a comic using its own scanned or embedded copyright pages.

No filename or parent-folder text is used as title or volume evidence. An
unclear or absent copyright page is returned as unidentified for manual review.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack, nullcontext
import json
from pathlib import Path
import re
import sys
import tempfile
import unicodedata

import comic_backend
import comic_ocr

_ORIGINAL = comic_ocr.ORIGINAL_LABEL
_DISALLOWED = re.compile(r'(?:https?://|www\.|電子書城|电子书城|版權所有|版权所有|出版日期|出版發行|發行所|出版社|ISBN|©|^譯者|^译者|^原作|^漫畫|^漫画|^作者|^角色原案)', re.I)
_IMPRINT = re.compile(r'^(?:青年館)$|\bComics\b.*\bSeries$', re.I)
_PUBLICATION_DATE_LABEL = r'(?:出版日期|出版年月|發行日期|上線日期|上线日期)\s*[：:/／]?\s*'
_PUBLICATION_DATE = re.compile(_PUBLICATION_DATE_LABEL + r'\d{4}')
_COPYRIGHT_MARKER = re.compile(r'ISBN|版權所有|版权所有|©', re.I)
_TEXT_TITLE = re.compile(r'^\s*(?:書名|书名|作品名|中文書名|中文书名|譯名|译名)\s*[：:/／]\s*')
_TEXT_VOLUME = re.compile(r'^\s*(?:卷號|卷号|卷數|卷数)\s*[：:/／]\s*(\d{1,4})\s*$')
_ISBN = re.compile(r'\bISBN(?:-1[03])?\s*[：:]?\s*([\d -]{9,22}[\dX])', re.I)
_EMPTY_ROLE = re.compile(rf'^{comic_ocr.ROLE_PREFIX}({comic_ocr.ROLE_LABELS})\s*(?:[：:/／]\s*[?？]*)?$')
_FULL_PUBLICATION_DATE = re.compile(
    _PUBLICATION_DATE_LABEL
    + r'(\d{4})\s*(?:年|[/.-])\s*(\d{1,2})\s*(?:月|[/.-])\s*(\d{1,2})(?!\d)'
)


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
            **_author_evidence(meta), 'publisher': meta['publisher'],
            'publisher_evidence': meta.get('publisher_evidence'), 'evidence_page': page.get('label'),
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
            'publisher_evidence': meta.get('publisher_evidence') if publisher else None,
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


def _same_colophon(rows, fields, image, image_page, marked, document):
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
    if _publisher_strength(image) in (1, 2) and text_publishers:
        # Replacing a storefront or distributor needs an edition match.
        # A colophon marker or a title alone can also appear in an advert.
        same_isbn = len(isbns) == 1 and isbns == image_isbns
        same_numbered_title = bool(image_title and titles == {image_title}
                                   and image.get('volume') and volumes == {image['volume']})
        return same_isbn or (same_numbered_title and bool(originals & image_originals))
    if marked and image_page.get('spine_document') == document:
        return True
    if len(isbns) == 1 and isbns == image_isbns:
        return True
    # A separate document can have its own colophon, including for a sample.
    # When we know the image's volume, require it on the text evidence too.
    return ((bool(image_title and titles == {image_title}) or bool(originals & image_originals))
            and (not image.get('volume') or volumes == {image['volume']}))


def _epub_text_credits(documents, text_checked, image=None, image_page=None):
    """Read only the visible text from the same final pages used for image OCR."""
    candidates = []
    for name, document in documents.items():
        rows = [comic_ocr.cleanup(row) for block in document['blocks'] for row in block.splitlines()]
        rows = [row for row in rows if row]
        if not rows or len(rows) > 160 or sum(map(len, rows)) > 5000:
            continue
        text_checked.add(name)
        fields = comic_ocr._page_fields([{'text': row} for row in rows])
        marked = document['colophon']
        explicit_publisher = fields['publishers'] and not fields['publisher_via_distribution']
        isbns = _isbns(rows)
        has_print_evidence = any(_COPYRIGHT_MARKER.search(row) for row in rows) and any(
            _PUBLICATION_DATE.search(row) for row in rows
        )
        titles, volumes = _text_identity_fields(rows)
        if not ((fields['authors'] or explicit_publisher or titles or volumes) and
                (has_print_evidence or (marked and (explicit_publisher or isbns)))):
            continue
        if image is not None and not _same_colophon(rows, fields, image, image_page or {}, marked, name):
            continue
        page = {'label': Path(name).name, 'passes': [{'lines': [{'text': row} for row in rows]}]}
        meta, warnings = comic_ocr.parse_pages([page])
        publisher = meta['publisher'] if not any(w.startswith('出版社辨識結果不一致') for w in warnings) else ''
        candidate = {'credits_verified': True, **_author_evidence(meta), 'publisher': publisher,
                     'publisher_evidence': meta.get('publisher_evidence') if publisher else None,
                     'evidence_page': page['label'], 'evidence_text': '\n'.join(rows)}
        _record_credit_pages(candidate, candidate, 'text:' + name)
        candidate['text_evidence_pages'] = {'text:' + name: candidate['evidence_text']}
        edition = {
            'copyright': True, 'isbns': isbns, 'originals': _original_titles(rows),
            'titles': set(titles), 'volumes': volumes,
            'publishers': {_comparable_title(publisher)} if _publisher_strength(candidate) == 3 else set(),
            'dates': {tuple(map(int, match.groups())) for row in rows
                      if (match := _FULL_PUBLICATION_DATE.search(unicodedata.normalize('NFKC', row)))},
        }
        candidates.append((candidate, edition, titles))
    if not candidates:
        return {}
    if any(not _matching_image_edition(left, right)
           for index, (_, left, _) in enumerate(candidates)
           for _, right, _ in candidates[index + 1:]):
        return {}
    base, _, _ = max(candidates, key=lambda entry: bool(entry[2]))
    titles = {}
    volumes = set()
    for candidate, edition, page_titles in candidates:
        titles.update(page_titles)
        volumes.update(edition['volumes'])
        if candidate is base:
            continue
        base.update(_merge_author_readings(base, candidate))
        _prefer_publisher(base, candidate)
        base['credit_pages'].extend(candidate['credit_pages'])
        base['text_evidence_pages'].update(candidate['text_evidence_pages'])
    if image is None and _publisher_strength(base) == 3:
        identity = _text_identity(titles, volumes)
        if identity:
            base.update(identity)
            base['_text_editions'] = [edition for _, edition, _ in candidates]
    if not (base['publisher'] or base['authors'] or base['author_candidates']):
        return {}
    return base


def _text_identity_fields(rows):
    titles = {}
    volumes = set()
    for row in rows:
        if label := _TEXT_TITLE.match(row):
            title, volume = _split_volume(row[label.end():])
            title = comic_ocr.cleanup(title)
            if len(title) > 1 and not title.isdecimal() and not _DISALLOWED.search(title):
                titles.setdefault(_comparable_title(title), title)
            if volume:
                volumes.add(volume)
        if label := _TEXT_VOLUME.fullmatch(unicodedata.normalize('NFKC', row)):
            volumes.add(str(int(label[1])))
    return titles, volumes


def _text_identity(titles, volumes):
    if len(titles) != 1 or len(volumes) > 1:
        return {}
    return {'identified': True, 'confidence': 'high', 'title': next(iter(titles.values())),
            'volume': next(iter(volumes), None)}


def _merge_author_readings(result, supplemental):
    """Combine verified edition evidence without resolving disputed roles."""
    supported_keys = ('authors', 'author_candidates')
    credits = [credit for source in (result, supplemental) for key in supported_keys for credit in source.get(key, [])]
    disputed_roles = {credit['role'] for source in (result, supplemental) for credit in source.get('author_candidates', [])}
    roles = comic_ocr.ROLE_ORDER
    author_roles = roles if any(c['role'] == '原作' for c in credits) else ('作者', '漫畫', '角色原案')
    settled = []
    alternatives = []
    for role in author_roles:
        # Equal readings can differ in Unicode width or OCR-added spaces.
        values = {}
        for credit in credits:
            if credit['role'] == role:
                values.setdefault(_comparable_title(credit['name']), credit)
        if role in disputed_roles or len(values) > 1:
            alternatives.extend(values.values())
        else:
            settled.extend(values.values())
    # A catch-all 作者 line can repeat the names listed under specific roles.
    # Suppress it even when the spelling of one of those roles is disputed.
    specific = {_comparable_title(c['name']) for c in settled + alternatives if c['role'] != '作者'}
    def is_distinct(credit):
        return credit['role'] != '作者' or not {
            _comparable_title(name) for name in re.split(r'[×／/]', credit['name'])
        }.issubset(specific)

    settled = [c for c in settled if is_distinct(c)]
    alternatives = [c for c in alternatives if is_distinct(c)]
    return {'authors': settled, 'author_candidates': alternatives}


def _record_credit_pages(result, evidence, page_id):
    if not page_id:
        return
    readings = result.setdefault('credit_pages', [])
    for key in ('authors', 'author_candidates'):
        for credit in evidence.get(key, []):
            reading = {**credit, 'page': page_id}
            if reading not in readings:
                readings.append(reading)


def _publisher_strength(result):
    if not result.get('publisher'):
        return 0
    return {'brand': 1, 'distribution': 2, 'explicit': 3}.get(result.get('publisher_evidence'), 3)


def _prefer_publisher(result, supplemental):
    if _publisher_strength(supplemental) <= _publisher_strength(result):
        return False
    result['publisher'] = supplemental['publisher']
    result['publisher_evidence'] = supplemental.get('publisher_evidence')
    if _publisher_strength(result) == 3 and 'warnings' in result:
        result['warnings'] = [warning for warning in result['warnings']
                              if not warning.startswith('出版社根據版權頁上的電子書品牌推測')]
    return True


def _merge_epub_credits(result, embedded):
    if not embedded:
        return
    evidence = _merge_author_readings(result, embedded)
    result.setdefault('credit_pages', []).extend(embedded.get('credit_pages', []))
    result.setdefault('text_evidence_pages', {}).update(embedded.get('text_evidence_pages', {}))
    publisher_changed = _prefer_publisher(result, embedded)
    if all(result.get(key, []) == value for key, value in evidence.items()) and not publisher_changed:
        return
    result.update(**evidence, evidence_text=embedded['evidence_text'])
    if evidence['authors'] or evidence['author_candidates']:
        result['warnings'] = [w for w in result['warnings'] if not w.startswith('未能確認作者')]
    if result.get('publisher'):
        result['warnings'] = [w for w in result['warnings'] if not w.startswith('未能確認出版社')]
    result['warnings'].append('已比對 EPUB 的圖片與文字版權頁。')


def _image_edition(page, verified):
    """Read edition identifiers from an already reviewed image page."""
    edition = {key: set() for key in ('titles', 'volumes', 'originals', 'isbns', 'publishers', 'dates')}
    edition['copyright'] = False
    for p in page.get('passes', []):
        if p.get('error'):
            continue
        lines = p.get('lines', [])
        rows = comic_ocr._coalesce_lines(lines)
        if any(_COPYRIGHT_MARKER.search(row) for row in rows):
            edition['copyright'] = True
        edition['originals'].update(_original_titles(rows))
        edition['isbns'].update(_isbns(rows))
        for row in rows:
            normalized = unicodedata.normalize('NFKC', row)
            if date := _FULL_PUBLICATION_DATE.search(normalized):
                edition['dates'].add(tuple(map(int, date.groups())))
            if label := _TEXT_TITLE.match(row):
                title, volume = _split_volume(row[label.end():])
                if title:
                    edition['titles'].add(_comparable_title(title))
                if volume:
                    edition['volumes'].add(volume)
            if label := _TEXT_VOLUME.fullmatch(normalized):
                edition['volumes'].add(str(int(label[1])))
        fields = comic_ocr._page_fields(lines)
        if not fields['publisher_via_distribution']:
            edition['publishers'].update(_comparable_title(name) for name in fields['publishers'])
        title, volume = _title_volume(lines)
        if title:
            edition['titles'].add(_comparable_title(title))
        if volume:
            edition['volumes'].add(volume)
    if verified.get('title'):
        edition['titles'].add(_comparable_title(verified['title']))
    if verified.get('volume'):
        edition['volumes'].add(verified['volume'])
    return edition


def _edition_conflicts(primary, other):
    return any(primary[key] and other[key] and primary[key] != other[key] for key in
               ('titles', 'volumes', 'originals', 'isbns', 'publishers', 'dates'))


def _matching_image_edition(primary, other):
    if not other['copyright'] or _edition_conflicts(primary, other):
        return False
    if len(primary['isbns']) == 1 and primary['isbns'] == other['isbns']:
        return True
    same_numbered_title = all(len(primary[key]) == 1 and primary[key] == other[key]
                              for key in ('titles', 'volumes'))
    same_date = len(primary['dates']) == 1 and primary['dates'] == other['dates']
    same_publisher_and_original = all(len(primary[key]) == 1 and primary[key] == other[key]
                                      for key in ('publishers', 'originals'))
    return same_numbered_title and (same_date or same_publisher_and_original)


def _unread_role_labels(page):
    """A visible role label without a name justifies continuing the scan."""
    roles = set()
    for p in page.get('passes', []):
        if p.get('error'):
            continue
        for row in comic_ocr._coalesce_lines(p.get('lines', [])):
            if match := _EMPTY_ROLE.fullmatch(row):
                # Let the regular credit parser canonicalize alternate labels.
                role, _ = comic_ocr._creator_entries(match[1] + '：甲')[0]
                roles.add(role)
    return roles


def _missing_credits(result, expected_roles):
    roles = {credit['role'] for key in ('authors', 'author_candidates') for credit in result.get(key, [])}
    if _publisher_strength(result) < 3 or not roles or not expected_roles.issubset(roles):
        return True
    # Generic 作者 can be the entirety of a single-creator credit, or the
    # writer alongside a named artist. A split credit can warrant a search.
    return ('原作' in roles and '漫畫' not in roles) or ('漫畫' in roles and not roles & {'原作', '作者'})


def _fill_image_credits(result, page):
    comic_ocr.refine_creators(page)
    meta, warnings = comic_ocr.parse_pages([page])
    filled = []
    evidence = _author_evidence(meta)
    merged = _merge_author_readings(result, evidence)
    _record_credit_pages(result, evidence, page.get('page_id'))
    if any(result.get(key, []) != value for key, value in merged.items()):
        current = result.get('authors', []) + result.get('author_candidates', [])
        combined = merged['authors'] + merged['author_candidates']
        previous_roles = {credit['role'] for credit in current}
        added_names = {(credit['role'], _comparable_title(credit['name'])) for credit in combined} - {
            (credit['role'], _comparable_title(credit['name'])) for credit in current
        }
        newly_disputed = {credit['role'] for credit in merged['author_candidates']} - {
            credit['role'] for credit in result.get('author_candidates', [])
        }
        result.update(merged)
        if previous_roles:
            changed = {role for role, _ in added_names} | newly_disputed
            filled.extend(role for role in comic_ocr.ROLE_ORDER if role in changed)
        else:
            filled.append('作者')
        for role in comic_ocr.ROLE_ORDER:
            values = [credit['name'] for credit in merged['author_candidates'] if credit['role'] == role]
            if values and not any(w.startswith(role + '辨識結果不一致') for w in result['warnings']):
                result['warnings'].append(f"{role}辨識結果不一致：{' / '.join(values)}，請確認。")
        if merged['authors'] or merged['author_candidates']:
            result['warnings'] = [w for w in result['warnings'] if not w.startswith('未能確認作者')]
    if (_publisher_strength(meta) == 3
            and not any(w.startswith('出版社辨識結果不一致') for w in warnings)
            and _prefer_publisher(result, meta)):
        filled.append('出版社')
    for label in filled:
        result['warnings'] = [w for w in result['warnings'] if not w.startswith('未能確認' + label)]
    if filled:
        result['warnings'].append('已從同版的「' + str(page.get('label') or '另一頁') + '」補充' + '及'.join(filled) + '，請核對。')
    return bool(filled)


def identify(source, password=None, output=None, evidence_only=False, ocr_plan=None):
    # The caller can retain previews in its own per-source temp directory for
    # the GUI. Without --output, clean up temporary images automatically.
    context = nullcontext(str(output)) if output else tempfile.TemporaryDirectory(prefix='comic-identify-')
    with context as tmp, ExitStack() as reading:
        options = {'ocr_plan': ocr_plan} if ocr_plan else {}
        info = comic_backend.preview(source, tmp, password=password, tail_only=True, reading=reading, **options)
        preview_pages = info.get('pages', [])[-comic_backend.OCR_PAGE_LIMIT:]
        # OCR starts at the very last page and works backwards, checking at
        # most four. The first/cover page is included only for short books.
        checked = []
        def materialize(page):
            load = page.pop('load', None)
            if load is not None:
                try:
                    page['path'] = load()
                except (comic_backend.PasswordRequired, comic_backend.PackCancelled):
                    raise
                except (comic_backend.ComicError, OSError) as exc:
                    read_errors.append(str(exc))
            return page.get('path')

        def retained_pages():
            if not output:
                return []
            if not evidence_only:
                return [page for page in preview_pages if materialize(page)]
            keep_paths = {p['path'] for p in checked if 'path' in p}
            for page in preview_pages:
                if 'path' in page and page['path'] not in keep_paths:
                    Path(page['path']).unlink(missing_ok=True)
            # Present pages in their normal reading order for the GUI.
            return [p for p in preview_pages if p.get('path') in keep_paths]
        errors = []
        read_errors = []
        uncertain = []
        credit_pages = []
        reviewed = []
        primary = None
        primary_path = None
        primary_edition = None
        supplements = []
        expected_roles = set()
        spine_documents = info.get('spine_documents')
        text_checked = set()
        image_slots = {page.get('spine_slot') for page in preview_pages}

        def read_epub(image=None, image_page=None):
            return _epub_text_credits(info.get('spine_text', {}), text_checked, image, image_page)

        def finish(result, path):
            result['preview_pages'] = retained_pages()
            result['evidence_path'] = path if output else None
            if read_errors:
                result['warnings'].append('部分版權候選頁無法讀取：' + ' / '.join(dict.fromkeys(read_errors)))
            if errors:
                result['warnings'].append('本機文字辨識錯誤：' + ' / '.join(dict.fromkeys(errors[:2])))
            if spine_documents is None:
                result['pages_checked'] = len(checked)
                result['pages_available'] = len(preview_pages)
            else:
                # A document's markup is not a substitute for inspecting its
                # raster page when that raster is the actual reading content.
                checked_slots = {page.get('spine_slot') for page in checked}
                result['pages_checked'] = sum(index in checked_slots or
                                              (index not in image_slots and name in text_checked)
                                              for index, name in enumerate(spine_documents))
                result['pages_available'] = len(spine_documents)
            result['page_count'] = info.get('page_count')
            if info.get('source_warnings'):
                result['source_warnings'] = info['source_warnings']
            return result

        def supplement(page, recognized):
            if recognized['confidence'] == 'uncertain':
                return
            edition = _image_edition(page, recognized)
            if (_matching_image_edition(primary_edition, edition)
                    and not any(_edition_conflicts(existing, edition) for existing in supplements)):
                expected_roles.update(_unread_role_labels(page))
                if _fill_image_credits(primary, page):
                    supplements.append(edition)

        for candidate in reversed(preview_pages):
            if not materialize(candidate):
                continue
            checked.append(candidate)
            try:
                result = comic_ocr.recognize([candidate['path']])
                page = result['pages'][0]
                page['label'] = candidate.get('label')
                page['page_id'] = candidate.get('page_id') or Path(candidate['path']).name
                page['spine_document'] = candidate.get('spine_document')
                identified = identify_colophon([page])
            except Exception as exc:
                errors.append(str(exc))
                continue
            passes = page.get('passes', [])
            if passes and all(p.get('error') for p in passes):
                errors.extend(str(p['error']) for p in passes)
            if primary is not None:
                supplement(page, identified)
                if not _missing_credits(primary, expected_roles):
                    return finish(primary, primary_path)
                continue
            if identified['identified']:
                comic_ocr.refine_creators(page)
                refined = identify_colophon([page])
                if refined['identified']:
                    identified = refined
                _record_credit_pages(identified, identified, page['page_id'])
                _merge_epub_credits(identified, read_epub(identified, page))
                expected_roles = _unread_role_labels(page)
                if uncertain:
                    identified['warnings'].append('較後頁面有辨識歧義，請核對版權頁。')
                if not _missing_credits(identified, expected_roles):
                    return finish(identified, candidate['path'])
                primary, primary_path = identified, candidate['path']
                primary_edition = _image_edition(page, identified)
                for older_page, older_result in reversed(reviewed):
                    supplement(older_page, older_result)
                    if not _missing_credits(primary, expected_roles):
                        return finish(primary, primary_path)
                continue
            reviewed.append((page, identified))
            if identified['confidence'] == 'uncertain':
                uncertain.extend(identified.get('warnings', []))
            if _credit_passes(page):
                credit_pages.append((page, candidate['path']))
        if primary is not None:
            return finish(primary, primary_path)
        result = {'identified': False, 'confidence': 'uncertain' if uncertain else 'none', 'title': '', 'volume': None,
                  'authors': [], 'publisher': '', 'evidence_page': None,
                  'warnings': ['未能從版權頁確認系列；請手動核對。']}
        if uncertain:
            result['warnings'].extend(dict.fromkeys(uncertain))
        evidence_path = None
        embedded = read_epub() if not uncertain or not credit_pages else {}
        text_editions = embedded.pop('_text_editions', [])
        if text_editions and not uncertain:
            partials = [(page, _image_edition(page, {})) for page, _ in credit_pages]
            if not any(_edition_conflicts(text, image) for text in text_editions
                       for _, image in partials):
                result.update(embedded)
                result['warnings'] = ['已從 EPUB 的文字版權頁讀取書名和署名。']
                for page, edition in partials:
                    if any(_matching_image_edition(text, edition) for text in text_editions):
                        _fill_image_credits(result, page)
                return finish(result, None)
        if len(credit_pages) == 1:
            page, path = credit_pages[0]
            comic_ocr.refine_creators(page)
            if credits := _independent_credits(page):
                credits['warnings'] = []
                _record_credit_pages(credits, credits, page.get('page_id'))
                _merge_epub_credits(credits, read_epub(credits, page))
                result['warnings'].extend(credits.pop('warnings'))
                result.update(credits)
                evidence_path = path
                result['warnings'].append('已讀取版權頁可確認的署名或出版社，請核對系列書名。')
        if not credit_pages:
            if embedded:
                # Conflicting raster evidence still requires manual review.
                for field in ('identified', 'confidence', 'title', 'volume'):
                    embedded.pop(field, None)
                result.update(embedded)
                result['warnings'].append('已從 EPUB 的文字版權頁讀取署名，請核對系列書名。')
        finish(result, evidence_path)
        # A failed OCR pass is not evidence that the page lacks a colophon.
        # Keep that case separate from successfully checking all candidates.
        result['fallback_eligible'] = (result['pages_available'] > 0
                                       and result['pages_checked'] == result['pages_available']
                                       and not read_errors
                                       and not errors)
        return result


def main():
    parser = argparse.ArgumentParser(description='在本機從版權頁辨識系列')
    parser.add_argument('source')
    parser.add_argument('--password')
    parser.add_argument('--output', help='保留版權頁預覽的資料夾')
    parser.add_argument('--evidence-only', action='store_true', help='只保留用作判斷的候選頁')
    parser.add_argument('--ocr-plan')
    args = parser.parse_args()
    try:
        plan = json.loads(Path(args.ocr_plan).read_text(encoding='utf-8')) if args.ocr_plan else None
        result = identify(args.source, args.password, args.output, args.evidence_only, plan)
        print(json.dumps({'ok': True, **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'identified': False, 'error': str(exc)}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
