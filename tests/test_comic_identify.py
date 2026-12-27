"""Copyright-page-only identification and multi-line title safety."""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import comic_identify as ci


def line(text, y, x=.15, height=.03):
    return {'text': text, 'x': x, 'y': y, 'width': .4, 'height': height, 'confidence': .95}


def page(title_lines, volume_label='原名：ブルーロック', *, publisher='發行所：東立出版社有限公司', creators=None):
    lines = [line('http://ebook.tongli.com.tw', .8, x=.36, height=.02)]
    y = .65
    for title in title_lines:
        lines.append(line(title, y)); y -= .05
    lines.append(line(volume_label, y)); y -= .05
    for creator in (creators or ['作者：金城宗幸', '漫畫：ノ村優介']):
        lines.append(line(creator, y)); y -= .05
    lines.append(line(publisher, y)); y -= .05
    lines.append(line('版權所有，禁止轉載', y))
    return {'path': '/tmp/page.jpg', 'label': 'copyright.jpg', 'passes': [
        {'language': 'zh-Hant', 'lines': lines}, {'language': 'ja-JP', 'lines': lines}]}


class ColophonIdentificationTests(unittest.TestCase):
    def test_digital_colophon_without_explicit_publisher(self):
        p = page(['通靈童子 紅 1'], volume_label='原名：SHAMAN KING レッドクリムゾン1',
                 publisher='上線日期：2020年10月13日', creators=['作者：武井宏之', '漫畫：JET 草村'])
        result = ci.identify_colophon([p])
        self.assertTrue(result['identified'])
        self.assertEqual((result['volume'], result['publisher']), ('1', '東立'))
        self.assertEqual([a['name'] for a in result['authors']], ['武井宏之', 'JET 草村'])
        self.assertTrue(any('品牌推測' in w for w in result['warnings']))
        lines = p['passes'][0]['lines']
        with patch.dict(lines[0], text=''):
            unbranded = ci.identify_colophon([p])
            self.assertTrue(unbranded['identified'])
            self.assertEqual(unbranded['publisher'], '')
        with patch.dict(lines[-1], text='新書推介'):
            self.assertFalse(ci.identify_colophon([p])['identified'])

    def test_numbered_local_title_directly_above_author(self):
        rows = [line(t, .65 - n * .05) for n, t in enumerate([
            '火鳳燎原82', '作者：陳某', '發行所：東立出版社有限公司',
            '出版日期：2026年8月17日', '版權所有，禁止轉載'])]
        p = {'path': 'local.jpg', 'passes': [{'language': 'zh-Hant', 'lines': rows}]}
        result = ci.identify_colophon([p])
        self.assertTrue(result['identified'])
        self.assertEqual((result['title'], result['volume'], result['publisher']), ('火鳳燎原', '82', '東立'))
        self.assertEqual([a['name'] for a in result['authors']], ['陳某'])
        for index, replacement in [(0, '東立電子書城'), (2, '東立電子書城'), (3, '新書廣告'), (4, '優惠活動')]:
            with self.subTest(index=index), patch.dict(rows[index], text=replacement):
                self.assertFalse(ci.identify_colophon([p])['identified'])

    def test_main_and_three_spinoff_titles_are_distinct(self):
        examples = [
            (page(['BLUE LOCK 藍色監獄 37']), 'BLUE LOCK 藍色監獄', '37'),
            (page(['BLUE LOCK 藍色監獄', '-EPISODE 凪-1']), 'BLUE LOCK 藍色監獄 -EPISODE 凪', '1'),
            (page(['BLUE LOCK 藍色監獄', '全彩精選（1）潔世一']), 'BLUE LOCK 藍色監獄 全彩精選 潔世一', '1'),
            (page(['BLUE LOCK 藍色監獄', '角色書 EGOIST BIBLE']), 'BLUE LOCK 藍色監獄 角色書 EGOIST BIBLE', None),
        ]
        results = [ci.identify_colophon([p]) for p, _, _ in examples]
        for result, (_, title, volume) in zip(results, examples):
            self.assertTrue(result['identified'], result)
            self.assertEqual((result['title'], result['volume']), (title, volume))
            self.assertEqual(result['publisher'], '東立')
            self.assertEqual([a['name'] for a in result['authors']], ['金城宗幸', 'ノ村優介'])
        self.assertEqual(len({ci._comparable_title(r['title']) for r in results}), 4)

    def test_publication_codes_above_title_are_not_part_of_title(self):
        p = page(['黑執事 33'])
        for ps in p['passes']:
            ps['lines'].insert(1, line('IC0104033 C2P176', .70))
        r = ci.identify_colophon([p])
        self.assertEqual((r['title'], r['volume']), ('黑執事', '33'))

    def test_imprint_and_slash_delimited_colophon(self):
        rows = [line(text, y) for text, y in [
            ('青年館', .70), ('GANTZ:E殺戮都市⑤', .65), ('（原名：GANTZ:E）', .61),
            ('原作／奧浩哉', .55), ('作畫／花月仁', .51),
            ('出版／城邦文化事業股份有限公司 尖端出版', .47),
            ('發行／其他公司', .43), ('出版日期／2026年6月', .35), ('版權所有', .25),
        ]]
        p = {'path': 'page.jpg', 'passes': [{'lines': rows}]}
        result = ci.identify_colophon([p])
        self.assertTrue(result['identified'], result)
        self.assertEqual((result['title'], result['volume'], result['publisher']), ('GANTZ:E殺戮都市', '5', '尖端'))
        self.assertEqual([a['name'] for a in result['authors']], ['奧浩哉', '花月仁'])

    def test_only_one_credible_page_can_supply_credits_without_a_title(self):
        sample = page(['http://example.com'])
        for p in sample['passes']:
            p['lines'] = p['lines'] + [line('出版日期／2026年6月', .16)]
        paths = ['/tmp/colophon.jpg', '/tmp/other.jpg']
        previews = {'pages': [{'path': p, 'label': Path(p).name} for p in paths]}
        with patch.object(ci.comic_backend, 'preview', return_value=previews), \
             patch.object(ci.comic_ocr, 'recognize', side_effect=[
                 {'pages': [{'passes': []}]}, {'pages': [sample]},
             ]):
            result = ci.identify('/tmp/comic', output='/tmp')
        self.assertFalse(result['identified'])
        self.assertEqual((result['title'], result['volume']), ('', None))
        self.assertTrue(result['credits_verified'])
        self.assertEqual(result['evidence_path'], paths[0])
        self.assertEqual(result['publisher'], '東立')
        self.assertEqual([a['name'] for a in result['authors']], ['金城宗幸', 'ノ村優介'])
        self.assertTrue(result['fallback_eligible'])

        with patch.object(ci.comic_backend, 'preview', return_value=previews), \
             patch.object(ci.comic_ocr, 'recognize', return_value={'pages': [sample]}):
            self.assertFalse(ci.identify('/tmp/comic').get('credits_verified', False))

    def test_partial_credits_require_publication_evidence_in_the_same_pass(self):
        p = page(['http://example.com'])
        p['passes'][1]['lines'] = [line('出版日期／2026年6月', .16), line('版權所有', .11)]
        self.assertEqual(ci._independent_credits(p), {})

    def test_only_disputed_role_needs_review_with_or_without_title(self):
        p = page(['測試作品 1'], creators=['原作：甲', '漫畫：乙'])
        other = [dict(row, text='原作：丙') if row['text'] == '原作：甲' else dict(row)
                 for row in p['passes'][0]['lines']]
        p['passes'][1]['lines'] = other
        for ps in p['passes']:
            ps['lines'] = [*ps['lines'], line('出版日期／2026年6月', .16)]
        for result in (ci.identify_colophon([p]), ci._independent_credits(p)):
            self.assertEqual(result['authors'], [{'role': '漫畫', 'name': '乙'}])
            self.assertEqual(result['author_candidates'], [
                {'role': '原作', 'name': '甲'}, {'role': '原作', 'name': '丙'},
            ])

    def test_epub_uses_text_colophon_and_ignores_unmarked_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'sample.epub'
            for marked in (True, False):
                with self.subTest(marked=marked):
                    role = ' role="doc-colophon"' if marked else ''
                    with zipfile.ZipFile(source, 'w') as book:
                        book.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                        book.writestr('book.opf', '<package><metadata/><manifest><item id="image" href="001.png"/>'
                                      '<item id="credits" href="credits.xhtml"/></manifest><spine><itemref idref="image"/>'
                                      '<itemref idref="credits"/></spine></package>')
                        book.writestr('001.png', b'test page')
                        book.writestr('credits.xhtml', f'<html><body{role}><p>出版者：\n <strong>東立出版社</strong></p>'
                                      '<p>原作：\n <span>甲</span></p><p>漫畫：乙</p><script>作者：錯誤</script></body></html>')
                    with patch.object(ci.comic_ocr, 'recognize', return_value={'pages': [{'passes': []}]}):
                        result = ci.identify(source)
                    self.assertFalse(result['identified'])
                    self.assertEqual(result.get('credits_verified', False), marked)
                    if marked:
                        self.assertEqual(result['authors'], [{'role': '原作', 'name': '甲'},
                                                             {'role': '漫畫', 'name': '乙'}])
                        self.assertNotIn('錯誤', result['evidence_text'])

    def test_text_only_epub_confirms_explicit_title_and_checks_the_same_last_four_documents(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'filename ignored 12.epub'
            for heading, volume, expected in [
                ('<p>書名：文字作品 2</p>', '2', '文字作品'),
                ('', '2', None),
                ('<p>書名：文字作品 3</p>', '2', None),
            ]:
                with self.subTest(heading=heading):
                    with zipfile.ZipFile(source, 'w') as book:
                        book.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                        manifest = ''.join(f'<item id="p{n}" href="chapter-{n}.xhtml"/>' for n in range(1, 6))
                        spine = ''.join(f'<itemref idref="p{n}"/>' for n in range(1, 6))
                        book.writestr('book.opf', f'<package><manifest>{manifest}</manifest><spine>{spine}</spine></package>')
                        book.writestr('chapter-1.xhtml', '<html><body role="doc-colophon">'
                                      '<p>書名：不在最後四頁的作品</p><p>出版者：尖端出版</p>'
                                      '<p>作者：不應匯入</p></body></html>')
                        for n in range(2, 5):
                            book.writestr(f'chapter-{n}.xhtml', '<html><body><p>附錄</p></body></html>')
                        book.writestr('chapter-5.xhtml', f'<html><body role="doc-colophon">{heading}'
                                      f'<p>卷號：{volume}</p><p>出版者：東立出版社</p>'
                                      '<p>原作：甲</p><p>漫畫：乙</p></body></html>')
                    with patch.object(ci.comic_ocr, 'recognize') as recognize:
                        result = ci.identify(source)
                    recognize.assert_not_called()
                    self.assertEqual((result['pages_checked'], result['pages_available']), (4, 4))
                    self.assertEqual(result['page_count'], 5)
                    self.assertEqual([a['name'] for a in result['authors']], ['甲', '乙'])
                    self.assertEqual(result['identified'], expected is not None)
                    self.assertEqual(result['title'], expected or '')
                    self.assertEqual(result['volume'], volume if expected else None)
                    if not expected:
                        self.assertTrue(result['fallback_eligible'])

    def test_complete_text_colophon_can_confirm_series_beside_partial_image_credits(self):
        rows = ['漫畫：乙', '出版者：青文出版社', '出版日期：2026年2月1日',
                'ISBN：9781234567897', '版權所有']
        text_name = 'colophon.xhtml'
        preview = {'pages': [{'path': '/tmp/page.png', 'label': 'page.png', 'page_id': 'image:0', 'spine_slot': 1}],
                   'spine_documents': [text_name, 'page.png'],
                   'spine_text': {text_name: {'blocks': [
                       '書名：測試作品 1\n原作：甲\n出版者：青文出版社\nISBN：9781234567897',
                   ], 'colophon': True}}}
        for isbn, expected in [('9781234567897', True), ('9781234567898', False)]:
            with self.subTest(isbn=isbn):
                rows[3] = 'ISBN：' + isbn
                image = {'passes': [{'lines': [line(row, .8 - index * .05)
                                              for index, row in enumerate(rows)]}]}
                with patch.object(ci.comic_backend, 'preview', return_value=preview), \
                     patch.object(ci.comic_ocr, 'recognize', return_value={'pages': [image]}):
                    result = ci.identify('fixture.epub')
                self.assertEqual(result['identified'], expected)
                self.assertEqual(result['title'], '測試作品' if expected else '')
                self.assertEqual((result['pages_checked'], result['pages_available']), (2, 2))
                self.assertEqual([credit['name'] for credit in result['authors']], ['甲', '乙'] if expected else ['乙'])

    def test_matching_text_pages_fill_split_credits_without_reading_fifth_page(self):
        documents = {
            'writer.xhtml': {'blocks': ['書名：測試作品 1\n原作：甲\n出版者：東立出版社\nISBN：9781234567897'], 'colophon': True},
            'artist.xhtml': {'blocks': ['漫畫：乙\nISBN：9781234567897'], 'colophon': True},
        }
        info = {'pages': [], 'spine_documents': ['writer.xhtml', 'artist.xhtml', None, None], 'spine_text': documents}
        with patch.object(ci.comic_backend, 'preview', return_value=info):
            result = ci.identify('fixture.epub')
        self.assertTrue(result['identified'])
        self.assertEqual((result['title'], result['volume'], result['publisher']), ('測試作品', '1', '東立'))
        self.assertEqual(result['authors'], [{'role': '原作', 'name': '甲'}, {'role': '漫畫', 'name': '乙'}])
        self.assertEqual(result['credit_pages'][1]['page'], 'text:artist.xhtml')
        self.assertEqual((result['pages_checked'], result['pages_available']), (2, 4))
        documents['artist.xhtml']['blocks'] = ['漫畫：乙\nISBN：9781234567898']
        self.assertEqual(ci._epub_text_credits(documents, set()), {})

    def test_unreadable_epub_spine_slot_does_not_count_as_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'example.epub'
            with zipfile.ZipFile(source, 'w') as book:
                book.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                book.writestr('book.opf', '<package><manifest><item id="credits" href="credits.xhtml"/></manifest>'
                              '<spine><itemref idref="missing"/><itemref idref="credits"/></spine></package>')
                book.writestr('credits.xhtml', '<html><body role="doc-colophon"><p>出版者：東立出版社</p>'
                              '<p>原作：甲</p></body></html>')
            result = ci.identify(source)
            self.assertFalse(result['identified'])
            self.assertEqual((result['pages_checked'], result['pages_available']), (1, 2))
            self.assertFalse(result['fallback_eligible'])
            self.assertEqual(result['authors'], [{'role': '原作', 'name': '甲'}])

    def test_epub_combines_title_and_publisher_on_separate_same_edition_pages(self):
        for publisher_isbn, identified in [('9781234567897', True), ('9781234567898', False)]:
            with self.subTest(publisher_isbn=publisher_isbn):
                text = {
                    'too-early.xhtml': {'colophon': True, 'blocks': ['書名：其他作品 3\n出版者：東立出版社']},
                    'book.xhtml': {'colophon': True, 'blocks': ['書名：測試作品\n原作：測試作者\nISBN：9781234567897']},
                    'publisher.xhtml': {'colophon': True, 'blocks': [f'卷號：8\n出版者：青文出版社\nISBN：{publisher_isbn}']},
                }
                info = {'pages': [], 'spine_documents': ['book.xhtml', 'publisher.xhtml', 'blank1.xhtml', 'blank2.xhtml'],
                        'spine_text': {name: text[name] for name in ('book.xhtml', 'publisher.xhtml')}}
                with patch.object(ci.comic_backend, 'preview', return_value=info):
                    result = ci.identify('fixture.epub')
                self.assertEqual(result['identified'], identified)
                self.assertEqual(result['pages_available'], 4)
                if identified:
                    self.assertEqual((result['title'], result['volume'], result['publisher']), ('測試作品', '8', '青文'))

    def test_epub_text_adds_missing_credits_without_overriding_image_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'example.epub'
            for title, creator, marked, merge in [
                ('測試作品 1', '甲', True, True),
                ('測試作品 1', '丙', True, True),
                ('其他作品 1', '錯誤署名', True, False),
                ('測試作品 2', '錯誤署名', True, False),
                ('測試作品', '沒有卷號的署名', True, False),
                (None, '其他書的署名', True, False),
                (None, '錯誤署名', False, False),
            ]:
                with self.subTest(title=title, creator=creator, marked=marked):
                    with zipfile.ZipFile(source, 'w') as archive:
                        archive.writestr('META-INF/container.xml', '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                        archive.writestr('book.opf', '<package><manifest><item id="scan" href="001.png"/>'
                                         '<item id="text" href="credits.xhtml"/></manifest><spine><itemref idref="scan"/>'
                                         '<itemref idref="text"/></spine></package>')
                        archive.writestr('001.png', b'image')
                        mark = ' role="doc-colophon"' if marked else ''
                        heading = '' if title is None else f'<p>書名：{title}</p>'
                        archive.writestr('credits.xhtml', f'<html><body{mark}>{heading}<p>出版者：東立出版社</p>'
                                         f'<p>原作：{creator}</p><p>漫畫：乙</p>'
                                         '<p>出版日期：2025年6月</p><p>版權所有</p></body></html>')
                    fixture = page(['測試作品 1'], creators=['原作：甲'])
                    with patch.object(ci.comic_ocr, 'recognize', return_value={'pages': [fixture]}):
                        result = ci.identify(source, output=root / 'preview')
                    self.assertTrue(result['identified'])
                    self.assertEqual((result['title'], result['volume']), ('測試作品', '1'))
                    self.assertEqual((result['pages_checked'], result['pages_available']), (2, 2))
                    self.assertTrue(Path(result['evidence_path']).is_file())
                    self.assertEqual(bool(result.get('evidence_text')), merge)
                    if merge and creator == '丙':
                        self.assertEqual(result['authors'], [{'role': '漫畫', 'name': '乙'}])
                        self.assertEqual([a['name'] for a in result['author_candidates']], ['甲', '丙'])
                    elif merge:
                        self.assertEqual([a['name'] for a in result['authors']], ['甲', '乙'])
                    else:
                        self.assertEqual([a['name'] for a in result['authors']], ['甲'])

    def test_conflicting_shared_original_subtitle_is_unidentified(self):
        p = page(['BLUE LOCK 藍色監獄', '-EPISODE 止-4'], volume_label='原名：ブルーロック -EPISODE 凪-4')
        r = ci.identify_colophon([p])
        self.assertFalse(r['identified'])
        self.assertEqual(r['confidence'], 'uncertain')

    def test_matching_shared_original_subtitle_is_accepted(self):
        p = page(['BLUE LOCK 藍色監獄', '-EPISODE 凪-4'], volume_label='原名：ブルーロック -EPISODE 凪-4')
        r = ci.identify_colophon([p])
        self.assertTrue(r['identified'])
        self.assertEqual(r['volume'], '4')

    def test_no_original_title_or_publisher_is_unidentified(self):
        p = page(['BLUE LOCK 37'], volume_label='這是介紹', publisher='出版社廣告')
        self.assertFalse(ci.identify_colophon([p])['identified'])

    def test_ads_and_covers_are_never_series_evidence(self):
        p = page(['BLUE LOCK 37'], publisher='活動頁面', creators=['原作：金城宗幸'])
        self.assertFalse(ci.identify_colophon([p])['identified'])

    def test_conflicting_passes_are_unidentified(self):
        p = page(['BLUE LOCK 藍色監獄 37'])
        q = page(['BLUE LOCK 藍色監獄', 'EPISODE 凪 1'])
        p['passes'][1] = q['passes'][1]
        r = ci.identify_colophon([p])
        self.assertFalse(r['identified'])
        self.assertEqual(r['confidence'], 'uncertain')

    def test_copyright_page_missing_title_is_unidentified(self):
        p = page(['BLUE LOCK 37'])
        for ps in p['passes']:
            ps['lines'][1]['text'] = 'http://example.com'
        self.assertFalse(ci.identify_colophon([p])['identified'])

    def test_explicit_colophon_skips_cover_and_retains_only_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f'preview-{i}.jpg' for i in range(3)]
            for f in paths:
                f.write_text('dummy')
            preview = {'pages': [{'path': str(f), 'label': label} for f, label in zip(paths, ['cover.jpg', 'p-001.jpg', 'p-colophon.jpg'])]}
            def fake_ocr(files):
                return {'pages': [page(['BLUE LOCK 藍色監獄 37'])], 'warnings': []}
            with patch.object(ci.comic_backend, 'preview', return_value=preview), patch.object(ci.comic_ocr, 'recognize', side_effect=fake_ocr) as recognizer:
                result = ci.identify('/data/untrusted-source-name', output=tmp, evidence_only=True)
            self.assertEqual(result['title'], 'BLUE LOCK 藍色監獄')
            self.assertEqual(result['volume'], '37')
            self.assertEqual(result['evidence_page'], 'p-colophon.jpg')
            self.assertEqual(result['evidence_path'], str(paths[-1]))
            self.assertEqual(recognizer.call_count, 1)
            self.assertFalse(paths[0].exists())
            self.assertFalse(paths[1].exists())
            self.assertTrue(paths[2].exists())

if __name__ == '__main__':
    unittest.main()
