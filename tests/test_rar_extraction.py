from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib

import comic_backend as backend


class RarExtractionTests(unittest.TestCase):
    def test_technical_listing_keeps_physical_order_and_marks_encrypted_pages(self):
        listing = b"""
        Name: second.png
        Type: File
        Size: 2
       CRC32: 12345678
        Name: first.png
        Type: File
        Size: 3
   CRC32 MAC: ABCDEF01
       Flags: encrypted
        Name: cover.jpg
        Type: Directory
"""
        result = backend.rar_technical_pages(listing)
        self.assertEqual([(page.name, page.size, page.crc, page.encrypted) for page in result],
                         [('second.png', 2, 0x12345678, False), ('first.png', 3, None, True)])

    def test_binary_batch_checks_each_page_then_uses_reading_order(self):
        payloads = {'chapter02/001.png': b'second', 'chapter01/100.png': b'first'}
        pages = [backend.RarPage(name, len(data), zlib.crc32(data)) for name, data in payloads.items()]
        for reverse in (False, True):
            with self.subTest(reverse=reverse), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                calls = []

                def binary_stream(action, path, password, entries, *, stdout):
                    calls.append(tuple(entries))
                    values = reversed(entries) if reverse else entries
                    stdout.write(b''.join(payloads[entry] for entry in values))

                with patch.object(backend, 'unrar', side_effect=binary_stream):
                    backend.extract_rar(Path('book.rar'), directory, pages, None)
                self.assertEqual([path.read_bytes() for path in sorted(directory.iterdir())], [b'first', b'second'])
                self.assertEqual(len(calls), 3 if reverse else 1)

    def test_scans_common_encrypted_archives_and_matches_output_bytes(self):
        try:
            rar = backend.command('rar')
            backend.command('unrar')
        except backend.ComicError:
            self.skipTest('RAR command-line tools are not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '02.png').write_bytes(b'second')
            (root / '01.png').write_bytes(b'first')
            for flag, count in (('', 2), ('-pfixture', 2), ('-hpfixture', None)):
                archive = root / f'book-{len(flag)}.rar'
                args = [rar, 'a', '-idq'] + ([flag] if flag else []) + [str(archive), '02.png', '01.png']
                subprocess.run(args, cwd=root, check=True, capture_output=True)
                source = backend.scan_selection([archive])['sources'][0]
                self.assertEqual((source['encrypted'], source['page_count'], source['error']), (bool(flag), count, None))
                output = root / f'pages-{len(flag)}'
                output.mkdir()
                result = backend.populate(archive, output, 'fixture' if flag else None)
                self.assertEqual([page.read_bytes() for page in result], [b'first', b'second'])
