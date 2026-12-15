#!/usr/bin/env python3
"""Local comic scanning and RAR creation. JSON on stdout; progress on stderr."""
from __future__ import annotations
import argparse
import errno
import signal
import time
import json
import os
import posixpath
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlsplit
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

OCR_PAGE_LIMIT = 4
IMAGE_EXTS={'.jpg','.jpeg','.png','.webp','.gif','.bmp','.avif'}
ZIP_EXTS={'.zip','.cbz','.epub'}
SOURCE_EXTS=ZIP_EXTS|{'.pdf','.rar','.cbr'}

class ComicError(Exception): pass

def natural(s):
    return [int(x) if x.isdigit() else x.casefold() for x in re.split(r'(\d+)',str(s))]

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
    for pattern in (r'(?i)vol(?:ume)?[.\s_-]*(\d{1,4}(?:\.\d+)?)',r'[（(【\[]\s*(\d{1,4}(?:\.\d+)?)\s*[）)】\]]',r'第\s*(\d{1,4}(?:\.\d+)?)\s*[卷集冊]',r'(?<!\d)(\d{1,4}(?:\.\d+)?)$'):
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
    match = re.match(r'^(.*?)\s*(?:[（(【]\s*\d{1,4}\s*[）)】]|第\s*\d{1,4}\s*[卷集冊]|(?i:vol(?:ume)?)[.\s_-]*\d{1,4})(?:\s*(?:[-–—]\s*.+)?)?\s*$', name)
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
    return name if re.fullmatch(r"\d{1,4}(?:\.\d+)?", name) else None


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

class PackCancelled(ComicError):
    pass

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
    try:
        os.link(staged, destination)
        return
    except OSError as exc:
        if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM):
            raise
    # exFAT lacks hard links. Reserve the name exclusively before replacing
    # our empty placeholder with the verified file on the same filesystem.
    with open(destination, 'xb') as placeholder:
        identity = os.fstat(placeholder.fileno())
    try:
        os.replace(staged, destination)
    except OSError:
        if os.path.samestat(identity, os.lstat(destination)):
            os.unlink(destination)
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
    # Published EPUBs often include a separate thumbnail outside the page directory.
    preferred=[i for i in items if re.search(r'(^|/)item/images?/',i.filename,re.I)]
    if preferred: items=preferred
    return sorted(items,key=lambda i:natural(i.filename))

def epub_preview_entries(z, items, pwd, tail_only):
    """Follow the EPUB spine for previews without changing exported files."""
    def xml(name):
        if z.getinfo(name).file_size > 4 * 1024 * 1024:
            raise ValueError('oversized EPUB XML')
        return ET.fromstring(z.read(name, pwd=pwd))

    def resolve(base, ref):
        path = unquote(urlsplit(ref).path)
        return posixpath.normpath(posixpath.join(posixpath.dirname(base), path))

    try:
        package = xml('META-INF/container.xml').find('.//{*}rootfile')
        if package is None:
            return None
        opf = package.attrib['full-path']
        book = xml(opf)
        manifest = {i.attrib['id']: resolve(opf, i.attrib['href'])
                    for i in book.findall('./{*}manifest/{*}item')}
        spine = [manifest[i.attrib['idref']] for i in book.findall('./{*}spine/{*}itemref')
                 if i.get('linear', 'yes') != 'no']
        images = {i.filename: i for i in items}
        def page(name):
            if name in images:
                return images[name]
            if is_image(name):
                return z.getinfo(name)
            for node in xml(name).iter():
                if node.tag.split('}')[-1] not in ('img', 'image'):
                    continue
                ref = node.get('src') or node.get('{http://www.w3.org/1999/xlink}href') or node.get('href')
                if ref and is_image(resolve(name, ref)):
                    return z.getinfo(resolve(name, ref))
            return None

        # Read only the tail documents needed, skipping text-only pages.
        pages = []
        for name in reversed(spine):
            image = page(name)
            if image is not None:
                pages.append(image)
                if len(pages) == (OCR_PAGE_LIMIT if tail_only else 6):
                    break
        pages.reverse()
        if not tail_only and spine:
            cover = page(spine[0])
            if cover is not None and cover not in pages:
                pages.insert(0, cover)
        return pages or None
    except (KeyError, ValueError, ET.ParseError, RuntimeError, LookupError, zipfile.BadZipFile):
        return None

