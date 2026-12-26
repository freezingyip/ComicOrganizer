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

    def test_slash_separated_publisher_precedes_distributor(self):
        for separator in ("/", "／"):
            with self.subTest(separator=separator):
                result, warnings = parse(
                    "發行：某傳媒股份有限公司",
                    f"出版{separator}城邦文化事業股份有限公司 尖端出版",
                    f"發行{separator}另一家股份有限公司",
                    f"出版日期{separator}2026年6月",
                )
                self.assertEqual(result["publisher"], "尖端")
                self.assertFalse(any("出版社辨識結果不一致" in warning for warning in warnings))

    def test_explicit_publisher_in_another_pass_precedes_distributor(self):
        page = {"path": "colophon.jpg", "passes": [
            {"lines": [{"text": "發行：某傳媒股份有限公司"}]},
            {"lines": [{"text": "發 行 所／青文出版社股份有限公司"}]},
        ]}
        result, warnings = parse_pages([page])
        self.assertEqual(result["publisher"], "青文")
        self.assertFalse(any("出版社辨識結果不一致" in warning for warning in warnings))

    def test_date_and_distributor_slash_are_not_publisher_labels(self):
        result, _ = parse("出版日期／2026年6月", "出版／2026年6月", "發行／某傳媒股份有限公司")
        self.assertEqual(result["publisher"], "")

    def test_legacy_distribution_colon_fallback(self):
        result, _ = parse("發行：東立出版社有限公司")
        self.assertEqual(result["publisher"], "東立")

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
