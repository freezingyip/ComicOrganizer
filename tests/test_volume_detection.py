import tempfile
import unittest
import zipfile
from pathlib import Path

from comic_backend import detect_volume, scan_directory, scan_selection


class VolumeDetectionTests(unittest.TestCase):
    def test_file_selection_excludes_siblings_and_preserves_source_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            other = root / '其他'
            other.mkdir()
            first, second, third = root / '漫畫 Vol.01.ZIP', root / '漫畫 Vol.02.cbz', other / '漫畫 Vol.03.epub'
            for path in (first, second, third, root / '未選取.zip'):
                with zipfile.ZipFile(path, 'w') as z:
                    z.writestr('001.jpg', b'image')
            self.assertEqual([s['path'] for s in scan_selection([first])['sources']], [str(first)])
            items = scan_selection([second, first, third, first])['sources']
            self.assertEqual([s['path'] for s in items], list(map(str, (first, second, third))))
            self.assertEqual([s['volume'] for s in items], [1, 2, 3])
            self.assertEqual(scan_selection([root]), scan_directory(root))

    def test_folder_names_keep_dot_and_numbers(self):
        for name, expected in [
            ('[漫畫][作者][青文][電子版]Vol.04', 4),
            ('[漫畫][作者][青文][電子版]Vol.05', 5),
            ('漫畫 Vol.06', 6),
            ('漫畫 07', 7),
            ('漫畫(08)', 8),
            ('漫畫 第9卷', 9),
            ('Kuroshitsuji34', 34),
        ]:
            with self.subTest(name=name):
                self.assertEqual(detect_volume(name), expected)

    def test_supported_file_extensions_only_are_removed(self):
        for name, expected in [
            ('漫畫 Vol.01.zip', 1),
            ('漫畫(02).epub', 2),
            ('[獵人][作者][Vol.38][東立].zip', 38),
            ('漫畫 第03卷.PDF', 3),
            ('Kuroshitsuji33.rar', 33),
            ('漫畫.04.cbz', 4),
            ('漫畫.cbz', None),
        ]:
            with self.subTest(name=name):
                self.assertEqual(detect_volume(name, is_file=True), expected)

    def test_scan_reports_folders_and_archives_as_distinct_volumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for n in (1, 2, 3):
                with zipfile.ZipFile(root / f'[漫畫][作者][青文][電子版]Vol.{n:02}.zip', 'w') as z:
                    z.writestr('001.jpg', b'image')
            for n in (4, 5, 6):
                folder = root / f'[漫畫][作者][青文][電子版]Vol.{n:02}'
                folder.mkdir()
                (folder / '001.jpg').write_bytes(b'image')
            items = scan_directory(root)['sources']
            self.assertEqual(len(items), 6)
            self.assertEqual([item['volume'] for item in items], [1, 2, 3, 4, 5, 6])
            self.assertEqual([item['kind'] for item in items], ['zip'] * 3 + ['folder'] * 3)
            self.assertTrue(all(item['page_count'] == 1 and item['error'] is None for item in items))

    def test_duplicate_volume_still_detected_for_user_choice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / '漫畫 Vol.04'
            folder.mkdir()
            (folder / '001.png').write_bytes(b'image')
            with zipfile.ZipFile(root / '漫畫 Vol.04.cbz', 'w') as z:
                z.writestr('001.png', b'image')
            items = scan_directory(root)['sources']
            self.assertEqual([item['volume'] for item in items], [4, 4])


if __name__ == '__main__':
    unittest.main()