def nested_entry(z):
    entries=[i for i in z.infolist() if not i.is_dir() and not any(x.startswith('.') or x=='__MACOSX' for x in PurePosixPath(i.filename).parts) and Path(i.filename).suffix.lower() in ('.epub','.cbz','.pdf')]
    return entries[0] if len(entries)==1 else None

def rar_list(path,password=None):
    argv=[command('unrar'),'lb','-c-','-p'+password if password else '-p-','--',str(path)]
    result=run(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    names=result.stdout.decode('utf-8','replace').splitlines()
    return sorted((n for n in names if is_image(n)),key=natural)

def folder_images(path):
    images=[]
    for p in path.rglob('*'):
        if p.is_symlink(): continue
        if p.is_file() and is_image(p.relative_to(path)): images.append(p)
    return sorted(images,key=lambda p:natural(p.relative_to(path)))

def zip_password(z, items, password):
    encrypted=any(i.flag_bits & 1 for i in items)
    if encrypted and not password: raise ComicError('此壓縮檔需要密碼。')
    return password.encode('utf-8') if password else None

def describe(path,password=None):
    p=Path(path)
    if not p.exists(): raise ComicError('找不到來源檔案。')
    if p.is_symlink(): raise ComicError('不處理符號連結。')
    if p.is_dir(): return {'kind':'folder','page_count':len(folder_images(p)),'encrypted':False}
    suffix=p.suffix.lower()
    # Some comic distributors rename ZIP archives to .rar without converting.
    if suffix in {'.rar', '.cbr'} and zipfile.is_zipfile(p):
        suffix='.zip'
    if suffix in ZIP_EXTS:
        try:
            with zipfile.ZipFile(p) as z:
                entries=zip_entries(z)
                if entries:
                    return {'kind':suffix[1:],'page_count':len(entries),'encrypted':any(i.flag_bits & 1 for i in entries)}
                inner=nested_entry(z)
                if inner:
                    encrypted=bool(inner.flag_bits & 1)
                    if encrypted and not password: return {'kind':suffix[1:],'page_count':None,'encrypted':True,'nested':inner.filename}
                    with tempfile.TemporaryDirectory(prefix='comic-inspect-') as t:
                        target=Path(t)/('nested'+Path(inner.filename).suffix)
                        try:
                            with z.open(inner,pwd=password.encode('utf-8') if password else None) as source, target.open('wb') as dest: copy_pages(source,dest)
                        except (RuntimeError,NotImplementedError) as e: raise ComicError('無法解開內層檔案，請檢查密碼或加密格式。') from e
                        result=describe(target,password)
                        return {'kind':suffix[1:],'page_count':result['page_count'],'encrypted':encrypted or result.get('encrypted',False),'nested':inner.filename}
                raise ComicError('壓縮檔中找不到圖片，或包含多個內層電子書。')
        except zipfile.BadZipFile as e: raise ComicError('ZIP 或 EPUB 格式損壞。') from e
    if suffix=='.pdf':
        fitz=get_pdf()
        with fitz.open(p) as doc:
            if doc.needs_pass and not (password and doc.authenticate(password)): raise ComicError('PDF 需要密碼或密碼錯誤。')
            return {'kind':'pdf','page_count':len(doc),'encrypted':bool(doc.is_encrypted)}
    if suffix in {'.rar','.cbr'}:
        items=rar_list(p,password)
        if not items: raise ComicError('RAR 中找不到圖片，或檔案需要密碼。')
        return {'kind':suffix[1:],'page_count':len(items),'encrypted':None}
    raise ComicError('不支援的來源格式。')

def scan_directory(root):
    root=Path(root).expanduser().resolve()
    if not root.is_dir(): raise ComicError('請選擇漫畫資料夾。')
    paths=[p for p in sorted(root.iterdir(),key=lambda p:natural(p.name)) if not p.name.startswith('.') and not p.is_symlink() and (p.is_dir() or p.suffix.lower() in SOURCE_EXTS)]
    if any(p.is_file() and is_image(p.name) for p in root.iterdir()): paths.insert(0,root)
    return scan_sources(root, paths)

def scan_selection(selection):
    paths=list(dict.fromkeys(Path(p).expanduser().resolve() for p in selection))
    if len(paths)==1 and paths[0].is_dir():
        return scan_directory(paths[0])
    groups={}
    for p in paths:
        if not p.is_file() or p.suffix.lower() not in SOURCE_EXTS:
            raise ComicError(f'請選擇一個資料夾或支援的漫畫檔案。無法加入「{p.name}」。')
        groups.setdefault(p.parent,[]).append(p)
    sources=[]
    for parent, files in groups.items():
        sources.extend(scan_sources(parent, sorted(files,key=lambda p:natural(p.name)))['sources'])
    return {'root':str(paths[0].parent) if len(groups)==1 else None,'sources':sources}

def scan_sources(root, paths):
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
            item.update(describe(p)); item['error']=None
            if item['kind']=='folder' and not item['page_count']: continue
        except Exception as e:
            item.update(kind='folder' if p.is_dir() else p.suffix.lower().lstrip('.'),page_count=None,encrypted=None,error=str(e))
        sources.append(item)
    return {'root':str(root),'sources':assign_series(sources, parent_name=root.name)}

def flat_page_names(names):
    # Inputs are already naturally sorted by full path. Renumber the whole
    # volume on collision so the next chapter starts after the previous one.
    keys = {unicodedata.normalize('NFC', name).casefold() for name in names}
    if len(keys) == len(names):
        return names
    width = max(4, len(str(len(names))))
    return [f'{i:0{width}d}{PurePosixPath(name).suffix}' for i, name in enumerate(names, 1)]

def populate(source, directory, password=None):
    p=Path(source)
    info=describe(p,password)
    d=Path(directory)
    if p.is_dir():
        entries=folder_images(p)
        names=flat_page_names([e.name for e in entries])
        for item,name in zip(entries,names):
            with item.open('rb') as src, (d/name).open('xb') as dst:
                copy_pages(src, dst)
    elif "." + info["kind"] in ZIP_EXTS:
        with zipfile.ZipFile(p) as z:
            entries=zip_entries(z)
            if entries:
                names=flat_page_names([PurePosixPath(e.filename.replace('\\','/')).name for e in entries])
                pwd=zip_password(z,entries,password)
                for item,name in zip(entries,names):
                    try:
                        with z.open(item,pwd=pwd) as a, (d/name).open('xb') as b: copy_pages(a,b)
                    except (RuntimeError,NotImplementedError) as e: raise ComicError('無法解開圖片，請檢查密碼或加密格式。') from e
            else:
                inner=nested_entry(z)
                if not inner: raise ComicError('找不到可處理的內層電子書。')
                with tempfile.TemporaryDirectory(prefix='comic-nested-') as t:
                    target=Path(t)/('nested'+Path(inner.filename).suffix)
                    try:
                        with z.open(inner,pwd=password.encode('utf-8') if password else None) as a,target.open('wb') as b: copy_pages(a,b)
                    except (RuntimeError,NotImplementedError) as e: raise ComicError('無法解開內層檔案，請檢查密碼或加密格式。') from e
                    populate(target,d,password)
    elif p.suffix.lower()=='.pdf':
        fitz=get_pdf()
        with fitz.open(p) as doc:
            if doc.needs_pass and not (password and doc.authenticate(password)): raise ComicError('PDF 需要密碼或密碼錯誤。')
            for i,page in enumerate(doc):
                checkpoint()
                # A rendered page includes text, vector art, and all images.
                page.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False).pil_save(str(d/f'{i+1:04}.jpg'),format='JPEG',quality=95)
                if (i+1)%25==0: print(f'正在轉換 PDF：{i+1}/{len(doc)}',file=sys.stderr,flush=True)
    elif p.suffix.lower() in {'.rar','.cbr'}:
        entries=rar_list(p,password)
        # unrar p cannot distinguish two entries with the same full path.
        if len(set(entries)) != len(entries):
            raise ComicError('RAR 內有完全相同的圖片路徑，無法分別讀取。')
        names=flat_page_names([PurePosixPath(x.replace('\\','/')).name for x in entries])
        for entry,name in zip(entries,names):
            # Extract to stdout rather than trusting archive paths on disk.
            with (d/name).open('xb') as dest:
                run([command('unrar'),'p','-inul','-p'+password if password else '-p-','--',str(p),entry],stdout=dest,stderr=subprocess.PIPE)
    else: raise ComicError('不支援的來源格式。')
    files=sorted((f for f in d.iterdir() if f.is_file()),key=lambda f:natural(f.name))
    if not files: raise ComicError('沒有可打包的圖片。')
    if info.get('page_count') and len(files) != info['page_count']:
        raise ComicError('整理後頁數與來源不符，已停止打包。')
    return files

