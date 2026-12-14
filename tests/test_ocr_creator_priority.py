import unittest
from comic_ocr import parse_pages


def page(*lines):
    return {'path':'image.jpg','passes':[{'language':'zh-Hant','lines':[{'text':line} for line in lines]}]}


class CreatorPriorityTests(unittest.TestCase):
    def test_explicit_publisher_colophon_preferred_to_bilingual_cover(self):
        m,w=parse_pages([page('原作：鳥山明 Akira Toriyama'), page('作者：原作：鳥山 明／漫畫：とよたろう','發行所：東立出版社有限公司')])
        self.assertEqual([a['name'] for a in m['authors']], ['鳥山明','とよたろう'])
        self.assertFalse(any('原作辨識結果不一致' in x for x in w), w)

    def test_latin_only_authors_and_western_full_names_preserved(self):
        m,_=parse_pages([page('原作：John Smith','漫畫：Coin','角色原案：NUMBER 8','發行所：尖端出版社')])
        self.assertEqual([a['name'] for a in m['authors']], ['John Smith','Coin','NUMBER 8'])

    def test_genuine_conflict_is_not_suppressed(self):
        m,w=parse_pages([page('原作：鳥山明'),page('原作：別人','發行所：東立出版社')])
        self.assertEqual(m['authors'][0]['name'],'別人')
        self.assertTrue(any('鳥山明' in x and '別人' in x for x in w))

    def test_equally_authoritative_mixed_script_name_warns(self):
        m,w=parse_pages([page('原作：鳥山明 Akira Toriyama','發行所：東立出版社'),page('原作：鳥山明','發行所：東立出版社')])
        self.assertEqual(m['authors'][0]['name'],'鳥山明 Akira Toriyama')
        self.assertTrue(any('原作辨識結果不一致' in x for x in w))

    def test_no_cjk_authority_do_not_strip_latin(self):
        m,_=parse_pages([page('原作：鳥山明 Akira Toriyama')])
        self.assertEqual(m['authors'][0]['name'],'鳥山明 Akira Toriyama')

if __name__ == '__main__':
    unittest.main()
