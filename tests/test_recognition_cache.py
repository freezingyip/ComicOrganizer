import base64
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class RecognitionCacheTests(unittest.TestCase):
    def test_reimport_reuses_evidence_and_manual_choices_but_rechecks_changed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "book.cbz"
            book.write_bytes(b"stable source")
            png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jFZkAAAAASUVORK5CYII="
            (root / "preview.png").write_bytes(base64.b64decode(png))
            source = {"name": book.name, "path": str(book), "kind": "cbz",
                      "volume": 1, "page_count": 4, "encrypted": False}
            (root / "comic_backend.py").write_text(f"print({json.dumps({'sources': [source]})!r})\n")
            (root / "comic_identify.py").write_text(
                "import argparse,json,shutil\nfrom pathlib import Path\n"
                "args=argparse.ArgumentParser(); args.add_argument('source'); args.add_argument('--output'); "
                "args.add_argument('--evidence-only',action='store_true'); p=args.parse_args()\n"
                "root=Path(__file__).parent; log=root/'calls'; n=len(log.read_text())+1 if log.exists() else 1; log.write_text('x'*n)\n"
                "out=Path(p.output); out.mkdir(parents=True,exist_ok=True); image=out/'evidence.png'; "
                "shutil.copyfile(root/'preview.png',image)\n"
                "print(json.dumps(dict(ok=True,identified=True,confidence='high',title='同一套漫畫',volume='1',"
                "authors=[dict(role='原作',name='OCR'+str(n))],publisher='測試出版社',pages_checked=1,pages_available=1,"
                "evidence_path=str(image),preview_pages=[dict(path=str(image),label='版權頁')],warnings=[])))\n"
            )
            app = (ROOT / "ComicOrganizer/ComicOrganizer.swift").read_text()
            app = app.replace("@main struct ComicOrganizerApp:", "struct ComicOrganizerApp:")
            harness = r'''
@main struct RecognitionCacheCheck {
    @MainActor static func idle(_ model: Model) async {
        for _ in 0..<400 {
            if !model.busy { return }
            try? await Task.sleep(nanoseconds: 25_000_000)
        }
        preconditionFailure("scan did not complete")
    }

    @MainActor static func main() async throws {
        let root = URL(fileURLWithPath: CommandLine.arguments[1])
        let source = root.appendingPathComponent("book.cbz")
        let log = root.appendingPathComponent("calls")
        let cache = root.appendingPathComponent("cache")
        let choices = root.appendingPathComponent("support/choices.json")
        let first = Model(cacheURL: cache, authorChoicesURL: choices)
        first.scan(source.path)
        await idle(first)
        precondition(first.authors == "OCR1")
        first.editAuthors("手動核對")
        let second = Model(cacheURL: cache, authorChoicesURL: choices)
        second.scan(source.path)
        await idle(second)
        precondition(second.authors == "手動核對" && second.authorsEdited)
        precondition((try? String(contentsOf: log, encoding: .utf8)) == "x")
        let restoredPreview = second.sources[0].colophonPreviewPath!
        precondition(FileManager.default.fileExists(atPath: restoredPreview))
        precondition(restoredPreview != first.sources[0].colophonPreviewPath)

        second.recognize(second.sources[0])
        await idle(second)
        precondition(second.authors == "手動核對")
        precondition((try? String(contentsOf: log, encoding: .utf8)) == "xx")
        second.useRecognizedAuthors()
        precondition(second.authors == "OCR2")
        try Data("changed size and modification time".utf8).write(to: source)
        second.scan(source.path)
        await idle(second)
        precondition(second.authors == "OCR3")
        precondition((try? String(contentsOf: log, encoding: .utf8)) == "xxx")
    }
}
'''
            swift = root / "test.swift"
            swift.write_text(app + harness)
            executable = root / "test"
            build = subprocess.run(
                ["swiftc", "-module-cache-path", "/tmp/comic-swift-cache",
                 "-parse-as-library", str(swift), "-o", str(executable)],
                capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([str(executable), str(root)], capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
