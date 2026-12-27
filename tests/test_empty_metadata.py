"""Verify optional filename fields in the real Swift model and pack flow."""
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EmptyMetadataTests(unittest.TestCase):
    def test_names_and_pack_allow_empty_fields(self):
        with tempfile.TemporaryDirectory(prefix='comic-empty-metadata-') as tmp:
            root = Path(tmp)
            # This stub records the backend invocation without writing a RAR.
            (root / 'comic_backend.py').write_text(textwrap.dedent('''
                import json, pathlib, sys
                with (pathlib.Path(__file__).parent / 'pack_calls.jsonl').open('a', encoding='utf-8') as out:
                    out.write(json.dumps(sys.argv[1:], ensure_ascii=False) + '\\n')
                print(json.dumps({'ok': True, 'page_count': 1}))
            '''))
            source = (ROOT / 'ComicOrganizer/ComicOrganizer.swift').read_text().replace(
                '@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source += textwrap.dedent('''
            @main struct EmptyMetadataTest {
              @MainActor static func main() async {
                let model = Model()
                let dir = CommandLine.arguments[1]
                let chapter = Source(path: dir + "/source-364", name: "364.2", kind: "folder", volume: "364.2", count: 1, error: nil, encrypted: false, chosen: true)
                let vol = Source(path: dir + "/source-vol", name: "4", kind: "folder", volume: "4", count: 1, error: nil, encrypted: false, chosen: true)
                model.folder = dir
                model.title = ""; model.authors = ""; model.publisher = ""; model.edition = ""
                model.numberKind = "chapter"
                precondition(model.target(chapter) == "Ch.364.2.rar")
                model.title = "   "; model.authors = " 作者 "; model.publisher = " "; model.edition = " 電子版 "
                precondition(model.target(chapter) == "[作者][電子版]Ch.364.2.rar")
                model.title = "BLUE LOCK"; model.authors = "作者"; model.publisher = "東立"; model.edition = "電子版"
                precondition(model.target(chapter) == "[BLUE LOCK][作者][東立][電子版]Ch.364.2.rar")
                model.title = ""; model.authors = ""; model.publisher = ""; model.edition = ""
                model.sources = [chapter]; model.pack()
                precondition(!model.busy && model.pendingPack.first?.output.hasSuffix("Ch.364.2.rar") == true)
                model.startPack()
                for _ in 0..<200 { if !model.busy { break }; try? await Task.sleep(nanoseconds: 50_000_000) }
                precondition(!model.busy && model.results.count == 1 && model.results[0].contains("Ch.364.2.rar"), "Empty chapter metadata must be accepted")
                model.numberKind = "volume"
                precondition(model.target(vol) == "Vol.04.rar")
                model.title = " "; model.authors = "作者"; model.publisher = ""; model.edition = ""
                precondition(model.target(vol) == "[作者]Vol.04.rar")
                model.title = "書名"; model.authors = "作者"; model.publisher = "東立"; model.edition = "電子版"
                precondition(model.target(vol) == "[書名][作者][東立][電子版]Vol.04.rar")
                model.title = ""; model.authors = ""; model.publisher = ""; model.edition = ""
                model.sources = [vol]; model.pack()
                precondition(!model.busy && model.pendingPack.first?.output.hasSuffix("Vol.04.rar") == true)
                model.startPack()
                for _ in 0..<200 { if !model.busy { break }; try? await Task.sleep(nanoseconds: 50_000_000) }
                precondition(!model.busy && model.results.count == 1 && model.results[0].contains("Vol.04.rar"), "Empty volume metadata must be accepted")
                let invalid = Source(path:"", name:"", kind:"folder", volume:"3/2", count:nil, error:nil, encrypted:false, chosen:true)
                model.numberKind = "chapter"; model.sources = [invalid]; model.pack()
                precondition(!model.busy && model.status.contains("有效"), "Invalid chapter number must still be rejected")
                print("PASS")
              }
            }
            ''')
            (root / 'test.swift').write_text(source)
            compiled = subprocess.run(['swiftc', '-module-cache-path', str(Path(tempfile.gettempdir()) / 'comic-swift-cache'),
                                       '-parse-as-library', str(root / 'test.swift'), '-o', str(root / 'test')],
                                      capture_output=True, text=True)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run([str(root / 'test'), str(root)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('PASS', result.stdout)
            calls = (root / 'pack_calls.jsonl').read_text().splitlines()
            self.assertEqual(len(calls), 2)
            self.assertIn('Ch.364.2.rar', calls[0])
            self.assertIn('Vol.04.rar', calls[1])


if __name__ == '__main__':
    unittest.main()
