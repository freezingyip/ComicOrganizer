import tempfile
import unittest
import zipfile
from pathlib import Path

from comic_backend import detect_series, detect_volume, scan_directory, scan_selection, preview, populate


class VolumeDetectionTests(unittest.TestCase):
    def test_explicit_volume_markers_preserve_large_and_fractional_numbers(self):
        for filename, volume in [('作品 Vol.12345.rar', 12345), ('作品 Vol.01.5.rar', '01.5'),
                                 ('作品 (12345).cbz', 12345), ('作品 第12345卷.zip', 12345)]:
            with self.subTest(filename=filename):
                self.assertEqual(detect_volume(filename, is_file=True), volume)
                self.assertEqual(detect_series(filename, is_file=True), ('作品', 'explicit'))

    def test_scan_and_preview_accept_superscript_digits_in_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / '²'
            folder.mkdir()
            (folder / '².png').write_bytes(b'superscript')
            (folder / '10.png').write_bytes(b'ten')
            (folder / '２.png').write_bytes(b'two')
            self.assertEqual([item['name'] for item in scan_directory(root)['sources']], ['²'])
            self.assertEqual([page['label'] for page in preview(folder, root / 'preview')['pages']],
                             ['２.png', '10.png', '².png'])

    def test_zip_disguised_as_rar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, number in [('作品 Vol.29.rar', 29), ('作品 Vol.31end.rar', 31), ('作品 Vol.30.cbr', 30)]:
                source = root / name
                with zipfile.ZipFile(source, 'w') as z:
                    z.writestr('cover.jpg', b'cover')
                    z.writestr('i-001.jpg', b'copyright')
                item = scan_selection([source])['sources'][0]
                self.assertEqual((item['kind'], item['page_count'], item['volume'], item['error']), ('zip', 2, number, None))
                last = preview(source, root/'preview', tail_only=True)['pages'][-1]
                self.assertEqual(Path(last['path']).read_bytes(), b'copyright')
                dest = root / str(number)
                dest.mkdir()
                self.assertEqual([f.read_bytes() for f in populate(source, dest)], [b'cover', b'copyright'])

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
