import errno
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import comic_backend as b


class PackControlTests(unittest.TestCase):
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

    def test_failed_install_removes_reservation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(b.os, 'link', side_effect=OSError(errno.ENOTSUP, 'no links')):
            src, dst = Path(tmp)/'stage', Path(tmp)/'book.rar'
            src.write_bytes(b'first')
            with patch.object(b.os, 'replace', side_effect=OSError('failed')), self.assertRaises(OSError):
                b.install_new(src, dst)
            self.assertFalse(dst.exists())
            self.assertTrue(src.exists())
