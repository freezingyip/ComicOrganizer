import unittest

from comic_ocr import parse_pages


def parse(*lines):
    page = {"path": "colophon.jpg", "passes": [{"language": "zh-Hant", "lines": [{"text": line} for line in lines]}]}
    return parse_pages([page])


class PublisherTests(unittest.TestCase):
    def test_explicit_publisher(self):
        result, warnings = parse("原作：吉岡剛", "發行所：台灣角川股份有限公司")
        self.assertEqual(result["publisher"], "台灣角川")
        self.assertFalse(any("品牌推測" in warning for warning in warnings))

    def test_bookstore_brand_on_copyright_page(self):
        result, warnings = parse("東立電子書城", "原作：謙虚同好會", "漫畫：石沢庸介", "ISBN: 123")
        self.assertEqual(result["publisher"], "東立")
        self.assertTrue(any("品牌推測" in warning for warning in warnings))

    def test_japanese_copyright_holder_is_not_assumed_publisher(self):
        result, _ = parse("原作：謙虚同好會", "日本講談社正式授權繁體中文數位版", "ISBN: 123")
        self.assertEqual(result["publisher"], "")

    def test_brand_alone_on_unrelated_page_is_not_colophon(self):
        result, _ = parse("東立電子書城", "活動頁面")
        self.assertEqual(result["publisher"], "")

    def test_explicit_publisher_precedes_conflicting_bookstore_brand(self):
        result, warnings = parse("東立電子書城", "原作：作者", "發行所：長鴻出版社股份有限公司")
        self.assertEqual(result["publisher"], "長鴻")
        self.assertTrue(any("不一致" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
