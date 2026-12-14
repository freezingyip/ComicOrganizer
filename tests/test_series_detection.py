import tempfile
import unittest
import zipfile
from pathlib import Path

from comic_backend import assign_series, detect_series, scan_directory

class SeriesDetectionTests(unittest.TestCase):
    def test_separate_related_series_with_overlapping_volume_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for title in ('BLUE GIANT 藍色巨星', 'BLUE GIANT SUPREME 藍色巨星 歐洲篇', 'BLUE GIANT EXPLORER 藍色巨星 美國篇'):
                for n in (1, 2):
                    with zipfile.ZipFile(root / f'[{title}][作者][尖端][電子版]Vol.{n:02}.zip', 'w') as z:
                        z.writestr('001.jpg', b'image')
            sources = scan_directory(root)['sources']
            groups = {s['series'] for s in sources}
            self.assertEqual(groups, {'BLUE GIANT 藍色巨星', 'BLUE GIANT SUPREME 藍色巨星 歐洲篇', 'BLUE GIANT EXPLORER 藍色巨星 美國篇'})
            self.assertTrue(all(s['series_confident'] for s in sources))
            self.assertEqual([s['volume'] for s in sources].count(1), 3)

    def test_folder_volume_suffix_remains_part_of_title_detection(self):
        self.assertEqual(detect_series('[漫畫][作者][青文][電子版]Vol.04'), ('漫畫', 'explicit'))
        self.assertEqual(detect_series('漫畫 Vol.04'), ('漫畫', 'explicit'))
        self.assertEqual(detect_series('漫畫 (05).epub', is_file=True), ('漫畫', 'explicit'))

    def test_ambiguous_and_numeric_names_are_not_assumed_same(self):
        sources = [{'name': x, '_is_file': True} for x in ('01.zip', '02.zip', 'unknown.epub', 'Kuroshitsuji33.rar', 'Vol.01.zip', 'Vol.02.zip')]
        assign_series(sources)
        self.assertTrue(all(not s['series_confident'] and not s['series'] for s in sources))

    def test_multiple_weak_prefixes_are_corroborated_but_not_mixed(self):
        sources = [{'name': x, '_is_file': True} for x in ('Kuroshitsuji33.rar', 'Kuroshitsuji34.zip', 'Other33.zip')]
        assign_series(sources)
        self.assertEqual([s['series'] for s in sources], ['Kuroshitsuji', 'Kuroshitsuji', ''])
        self.assertEqual([s['series_confident'] for s in sources], [True, True, False])

    def test_unicode_normalization_does_not_create_two_groups(self):
        sources = [{'name': x, '_is_file': True} for x in ('[やまがた][作者]Vol.01.zip', '[やまがた][作者]Vol.02.zip')]
        assign_series(sources)
        self.assertEqual(sources[0]['series'], sources[1]['series'])

if __name__ == '__main__': unittest.main()