def preview(source,output,password=None, *, tail_only=False):
    # Preview only the first and last few pages; avoid rendering entire PDFs.
    out=Path(output); out.mkdir(parents=True,exist_ok=True)
    p=Path(source)
    info=describe(p,password)
    if info['page_count'] == 0: raise ComicError('找不到可預覽的圖片。')
    result=[]
    def chosen_indices(count):
        # Identification examines the final four in reverse order. Keep the
        # existing cover-plus-tail selection for ordinary preview callers.
        if tail_only: return list(range(max(0,count-OCR_PAGE_LIMIT), count))
        return sorted(set([0]+list(range(max(0,count-6),count))))
    def add(label, ext, data):
        target=out/f'preview-{len(result):02}{ext}'
        target.write_bytes(data)
        result.append({'path':str(target.resolve()),'label':label})
    if p.suffix.lower()=='.pdf' and p.is_file():
        fitz=get_pdf()
        with fitz.open(p) as doc:
            if doc.needs_pass and not (password and doc.authenticate(password)): raise ComicError('PDF 需要密碼或密碼錯誤。')
            for i in chosen_indices(len(doc)):
                add(f'第 {i+1} 頁','.png',doc[i].get_pixmap(matrix=fitz.Matrix(1.5,1.5),alpha=False).tobytes('png'))
    elif p.is_dir():
        files=folder_images(p)
        for i in chosen_indices(len(files)):
            f=files[i]; add(f.name,f.suffix.lower(),f.read_bytes())
    elif "." + info["kind"] in ZIP_EXTS and not info.get('nested'):
        with zipfile.ZipFile(p) as z:
            items=zip_entries(z); pwd=zip_password(z,items,password)
            pages = epub_preview_entries(z,items,pwd,tail_only) if p.suffix.lower()=='.epub' else None
            for item in pages or [items[i] for i in chosen_indices(len(items))]:
                try: data=z.read(item,pwd=pwd)
                except (RuntimeError,NotImplementedError) as e: raise ComicError('無法解開圖片，請檢查密碼或加密格式。') from e
                name=PurePosixPath(item.filename.replace('\\','/')).name
                add(name,Path(name).suffix.lower(),data)
    elif p.suffix.lower() in {'.rar','.cbr'}:
        items=rar_list(p,password)
        for i in chosen_indices(len(items)):
            entry=items[i]
            content=run([command('unrar'),'p','-inul','-p'+password if password else '-p-','--',str(p),entry],stdout=subprocess.PIPE,stderr=subprocess.PIPE).stdout
            name=PurePosixPath(entry.replace('\\','/')).name
            add(name,Path(name).suffix.lower(),content)
    else:
        # Nested books are unpacked in a temporary folder.
        with tempfile.TemporaryDirectory(prefix='comic-preview-') as tmp:
            files=populate(source,tmp,password)
            for i in chosen_indices(len(files)):
                f=files[i]; add(f.name,f.suffix.lower(),f.read_bytes())
    return {'pages':result,'page_count':info['page_count']}

