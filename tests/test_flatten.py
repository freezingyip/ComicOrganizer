import tempfile
import unittest
import zipfile
from pathlib import Path

from comic_backend import populate, flat_page_names


class FlattenTests(unittest.TestCase):
    def test_preserve_chapter_order_and_page_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / 'book'
            archive = root / 'book.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                for name, content in [('10/000.JPG', b'third'), ('2/010.png', b'second'), ('2/000.jpg', b'first')]:
                    path = folder / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                    z.writestr(name, content)
            for source in (archive, folder):
                out = root / ('out' + source.suffix)
                out.mkdir()
                pages = populate(source, out)
                self.assertEqual([p.name for p in pages], ['0001.jpg', '0002.png', '0003.JPG'])
                self.assertEqual([p.read_bytes() for p in pages], [b'first', b'second', b'third'])

    def test_unique_names_preserved(self):
        self.assertEqual(flat_page_names(['cover.jpg','01.jpg']), ['cover.jpg','01.jpg'])
