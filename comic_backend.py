#!/usr/bin/env python3
"""Local comic scanning and RAR creation with JSON results."""
from __future__ import annotations
import argparse
from contextlib import nullcontext
import ctypes
from dataclasses import dataclass
import errno
import hashlib
import signal
import time
import json
import os
import posixpath
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlsplit
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
import zlib
from pathlib import Path, PurePosixPath

OCR_PAGE_LIMIT = 4
MAX_NESTED_ARCHIVES = 8
IMAGE_EXTS={'.jpg','.jpeg','.png','.webp','.gif','.bmp','.avif'}
ZIP_EXTS={'.zip','.cbz','.epub'}
SOURCE_EXTS=ZIP_EXTS|{'.pdf','.rar','.cbr'}

class ComicError(Exception): pass

def natural(s):
    parts = re.split(r'(\d+)', str(s))
    return [int(part) if index % 2 else part.casefold() for index, part in enumerate(parts)]

def is_image(name):
    s=str(name).replace('\\','/')
    parts=PurePosixPath(s).parts
    return bool(parts) and not any(p.startswith('.') or p == '__MACOSX' for p in parts) and Path(s).suffix.lower() in IMAGE_EXTS

def detect_volume(name, *, is_file=False):
    # A folder named "Vol.04" has no extension: Path.stem would remove
    # ".04" and silently hide its volume number. Only strip a recognized
    # file extension when this source is actually a file.
    name=Path(name).name
    if is_file and Path(name).suffix.lower() in SOURCE_EXTS:
        name=Path(name).stem
    # Retain fractional numbers as strings; converting 364.2 to int or
    # matching its last digit would point to the wrong source.
    for pattern in (r'(?i)vol(?:ume)?[.\s_-]*(\d+(?:\.\d+)?)',r'[（(【\[]\s*(\d+(?:\.\d+)?)\s*[）)】\]]',r'第\s*(\d+(?:\.\d+)?)\s*[卷集冊]',r'(?<!\d)(\d{1,4}(?:\.\d+)?)$'):
        m=re.search(pattern,name)
        if m:
            number=m.group(1)
            return number if '.' in number else int(number)
    return None

def detect_series(name, *, is_file=False):
    """Return (title, evidence) from an explicit title or a volume-labelled name.

    Never infer a title from the parent folder when individual sources are
    ambiguous: one folder can contain multiple independent series. ASCII
    suffixes like ``Kuroshitsuji33`` are returned as weak evidence and are
    promoted only after corroboration by other sources in the same folder.
    """
    name = Path(name).name
    if is_file and Path(name).suffix.lower() in SOURCE_EXTS:
        name = Path(name).stem
    name = unicodedata.normalize('NFC', name).strip()
    def meaningful(title):
        return bool(title) and not re.fullmatch(r'(?i)(?:vol(?:ume)?|v|第|冊|卷|集|\d+)', title.strip())

    name = re.sub(r'(?i)^\[comic\](?=(?:\[[^\]]+\]){3})', '', name)
    bracket = re.match(r'^\[([^\[\]]+)\]', name)
    if bracket:
        title = bracket.group(1).strip()
        if not re.fullmatch(r'(?i)(?:vol(?:ume)?[.\s_-]*)?\d+|第\s*\d+\s*[卷集冊]', title):
            return title, 'explicit'
        return '', ''
    # Restrict to identifiable volume markers. A bare trailing number is
    # weaker: it may form part of a work's title rather than a volume number.
    match = re.match(r'^(.*?)\s*(?:[（(【]\s*\d+(?:\.\d+)?\s*[）)】]|第\s*\d+(?:\.\d+)?\s*[卷集冊]|(?i:vol(?:ume)?)[.\s_-]*\d+(?:\.\d+)?)(?:\s*(?:[-–—]\s*.+)?)?\s*$', name)
    if match:
        title = match.group(1).strip(' \t._-–—')
        if meaningful(title):
            return title, 'explicit'
    match = re.match(r'^(.*?)[\s._-]*(\d{1,4})\.?$', name)
    if match:
        title = match.group(1).strip(' \t._-–—')
        if meaningful(title):
            return title, 'weak'
    return '', ''


def numeric_source_id(name, *, is_file=False):
    name = Path(name).name
    if is_file and Path(name).suffix.lower() in SOURCE_EXTS:
        name = Path(name).stem
    if not re.fullmatch(r"\d{1,4}(?:\.\d+)?", name):
        return None
    # Keep the original padding while making decimal digits valid for the
    # app's chapter-number field, including digits read from full-width names.
    return ''.join(str(unicodedata.decimal(char)) if char.isdecimal() else char for char in name)


def chapter_evidence(path, number):
    """Read explicit child folder markers without inferring from the number alone.

    Return chapter ID, normalized series prefix, and whether a chapter-like
    child was present. Conflicting or ambiguous child folders are not guessed.
    """
    path = Path(path)
    if not path.is_dir() or not number:
        return None, None, False
    candidates = []
    try:
        children = list(path.iterdir())
    except OSError:
        return None, None, False
    for child in children:
        if child.is_symlink() or not child.is_dir() or child.name.startswith('.'):
            continue
        m = re.search(r'(?i)(?:^|[\s_-])chapter[\s_-]*(\d{1,4}(?:\.\d+)?)(?:[\s_-]|$)', child.name)
        if m:
            prefix = re.sub(r'[\s_-]+', '', child.name[:m.start()].casefold())
            candidates.append((m.group(1), prefix))
    if len(candidates) != 1:
        return None, None, bool(candidates)
    chapter, prefix = candidates[0]
    # Decimal comparison allows padding (e.g. 0347 / 347) without losing
    # the exact source identifier used for naming.
    from decimal import Decimal
    if Decimal(chapter) != Decimal(number):
        return None, None, True
    return number, prefix, True


def assign_series(sources, parent_name=None):
    """Populate series information without merging unidentified sources."""
    candidates = [detect_series(item['name'], is_file=item.get('_is_file', False)) for item in sources]
    # Weak trailing-number matches need another source with the same prefix.
    # Counts across explicit names can corroborate a weak name too.
    keys = [unicodedata.normalize('NFC', title).casefold() for title, _ in candidates]
    counts = {key: keys.count(key) for key in set(keys) if key}
    labels = {}
    for (title, evidence), key in zip(candidates, keys):
        if key and evidence == 'explicit':
            labels.setdefault(key, title)
    numeric = [numeric_source_id(item['name'], is_file=item.get('_is_file', False)) for item in sources]
    # Only suggest the parent name if every recognized source is purely
    # numeric. Preserve weak confidence so the UI can ask for review.
    infer_numeric = bool(parent_name and len(sources) >= 2 and all(numeric))
    markers = [item.get('_chapter_marker', False) for item in sources]
    chapters = [item.get('chapter') for item in sources]
    prefixes = {item.get('_chapter_prefix') for item in sources if item.get('_chapter_prefix')}
    if any(markers) and (not all(chapters) or len(prefixes) > 1):
        infer_numeric = False
    for item, (title, evidence), key in zip(sources, candidates, keys):
        confident = bool(title and (evidence == 'explicit' or counts.get(key, 0) >= 2))
        if confident:
            item['series'] = labels.setdefault(key, title)
        else:
            item['series'] = ''
        item['series_confident'] = confident
        item['series_inferred'] = bool(infer_numeric and not confident)
        if item['series_inferred']:
            item['series'] = parent_name
        item.pop('_is_file', None)
        item.pop('_chapter_marker', None)
        item.pop('_chapter_prefix', None)
    return sources


