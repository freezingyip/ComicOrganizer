import unittest
from comic_ocr import parse_pages


def rect(text, x, y, width, height):
    return dict(text=text, x=x, y=y, width=width, height=height)


def parse(lines):
    return parse_pages([{'path': 'colophon.png', 'passes': [{'language': 'zh-Hant', 'lines': lines}]}])


class ColophonLayoutTests(unittest.TestCase):
    def test_split_labels_and_values_on_same_row(self):
        # Representative geometry from a real two-column imprint.
        lines = [
            rect('黑執事33', .5509, .8270, .1483, .0507),
            rect('原名：黒執事33', .5507, .7997, .1209, .0266),
            rect('作', .5523, .7592, .0334, .0214),
            rect('者', .6076, .7573, .0218, .0233),
            rect('枢やな', .6584, .7553, .0581, .0272),
            rect('譯者', .5506, .7316, .0763, .0245),
            rect('尤靜慧', .6584, .7300, .0494, .0235),
            rect('■發行人', .5476, .6518, .0808, .0281),
            rect('范萬楠', .6570, .6505, .0480, .0235),
            rect('■發行所', .5464, .6273, .0803, .0246),
            rect('東立出版社有限公司', .6551, .6204, .1432, .0297),
        ]
        metadata, warnings = parse(lines)
        self.assertEqual(metadata['title'], '黑執事')
        self.assertEqual(metadata['authors'], [{'role': '作者', 'name': '枢やな'}])
        self.assertEqual(metadata['publisher'], '東立')
        self.assertFalse(warnings)

    def test_publisher_person_is_not_a_publisher(self):
        metadata, _ = parse([rect('■發行人', .2, .7, .08, .025), rect('范萬楠', .32, .7, .08, .025)])
        self.assertEqual(metadata['publisher'], '')

    def test_adjacent_rows_are_not_paired(self):
        metadata, _ = parse([rect('■發行所', .2, .7, .08, .025), rect('東立出版社有限公司', .32, .67, .2, .025)])
        self.assertEqual(metadata['publisher'], '')

    def test_distant_columns_are_not_paired(self):
        metadata, _ = parse([rect('■發行所', .1, .7, .08, .025), rect('東立出版社有限公司', .75, .7, .2, .025)])
        self.assertEqual(metadata['publisher'], '')

    def test_missing_coordinates_do_not_pair_unrelated_lines(self):
        metadata, _ = parse([{'text': '作者'}, {'text': '其他行'}])
        self.assertEqual(metadata['authors'], [])


if __name__ == '__main__':
    unittest.main()
