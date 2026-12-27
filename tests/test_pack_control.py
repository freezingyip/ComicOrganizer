import errno
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import comic_backend as b


class PackControlTests(unittest.TestCase):
    def test_source_change_during_pack_discards_output(self):
        try:
            b.command('rar')
            b.command('unrar')
        except b.ComicError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for packed_source in (False, True):
                with self.subTest(packed_source=packed_source):
                    if packed_source:
                        source = root / 'source.cbz'
                        with zipfile.ZipFile(source, 'w') as z:
                            z.writestr('001.png', b'old page')
                        changed = source
                    else:
                        source = root / 'pages'
                        source.mkdir()
                        changed = source / '001.png'
                        changed.write_bytes(b'old page')
                    destination = root / 'output.rar'
                    destination.write_bytes(b'existing output')

                    def change_source(stage, *args):
                        if stage == 'save':
                            changed.write_bytes(b'updated source')

                    with patch.object(b, 'report_progress', side_effect=change_source):
                        with self.assertRaisesRegex(b.ComicError, '打包期間來源已變更'):
                            b.pack(source, destination, overwrite=True)
                    self.assertEqual(destination.read_bytes(), b'existing output')
                    self.assertEqual(list(root.glob('.comic-*.rar')), [])

    def test_pack_progress_updates_are_complete_and_throttled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'progress.json'
            with patch.object(b, '_progress_file', path):
                b.report_progress('extract', 1, 27)
                b.report_progress('extract', 2, 27)
                self.assertEqual(json.loads(path.read_text()), {'stage': 'extract', 'done': 1, 'total': 27})
                b.report_progress('extract', 27, 27)
                self.assertEqual(json.loads(path.read_text())['done'], 27)
                b.report_progress('verify')
                self.assertEqual(json.loads(path.read_text()), {'stage': 'verify', 'done': None, 'total': None})
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_source_hard_link_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'original.rar'
            source.write_bytes(b'original')
            alias = source.with_name('alias.rar')
            alias.hardlink_to(source)
            with self.assertRaisesRegex(b.ComicError, '輸出不能與來源檔案相同'):
                b.pack(source, alias, overwrite=True)
            self.assertEqual(source.read_bytes(), b'original')
            self.assertEqual(alias.read_bytes(), b'original')

    def test_overwrite_refuses_destination_replaced_during_pack(self):
        try:
            b.command('rar')
            b.command('unrar')
        except b.ComicError as exc:
            self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'pages'
            source.mkdir()
            (source / '001.png').write_bytes(b'fixture')
            destination = root / 'volume.rar'
            for mutate_existing in (False, True):
                with self.subTest(mutate_existing=mutate_existing):
                    destination.write_bytes(b'original')
                    expected = b.overwrite_stamp(destination)

                    def replace(stage, *args):
                        if stage == 'save':
                            if not mutate_existing:
                                replacement = root / 'replacement'
                                replacement.write_bytes(b'new file')
                                replacement.replace(destination)
                            else:
                                destination.write_bytes(b'new file')

                    with patch.object(b, 'report_progress', side_effect=replace):
                        with self.assertRaisesRegex(b.ComicError, '同名檔案已變更'):
                            b.pack(source, destination, overwrite=True, expected_destination=expected)
                    self.assertEqual(destination.read_bytes(), b'new file')
                    self.assertEqual(list(root.glob('.comic-*.rar')), [])
                    with self.assertRaisesRegex(b.ComicError, '同名檔案已變更'):
                        b.pack(source, destination, overwrite=True, expected_destination=expected)

            result = b.pack(source, destination, overwrite=True, expected_destination=b.overwrite_stamp(destination))
            self.assertEqual(result['page_count'], 1)
            self.assertEqual(b.rar_list(destination), ['001.png'])

    def test_no_links_no_clobber(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(b.os, 'link', side_effect=OSError(errno.ENOTSUP, 'no links')):
            src, dst = Path(tmp)/'stage', Path(tmp)/'book.rar'
            src.write_bytes(b'first')
            b.install_new(src, dst)
            src.write_bytes(b'second')
            with self.assertRaises(FileExistsError):
                b.install_new(src, dst)
            self.assertEqual(dst.read_bytes(), b'first')
            self.assertEqual(src.read_bytes(), b'second')

    def test_exclusive_copy_detects_replacement_and_preserves_other_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(b.os, 'link', side_effect=OSError(errno.ENOTSUP, 'no links')), \
             patch.object(b.sys, 'platform', 'linux'):
            src, dst = Path(tmp)/'stage', Path(tmp)/'book.rar'
            src.write_bytes(b'archive')
            other = dst.with_suffix('.new')
            other.write_bytes(b'concurrent file')

            def replace_during_copy(_src, handle):
                other.replace(dst)
                handle.write(b'archive')

            with patch.object(b, 'copy_pages', side_effect=replace_during_copy), self.assertRaises(FileExistsError):
                b.install_new(src, dst)
            self.assertEqual(dst.read_bytes(), b'concurrent file')

    def test_cancelled_copy_removes_partial_output(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(b.os, 'link', side_effect=OSError(errno.ENOTSUP, 'no links')), \
             patch.object(b.sys, 'platform', 'linux'):
            src, dst = Path(tmp)/'stage', Path(tmp)/'book.rar'
            src.write_bytes(b'first')
            def cancel_copy(_src, handle):
                handle.write(b'partial')
                raise b.PackCancelled('cancelled')
            with patch.object(b, 'copy_pages', side_effect=cancel_copy), self.assertRaises(b.PackCancelled):
                b.install_new(src, dst)
            self.assertFalse(dst.exists())
            self.assertTrue(src.exists())
