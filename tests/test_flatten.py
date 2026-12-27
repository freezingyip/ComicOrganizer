import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import comic_backend
from comic_backend import describe, flat_page_names, populate, preview


class FlattenTests(unittest.TestCase):
    def test_import_preview_and_unpack_agree_on_nested_archive_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested, name, payload = root / 'nested.cbz', '001.png', b'page'
            pages = root / 'pages'
            pages.mkdir()
            for depth in range(10):
                layer = BytesIO()
                with zipfile.ZipFile(layer, 'w') as archive:
                    archive.writestr(name, payload)
                name, payload = nested.name, layer.getvalue()
                if depth >= 8:
                    nested.write_bytes(payload)
                    operations = (lambda: describe(nested), lambda: preview(nested, root / 'preview'),
                                  lambda: populate(nested, pages))
                    for operation in operations:
                        if depth == 8:
                            self.assertTrue(operation())
                        else:
                            with self.assertRaisesRegex(comic_backend.ComicError, '內層檔案過多'):
                                operation()

    def test_preserve_chapter_order_and_page_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'book'
            archive = root / 'book.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                for name, content in [('10/000.JPG', b'third'), ('2/010.png', b'second'), ('2/000.jpg', b'first')]:
                    path = folder / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                    z.writestr(name, content)
            for source in (archive, folder):
                out = root / ('out' + source.suffix)
                out.mkdir()
                pages = populate(source, out)
                self.assertEqual([p.name for p in pages], ['0001.jpg', '0002.png', '0003.JPG'])
                self.assertEqual([p.read_bytes() for p in pages], [b'first', b'second', b'third'])

    def test_unique_names_preserved(self):
        self.assertEqual(flat_page_names(['01.jpg', 'cover.jpg']), ['01.jpg', 'cover.jpg'])

    def test_unique_basenames_renumbered_if_flattening_would_reverse_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder, archive = root / 'book', root / 'book.cbz'
            with zipfile.ZipFile(archive, 'w') as z:
                for name, content in [('chapter02/001.png', b'second'), ('chapter01/100.png', b'first')]:
                    path = folder / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                    z.writestr(name, content)
            for source in (archive, folder):
                out = root / ('out' + source.suffix)
                out.mkdir()
                pages = populate(source, out)
                self.assertEqual([p.name for p in pages], ['0001.png', '0002.png'])
                self.assertEqual([p.read_bytes() for p in pages], [b'first', b'second'])

    def test_cbz_preserves_images_inside_and_outside_epub_style_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'book.cbz'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('item/image/001.png', b'page one')
                z.writestr('pages/002.png', b'page two')
            out = root / 'out'
            out.mkdir()
            self.assertEqual(describe(archive)['page_count'], 2)
            self.assertEqual(preview(archive, root / 'preview')['page_count'], 2)
            self.assertEqual([p.read_bytes() for p in populate(archive, out)], [b'page one', b'page two'])

    def test_epub_spine_and_unmapped_images_have_explicit_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / 'book.epub'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="item/book.opf"/></rootfiles></container>')
                z.writestr('item/book.opf', '<package><manifest>'
                           '<item id="a" href="pages/chapter.xhtml"/>'
                           '<item id="b" href="image/001.png"/>'
                           '</manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
                z.writestr('item/pages/chapter.xhtml', '<html><img src="../image/003.png"/><img src="../image/002.png"/></html>')
                z.writestr('item/image/003.png', b'page one')
                z.writestr('item/image/002.png', b'page two')
                z.writestr('item/image/001.png', b'page three')
                z.writestr('extras/004.png', b'unmapped asset')
            out = root / 'out'
            out.mkdir()
            info = describe(archive)
            self.assertEqual(info['page_count'], 4)
            self.assertIn('另保留 1 張', info['source_warnings'][0])
            pages = preview(archive, root / 'preview', tail_only=True)['pages']
            self.assertEqual([p['label'] for p in pages], ['003.png', '002.png', '001.png'])
            with patch.object(comic_backend, 'zip_page_plan', wraps=comic_backend.zip_page_plan) as make_plan:
                pages = populate(archive, out)
            self.assertEqual(make_plan.call_count, 1)
            self.assertEqual([p.name for p in pages], ['0001.png', '0002.png', '0003.png', '0004.png'])
            self.assertEqual([p.read_bytes() for p in pages], [b'page one', b'page two', b'page three', b'unmapped asset'])

    def test_missing_epub_spine_page_blocks_export_but_broken_package_retains_raw_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for opf, expected in [
                ('<package><manifest><item id="a" href="pages/absent.xhtml"/>'
                 '<item id="b" href="image/002.png"/>'
                 '</manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>',
                 None),
                ('<invalid', [b'one', b'two']),
            ]:
                archive = root / 'book.epub'
                with zipfile.ZipFile(archive, 'w') as z:
                    z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="item/book.opf"/></rootfiles></container>')
                    z.writestr('item/book.opf', opf)
                    z.writestr('item/image/002.png', b'two')
                    z.writestr('item/cover/001.png', b'one')
                info = describe(archive)
                self.assertEqual(info['page_count'], 2)
                self.assertTrue(info['source_warnings'])
                with tempfile.TemporaryDirectory(dir=root) as out:
                    if expected is None:
                        self.assertIn('pages/absent.xhtml', info['source_warnings'][0])
                        with self.assertRaisesRegex(comic_backend.ComicError, '無法保留的項目.*pages/absent.xhtml'):
                            populate(archive, out)
                        self.assertEqual(list(Path(out).iterdir()), [])
                    else:
                        self.assertEqual([p.read_bytes() for p in populate(archive, out)], expected)

    def test_nested_cbz_preview_unwraps_once_and_reads_only_tail_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inner = root / 'inner.cbz'
            with zipfile.ZipFile(inner, 'w') as z:
                for index in range(1, 13):
                    z.writestr(f'{index:02}.png', str(index).encode())
            outer = root / 'outer.zip'
            with zipfile.ZipFile(outer, 'w') as z:
                z.write(inner, 'inner.cbz')

            original_open = zipfile.ZipFile.open
            opened = []

            def record(z, name, *args, **kwargs):
                opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
                return original_open(z, name, *args, **kwargs)

            with patch.object(zipfile.ZipFile, 'open', record):
                result = preview(outer, root / 'preview', tail_only=True)
            self.assertEqual(result['page_count'], 12)
            self.assertEqual([p['label'] for p in result['pages']], ['09.png', '10.png', '11.png', '12.png'])
            self.assertEqual(opened, ['inner.cbz', '09.png', '10.png', '11.png', '12.png'])
