import unittest
from comic_ocr import parse_pages


def box(text, x, y, width, height):
    return dict(text=text, x=x, y=y, width=width, height=height)


def page(lines):
    return {'path': 'imprint.jpg', 'passes': [{'language': 'zh-Hant', 'lines': lines}]}


class VerticalColophonTests(unittest.TestCase):
    def test_vertical_publisher_and_all_creators(self):
        lines = [
            box('原作／進行諸島（GAノベル／SBクリエイティブ）', .259, .693, .478, .022),
            box('漫画／Coin', .444, .674, .122, .019),
            box('角色原案／赤井てら', .397, .654, .212, .019),
            box('發行人', .469, .465, .051, .013),
            box('韓京岳', .463, .448, .062, .017),
            box('出版發行', .457, .426, .072, .013),
            box('未來數位有限公司', .416, .410, .158, .016),
            box('印刷', .463, .346, .049, .013),
            box('亞捷文創有限公司', .416, .330, .158, .017),
        ]
        metadata, warnings = parse_pages([page(lines)])
        self.assertEqual(metadata['publisher'], '未來數位')
        self.assertEqual(metadata['authors'], [
            {'role': '原作', 'name': '進行諸島'},
            {'role': '漫畫', 'name': 'Coin'},
            {'role': '角色原案', 'name': '赤井てら'},
        ])
        self.assertNotIn('未能確認出版社，請手動確認。', warnings)

    def test_vertical_publisher_does_not_guess_from_person_or_far_away(self):
        lines = [box('出版發行', .457, .426, .072, .013),
                 box('韓京岳', .463, .410, .062, .016),
                 box('未來數位有限公司', .416, .30, .158, .016)]
        metadata, _ = parse_pages([page(lines)])
        self.assertEqual(metadata['publisher'], '')

    def test_horizontal_non_aligned_company_does_not_match(self):
        lines = [box('出版發行', .1, .426, .07, .013),
                 box('未來數位有限公司', .7, .410, .16, .016)]
        metadata, _ = parse_pages([page(lines)])
        self.assertEqual(metadata['publisher'], '')

    def test_conflicting_publishers_are_flagged(self):
        metadata, warnings = parse_pages([
            page([box('出版發行', .457, .426, .072, .013), box('未來數位有限公司', .416, .410, .158, .016)]),
            page([box('發行所：東立出版社有限公司', .3, .5, .4, .03)]),
        ])
        self.assertEqual(metadata['publisher'], '未來數位')
        self.assertTrue(any('出版社辨識結果不一致' in w and '東立' in w for w in warnings))

    def test_slash_and_colon_separators(self):
        metadata, _ = parse_pages([page([
            {'text': '原作/進行諸島'}, {'text': '漫畫：Coin'}, {'text': '角色原案／赤井てら'},
        ])])
        self.assertEqual([x['name'] for x in metadata['authors']], ['進行諸島', 'Coin', '赤井てら'])


if __name__ == '__main__':
    unittest.main()