def command(name):
    # Finder apps often have a minimal PATH.
    for p in (shutil.which(name),f'/opt/homebrew/bin/{name}',f'/usr/local/bin/{name}',f'/usr/bin/{name}'):
        if p and os.path.isfile(p) and os.access(p,os.X_OK): return p
    raise ComicError(f'找不到 {name}。請先安裝 RAR 命令列工具。')

# The GUI starts one backend process per volume with a shared batch state.
_control = None
_progress_file = None


def report_progress(stage, done=None, total=None):
    if _progress_file is None:
        return
    # Limit writes during page-by-page work. A progress update must never
    # change a pack outcome if the UI has already gone away.
    if done is not None and done not in (1, total) and done % 10 != 0:
        return
    staging = _progress_file.with_suffix('.tmp')
    try:
        staging.write_text(json.dumps({'stage': stage, 'done': done, 'total': total}), encoding='utf-8')
        os.replace(staging, _progress_file)
    except OSError:
        pass

class PackCancelled(ComicError):
    pass


class PasswordRequired(ComicError):
    def __init__(self, message, page_count=None):
        super().__init__(message)
        self.page_count = page_count

def checkpoint(child=None):
    if _control is None:
        return
    stopped = False
    try:
        while True:
            state = _control.read_text()
            if state == 'cancel':
                raise PackCancelled('已取消處理')
            if state != 'pause':
                return
            if child is not None and not stopped:
                child.send_signal(signal.SIGSTOP)
                stopped = True
            time.sleep(.1)
    finally:
        if stopped:
            child.send_signal(signal.SIGCONT)

def copy_pages(src, dst):
    while True:
        checkpoint()
        data = src.read(1024 * 1024)
        if not data:
            return
        dst.write(data)

def install_new(staged, destination):
    unsupported = (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM)
    try:
        os.link(staged, destination)
        return
    except OSError as exc:
        if exc.errno not in unsupported:
            raise
    if sys.platform == 'darwin':
        rename = ctypes.CDLL(None, use_errno=True).renamex_np
        rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        rename.restype = ctypes.c_int
        if rename(os.fsencode(staged), os.fsencode(destination), 0x00000004) == 0:  # RENAME_EXCL
            return
        error = ctypes.get_errno()
        if error not in unsupported:
            raise OSError(error, os.strerror(error), destination)
    # For volumes without exclusive rename, write through the exclusively
    # created handle. Replacing its name could clobber another process's file.
    with open(staged, 'rb') as src:
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        identity = os.fstat(fd)
        try:
            with os.fdopen(fd, 'wb') as dst:
                copy_pages(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
                if not os.path.samestat(identity, os.lstat(destination)):
                    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), destination)
        except BaseException:
            try:
                if os.path.samestat(identity, os.lstat(destination)):
                    os.unlink(destination)
            except OSError:
                pass
            raise

def run(args, **kwargs):
    try:
        if _control is None:
            return subprocess.run(args,check=True,**kwargs)
        checkpoint()
        with subprocess.Popen(args, **kwargs) as child:
            try:
                while True:
                    checkpoint(child)
                    try:
                        stdout, stderr = child.communicate(timeout=.15)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except BaseException:
                child.kill()
                child.communicate()
                raise
            result = subprocess.CompletedProcess(args, child.returncode, stdout, stderr)
            result.check_returncode()
            return result
    except subprocess.CalledProcessError as e:
        err=e.stderr.decode('utf-8','replace') if isinstance(e.stderr,bytes) else (e.stderr or '')
        raise ComicError(f'指令執行失敗（{e.returncode}）：{err.strip()[:500]}') from e

def get_pdf():
    try:
        import pymupdf
        return pymupdf
    except ImportError as e:
        raise ComicError('處理 PDF 需要安裝 PyMuPDF。') from e

def zip_entries(z):
    items=[i for i in z.infolist() if not i.is_dir() and is_image(i.filename)]
    return sorted(items,key=lambda i:natural(i.filename))


def epub_xml(z, name, pwd=None):
    entry = z.getinfo(name)
    if entry.file_size > 4 * 1024 * 1024:
        raise ValueError('oversized EPUB XML')
    if entry.flag_bits & 1:
        if not pwd:
            raise PasswordRequired('EPUB 的閱讀清單或頁面需要密碼。')
        try:
            data = z.read(entry, pwd=pwd)
        except (RuntimeError, NotImplementedError) as exc:
            raise PasswordRequired('無法讀取加密的 EPUB 頁面，請檢查密碼或加密格式。') from exc
    else:
        data = z.read(entry)
    return ET.fromstring(data)


def epub_local_path(base, ref):
    url = urlsplit(ref)
    path = unquote(url.path)
    if url.scheme or url.netloc or not path or path.startswith('/'):
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(base), path))
    return resolved if resolved != '..' and not resolved.startswith('../') else None


def epub_documents(z, pwd=None):
    """Return the book package and local reading-order document paths."""
    package = epub_xml(z, 'META-INF/container.xml', pwd).find('.//{*}rootfile')
    if package is None:
        raise ValueError('missing EPUB rootfile')
    opf = package.attrib['full-path']
    book = epub_xml(z, opf, pwd)
    manifest = {item.attrib['id']: epub_local_path(opf, item.attrib['href'])
                for item in book.findall('./{*}manifest/{*}item')}
    spine = [manifest.get(item.get('idref')) for item in book.findall('./{*}spine/{*}itemref')
             if item.get('linear', 'yes') != 'no']
    if not spine:
        raise ValueError('missing EPUB spine')
    return book, spine


_EPUB_PARSE_ERRORS = (KeyError, ValueError, ET.ParseError, RuntimeError, LookupError, zipfile.BadZipFile)


@dataclass(frozen=True)
class EpubRenderedPage:
    document: str
    blocks: tuple[str | zipfile.ZipInfo, ...]
    encrypted: bool
    incomplete: bool

    @property
    def filename(self):
        return self.document + '.png'


@dataclass
class ZipPagePlan:
    pages: list[zipfile.ZipInfo | EpubRenderedPage]
    warnings: list[str]
    tail_pages: list[tuple[str | None, zipfile.ZipInfo | None]] | None = None
    text_pages: dict | None = None
    blocked_documents: tuple[str, ...] = ()


_CSS_BACKGROUNDS = re.compile(r'(?:^|;)\s*(background(?:-image)?)\s*:\s*([^;]+)', re.I)
_CSS_URL = re.compile(r'''url\(\s*(?:"([^"]*)"|'([^']*)'|([^\s"'()]+))\s*\)''', re.I)
_CSS_SIMPLE = re.compile(r'(?:\*|[a-zA-Z][\w-]*)?(?:[.#][\w-]+)*')
_CSS_PRINT_ONLY = re.compile(r'(?:only\s+)?print(?:\s+and\s+[^,]+)?', re.I)


