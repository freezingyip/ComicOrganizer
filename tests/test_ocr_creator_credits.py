import unittest
from comic_ocr import _creator_entries, parse_pages


def page(*texts):
    return {'path': '/tmp/colophon', 'passes': [{'language':'zh-Hant','lines':[{'text': t} for t in texts]}]}


class CreatorCreditTests(unittest.TestCase):
    def test_nested_wrapper_and_multiple_roles(self):
        metadata, _ = parse_pages([page('作者：原作：鳥山 明／漫畫：とよたろう', '發行所：東立出版社有限公司')])
        self.assertEqual(metadata['authors'], [{'role':'原作','name':'鳥山明'}, {'role':'漫畫','name':'とよたろう'}])
        self.assertEqual(metadata['publisher'], '東立')

    def test_direct_combined_roles(self):
        self.assertEqual(_creator_entries('原作：鳥山 明 / 漫画：とよたろう'), [('原作','鳥山明'),('漫畫','とよたろう')])

    def test_original_creator_imprint_slash_not_misread(self):
        self.assertEqual(_creator_entries('原作／進行諸島（GAノベル／SBクリエイティブ刊）'), [('原作','進行諸島')])

    def test_combined_storyboard_and_original_credit(self):
        metadata, _ = parse_pages([page(
            '分鏡•原作：江藤俊司', '漫 畫：疾狼', '背 景：3rd le',
            '上 色：Studio No.9', '譯者：吳筱昀',
        )])
        self.assertEqual(metadata['authors'], [
            {'role': '原作', 'name': '江藤俊司'},
            {'role': '漫畫', 'name': '疾狼'},
        ])

    def test_storyboard_and_original_label_inside_combined_credits(self):
        self.assertEqual(
            _creator_entries('作者：分 鏡／原 作：江藤 俊司／漫 畫：疾狼'),
            [('原作', '江藤俊司'), ('漫畫', '疾狼')],
        )

    def test_standalone_storyboard_credit_is_not_treated_as_original_creator(self):
        self.assertEqual(_creator_entries('分鏡：江藤俊司'), [])

    def test_generic_repeat_does_not_duplicate_specific_credits(self):
        metadata, _ = parse_pages([page('原作：鳥山明','漫畫：とよたろう','作者：鳥山明×とよたろう')])
        self.assertEqual(metadata['authors'], [{'role':'原作','name':'鳥山明'}, {'role':'漫畫','name':'とよたろう'}])

    def test_generic_with_extra_name_preserved(self):
        metadata, _ = parse_pages([page('原作：鳥山明','漫畫：とよたろう','作者：鳥山明×とよたろう×其他')])
        self.assertEqual(len(metadata['authors']), 3)

    def test_western_name_space_is_preserved(self):
        self.assertEqual(_creator_entries('作者：John Smith'), [('作者','John Smith')])

if __name__ == '__main__': unittest.main()
