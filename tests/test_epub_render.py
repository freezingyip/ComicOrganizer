from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

import comic_backend as backend


def png(rgb):
    def chunk(label, data):
        return struct.pack('!I', len(data)) + label + data + struct.pack('!I', zlib.crc32(label + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', 2, 2, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress((b'\0' + bytes(rgb) * 2) * 2)) + chunk(b'IEND', b''))


def epub(target, spine, files):
    with zipfile.ZipFile(target, 'w') as book:
        book.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
        manifest = ''.join(f'<item id="p{i}" href="{name}"/>' for i, name in enumerate(spine))
        reading_order = ''.join(f'<itemref idref="p{i}"/>' for i in range(len(spine)))
        book.writestr('book.opf', f'<package><manifest>{manifest}</manifest><spine>{reading_order}</spine></package>')
        for name, value in files.items():
            book.writestr(name, value)


class EpubRenderTests(unittest.TestCase):
    def test_static_css_backgrounds_follow_spine_and_read_shared_stylesheet_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'backgrounds.epub'
            pages = ['Text/doc1.xhtml', 'Text/doc2.xhtml', 'Text/doc3.xhtml', 'Text/doc4.xhtml']
            first = png((162, 0, 0))
            second = png((56, 10, 0))
            third = png((244, 222, 0))
            fourth = png((0, 0, 10))
            epub(book, pages, {
                pages[0]: '<html><body style="background:url(\'../Images/z.png\') center no-repeat"/></html>',
                pages[1]: '<html><head><link rel="stylesheet" href="../Styles/common.css"/></head>'
                          '<body><div class="chapter"><div id="page2" class="frame"/></div></body></html>',
                pages[2]: '<html><head><style>#cover {background-image:url("../Images/c%20space.png")}</style></head>'
                          '<body id="cover"/></html>',
                pages[3]: '<html><head><link rel="stylesheet" href="../Styles/common.css"/></head>'
                          '<body><section class="panel"/></body></html>',
                'Styles/common.css': '.frame {background-image: none} body .chapter #page2 { '
                                     'background-image: url("../Images/a.png"); } '
                                     '.panel {background: url(../Images/b.png) fixed no-repeat}',
                'Images/z.png': first, 'Images/a.png': second, 'Images/c space.png': third, 'Images/b.png': fourth,
            })
            original_open = zipfile.ZipFile.open
            css_reads = []

            def track(archive, entry, *args, **kwargs):
                if (entry.filename if isinstance(entry, zipfile.ZipInfo) else entry) == 'Styles/common.css':
                    css_reads.append(entry)
                return original_open(archive, entry, *args, **kwargs)

            with patch.object(zipfile.ZipFile, 'open', track):
                scanned = backend.describe(book)
            self.assertEqual(scanned['page_count'], 4)
            self.assertNotIn('source_warnings', scanned)
            self.assertEqual(len(css_reads), 1)
            preview = backend.preview(book, root / 'ocr', tail_only=True)
            self.assertEqual(preview['spine_documents'], pages)
            self.assertEqual([Path(p['path']).read_bytes() for p in preview['pages']], [first, second, third, fourth])
            output = root / 'out'
            output.mkdir()
            self.assertEqual([p.read_bytes() for p in backend.populate(book, output)], [first, second, third, fourth])

    def test_ambiguous_css_documents_are_named_and_block_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'complex.epub'
            epub(book, ['001.png', 'assets/002.xhtml', 'assets/003.xhtml', 'assets/004.xhtml'], {
                '001.png': png((0, 0, 0)), 'background.png': png((120, 0, 0)),
                'assets/002.xhtml': '<html><head><style>@media (min-width:30px) { '
                                    'body {background-image:url(../background.png)} }</style></head><body/></html>',
                'assets/003.xhtml': '<html><body style="background-image:url(https://example.com/online.png)"/></html>',
                'assets/004.xhtml': '<html><body style="background-image:url(../missing.png)"/></html>',
            })
            warning = backend.describe(book)['source_warnings'][0]
            self.assertIn('assets/002.xhtml', warning)
            self.assertIn('assets/003.xhtml', warning)
            self.assertIn('assets/004.xhtml', warning)
            output = root / 'out'
            output.mkdir()
            with self.assertRaisesRegex(backend.ComicError, 'assets/002.xhtml.*assets/003.xhtml'):
                backend.populate(book, output)
            self.assertEqual(list(output.iterdir()), [])

    def test_css_none_reset_and_specificity_use_the_effective_background(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'cascade.epub'
            winning = png((255, 32, 0))
            advertised = png((0, 22, 66))
            epub(book, ['page.xhtml'], {
                'page.xhtml': '<html><head><style>body {background-image: url(ad.png)} '
                              '#page {background-image: url(page.png)} '
                              '.page {background-image: url(ad.png)}</style></head>'
                              '<body style="background:none"><div id="page" class="page"/></body></html>',
                'page.png': winning, 'ad.png': advertised,
            })
            preview = backend.preview(book, root/'preview', tail_only=True)
            self.assertEqual([p['label'] for p in preview['pages']], ['page.png'])
            self.assertEqual(Path(preview['pages'][0]['path']).read_bytes(), winning)
            self.assertEqual(preview['page_count'], 1)

    def test_screen_reset_excludes_hidden_background_and_unknown_reset_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'screen.epub'
            html = ('<html><head><style>body {background-image:url(hidden.png)} '
                    '@media %s {body {background:none}}</style></head>'
                    '<body><img src="page.png"/></body></html>')
            for media in ('screen', '(min-width: 768px)'):
                with self.subTest(media=media):
                    epub(book, ['page.xhtml'], {'page.xhtml': html % media,
                                                 'page.png': png((255, 0, 0)), 'hidden.png': png((0, 0, 255))})
                    output = root / ('screen' if media == 'screen' else 'unknown')
                    output.mkdir()
                    if media == 'screen':
                        self.assertEqual([p.name for p in backend.populate(book, output)], ['page.png'])
                    else:
                        with self.assertRaisesRegex(backend.ComicError, 'page.xhtml'):
                            backend.populate(book, output)

    def test_import_reuses_four_slot_plan_until_archive_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'plan.epub'
            spine = [f'p{i}.xhtml' for i in range(8)]
            entries = {name: f'<html><body><img src="{i}.png"/></body></html>' for i, name in enumerate(spine)}
            entries.update({f'{i}.png': png((i, 0, 0)) for i in range(8)})
            epub(book, spine, entries)
            saved = backend.scan_selection([book], include_ocr_plan=True)['sources'][0]['ocr_plan']
            with patch.object(backend, 'zip_page_plan', wraps=backend.zip_page_plan) as plan:
                result = backend.preview(book, root / 'cached', tail_only=True, ocr_plan=saved)
                plan.assert_not_called()
            self.assertEqual(result['spine_documents'], spine[-4:])
            self.assertEqual([p['page_id'] for p in result['pages']], ['image:0', 'image:1', 'image:2', 'image:3'])
            single = backend.preview(book, root / 'original', tail_only=True, page_id='image:1')
            self.assertEqual(Path(single['pages'][0]['path']).read_bytes(), entries['5.png'])
            epub(book, spine[:-1], entries)
            with patch.object(backend, 'zip_page_plan', wraps=backend.zip_page_plan) as plan:
                refreshed = backend.preview(book, root / 'refreshed', tail_only=True, ocr_plan=saved)
                plan.assert_called_once()
            self.assertEqual(refreshed['spine_documents'], spine[-5:-1])

    def test_print_only_background_styles_do_not_block_packaging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'print.epub'
            out = root / 'out'
            out.mkdir()
            visible = png((31, 32, 33))
            css = 'body {background-image:url(missing-print-image.png)}'
            epub(book, ['page.xhtml'], {
                'page.xhtml': '<html><head><link rel="stylesheet" media="print" href="missing-print.css"/>'
                              f'<style media="only print">{css}</style>'
                              f'<style>@media print and (color) {{{css}}}</style>'
                              '</head><body><img src="visible.png"/></body></html>',
                'visible.png': visible,
            })
            self.assertEqual([page.read_bytes() for page in backend.populate(book, out)], [visible])

    def test_missing_image_in_raster_wrapper_blocks_incomplete_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'missing.epub'
            out = root / 'out'
            out.mkdir()
            epub(book, ['page.xhtml'], {
                'page.xhtml': '<html><body><img src="visible.png"/><img src="missing.png"/></body></html>',
                'visible.png': png((1, 2, 3)),
            })
            self.assertIn('page.xhtml', backend.describe(book)['source_warnings'][0])
            with self.assertRaisesRegex(backend.ComicError, '無法保留的項目.*page.xhtml'):
                backend.populate(book, out)
            self.assertEqual(list(out.iterdir()), [])

    def test_exact_raster_bytes_text_and_mixed_pages_in_rar_reading_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'book.epub'
            raw = png((204, 0, 0))
            inset = png((0, 130, 184))
            epub(book, ['001.xhtml', '002.xhtml', '003.xhtml'], {
                '001.xhtml': '<html><head><title>Not displayed</title></head><body><img src="001.png"/></body></html>',
                '001.png': raw,
                '002.xhtml': '<html><body><p>插圖上文</p><img src="inset.png"/><p>插圖下文</p></body></html>',
                'inset.png': inset,
                '003.xhtml': '<html><body><h1>版權頁</h1><p>作者：日本語の作者</p><p hidden="">不顯示</p>'
                             '<section style="display: none">隱藏註解</section><script>不執行</script></body></html>',
            })
            info = backend.describe(book)
            self.assertEqual(info['page_count'], 3)
            self.assertTrue(any('2 個含文字的閱讀頁' in warning for warning in info['source_warnings']))
            ocr = backend.preview(book, root/'ocr', tail_only=True)
            self.assertEqual(ocr['spine_documents'], ['001.xhtml', '002.xhtml', '003.xhtml'])
            self.assertEqual([p['spine_document'] for p in ocr['pages']], ['001.xhtml', '002.xhtml'])
            self.assertEqual(Path(ocr['pages'][0]['path']).read_bytes(), raw)
            self.assertEqual(Path(ocr['pages'][1]['path']).read_bytes(), inset)
            rendered_inputs = []

            def track(z, item, out, pwd):
                rendered_inputs.append((item.document, tuple(
                    block if isinstance(block, str) else block.filename for block in item.blocks
                )))
                return render(z, item, out, pwd)

            render = backend.render_epub_page
            output = root/'out'
            output.mkdir()
            with patch.object(backend, 'render_epub_page', side_effect=track):
                result = backend.populate(book, output)
            self.assertEqual([p.name for p in result], ['001.png', '002.xhtml.png', '003.xhtml.png'])
            self.assertEqual(result[0].read_bytes(), raw)
            self.assertEqual(rendered_inputs, [
                ('002.xhtml', ('插圖上文', 'inset.png', '插圖下文')),
                ('003.xhtml', ('版權頁\n\n作者：日本語の作者',)),
            ])
            for path in result[1:]:
                self.assertEqual(path.read_bytes()[:8], b'\x89PNG\r\n\x1a\n')
                self.assertGreater(path.stat().st_size, 1000)

    def test_text_only_epub_and_ocr_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root/'book.epub'
            epub(book, ['001.png', '002.xhtml', '003.xhtml', '004.xhtml', '005.xhtml'], {
                '001.png': png((0, 0, 0)),
                **{f'{i:03}.xhtml': f'<html><body><p>第 {i} 頁</p></body></html>' for i in range(2, 6)},
            })
            ocr = backend.preview(book, root/'ocr', tail_only=True)
            self.assertEqual(ocr['pages'], [])
            self.assertEqual(ocr['spine_documents'], ['002.xhtml', '003.xhtml', '004.xhtml', '005.xhtml'])
            self.assertEqual(ocr['page_count'], 5)
            epub(book, ['001.xhtml'], {'001.xhtml': '<html><body><p>純文字</p></body></html>'})
            self.assertEqual(backend.describe(book)['page_count'], 1)
            drawn = backend.preview(book, root/'image')
            self.assertEqual(drawn['pages'][0]['label'], '001.xhtml')
            self.assertTrue(Path(drawn['pages'][0]['path']).read_bytes().startswith(b'\x89PNG'))

    def test_external_and_missing_images_are_never_loaded_or_silently_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root/'book.epub'
            epub(book, ['credits.xhtml'], {
                'credits.xhtml': '<html><body><p>版權</p><img src="https://example.com/outer.png"/>'
                                  '<img src="absent.png"/></body></html>',
            })
            self.assertTrue(any('無法完整對應' in warning for warning in backend.describe(book)['source_warnings']))
            output = root/'out'
            output.mkdir()
            with patch.object(backend, 'epub_renderer') as render:
                with self.assertRaisesRegex(backend.ComicError, '含有無法保留的項目'):
                    backend.populate(book, output)
            render.assert_not_called()
            self.assertEqual(list(output.iterdir()), [])

    def test_four_page_window_counts_images_in_multi_image_wrappers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'book.epub'
            epub(book, ['older.xhtml', 'images.xhtml', 'colophon.xhtml'], {
                'older.xhtml': '<html><body><p>不在最後四頁</p></body></html>',
                'images.xhtml': '<html><body>' + ''.join(f'<img src="{i}.png"/>' for i in range(4))
                                + '</body></html>',
                **{f'{i}.png': png((i, 0, 0)) for i in range(4)},
                'colophon.xhtml': '<html><body><p>版權頁</p></body></html>',
            })
            preview = backend.preview(book, root / 'preview', tail_only=True)
            self.assertEqual(preview['page_count'], 6)
            self.assertEqual([page['label'] for page in preview['pages']], ['1.png', '2.png', '3.png'])
            self.assertEqual([page['spine_slot'] for page in preview['pages']], [0, 1, 2])
            self.assertEqual(list(preview['spine_text']), ['colophon.xhtml'])
