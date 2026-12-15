"""Identification examines final pages in order and retains reviewed pages."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import comic_backend
import comic_identify


class LastFourTests(unittest.TestCase):
    def test_epub_preview_follows_spine_even_when_last_image_sorts_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = Path(tmp) / 'book.epub'
            with zipfile.ZipFile(book, 'w') as z:
                z.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="item/book.opf"/></rootfiles></container>')
                manifest, spine = [], []
                for n in range(10):
                    name = 'i-colophon.jpg' if n == 9 else f'img{n}.jpg'
                    z.writestr('item/image/' + name, b'image')
                    z.writestr(f'item/xhtml/{n}.xhtml', f'<svg xmlns:xlink="http://www.w3.org/1999/xlink"><image xlink:href="../image/{name}"/></svg>')
                    manifest.append(f'<item id="p{n}" href="xhtml/{n}.xhtml"/>')
                    spine.append(f'<itemref idref="p{n}"/>')
                z.writestr('item/book.opf', '<package xmlns="http://www.idpf.org/2007/opf"><manifest>' + ''.join(manifest) + '</manifest><spine>' + ''.join(spine) + '</spine></package>')
            for tail, first in [(True, 'img6.jpg'), (False, 'img0.jpg')]:
                pages = comic_backend.preview(book, Path(tmp)/'out', tail_only=tail)['pages']
                self.assertEqual([p['label'] for p in pages], [first] + [f'img{n}.jpg' for n in range(7 if tail else 4,9)] + ['i-colophon.jpg'])

    def test_tail_only_picks_last_four_and_excludes_earlier_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'book'; root.mkdir()
            for n in range(1, 11):
                (root / f'{n:02}.jpg').write_bytes(b'image')
            result = comic_backend.preview(root, Path(tmp) / 'out', tail_only=True)
            self.assertEqual([p['label'] for p in result['pages']], [f'{n:02}.jpg' for n in range(7, 11)])
            normal = comic_backend.preview(root, Path(tmp) / 'normal')
            self.assertEqual(normal['pages'][0]['label'], '01.jpg')

    def test_last_first_continue_through_ambiguity_and_error_until_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            paths = [folder / f'page-{i}.jpg' for i in range(4, 8)]
            for path in paths: path.write_bytes(b'image')
            previews = {'pages': [{'path': str(path), 'label': path.name} for path in paths]}
            examined = []
            def recognize(items):
                examined.append(Path(items[0]).name)
                if examined[-1] == 'page-6.jpg': raise RuntimeError('page OCR unavailable')
                return {'pages': [{'passes': []}], 'warnings': []}
            def identify(pages):
                label = pages[0]['label']
                if label == 'page-7.jpg': return {'identified': False, 'confidence': 'uncertain', 'warnings': ['有歧義']}
                if label == 'page-5.jpg': return {'identified': True, 'confidence': 'high', 'title': '作品', 'volume': '1', 'warnings': []}
                return {'identified': False, 'confidence': 'none', 'warnings': []}
            with patch.object(comic_identify.comic_backend, 'preview', return_value=previews) as preview, \
                 patch.object(comic_identify.comic_ocr, 'recognize', side_effect=recognize), \
                 patch.object(comic_identify, 'identify_colophon', side_effect=identify):
                result = comic_identify.identify('/book', output=tmp, evidence_only=True)
            self.assertEqual(examined, ['page-7.jpg', 'page-6.jpg', 'page-5.jpg'])
            self.assertEqual(result['pages_checked'], 3)
            self.assertEqual(result['pages_available'], 4)
            self.assertEqual(result['evidence_page'] if 'evidence_page' in result else None, None)
            self.assertEqual(result['evidence_path'], str(paths[1]))
            self.assertEqual([p['label'] for p in result['preview_pages']], [f'page-{n}.jpg' for n in range(5, 8)])
            self.assertTrue(any('歧義' in w for w in result['warnings']))
            self.assertFalse(paths[0].exists())
            preview.assert_called_once_with('/book', tmp, password=None, tail_only=True)

    def test_four_failures_do_not_claim_identification(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f'{n}.jpg' for n in range(4)]
            for path in paths: path.write_bytes(b'image')
            previews = {'pages': [{'path': str(p), 'label': p.name} for p in paths]}
            with patch.object(comic_identify.comic_backend, 'preview', return_value=previews), \
                 patch.object(comic_identify.comic_ocr, 'recognize', return_value={'pages':[{'passes': []}]}):
                result = comic_identify.identify('/book', output=tmp, evidence_only=True)
            self.assertFalse(result['identified'])
            self.assertTrue(result['fallback_eligible'])
            self.assertEqual((result['pages_checked'], result['pages_available']), (4, 4))
            self.assertEqual(len(result['preview_pages']), 4)
            self.assertTrue(all(p.exists() for p in paths))

    def test_ocr_error_does_not_enable_filename_fallback(self):
        previews = {'pages': [{'path': '/tmp/page.jpg', 'label': 'page.jpg'}]}
        with patch.object(comic_identify.comic_backend, 'preview', return_value=previews), \
             patch.object(comic_identify.comic_ocr, 'recognize', side_effect=RuntimeError('OCR failed')):
            result = comic_identify.identify('/book')
        self.assertFalse(result['identified'])
        self.assertFalse(result['fallback_eligible'])

    def test_parenthesized_original_excludes_imprint(self):
        for label in ('（原著名：原題）', '(原書名: 原題)'):
            lines = [{'text': t, 'x': .16, 'width': .5, 'height': .02, 'y': .85 - n*.03}
                     for n,t in enumerate(['Kadokawa Comics Boy Series', '作品外傳 3', label,
                                          '漫畫：乙', '原作：甲', '發行所：台灣角川股份有限公司'])]
            result = comic_identify.identify_colophon([{'passes':[{'lines':lines}]}])
            self.assertEqual((result['title'],result['volume'],result['publisher']), ('作品外傳','3','台灣角川'))
            self.assertEqual([a['name'] for a in result['authors']], ['甲','乙'])

    def test_short_work_checks_every_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'book'; root.mkdir()
            for n in range(2): (root / f'{n}.jpg').write_bytes(b'image')
            result = comic_backend.preview(root, Path(tmp) / 'out', tail_only=True)
            self.assertEqual([p['label'] for p in result['pages']], ['0.jpg','1.jpg'])

    def test_japanese_title_layout_requires_publication_and_creators(self):
        def line(text,y,x=.25,h=.02):
            return {'text':text,'x':x,'y':y,'width':.3,'height':h}
        lines=[line('GC',.91),line('UP!',.89),line('用暗殺技能成為異世界最強',.85),
               line('～鍊金術與暗殺術封頂的我暗地裡支配世界～',.83),line('1',.78,x=.49),
               line('2022年7月16日 初版發行',.74),line('原作／進行諸島',.69),
               line('漫画／Coin',.67),line('角色原案／赤井てら',.65),line('日文書名',.60),
               line('出版發行',.43,x=.46),line('未來數位有限公司',.41,x=.42),line('版權所有',.20)]
        page={'path':'/tmp/example','label':'copyright.jpg','passes':[{'language':'zh-Hant','lines':lines}]}
        result=comic_identify.identify_colophon([page])
        self.assertTrue(result['identified'], result)
        self.assertEqual(result['title'], '用暗殺技能成為異世界最強 ～鍊金術與暗殺術封頂的我暗地裡支配世界～')
        self.assertEqual(result['volume'], '1')
        self.assertEqual(result['publisher'], '未來數位')
        # An unlabelled title and one credit without publisher cannot group.
        bad={'passes':[{'lines':lines[:8]}]}
        self.assertFalse(comic_identify.identify_colophon([bad])['identified'])

if __name__ == '__main__': unittest.main()
