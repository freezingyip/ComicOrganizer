import tempfile
import unittest
from pathlib import Path
from comic_backend import detect_volume, scan_directory


def make_numbered(root, name, child=None):
    d = root / name
    d.mkdir()
    if child:
        d = d / child
        d.mkdir()
    (d / '001.png').write_bytes(b'image')


class ChapterDetectionTests(unittest.TestCase):
    def test_exact_fractional_number_and_matching_chapter_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'BLUE LOCK'; root.mkdir()
            for n in ('347', '364', '364.2'):
                make_numbered(root, n, f'blue-lock - chapter-{n}-123')
            items = scan_directory(root)['sources']
            self.assertEqual([x['chapter'] for x in items], ['347', '364', '364.2'])
            self.assertTrue(all(x['volume'] is None and x['number_kind'] == 'chapter' for x in items))
            self.assertTrue(all(x['series'] == 'BLUE LOCK' and x['series_inferred'] and not x['series_confident'] for x in items))

    def test_numeric_folders_without_chapter_label_are_not_called_chapters(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'Book'; root.mkdir()
            for n in ('01','02','2.5'): make_numbered(root,n)
            items = scan_directory(root)['sources']
            self.assertFalse(any(x.get('chapter') or x.get('number_kind') == 'chapter' for x in items))
            self.assertEqual([x['volume'] for x in items], [1,2,'2.5'])
            self.assertTrue(all(x['series'] == 'Book' and x['series_inferred'] and not x['series_confident'] for x in items))

    def test_full_width_chapter_numbers_can_be_used_by_the_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_numbered(root, '０３６４.２', 'book - chapter-364.2-42')
            source = scan_directory(root)['sources'][0]
            self.assertEqual((source['name'], source['chapter']), ('０３６４.２', '0364.2'))

    def test_mixed_non_numeric_items_do_not_get_parent_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'Book'; root.mkdir()
            make_numbered(root, '01'); make_numbered(root, '02'); make_numbered(root, '[Other][Author]Vol.01')
            items = scan_directory(root)['sources']
            self.assertTrue(all(not x['series_inferred'] for x in items))
            self.assertEqual([x['series'] for x in items if x['name'] in ('01','02')], ['', ''])

    def test_mismatched_child_chapter_does_not_classify_or_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'Book'; root.mkdir()
            make_numbered(root,'01','book - chapter-1-42')
            make_numbered(root,'02','book - chapter-3-42')
            items = scan_directory(root)['sources']
            self.assertEqual(items[0]['chapter'], '01')
            self.assertNotIn('chapter', items[1])
            self.assertTrue(all(not x['series_inferred'] for x in items))

    def test_distinct_child_titles_do_not_get_same_inferred_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'Book'; root.mkdir()
            make_numbered(root,'01','one - chapter-01-42')
            make_numbered(root,'02','two - chapter-02-42')
            items = scan_directory(root)['sources']
            self.assertTrue(all(not x['series_inferred'] for x in items))

    def test_fractional_volume_is_not_truncated(self):
        self.assertEqual(detect_volume('364.2'), '364.2')
        self.assertEqual(detect_volume('Book Vol.364.2.rar', is_file=True), '364.2')
        self.assertEqual(detect_volume('Vol.04'), 4)

if __name__ == '__main__': unittest.main()
