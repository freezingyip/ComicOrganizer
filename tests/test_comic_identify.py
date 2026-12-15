"""Copyright-page-only identification and multi-line title safety."""
import tempfile
import unittest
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
