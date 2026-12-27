"""Cover conflicting author readings through scanning and manual recognition."""
import json
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AuthorReviewGuiTests(unittest.TestCase):
    def test_conflict_requires_a_choice_and_retry_preserves_it(self):
        with tempfile.TemporaryDirectory(prefix="comic-author-gui-") as tmp:
            root = Path(tmp)
            sources = [
                {"name": name, "path": str(root / name), "kind": "zip", "page_count": 1,
                 "error": None, "encrypted": False, "source_warnings": ["測試來源警示"]}
                for name in ("one.zip", "two.zip", "three.zip")
            ]
            scan_result = json.dumps({"ok": True, "sources": sources})
            (root / "comic_backend.py").write_text(f"print({scan_result!r})\n")
            (root / "comic_identify.py").write_text(textwrap.dedent('''\
                import json
                from pathlib import Path
                import sys

                first = Path(sys.argv[1]).name == "one.zip"
                third = Path(sys.argv[1]).name == "three.zip"
                authors = [{"role": "原作", "name": "江藤俊司"}]
                if not third:
                    authors.append({"role": "漫畫", "name": "疾狼" if first else "疾狠"})
                print(json.dumps({
                    "ok": True, "identified": True, "confidence": "high",
                    "title": "測試作品", "volume": "1" if first or "revised-volume" in sys.argv else "3" if third else "2",
                    "authors": authors,
                    "author_candidates": [{"role": "角色原案", "name": "甲"}, {"role": "角色原案", "name": "乙"}] if third else [],
                    "evidence_text": "作者：江藤俊司" if first or third else "",
                    "preview_pages": [] if first else [{"path": "/tmp/no-such-preview.png", "label": "page"}],
                }))
            '''))
            app = (ROOT / "ComicOrganizer" / "ComicOrganizer.swift").read_text()
            app = app.replace("@main struct ComicOrganizerApp:", "struct ComicOrganizerApp:")
            harness = textwrap.dedent('''
                @main struct AuthorReviewChecks {
                    @MainActor static func waitUntilIdle(_ model: Model) async {
                        for _ in 0..<200 {
                            if !model.busy { return }
                            try? await Task.sleep(nanoseconds: 50_000_000)
                        }
                        preconditionFailure("Recognition did not finish")
                    }

                    @MainActor static func main() async {
                        let model = Model()
                        model.scan(CommandLine.arguments[1])
                        await waitUntilIdle(model)
                        let candidates = authorCandidates(model.sources)
                        precondition(model.authors == "江藤俊司" && model.authorReviewWarning != nil)
                        precondition(model.metadataWarnings.contains("測試來源警示"))
                        precondition(candidates.count == 4)
                        let first = candidates.first { $0.name == "疾狼" && $0.role == "漫畫" }!
                        let second = candidates.first { $0.name == "疾狠" && $0.role == "漫畫" }!
                        let designer = candidates.first { $0.name == "乙" && $0.role == "角色原案" }!
                        precondition(first.sources == ["第 1 卷"] && second.sources == ["第 2 卷"])
                        precondition(designer.sources == ["第 3 卷"])
                        let firstVolume = model.sources.first { $0.volume == "1" }!
                        let secondVolume = model.sources.first { $0.volume == "2" }!
                        let thirdVolume = model.sources.first { $0.volume == "3" }!
                        model.showAuthorEvidence(thirdVolume)
                        precondition(model.previewText == "作者：江藤俊司" && model.previewIndex == -1)
                        model.turnPreview(1)
                        precondition(model.previewIndex == 0)
                        model.turnPreview(-1)
                        precondition(model.previewIndex == -1)
                        model.recognize(firstVolume)
                        await waitUntilIdle(model)
                        precondition(model.previewText == "作者：江藤俊司" && model.previewIndex == -1)
                        model.recognize(secondVolume)
                        await waitUntilIdle(model)
                        precondition(model.authors == "江藤俊司" && model.authorReviewWarning != nil)
                        model.chooseAuthor(first)
                        precondition(model.authors == "江藤俊司×疾狼" && model.authorReviewWarning != nil)
                        model.chooseAuthor(designer)
                        precondition(!model.authorsEdited && model.authorReviewWarning == nil)
                        model.recognize(secondVolume)
                        await waitUntilIdle(model)
                        precondition(model.authors == "江藤俊司×疾狼×乙")
                        precondition(model.target(secondVolume).contains("[江藤俊司×疾狼×乙]"))
                        model.editAuthors("我的作者")
                        model.chooseAuthor(second)
                        precondition(model.authors == "我的作者" && model.authorReviewWarning == nil)
                        model.useRecognizedAuthors()
                        precondition(model.authors == "江藤俊司" && model.authorReviewWarning != nil)
                        let revised = model.sources.firstIndex { $0.id == secondVolume.id }!
                        precondition(model.sources[revised].chosen)
                        model.sources[revised].password = "revised-volume"
                        model.recognize(model.sources[revised])
                        await waitUntilIdle(model)
                        let matches = model.sources.filter { $0.volume == "1" }
                        precondition(matches.count == 2 && matches.allSatisfy { !$0.chosen })
                        print("PASS")
                    }
                }
            ''')
            swift_file = root / "test.swift"
            swift_file.write_text(app + harness)
            executable = root / "test"
            result = subprocess.run(
                ["swiftc", "-module-cache-path", "/tmp/comic-swift-cache",
                 "-parse-as-library", str(swift_file), "-o", str(executable)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(executable), str(root)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS", result.stdout)
