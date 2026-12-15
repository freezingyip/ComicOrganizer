import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import comic_backend as b


class PackControlTests(unittest.TestCase):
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
