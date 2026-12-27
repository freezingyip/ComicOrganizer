"""Identification examines final pages in order and retains reviewed pages."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import ANY, patch

import comic_backend
import comic_identify


def colophon(*rows):
    lines = [{'text': text, 'x': .16, 'width': .5, 'y': .85 - index * .03,
              'height': .02, 'confidence': .9} for index, text in enumerate(rows)]
    return {'passes': [{'lines': lines}]}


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
                if label == 'page-5.jpg':
                    return {'identified': True, 'confidence': 'high', 'title': '作品', 'volume': '1',
                            'authors': [{'role': '作者', 'name': '甲'}], 'publisher': '青文', 'warnings': []}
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
            preview.assert_called_once_with('/book', tmp, password=None, tail_only=True, reading=ANY)

    def identify_image_pages(self, *pages):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f'{i}.jpg' for i in range(1, len(pages) + 1)]
            for path in paths:
                path.write_bytes(b'image')
            previews = {'pages': [{'path': str(path), 'label': path.name} for path in paths], 'page_count': 150}
            with patch.object(comic_identify.comic_backend, 'preview', return_value=previews), \
                 patch.object(comic_identify.comic_ocr, 'recognize',
                              side_effect=[{'pages': [page]} for page in reversed(pages)]) as recognize:
                result = comic_identify.identify('/book', output=tmp, evidence_only=True)
            self.assertEqual(recognize.call_count, result['pages_checked'])
            return result

    def test_same_edition_isbn_recovers_missing_author_and_keeps_primary_preview(self):
        verified_title = colophon('測試作品 1', '原名：原題 1', '發行所：青文出版社',
                                  'ISBN：978-957-123-456-7')
        credits = colophon('原作：甲', '漫畫：乙', '版權所有', 'ISBN：9789571234567')
        result = self.identify_image_pages(colophon('不應讀取'), credits, verified_title)
        self.assertTrue(result['identified'])
        self.assertEqual((result['title'], result['volume'], result['publisher']), ('測試作品', '1', '青文'))
        self.assertEqual([credit['name'] for credit in result['authors']], ['甲', '乙'])
        self.assertEqual(result['pages_checked'], 2)
        self.assertEqual(Path(result['evidence_path']).name, '3.jpg')
        self.assertEqual([preview['label'] for preview in result['preview_pages']], ['2.jpg', '3.jpg'])
        self.assertTrue(any('補充作者' in warning for warning in result['warnings']))
        self.assertFalse(any('未能確認作者' in warning for warning in result['warnings']))

    def test_matching_title_volume_and_date_can_fill_publisher_from_already_read_page(self):
        title = colophon('測試作品 2', '原名：原題 2', '作者：甲',
                         '出版日期：2026年2月15日', '版權所有')
        publisher = colophon('書名：測試作品 2', '出版者：青文出版社',
                             '出版日期：2026/02/15', '版權所有')
        result = self.identify_image_pages(colophon('不應讀取'), title, publisher)
        self.assertTrue(result['identified'])
        self.assertEqual(result['publisher'], '青文')
        self.assertEqual([credit['name'] for credit in result['authors']], ['甲'])
        self.assertEqual(result['pages_checked'], 2)
        self.assertEqual(Path(result['evidence_path']).name, '2.jpg')
        self.assertTrue(any('補充出版社' in warning for warning in result['warnings']))

    def test_same_isbn_separate_manga_credit_completes_original_author(self):
        title = colophon('測試作品 1', '原名：原題 1', '發行所：青文出版社',
                         '原作：甲', 'ISBN：978-957-123-456-7')
        artist = colophon('漫畫：乙', '作者：甲×乙', 'ISBN：9789571234567')
        result = self.identify_image_pages(colophon('不應讀取'), artist, title)
        self.assertTrue(result['identified'])
        self.assertEqual(result['authors'], [
            {'role': '原作', 'name': '甲'}, {'role': '漫畫', 'name': '乙'},
        ])
        self.assertEqual(result['pages_checked'], 2)
        self.assertEqual([p['label'] for p in result['preview_pages']], ['2.jpg', '3.jpg'])
        self.assertTrue(any('2.jpg' in warning and '補充漫畫' in warning for warning in result['warnings']))

    def test_edition_reconciliation_exposes_conflict_for_only_the_affected_role(self):
        title = colophon('測試作品 1', '原名：原題 1', '發行所：青文出版社', '原作：甲',
                         'ISBN：978-957-123-456-7')
        disputed = colophon('原作：丙', '漫畫：乙', 'ISBN：9789571234567')
        result = self.identify_image_pages(disputed, title)
        self.assertEqual(result['authors'], [{'role': '漫畫', 'name': '乙'}])
        self.assertEqual(result['author_candidates'], [
            {'role': '原作', 'name': '甲'}, {'role': '原作', 'name': '丙'},
        ])
        self.assertEqual({credit['name']: credit['page'] for credit in result['credit_pages']},
                         {'甲': '2.jpg', '丙': '1.jpg', '乙': '1.jpg'})
        self.assertTrue(any('原作辨識結果不一致' in warning for warning in result['warnings']))

    def test_unread_role_label_extends_search_even_when_generic_author_present(self):
        title = colophon('測試作品 1', '原名：原題 1', '發行所：青文出版社',
                         '作者：甲', '角色設計：', 'ISBN：978-957-123-456-7')
        design = colophon('角色原案：乙', 'ISBN：9789571234567')
        result = self.identify_image_pages(colophon('不應讀取'), design, title)
        self.assertEqual(result['authors'], [
            {'role': '作者', 'name': '甲'}, {'role': '角色原案', 'name': '乙'},
        ])
        self.assertEqual(result['pages_checked'], 2)

    def test_single_author_or_complete_split_credit_stays_fast(self):
        for credits in [('作者：甲',), ('原作：甲', '漫畫：乙'), ('作者：甲', '作畫：乙')]:
            with self.subTest(credits=credits):
                title = colophon('測試作品 1', '原名：原題 1', '發行所：青文出版社',
                                 *credits, 'ISBN：978-957-123-456-7')
                result = self.identify_image_pages(colophon('不應讀取'), title)
                self.assertTrue(result['identified'])
                self.assertEqual(result['pages_checked'], 1)

    def test_explicit_publisher_replaces_storefront_only_for_same_edition(self):
        storefront = colophon('測試作品 1', '原名：原題 1', '原作：甲', '漫畫：乙',
                              '出版日期：2026年4月2日', 'ISBN：9781234567897',
                              'ebook.tongli.com.tw', '版權所有')
        for isbn, expected in [('9781234567897', '青文'), ('9781234567898', '東立')]:
            with self.subTest(isbn=isbn):
                printed = colophon('發行所：青文出版社', f'ISBN：{isbn}', '版權所有')
                result = self.identify_image_pages(printed, storefront)
                self.assertEqual(result['publisher'], expected)
                self.assertEqual(result['publisher_evidence'], 'explicit' if expected == '青文' else 'brand')
                self.assertEqual(result['pages_checked'], 2)

    def test_damaged_tail_page_is_read_only_if_needed_and_does_not_block_ocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / 'book.cbz'
            complete = colophon('測試作品 1', '原名：原題 1', '作者：甲',
                                 '發行所：青文出版社', 'ISBN：9781234567897')
            for damaged in ('002.png', '005.png'):
                with self.subTest(damaged=damaged):
                    with zipfile.ZipFile(book, 'w') as z:
                        for i in range(1, 6):
                            z.writestr(f'{i:03}.png', bytes([i]))
                    with zipfile.ZipFile(book) as z:
                        offset = z.getinfo(damaged).header_offset
                    with book.open('r+b') as f:
                        f.seek(offset + 30 + len(damaged))
                        f.write(b'!')
                    opened = []
                    read = zipfile.ZipFile.read
                    def track(z, item, *args, **kwargs):
                        opened.append(item.filename)
                        return read(z, item, *args, **kwargs)
                    with patch.object(zipfile.ZipFile, 'read', track), patch.object(
                        comic_identify.comic_ocr, 'recognize', return_value={'pages': [complete]}
                    ) as recognize:
                        result = comic_identify.identify(book, output=root / 'preview', evidence_only=True)
                    self.assertTrue(result['identified'])
                    self.assertEqual((result['pages_checked'], result['pages_available']), (1, 4))
                    recognize.assert_called_once()
                    self.assertEqual(opened, ['005.png'] if damaged == '002.png' else ['005.png', '004.png'])
                    self.assertEqual(any(damaged in warning for warning in result['warnings']), damaged == '005.png')

    def test_companion_with_disagreeing_edition_evidence_is_ignored(self):
        title_rows = ('測試作品 1', '原名：原題 1', '發行所：青文出版社',
                      '出版日期：2026年2月15日', 'ISBN：978-957-123-456-7')
        companion_rows = ('書名：測試作品 1', '原名：原題 1', '發行所：青文出版社',
                          '出版日期：2026年2月15日', 'ISBN：978-957-123-456-7', '作者：甲')
        for index, conflict in [(0, '書名：別的作品 1'), (0, '書名：測試作品 2'), (1, '原名：不同原題'),
                                (2, '發行所：尖端出版社'), (3, '出版日期：2026年3月15日'),
                                (4, 'ISBN：978-957-123-456-8')]:
            with self.subTest(conflict=conflict):
                rows = list(companion_rows)
                rows[index] = conflict
                result = self.identify_image_pages(colophon(*rows), colophon(*title_rows))
                self.assertTrue(result['identified'])
                self.assertEqual(result['authors'], [])
                self.assertEqual(result['publisher'], '青文')
                self.assertEqual(result['pages_checked'], 2)

    def test_same_title_alone_does_not_adopt_other_advertised_credits(self):
        title = colophon('測試作品 1', '原名：原題 1', '發行所：青文出版社', '版權所有')
        ad = colophon('書名：測試作品 1', '作者：另一位', '版權所有')
        result = self.identify_image_pages(ad, title)
        self.assertTrue(result['identified'])
        self.assertEqual(result['authors'], [])
        self.assertEqual(result['publisher'], '青文')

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

    def test_partial_epub_credits_do_not_hide_raster_ocr_failure(self):
        previews = {
            'pages': [{'path': '/tmp/page.jpg', 'label': 'page.jpg', 'spine_slot': 1}],
            'spine_documents': ['publisher.xhtml', 'page.jpg'],
            'spine_text': {'publisher.xhtml': {'colophon': True, 'blocks': ['出版者：東立出版社\n作者：甲']}},
        }
        with patch.object(comic_identify.comic_backend, 'preview', return_value=previews), \
             patch.object(comic_identify.comic_ocr, 'recognize', side_effect=RuntimeError('OCR failed')):
            result = comic_identify.identify('book.epub')
        self.assertFalse(result['identified'])
        self.assertTrue(result['credits_verified'])
        self.assertEqual(result['publisher'], '東立')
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