def pack(source,destination,password=None,overwrite=False):
    destination=Path(destination).expanduser().absolute()
    if destination.suffix.lower()!='.rar': raise ComicError('輸出檔案必須是 .rar。')
    if destination.resolve() == Path(source).resolve(): raise ComicError('輸出不能與來源檔案相同。')
    if destination.exists() and not overwrite: raise ComicError('輸出檔案已存在，請選擇跳過、另存或覆蓋。')
    if not destination.parent.is_dir(): raise ComicError('輸出資料夾不存在。')
    with tempfile.TemporaryDirectory(prefix='comic-pack-') as tmp:
        stage=Path(tmp)/'pages'; stage.mkdir()
        print('正在整理圖片…',file=sys.stderr,flush=True)
        files=populate(source,stage,password)
        archive=Path(tmp)/'result.rar'
        print(f'正在壓縮 {len(files)} 頁…',file=sys.stderr,flush=True)
        run([command('rar'),'a','-idq','-rr3','-m5','-ep','--',str(archive)]+[f.name for f in files],cwd=stage,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        print('正在檢查壓縮檔…',file=sys.stderr,flush=True)
        run([command('rar'),'t','-idq','--',str(archive)],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        listed=rar_list(archive)
        if sorted(listed,key=natural)!=sorted([f.name for f in files],key=natural): raise ComicError('壓縮檔的圖片清單與來源不符。')
        # Stage on the destination filesystem, then atomically install without replacing
        # an existing file unless overwrite was explicitly chosen.
        fd,tmp_dest=tempfile.mkstemp(prefix='.comic-',suffix='.rar',dir=destination.parent)
        try:
            with os.fdopen(fd,'wb') as w, archive.open('rb') as r: copy_pages(r,w); w.flush(); os.fsync(w.fileno())
            checkpoint()
            if overwrite: os.replace(tmp_dest,destination); tmp_dest=None
            else:
                try: install_new(tmp_dest,destination)
                except FileExistsError as e: raise ComicError('輸出檔案已存在，請選擇跳過、另存或覆蓋。') from e
        finally:
            if tmp_dest and os.path.exists(tmp_dest): os.unlink(tmp_dest)
    return {'archive':str(destination),'page_count':len(files),'bytes':destination.stat().st_size}

def main():
    global _control
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='action',required=True)
    s=sub.add_parser('scan');s.add_argument('selection',nargs='+')
    s=sub.add_parser('preview');s.add_argument('source');s.add_argument('--output',required=True);s.add_argument('--password')
    s=sub.add_parser('pack');s.add_argument('source');s.add_argument('--destination',required=True);s.add_argument('--password');s.add_argument('--overwrite',action='store_true');s.add_argument('--control')
    args=parser.parse_args()
    try:
        if args.action=='scan': result=scan_selection(args.selection)
        elif args.action=='preview': result=preview(args.source,args.output,args.password)
        else:
            if args.control:
                _control = Path(args.control)
            checkpoint()
            result=pack(args.source,args.destination,args.password,args.overwrite)
        print(json.dumps({'ok':True,**result},ensure_ascii=False))
    except Exception as e:
        print(json.dumps({'ok':False,'error':str(e)},ensure_ascii=False)); sys.exit(1)
if __name__=='__main__': main()
