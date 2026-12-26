"""Verify batch destination protection with temporary files and the Swift Model."""
import json
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PackOutputPlanTests(unittest.TestCase):
    def test_output_plan_protects_other_series_and_reserves_filenames(self):
        with tempfile.TemporaryDirectory(prefix="comic-pack-plan-") as tmp:
            directory = Path(tmp)
            source = directory / "input.zip"
            source.write_bytes(b"first source")
            protected = directory / "Vol.02.rar"
            protected.write_bytes(b"other series source")
            alternative = directory / "Vol.02 (2).rar"
            alternative.write_bytes(b"existing alternative")
            (directory / "directory.rar").mkdir()
            (directory / "folder-alias").symlink_to(directory, target_is_directory=True)
            (directory / "source-alias.rar").symlink_to(protected)
            (directory / "dangling.rar").symlink_to(directory / "missing")
            (directory / "linked-source.rar").hardlink_to(protected)
            entries = [
                {"name": p.name, "path": str(p), "volume": i, "kind": p.suffix[1:], "page_count": 1}
                for i, p in enumerate((source, protected), 1)
            ]
            reply = json.dumps({"ok": True, "sources": entries})
            (directory / "comic_backend.py").write_text(f"print({reply!r})\n")
            (directory / "comic_identify.py").write_text(textwrap.dedent("""\
                import json, pathlib, sys
                first = pathlib.Path(sys.argv[1]).name == "input.zip"
                print(json.dumps({"ok": True, "identified": True, "confidence": "high",
                                  "title": "系列甲" if first else "系列乙",
                                  "volume": "1" if first else "2"}))
            """))
            app = (ROOT / "ComicOrganizer/ComicOrganizer.swift").read_text()
            app = app.replace("@main struct ComicOrganizerApp:", "struct ComicOrganizerApp:")
            probe = textwrap.dedent("""\
                @main struct PackPlanTest {
                    @MainActor static func main() async throws {
                        let directory = URL(fileURLWithPath: CommandLine.arguments[1])
                        let model = Model()
                        model.scan(directory.path)
                        for _ in 0..<200 {
                            if !model.busy { break }
                            try? await Task.sleep(nanoseconds: 50_000_000)
                        }
                        precondition(!model.busy && model.seriesOptions.count == 2, "fixture must load two series")
                        precondition(model.sources.count == 1 && model.sources[0].name == "input.zip")
                        func path(_ name: String) -> String { directory.appendingPathComponent(name).path }
                        var planner = model.packOutputPlan()
                        precondition(planner.collision(at: path("input.zip")) == .source)
                        precondition(planner.collision(at: path("Vol.02.rar")) == .source,
                                     "an unchecked source from another series must be protected")
                        precondition(planner.collision(at: path("folder-alias/Vol.02.rar")) == .source)
                        precondition(planner.collision(at: path("source-alias.rar")) == .source)
                        precondition(planner.collision(at: path("linked-source.rar")) == .source)
                        let caseSensitive = try directory.resourceValues(forKeys: [.volumeSupportsCaseSensitiveNamesKey])
                            .volumeSupportsCaseSensitiveNames == true
                        precondition(planner.collision(at: path("vol.02.rar")) == (caseSensitive ? nil : .source))
                        precondition(planner.collision(at: path("Vol.02 (2).rar")) == .existingFile)
                        precondition(planner.collision(at: path("directory.rar")) == .existingDirectory)
                        precondition(planner.collision(at: path("dangling.rar")) == .existingFile)
                        let alternate = planner.availableAlternative(to: path("Vol.02.rar"))
                        precondition(alternate == path("Vol.02 (3).rar"))
                        planner.reserve(alternate)
                        precondition(planner.collision(at: path("folder-alias/Vol.02 (3).rar")) == .planned)
                        precondition(planner.availableAlternative(to: path("Vol.02.rar")) == path("Vol.02 (4).rar"))
                        planner.reserve(path("Future.rar"))
                        precondition(planner.collision(at: path("future.rar")) == (caseSensitive ? nil : .planned))
                        print("PASS")
                    }
                }
            """)
            (directory / "test.swift").write_text(app + probe)
            compiled = subprocess.run(
                ["swiftc", "-module-cache-path", "/tmp/comic-swift-cache", "-parse-as-library",
                 str(directory / "test.swift"), "-o", str(directory / "test")],
                capture_output=True, text=True,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run([str(directory / "test"), str(directory)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS", result.stdout)
            self.assertEqual(protected.read_bytes(), b"other series source")


if __name__ == "__main__":
    unittest.main()