def css_background_rules(css, active=True):
    """Yield rule blocks, preserving screen media order and uncertainty."""
    start = 0
    depth = 0
    selector = ''
    content = 0
    tokens = re.finditer(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{};]''', css)
    for token in tokens:
        if token[0] == '{':
            if depth == 0:
                selector = css[start:token.start()].strip()
                content = token.end()
            depth += 1
        elif token[0] == '}' and depth:
            depth -= 1
            if depth == 0:
                body = css[content:token.start()]
                if selector.lower().startswith('@media'):
                    media = selector[6:].strip().lower()
                    if not _CSS_PRINT_ONLY.fullmatch(media):
                        yield from css_background_rules(body, active and media in {'screen', 'all'})
                elif selector.startswith('@'):
                    yield selector, body, False
                    if '{' in body:
                        yield from css_background_rules(body, False)
                else:
                    yield selector, body, active
                start = token.end()
        elif token[0] == ';' and depth == 0:
            start = token.end()


def epub_backgrounds(z, document, name, pwd, css_cache):
    """Resolve raster background declarations without evaluating CSS or fetching URLs."""
    styles = []
    unsupported = False
    uncertain_reset = False
    ordinary_media = {'', 'all', 'screen'}
    for node in document.iter():
        tag = node.tag.rsplit('}', 1)[-1].lower()
        media = node.get('media', '').lower().strip()
        if _CSS_PRINT_ONLY.fullmatch(media):
            continue
        if tag == 'style':
            stylesheet = ''.join(node.itertext())
            if media in ordinary_media:
                styles.append((name, stylesheet))
            else:
                unsupported |= bool(re.search(r'\b(?:background(?:-image)?\s*:|@import\b)', stylesheet, re.I))
        elif tag == 'link' and 'stylesheet' in node.get('rel', '').lower().split():
            try:
                sheet = epub_local_path(name, node.get('href', ''))
                if not sheet:
                    raise ValueError('nonlocal stylesheet')
                if sheet not in css_cache:
                    entry = z.getinfo(sheet)
                    if entry.file_size > 1024 * 1024:
                        raise ValueError('oversized stylesheet')
                    if entry.flag_bits & 1:
                        if not pwd:
                            raise PasswordRequired('EPUB 的樣式表需要密碼。')
                        try:
                            data = z.read(entry, pwd=pwd)
                        except (RuntimeError, NotImplementedError) as exc:
                            raise PasswordRequired('無法讀取加密的 EPUB 樣式表。') from exc
                    else:
                        data = z.read(entry)
                    css_cache[sheet] = data.decode('utf-8-sig')
                stylesheet = css_cache[sheet]
                if media not in ordinary_media:
                    unsupported |= bool(re.search(r'\b(?:background(?:-image)?\s*:|@import\b)', stylesheet, re.I))
                else:
                    styles.append((sheet, stylesheet))
            except _EPUB_PARSE_ERRORS:
                unsupported = True
    rules = []

    def declaration(style, base):
        values = []
        for prop, value in _CSS_BACKGROUNDS.findall(style):
            prop = prop.lower()
            important = bool(re.search(r'\s*!important\s*$', value, re.I))
            value = re.sub(r'\s*!important\s*$', '', value, flags=re.I).strip()
            urls = list(_CSS_URL.finditer(value))
            if urls:
                ref = next(group for group in urls[0].groups() if group is not None)
                rest = _CSS_URL.sub('', value)
                try:
                    path = epub_local_path(base, ref)
                except ValueError:
                    path = None
                unsupported_image = (len(urls) != 1 or bool(re.search(r'[,()]', rest))
                                     or '\\' in ref or path is None)
                values.append((important, path, unsupported_image))
            elif re.search(r'\b(?:var|url|image-set|cross-fade)\s*\(', value, re.I):
                values.append((important, None, True))
            elif prop == 'background' or value.lower() in {'none', 'initial', 'unset'}:
                values.append((important, None, False))
        return values

    for base, stylesheet in styles:
        css = re.sub(r'/\*.*?\*/', '', stylesheet, flags=re.S)
        if re.search(r'@import\b', css, re.I):
            unsupported = True
        for selectors, style, active in css_background_rules(css):
            values = declaration(style, base)
            if not values:
                continue
            # Ignore the bodies of at-rules only when they do not affect backgrounds.
            # An at-rule's inner blocks cannot be treated as unconditional CSS.
            if not active:
                unsupported = unsupported or any(path or flag for _, path, flag in values)
                uncertain_reset = True
                continue
            for selector in selectors.split(','):
                parts = selector.split()
                if not parts or any(not _CSS_SIMPLE.fullmatch(part) for part in parts):
                    unsupported = unsupported or any(path or flag for _, path, flag in values)
                    uncertain_reset = True
                    continue
                specificity = (sum(s.count('#') for s in parts), sum(s.count('.') for s in parts),
                               sum(part[0].isalpha() for part in parts))
                rules.append((parts, specificity, values))

    def matches(part, node):
        tag = re.match(r'^\w[\w-]*', part)
        node_tag = node.tag.rsplit('}', 1)[-1]
        if tag and tag[0].lower() != node_tag.lower():
            return False
        classes = node.get('class', '').split()
        return all(token in classes if symbol == '.' else token == node.get('id')
                   for symbol, token in re.findall(r'([.#])([\w-]+)', part))

    def match_selector(parts, node, ancestors):
        if not matches(parts[-1], node):
            return False
        nodes = iter(reversed(ancestors))
        return all(any(matches(part, ancestor) for ancestor in nodes) for part in reversed(parts[:-1]))

    backgrounds = {}
    referenced = set()

    def visit(node, ancestors):
        nonlocal unsupported
        style = node.get('style', '')
        if 'hidden' in node.attrib or re.search(r'\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b', style, re.I):
            return
        candidates = []
        for order, (parts, specificity, values) in enumerate(rules):
            if match_selector(parts, node, ancestors):
                candidates.extend((important, specificity, order, i, path, flag)
                                  for i, (important, path, flag) in enumerate(values))
        candidates.extend((important, (1000000, 0, 0), len(rules), i, path, flag)
                          for i, (important, path, flag) in enumerate(declaration(style, name)))
        if candidates:
            referenced.update(path for _, _, _, _, path, flag in candidates if path and not flag)
            *_, path, flag = max(candidates, key=lambda entry: entry[:4])
            unsupported |= flag
            if path and not flag:
                backgrounds[node] = path
        tag = node.tag.rsplit('}', 1)[-1]
        if tag.lower() not in {'head', 'script', 'style', 'template', 'title', 'desc', 'defs'}:
            for child in node:
                visit(child, [*ancestors, node])

    if styles or any(node.get('style') for node in document.iter()):
        visit(document, [])
    return backgrounds, referenced, unsupported or (uncertain_reset and bool(backgrounds))


def epub_visible_blocks(document, name, images, backgrounds=None):
    """Represent body content as ordered text and local raster images."""
    body = document.find('.//{*}body')
    blocks = []
    text = []
    incomplete = False
    backgrounds = backgrounds or {}
    colophon = False
    ignored = {'head', 'script', 'style', 'template', 'title', 'desc', 'defs'}
    block_tags = {'address', 'article', 'blockquote', 'br', 'dd', 'div', 'dl', 'dt', 'figcaption',
                  'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'hr', 'li', 'p', 'pre', 'section',
                  'table', 'td', 'th', 'tr'}

    def flush_text():
        value = '\n\n'.join(
            line for line in (re.sub(r'\s+', ' ', part).strip() for part in ''.join(text).splitlines()) if line
        )
        if value:
            blocks.append(value)
        text.clear()

    svg_art = {'path', 'circle', 'ellipse', 'line', 'polygon', 'polyline', 'rect', 'use'}

    def append_text(value, preformatted):
        if value:
            text.append(value if preformatted else re.sub(r'\s+', ' ', value))

    def walk(node, inside_svg=False, preformatted=False):
        nonlocal incomplete, colophon
        tag = node.tag.rsplit('}', 1)[-1].lower()
        if tag in ignored or 'hidden' in node.attrib:
            return
        if node.get('style') and re.search(r'\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b',
                                          node.get('style', ''), flags=re.I):
            return
        colophon |= ('colophon' in node.get('{http://www.idpf.org/2007/ops}type', '').split()
                     or node.get('role') == 'doc-colophon')
        inside_svg = inside_svg or tag == 'svg'
        if inside_svg and tag in svg_art:
            incomplete = True
        if node in backgrounds:
            target = backgrounds[node]
            if target in images:
                flush_text()
                blocks.append(images[target])
            else:
                incomplete = True
        if tag in ('img', 'image'):
            ref = node.get('src') or node.get('{http://www.w3.org/1999/xlink}href') or node.get('href')
            try:
                target = epub_local_path(name, ref) if ref else None
            except ValueError:
                target = None
            if target in images:
                flush_text()
                blocks.append(images[target])
            else:
                incomplete = True
            return
        if tag in {'iframe', 'object', 'embed', 'video', 'audio', 'canvas', 'math'}:
            incomplete = True
            return
        preformatted = preformatted or tag == 'pre'
        if tag in block_tags:
            text.append('\n')
        append_text(node.text, preformatted)
        for child in node:
            walk(child, inside_svg, preformatted)
            append_text(child.tail, preformatted)
        if tag in block_tags:
            text.append('\n')

    if body is not None and document in backgrounds:
        target = backgrounds[document]
        if target in images:
            blocks.append(images[target])
        else:
            incomplete = True
    walk(document if body is None else body)
    flush_text()
    return blocks, incomplete, colophon


def zip_page_plan(z, suffix, password):
    """Plan scans, previews and exports without changing pure image pages."""
    images = zip_entries(z)
    if suffix != '.epub':
        return ZipPagePlan(images, [])
    pwd = password.encode('utf-8') if password else None
    try:
        _, spine = epub_documents(z, pwd)
    except _EPUB_PARSE_ERRORS:
        return ZipPagePlan(images, ['無法讀取 EPUB 閱讀清單，將依檔名排序並保留所有圖片。'])

    by_name = {image.filename: image for image in images}
    pages = []
    tail_pages = []
    text_pages = {}
    mapped = set()
    styled_images = set()
    unresolved = False
    text_count = 0
    blocked = []
    css_cache = {}
    for position, name in enumerate(spine, 1):
        checkpoint()
        if name in by_name:
            image = by_name[name]
            pages.append(image)
            mapped.add(image)
            tail_pages.append((name, image))
            continue
        elif name is None or is_image(name):
            unresolved = True
            blocked.append(name or f'閱讀清單第 {position} 項')
            tail_pages.append((name, None))
            continue
        else:
            try:
                entry = z.getinfo(name)
                document = epub_xml(z, name, pwd)
                backgrounds, referenced, complex_background = epub_backgrounds(z, document, name, pwd, css_cache)
                styled_images.update(referenced)
                blocks, incomplete, colophon = epub_visible_blocks(document, name, by_name, backgrounds)
                raster = [block for block in blocks if isinstance(block, zipfile.ZipInfo)]
                if (complex_background or (backgrounds and (incomplete or len(raster) != 1
                        or any(isinstance(block, str) for block in blocks))) or (referenced and not blocks)):
                    # A single full-page raster has an unambiguous position.
                    # Further elements need a layout engine to compose safely.
                    blocked.append(name)
                    tail_pages.append((name, None))
                    continue
            except _EPUB_PARSE_ERRORS + (RecursionError,):
                unresolved = True
                blocked.append(name)
                tail_pages.append((name, None))
                continue
        unresolved |= incomplete
        raster_parts = [block for block in blocks if isinstance(block, zipfile.ZipInfo)]
        has_text = any(isinstance(block, str) for block in blocks)
        if incomplete and not has_text:
            blocked.append(name)
            if not raster_parts:
                tail_pages.append((name, None))
                continue
        mapped.update(raster_parts)
        if has_text:
            locked = bool(entry.flag_bits & 1) or any(part.flag_bits & 1 for part in raster_parts)
            pages.append(EpubRenderedPage(name, tuple(blocks), locked, incomplete))
            text_count += 1
            # A short caption or imprint can accompany a full-page image.
            # Keep the image available for OCR in the same slot as its text.
            tail_pages.append((name, raster_parts[-1] if raster_parts else None))
            text_pages[name] = {'blocks': [block for block in blocks if isinstance(block, str)],
                                'colophon': colophon}
        else:
            pages.extend(raster_parts)
            tail_pages.extend((name, image) for image in raster_parts)
            if not raster_parts:
                tail_pages.append((name, None))
    blocked = tuple(dict.fromkeys(blocked))
    warnings = []
    if blocked:
        warnings.append('以下 EPUB 頁面含有無法完整保留的圖片或版面，請先檢查來源方可輸出：'
                        + '、'.join(blocked))
    if not pages and not blocked:
        return ZipPagePlan(images, ['EPUB 閱讀清單未能對應頁面，將依檔名排序並保留所有圖片。'])
    supplemental = [entry for entry in images if entry not in mapped and entry.filename not in styled_images]
    if unresolved:
        warnings.append('EPUB 部分閱讀頁無法完整對應，請核對來源。')
    if text_count:
        warnings.append(f'EPUB 有 {text_count} 個含文字的閱讀頁，輸出 RAR 時會以本機字型轉成圖片。')
    if supplemental:
        warnings.append(f'另保留 {len(supplemental)} 張閱讀清單以外的圖片，排在 RAR 末尾。')
    tail_pages = tail_pages[-OCR_PAGE_LIMIT:]
    return ZipPagePlan(pages + supplemental, warnings, tail_pages,
                       {name: text_pages[name] for name, _ in tail_pages if name in text_pages}, blocked)


def epub_renderer():
    root = Path(__file__).resolve().parent
    source = root / 'epub_render.swift'
    bundled = root / 'epub_render'
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return bundled
    if not source.is_file() or sys.platform != 'darwin':
        raise ComicError('找不到 EPUB 文字頁轉圖工具，請重新安裝漫畫整理工具。')
    fingerprint = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    with tempfile.TemporaryDirectory(prefix='comic-epub-build-') as tmp:
        cache = Path(tempfile.gettempdir()) / f'comic-epub-render-{os.getuid()}'
        cache.mkdir(mode=0o700, exist_ok=True)
        if cache.is_symlink() or cache.stat().st_uid != os.getuid() or cache.stat().st_mode & 0o077:
            raise ComicError('EPUB 文字頁轉圖工具的快取目錄無法使用。')
        target = cache / fingerprint
        if target.is_file() and not target.is_symlink() and os.access(target, os.X_OK):
            return target
        built = Path(tmp) / 'epub_render'
        run(['/usr/bin/swiftc', '-module-cache-path', str(Path(tmp) / 'modules'),
             '-O', str(source), '-o', str(built)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        os.replace(built, target)
        return target


def page_encrypted(page):
    if isinstance(page, EpubRenderedPage):
        return page.encrypted
    return bool(page.flag_bits & 1)


def render_epub_page(z, page, output, pwd):
    if page.incomplete:
        raise ComicError(f'EPUB 文字頁「{Path(page.document).name}」含有無法保留的項目，已停止打包。')
    try:
        with tempfile.TemporaryDirectory(prefix='comic-epub-render-') as tmp:
            blocks = []
            for index, block in enumerate(page.blocks):
                if isinstance(block, str):
                    blocks.append({'text': block})
                else:
                    image = Path(tmp) / str(index)
                    with z.open(block, pwd=pwd) as source, image.open('xb') as dest:
                        copy_pages(source, dest)
                    blocks.append({'image': str(image)})
            manifest = Path(tmp) / 'page.json'
            manifest.write_text(json.dumps(blocks, ensure_ascii=False), encoding='utf-8')
            run([str(epub_renderer()), str(manifest), str(output)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (ComicError, RuntimeError, OSError) as exc:
        if isinstance(exc, PackCancelled):
            raise
        raise ComicError(f'EPUB 文字頁「{Path(page.document).name}」轉圖失敗，已停止處理：{exc}') from exc
    if not output.is_file() or output.stat().st_size == 0:
        raise ComicError(f'EPUB 文字頁「{Path(page.document).name}」未產生圖片。')

def nested_entry(z):
    entries=[i for i in z.infolist() if not i.is_dir() and not any(x.startswith('.') or x=='__MACOSX' for x in PurePosixPath(i.filename).parts) and Path(i.filename).suffix.lower() in ('.epub','.cbz','.pdf')]
    return entries[0] if len(entries)==1 else None

def copy_nested_book(z, entry, target, password):
    pwd = zip_password(z, [entry], password)
    try:
        with z.open(entry, pwd=pwd) as source, target.open('wb') as dest:
            copy_pages(source, dest)
    except (RuntimeError, NotImplementedError) as e:
        raise ComicError('無法解開內層檔案，請檢查密碼或加密格式。') from e

def unrar_args(action, path, password, entries):
    # Disable archive comments, local configuration, and filename list files.
    switches = ['-inul'] if action == 'p' else ['-c-']
    return [command('unrar'), action, '-cfg-', '-@', *switches,
            '-p' + password if password else '-p-', '--', str(path), *entries]


def unrar(action, path, password=None, entries=(), *, stdout=subprocess.PIPE):
    argv = unrar_args(action, path, password, entries)
    try:
        return run(argv, stdout=stdout, stderr=subprocess.PIPE).stdout
    except ComicError as exc:
        cause = exc.__cause__
        if isinstance(cause, subprocess.CalledProcessError) and cause.returncode == 11:
            raise PasswordRequired('RAR 需要密碼或密碼錯誤。') from exc
        raise


def rar_list(path,password=None):
    names=unrar('lb',path,password).decode('utf-8','replace').split('\n')
    return sorted((n for n in names if is_image(n)),key=natural)


@dataclass(frozen=True)
class RarPage:
    name: str
    size: int | None = None
    crc: int | None = None
    encrypted: bool = False


def rar_technical_pages(data):
    """Parse regular image entries in the archive's physical order."""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return None
    entries = []
    record = None
    for line in text.split('\n'):
        field = re.fullmatch(r' +([A-Za-z][A-Za-z0-9 ]*): (.*)', line)
        if not field:
            continue
        key, value = field.groups()
        if key == 'Name':
            record = {'Name': value}
            entries.append(record)
        elif record is not None:
            record[key] = value
    if not entries or any('Type' not in record for record in entries):
        return None
    pages = []
    for entry in entries:
        if entry['Type'] == 'Directory' or not is_image(entry['Name']):
            continue
        if entry['Type'] != 'File':
            raise ComicError('RAR 包含無法作為圖片讀取的特殊項目。')
        size = entry.get('Size', '')
        crc = entry.get('CRC32', '')
        encrypted = 'encrypted' in entry.get('Flags', '').casefold().split() or 'CRC32 MAC' in entry
        pages.append(RarPage(entry['Name'], int(size) if re.fullmatch(r'[0-9]+', size) else None,
                             int(crc, 16) if re.fullmatch(r'[0-9a-fA-F]{8}', crc) else None, encrypted))
    return pages


def rar_pages(path, password=None):
    try:
        data = unrar('lt', path, password)
    except (PackCancelled, PasswordRequired):
        raise
    except ComicError:
        # Older or alternative UnRAR builds may not support technical listing.
        data = b''
    pages = rar_technical_pages(data)
    if pages is not None:
        return pages
    return [RarPage(name) for name in rar_list(path, password)]


class RarStreamMismatch(ComicError):
    pass


def copy_rar_page(read, destination, size, crc):
    actual_crc = 0
    remaining = size
    while remaining:
        chunk = read(min(1024 * 1024, remaining))
        if not chunk:
            raise RarStreamMismatch('RAR 圖片大小與來源清單不符。')
        destination.write(chunk)
        remaining -= len(chunk)
        actual_crc = zlib.crc32(chunk, actual_crc)
    if actual_crc != crc:
        raise RarStreamMismatch('RAR 圖片內容與來源清單不符。')


def stage_rar_pages(path, staged, pages, by_entry, password):
    args = unrar_args('p', path, password, [page.name for page in pages])
    checkpoint()
    # -inul suppresses UnRAR messages. Drain stdout directly into each page,
    # keeping at most one chunk in memory. Poll for pause and cancellation
    # even when UnRAR has yet to produce any more output.
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as child:
        def read(size):
            while True:
                checkpoint(child)
                if select.select([child.stdout], [], [], .15)[0]:
                    return child.stdout.read(size)

        try:
            for index, page in enumerate(pages, 1):
                with (staged / by_entry[page.name]).open('xb') as dest:
                    copy_rar_page(read, dest, page.size, page.crc)
                report_progress('extract', index, len(pages))
            if read(1):
                raise RarStreamMismatch('RAR 含有未能對應的圖片資料。')
            while child.poll() is None:
                checkpoint(child)
                try:
                    child.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    continue
            if child.returncode == 11:
                raise PasswordRequired('RAR 需要密碼或密碼錯誤。')
            if child.returncode != 0:
                raise ComicError(f'UnRAR 解壓失敗（{child.returncode}）。')
        finally:
            if child.poll() is None:
                child.kill()


def extract_rar(path, directory, pages, password):
    ordered = sorted(pages, key=lambda page: natural(page.name))
    names = flat_page_names([PurePosixPath(page.name.replace('\\', '/')).name for page in ordered])
    by_entry = dict(zip((page.name for page in ordered), names))
    if len(by_entry) != len(pages):
        raise ComicError('RAR 內有完全相同的圖片路徑，無法分別讀取。')
    if any('*' in page.name or '?' in page.name for page in pages):
        raise ComicError('RAR 內的圖片檔名包含萬用字元，無法確認解壓結果。')

    if (len(pages) > 1
            and all(page.size is not None and page.crc is not None and not page.encrypted for page in pages)
            and sum(len(os.fsencode(page.name)) + 1 for page in pages) <= 60_000):
        # Read one binary stream in archive order, then verify the size and
        # checksum of every slice before publishing any extracted page.
        try:
            with tempfile.TemporaryDirectory(dir=directory) as temporary:
                staged = Path(temporary)
                stage_rar_pages(path, staged, pages, by_entry, password)
                for name in names:
                    checkpoint()
                    (staged / name).rename(directory / name)
            return
        except (RarStreamMismatch, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno != errno.E2BIG:
                raise
            # Retry per entry if this build emitted a different stream order
            # or the operating system rejected the combined argument list.
            report_progress('extract')

    for index, (page, name) in enumerate(zip(ordered, names), 1):
        with (directory / name).open('xb') as dest:
            unrar('p', path, password, [page.name], stdout=dest)
        if page.size is not None and (directory / name).stat().st_size != page.size:
            raise ComicError('RAR 圖片大小與來源清單不符。')
        report_progress('extract', index, len(pages))


def folder_images(path):
    images=[]
    for p in path.rglob('*'):
        if p.is_symlink(): continue
        if p.is_file() and is_image(p.relative_to(path)): images.append(p)
    return sorted(images,key=lambda p:natural(p.relative_to(path)))

def zip_password(z, items, password):
    encrypted=any(page_encrypted(i) for i in items)
    if encrypted and not password: raise ComicError('此壓縮檔需要密碼。')
    return password.encode('utf-8') if password else None

def source_suffix(path):
    suffix = path.suffix.lower()
    # Some distributors give a ZIP file a .rar or .cbr extension.
    if suffix in {'.rar', '.cbr'} and zipfile.is_zipfile(path):
        return '.zip'
    return suffix

def archive_stamp(stat):
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def epub_ocr_plan(z, plan):
    if plan.tail_pages is None or not plan.pages:
        return None
    return {
        'stamp': archive_stamp(os.fstat(z.fp.fileno())),
        'page_count': len(plan.pages), 'source_warnings': plan.warnings,
        'slots': [[name, item.header_offset if item else None] for name, item in plan.tail_pages],
        'spine_text': {name: value for name, value in plan.text_pages.items()
                       if sum(map(len, value['blocks'])) <= 8000},
    }


def read_epub_ocr_plan(z, saved):
    if not isinstance(saved, dict) or saved.get('stamp') != archive_stamp(os.fstat(z.fp.fileno())):
        return None
    slots = saved.get('slots')
    if not isinstance(slots, list) or not 1 <= len(slots) <= OCR_PAGE_LIMIT:
        return None
    entries = {item.header_offset: item for item in z.infolist() if is_image(item.filename) and not item.is_dir()}
    try:
        pages = [(name, entries[offset] if offset is not None else None) for name, offset in slots]
    except (KeyError, TypeError, ValueError):
        return None
    return pages


def describe(path,password=None, *, include_rar_pages=False, include_ocr_plan=False, _nested_depth=0):
    p=Path(path)
    if not p.exists(): raise ComicError('找不到來源檔案。')
    if p.is_symlink(): raise ComicError('不處理符號連結。')
    if p.is_dir(): return {'kind':'folder','page_count':len(folder_images(p)),'encrypted':False}
    suffix=source_suffix(p)
    if suffix in ZIP_EXTS:
        try:
            with zipfile.ZipFile(p) as z:
                plan = zip_page_plan(z, suffix, password)
                entries, warnings = plan.pages, plan.warnings
                if not entries and plan.blocked_documents:
                    raise ComicError(warnings[0])
                if entries:
                    info = {'kind':suffix[1:],'page_count':len(entries),'encrypted':any(page_encrypted(i) for i in entries)}
                    if warnings:
                        info['source_warnings'] = warnings
                    if include_ocr_plan and suffix == '.epub' and not info['encrypted']:
                        info['ocr_plan'] = epub_ocr_plan(z, plan)
                    return info
                inner=nested_entry(z)
                if inner:
                    if _nested_depth >= MAX_NESTED_ARCHIVES:
                        raise ComicError('壓縮檔的內層檔案過多，請先手動解壓。')
                    encrypted=bool(inner.flag_bits & 1)
                    if encrypted and not password: return {'kind':suffix[1:],'page_count':None,'encrypted':True,'nested':inner.filename}
                    with tempfile.TemporaryDirectory(prefix='comic-inspect-') as t:
                        target=Path(t)/('nested'+Path(inner.filename).suffix)
                        copy_nested_book(z, inner, target, password)
                        result=describe(target,password,_nested_depth=_nested_depth + 1)
                        info = {'kind':suffix[1:],'page_count':result['page_count'],'encrypted':encrypted or result.get('encrypted',False),'nested':inner.filename}
                        if 'source_warnings' in result:
                            info['source_warnings'] = result['source_warnings']
                        return info
                raise ComicError('壓縮檔中找不到圖片，或包含多個內層電子書。')
        except zipfile.BadZipFile as e: raise ComicError('ZIP 或 EPUB 格式損壞。') from e
    if suffix=='.pdf':
        fitz=get_pdf()
        with fitz.open(p) as doc:
            encrypted = bool(doc.needs_pass)
            if encrypted and not (password and doc.authenticate(password)):
                raise PasswordRequired('PDF 需要密碼或密碼錯誤。')
            return {'kind':'pdf','page_count':len(doc),'encrypted':encrypted and not password}
    if suffix in {'.rar','.cbr'}:
        pages = rar_pages(p, password)
        if not pages: raise ComicError('RAR 中找不到圖片，或檔案需要密碼。')
        encrypted = any(page.encrypted for page in pages)
        if encrypted and not password:
            raise PasswordRequired('RAR 需要密碼。', len(pages))
        info = {'kind':suffix[1:],'page_count':len(pages),'encrypted':encrypted and not password}
        if include_rar_pages:
            info['rar_pages'] = pages
        return info
    raise ComicError('不支援的來源格式。')

def scan_directory(root, *, include_ocr_plan=False):
    root=Path(root).expanduser().resolve()
    if not root.is_dir(): raise ComicError('請選擇漫畫資料夾。')
    paths=[p for p in sorted(root.iterdir(),key=lambda p:natural(p.name)) if not p.name.startswith('.') and not p.is_symlink() and (p.is_dir() or p.suffix.lower() in SOURCE_EXTS)]
    if any(p.is_file() and is_image(p.name) for p in root.iterdir()): paths.insert(0,root)
    return scan_sources(root, paths, include_ocr_plan=include_ocr_plan)

def scan_selection(selection, *, include_ocr_plan=False):
    paths=list(dict.fromkeys(Path(p).expanduser().resolve() for p in selection))
    if len(paths)==1 and paths[0].is_dir():
        return scan_directory(paths[0], include_ocr_plan=include_ocr_plan)
    groups={}
    for p in paths:
        if not p.is_file() or p.suffix.lower() not in SOURCE_EXTS:
            raise ComicError(f'請選擇一個資料夾或支援的漫畫檔案。無法加入「{p.name}」。')
        groups.setdefault(p.parent,[]).append(p)
    sources=[]
    for parent, files in groups.items():
        sources.extend(scan_sources(parent, sorted(files,key=lambda p:natural(p.name)),
                                    include_ocr_plan=include_ocr_plan)['sources'])
    return {'root':str(paths[0].parent) if len(groups)==1 else None,'sources':sources}

def scan_sources(root, paths, *, include_ocr_plan=False):
    sources=[]
    for p in paths:
        number = numeric_source_id(p.name, is_file=p.is_file())
        chapter, chapter_prefix, chapter_marker = chapter_evidence(p, number)
        item={'path':str(p),'name':p.name,'volume':detect_volume(p.name,is_file=p.is_file()),'_is_file':p.is_file(), '_chapter_marker': chapter_marker, '_chapter_prefix': chapter_prefix}
        if chapter is not None:
            item['number_kind'] = 'chapter'
            item['chapter'] = chapter
            item['volume'] = None
        try:
            item.update(describe(p, include_ocr_plan=include_ocr_plan)); item['error']=None
            if item['kind']=='folder' and not item['page_count']: continue
        except PasswordRequired as e:
            item.update(kind=p.suffix.lower().lstrip('.'), page_count=e.page_count, encrypted=True, error=None)
        except Exception as e:
            item.update(kind='folder' if p.is_dir() else p.suffix.lower().lstrip('.'),page_count=None,encrypted=None,error=str(e))
        sources.append(item)
    return {'root':str(root),'sources':assign_series(sources, parent_name=root.name)}

def flat_page_names(names):
    # Full paths or EPUB records establish reading order. Flattening can
    # change that order even when the original basenames are all distinct.
    keys = [natural(unicodedata.normalize('NFC', name)) for name in names]
    # UnRAR uses wildcard matching and a line-based file listing. Choose
    # unambiguous output names for images that cannot survive a round trip.
    literal_names = not any(re.search(r'[*?\r\n]', name) for name in names)
    if literal_names and all(left < right for left, right in zip(keys, keys[1:])):
        return names
    width = max(4, len(str(len(names))))
    return [f'{i:0{width}d}{PurePosixPath(name).suffix}' for i, name in enumerate(names, 1)]

def populate(source, directory, password=None, *, _nested_depth=0):
    p=Path(source)
    if not p.exists(): raise ComicError('找不到來源檔案。')
    if p.is_symlink(): raise ComicError('不處理符號連結。')
    d=Path(directory)
    suffix=source_suffix(p)
    if p.is_dir():
        entries=folder_images(p)
        expected_count = len(entries)
        names=flat_page_names([e.name for e in entries])
        for index, (item, name) in enumerate(zip(entries, names), 1):
            with item.open('rb') as src, (d/name).open('xb') as dst:
                copy_pages(src, dst)
            report_progress('extract', index, len(entries))
    elif suffix in ZIP_EXTS:
        try:
            with zipfile.ZipFile(p) as z:
                plan = zip_page_plan(z, suffix, password)
                if plan.blocked_documents:
                    raise ComicError('EPUB 部分頁面含有無法保留的項目，已停止打包：' + '、'.join(plan.blocked_documents))
                entries = plan.pages
                if not entries:
                    inner = nested_entry(z)
                    if inner is None:
                        raise ComicError('壓縮檔中找不到圖片，或包含多個內層電子書。')
                    if _nested_depth >= MAX_NESTED_ARCHIVES:
                        raise ComicError('壓縮檔的內層檔案過多，請先手動解壓。')
                    with tempfile.TemporaryDirectory(prefix='comic-nested-') as tmp:
                        target = Path(tmp) / ('nested' + Path(inner.filename).suffix)
                        copy_nested_book(z, inner, target, password)
                        return populate(target, d, password, _nested_depth=_nested_depth + 1)
                expected_count = len(entries)
                filenames = [PurePosixPath(entry.filename.replace('\\', '/')).name for entry in entries]
                names = flat_page_names(filenames)
                pwd = zip_password(z, entries, password)
                for index, (item, name) in enumerate(zip(entries, names), 1):
                    if isinstance(item, EpubRenderedPage):
                        render_epub_page(z, item, d / name, pwd)
                    else:
                        try:
                            with z.open(item, pwd=pwd) as source_page, (d / name).open('xb') as output_page:
                                copy_pages(source_page, output_page)
                        except (RuntimeError, NotImplementedError) as exc:
                            raise ComicError('無法解開圖片，請檢查密碼或加密格式。') from exc
                    report_progress('extract', index, expected_count)
        except zipfile.BadZipFile as exc:
            raise ComicError('ZIP 或 EPUB 格式損壞。') from exc
    elif suffix=='.pdf':
        fitz=get_pdf()
        with fitz.open(p) as doc:
            if doc.needs_pass and not (password and doc.authenticate(password)):
                raise PasswordRequired('PDF 需要密碼或密碼錯誤。')
            expected_count = len(doc)
            for i,page in enumerate(doc):
                checkpoint()
                # A rendered page includes text, vector art, and all images.
                page.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False).save(str(d/f'{i+1:04}.jpg'), jpg_quality=95)
                report_progress('extract', i+1, len(doc))
    elif suffix in {'.rar','.cbr'}:
        info = describe(p, password, include_rar_pages=True)
        expected_count = info['page_count']
        extract_rar(p, d, info['rar_pages'], password)
    else: raise ComicError('不支援的來源格式。')
    files=sorted((f for f in d.iterdir() if f.is_file()),key=lambda f:natural(f.name))
    if not files: raise ComicError('沒有可打包的圖片。')
    if len(files) != expected_count:
        raise ComicError('整理後頁數與來源不符，已停止打包。')
    return files

def preview(source,output,password=None, *, tail_only=False, page_id=None, ocr_plan=None, reading=None, _nested_depth=0):
    # Preview only the first and last few pages; avoid rendering entire PDFs.
    out=Path(output); out.mkdir(parents=True,exist_ok=True)
    p=Path(source)
    result=[]
    def chosen_indices(count):
        # Identification examines the final four in reverse order. Keep the
        # existing cover-plus-tail selection for ordinary preview callers.
        if tail_only:
            indices = range(max(0,count-OCR_PAGE_LIMIT), count)
        else:
            indices = sorted(set([0]+list(range(max(0,count-6),count))))
        return [index for index in indices if page_id is None or page_id == f'image:{index}']
    def add(label, ext, read_page, index):
        target = out / f'preview-{len(result):02}{ext}'
        page = {'label': label, 'page_id': f'image:{index}'}

        def load():
            try:
                data = read_page()
            except (PasswordRequired, PackCancelled):
                raise
            except Exception as exc:
                raise ComicError(f'「{label}」無法讀取：{exc}') from exc
            target.write_bytes(data)
            return str(target.resolve())

        if reading is None:
            page['path'] = load()
        else:
            page['load'] = load
        result.append(page)

    def managed(resource):
        return resource if reading is None else nullcontext(reading.enter_context(resource))

    suffix = source_suffix(p)
    if suffix in ZIP_EXTS and p.is_file() and not p.is_symlink():
        try:
            with managed(zipfile.ZipFile(p)) as z:
                saved = read_epub_ocr_plan(z, ocr_plan) if suffix == '.epub' and tail_only else None
                if saved is not None:
                    candidates = [(slot, document, item) for slot, (document, item) in enumerate(saved)
                                  if item is not None]
                    pwd = zip_password(z, [item for _, _, item in candidates], password)
                    for i in chosen_indices(len(candidates)):
                        slot, document, item = candidates[i]
                        name = PurePosixPath(item.filename).name
                        add(name, Path(name).suffix.lower(), lambda item=item: z.read(item, pwd=pwd), i)
                        result[-1].update(spine_document=document, spine_slot=slot)
                    return {'pages': result, 'page_count': ocr_plan['page_count'],
                            'source_warnings': ocr_plan['source_warnings'],
                            'spine_documents': [document for document, _ in saved],
                            'spine_text': ocr_plan['spine_text']}
                plan = zip_page_plan(z, suffix, password)
                items = plan.pages
                if not items:
                    if plan.blocked_documents:
                        raise ComicError(plan.warnings[0])
                    inner = nested_entry(z)
                    if inner is None:
                        raise ComicError('壓縮檔中找不到圖片，或包含多個內層電子書。')
                    if _nested_depth >= MAX_NESTED_ARCHIVES:
                        raise ComicError('壓縮檔的內層檔案過多，請先手動解壓。')
                    with managed(tempfile.TemporaryDirectory(prefix='comic-preview-')) as tmp:
                        target = Path(tmp) / ('nested' + Path(inner.filename).suffix)
                        copy_nested_book(z, inner, target, password)
                        return preview(target, out, password, tail_only=tail_only, page_id=page_id, reading=reading,
                                       _nested_depth=_nested_depth + 1)
                # Unmapped assets may include ads or thumbnails. Retain them
                # in the export but prefer the actual reading sequence for OCR.
                spine_pages = plan.tail_pages if tail_only else None
                if spine_pages is not None:
                    spine_pages = [(index, document, entry) for index, (document, entry) in enumerate(spine_pages)
                                   if entry is not None]
                candidates = [entry for _, _, entry in spine_pages] if spine_pages is not None else items
                pwd = zip_password(z, candidates, password)
                for i in chosen_indices(len(candidates)):
                    item = candidates[i]
                    if isinstance(item, EpubRenderedPage):
                        target = out / f'preview-{len(result):02}.png'
                        render_epub_page(z, item, target, pwd)
                        result.append({'path': str(target.resolve()), 'label': Path(item.document).name})
                    else:
                        name=PurePosixPath(item.filename.replace('\\','/')).name
                        add(name,Path(name).suffix.lower(),lambda item=item: z.read(item,pwd=pwd),i)
                        if spine_pages is not None:
                            index, document, _ = spine_pages[i]
                            result[-1].update(spine_document=document, spine_slot=index)
        except zipfile.BadZipFile as e:
            raise ComicError('ZIP 或 EPUB 格式損壞。') from e
        info = {'pages': result, 'page_count': len(items)}
        if plan.warnings:
            info['source_warnings'] = plan.warnings
        if tail_only and plan.tail_pages is not None:
            info['spine_documents'] = [document for document, _ in plan.tail_pages]
            info['spine_text'] = plan.text_pages
        return info
    info=describe(p,password,include_rar_pages=True)
    if info['page_count'] == 0: raise ComicError('找不到可預覽的圖片。')
    if p.suffix.lower()=='.pdf' and p.is_file():
        fitz=get_pdf()
        with managed(fitz.open(p)) as doc:
            if doc.needs_pass and not (password and doc.authenticate(password)): raise ComicError('PDF 需要密碼或密碼錯誤。')
            for i in chosen_indices(len(doc)):
                scale = 2 if page_id is not None else 1.5
                add(f'第 {i+1} 頁','.png',
                    lambda i=i: doc[i].get_pixmap(matrix=fitz.Matrix(scale,scale),alpha=False).tobytes('png'),i)
    elif p.is_dir():
        files=folder_images(p)
        for i in chosen_indices(len(files)):
            f=files[i]; add(f.name,f.suffix.lower(),f.read_bytes,i)
    elif p.suffix.lower() in {'.rar','.cbr'}:
        items=sorted((page.name for page in info['rar_pages']), key=natural)
        if len(set(items)) != len(items) or any('*' in name or '?' in name for name in items):
            raise ComicError('RAR 內的圖片路徑無法唯一對應，請先核對檔案。')
        for i in chosen_indices(len(items)):
            entry=items[i]
            name=PurePosixPath(entry.replace('\\','/')).name
            add(name,Path(name).suffix.lower(),lambda entry=entry: unrar('p',p,password,[entry]),i)
    return {'pages':result,'page_count':info['page_count']}

def overwrite_stamp(path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(entry.st_mode):
        raise ComicError('只能覆蓋一般檔案，請另存新檔。')
    return ':'.join(map(str, archive_stamp(entry)))


def pack_source_stamp(path):
    entry = path.lstat()
    if not stat.S_ISDIR(entry.st_mode):
        return archive_stamp(entry)
    # Ignore unrelated directory entries, including a staged RAR that may
    # be written next to the source images.
    pages = {}
    for image in folder_images(path):
        checkpoint()
        pages[image.relative_to(path)] = archive_stamp(image.lstat())
    return entry.st_dev, entry.st_ino, pages


def pack(source,destination,password=None,overwrite=False,expected_destination=None):
    destination=Path(destination).expanduser().absolute()
    source_path = Path(source)
    if destination.suffix.lower()!='.rar': raise ComicError('輸出檔案必須是 .rar。')
    def protect_source():
        if destination.resolve() == source_path.resolve():
            raise ComicError('輸出不能與來源檔案相同。')
        try:
            same_file = destination.samefile(source_path)
        except FileNotFoundError:
            return
        if same_file:
            raise ComicError('輸出不能與來源檔案相同。')
    protect_source()
    if destination.exists() and not overwrite: raise ComicError('輸出檔案已存在，請選擇跳過、另存或覆蓋。')
    if not destination.parent.is_dir(): raise ComicError('輸出資料夾不存在。')
    if overwrite:
        # Resolve the parent once so a directory symlink cannot redirect
        # the final replacement after the destination has been checked.
        destination = destination.parent.resolve() / destination.name
        initial_destination = overwrite_stamp(destination)
        if expected_destination is not None and expected_destination != initial_destination:
            raise ComicError('確認後同名檔案已變更，請重新預覽。')
    with tempfile.TemporaryDirectory(prefix='comic-pack-') as tmp:
        stage=Path(tmp)/'pages'; stage.mkdir()
        report_progress('extract')
        try:
            source_stamp = pack_source_stamp(source_path)
        except FileNotFoundError as exc:
            raise ComicError('找不到來源檔案。') from exc
        files=populate(source,stage,password)
        archive=Path(tmp)/'result.rar'
        # Keep large books below the system's argument limit. The relative
        # path prefix also keeps leading @ and - in page names literal.
        members = Path(tmp) / 'pages.txt'
        with members.open('w', encoding='utf-8') as listing:
            for file in files:
                listing.write('./' + file.name + '\n')
        report_progress('compress')
        rar = command('rar')
        run([rar,'a','-cfg-','-scfl','-idq','-rr3','-m5','-ep','--',str(archive),'@'+str(members)],
            cwd=stage,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        report_progress('verify')
        run([rar,'t','-cfg-','-idq','--',str(archive)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        listed=rar_list(archive)
        if sorted(listed,key=natural)!=sorted([f.name for f in files],key=natural): raise ComicError('壓縮檔的圖片清單與來源不符。')
        # Stage on the destination filesystem, then atomically install without replacing
        # an existing file unless overwrite was explicitly chosen.
        fd,tmp_dest=tempfile.mkstemp(prefix='.comic-',suffix='.rar',dir=destination.parent)
        try:
            report_progress('save')
            with os.fdopen(fd,'wb') as w, archive.open('rb') as r: copy_pages(r,w); w.flush(); os.fsync(w.fileno())
            checkpoint()
            try:
                unchanged = pack_source_stamp(source_path) == source_stamp
            except FileNotFoundError:
                unchanged = False
            if not unchanged:
                raise ComicError('打包期間來源已變更，請重新確認來源後再處理。')
            checkpoint()
            if overwrite and initial_destination is not None:
                protect_source()
                if overwrite_stamp(destination) != initial_destination:
                    raise ComicError('打包期間同名檔案已變更，請重新預覽。')
                os.replace(tmp_dest,destination)
                tmp_dest=None
            else:
                try: install_new(tmp_dest,destination)
                except FileExistsError as e: raise ComicError('輸出檔案已存在，請選擇跳過、另存或覆蓋。') from e
        finally:
            if tmp_dest and os.path.exists(tmp_dest): os.unlink(tmp_dest)
    return {'archive':str(destination),'page_count':len(files),'bytes':destination.stat().st_size}

def main():
    global _control, _progress_file
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='action',required=True)
    s=sub.add_parser('scan');s.add_argument('selection',nargs='+');s.add_argument('--ocr-plans',action='store_true')
    s=sub.add_parser('preview');s.add_argument('source');s.add_argument('--output',required=True);s.add_argument('--password');s.add_argument('--page-id')
    s=sub.add_parser('pack');s.add_argument('source');s.add_argument('--destination',required=True);s.add_argument('--password');s.add_argument('--overwrite',action='store_true');s.add_argument('--expected-destination');s.add_argument('--control');s.add_argument('--progress-file')
    args=parser.parse_args()
    try:
        if args.action=='scan': result=scan_selection(args.selection, include_ocr_plan=args.ocr_plans)
        elif args.action=='preview': result=preview(args.source,args.output,args.password,
                                                   tail_only=args.page_id is not None,page_id=args.page_id)
        else:
            if args.control:
                _control = Path(args.control)
            if args.progress_file:
                _progress_file = Path(args.progress_file)
            checkpoint()
            result=pack(args.source,args.destination,args.password,args.overwrite,args.expected_destination)
        print(json.dumps({'ok':True,**result},ensure_ascii=False))
    except Exception as e:
        print(json.dumps({'ok':False,'error':str(e)},ensure_ascii=False)); sys.exit(1)
if __name__=='__main__': main()
