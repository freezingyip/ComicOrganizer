from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

import comic_backend as backend


class RarExtractionTests(unittest.TestCase):
    def test_pack_large_volume_without_passing_page_names_as_arguments(self):
        try:
            backend.command('rar')
            backend.command('unrar')
        except backend.ComicError:
            self.skipTest('RAR command-line tools are not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'pages'
            source.mkdir()
            count = 4700
            for index in range(count):
                name = f'{index:04d}-' + 'x' * 218 + '漫畫.png'
                (source / name).write_bytes(str(index).encode())
            archive = root / 'book.rar'
            self.assertEqual(backend.pack(source, archive)['page_count'], count)
            pages = backend.preview(archive, root / 'preview', tail_only=True)['pages']
            self.assertEqual([Path(p['path']).read_bytes() for p in pages],
                             [str(index).encode() for index in range(count - 4, count)])

    def test_pack_can_round_trip_page_names_with_wildcards_and_line_breaks(self):
        try:
            backend.command('rar')
            backend.command('unrar')
        except backend.ComicError:
            self.skipTest('RAR command-line tools are not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source'
            source.mkdir()
            for index, name in enumerate(('01?.png', '02*.png', '03\npage.png')):
                (source / name).write_bytes(bytes([index]))
            archive = root / 'book.rar'
            self.assertEqual(backend.pack(source, archive)['page_count'], 3)
            pages = backend.preview(archive, root / 'preview', tail_only=True)['pages']
            self.assertEqual([page['label'] for page in pages], ['0001.png', '0002.png', '0003.png'])
            output = root / 'extracted'
            output.mkdir()
            self.assertEqual([page.read_bytes() for page in backend.populate(archive, output)], [b'\0', b'\1', b'\2'])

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

                def binary_stream_args(action, path, password, entries):
                    calls.append(tuple(entries))
                    values = reversed(entries) if reverse else entries
                    payload = b''.join(payloads[entry] for entry in values)
                    return [sys.executable, '-c', f'import sys; sys.stdout.buffer.write({payload!r})']

                with patch.object(backend, 'unrar_args', side_effect=binary_stream_args):
                    backend.extract_rar(Path('book.rar'), directory, pages, None)
                self.assertEqual([path.read_bytes() for path in sorted(directory.iterdir())], [b'first', b'second'])
                self.assertEqual(len(calls), 3 if reverse else 1)

    def test_stream_cancellation_kills_child_and_removes_staged_pages(self):
        first = b'first page'
        second = b'second page'
        pages = [backend.RarPage(f'{index}.png', len(data), zlib.crc32(data))
                 for index, data in enumerate((first, second), 1)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / 'extracted'
            directory.mkdir()
            control = root / 'control'
            control.write_text('run')
            args = [sys.executable, '-c',
                    f'import sys, time; sys.stdout.buffer.write({first!r}); sys.stdout.flush(); time.sleep(30)']
            children = []
            checkpoints = []
            popen = subprocess.Popen
            checkpoint = backend.checkpoint

            def start(*args, **kwargs):
                child = popen(*args, **kwargs)
                children.append(child)
                return child

            def observe_checkpoint(child=None):
                # Let one page reach the staging folder, then cancel while
                # the pipe is blocked waiting for the rest of the archive.
                if child is not None and any(directory.glob('*/2.png')):
                    checkpoints.append(child.pid)
                    if len(checkpoints) == 2:
                        control.write_text('cancel')
                checkpoint(child)

            with patch.object(backend, 'unrar_args', return_value=args), \
                 patch.object(backend, '_control', control), \
                 patch.object(backend.subprocess, 'Popen', side_effect=start), \
                 patch.object(backend, 'checkpoint', side_effect=observe_checkpoint), \
                 self.assertRaises(backend.PackCancelled):
                backend.extract_rar(Path('book.rar'), directory, pages, None)
            self.assertEqual(len(children), 1)
            self.assertIsNotNone(children[0].poll())
            self.assertEqual(list(directory.iterdir()), [])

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
