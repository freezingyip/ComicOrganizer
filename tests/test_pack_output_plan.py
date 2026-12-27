"""Verify batch destination protection with temporary files and the Swift Model."""
import json
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PackOutputPlanTests(unittest.TestCase):
    def test_retry_only_failed_and_unfinished_sources_using_current_fields(self):
        with tempfile.TemporaryDirectory(prefix="comic-pack-retry-") as tmp:
            root = Path(tmp)
            (root / "comic_backend.py").write_text(textwrap.dedent('''\
                import json, sys, time
                from pathlib import Path
                root = Path(__file__).parent
                number = Path(sys.argv[2]).stem
                with (root / 'calls').open('a') as log:
                    log.write(number + '\\n')
                if '--password' not in sys.argv and number == '2':
                    print(json.dumps({'ok': False, 'error': '測試失敗'}))
                    sys.exit(1)
                if '--password' not in sys.argv and number == '3':
                    (root / 'started').touch()
                    control = Path(sys.argv[sys.argv.index('--control') + 1])
                    while control.read_text() != 'cancel':
                        time.sleep(.02)
                    sys.exit(1)
                print(json.dumps({'ok': True, 'page_count': 1}))
            '''))
            app = (ROOT / "ComicOrganizer/ComicOrganizer.swift").read_text().replace(
                "@main struct ComicOrganizerApp:", "struct ComicOrganizerApp:"
            ).replace("private var seriesStates:", "var seriesStates:")
            harness = r'''
@main struct RetryTest {
    @MainActor static func idle(_ model: Model) async {
        for _ in 0..<400 {
            if !model.busy { return }
            try? await Task.sleep(nanoseconds: 25_000_000)
        }
        preconditionFailure("batch timed out")
    }

    @MainActor static func main() async throws {
        let root = URL(fileURLWithPath: CommandLine.arguments[1])
        let model = Model()
        model.folder = root.path
        model.selectedSeries = "source-series"
        model.seriesOptions = [
            SeriesOption(id: "source-series", label: "來源系列", confident: true),
            SeriesOption(id: "destination-series", label: "目標系列", confident: true)
        ]
        model.seriesStates["source-series"] = SeriesState()
        model.seriesStates["destination-series"] = SeriesState()
        for n in 1...5 {
            let path = root.appendingPathComponent("\(n).zip").path
            model.sources.append(Source(path: path, name: "\(n).zip", kind: "zip",
                                        volume: "\(n)", count: 1, encrypted: false, chosen: true))
        }
        model.pack()
        model.setPackAction(.skip, for: model.sources[4].id)
        model.startPack()
        let started = root.appendingPathComponent("started").path
        for _ in 0..<400 {
            if FileManager.default.fileExists(atPath: started) { break }
            try? await Task.sleep(nanoseconds: 25_000_000)
        }
        precondition(FileManager.default.fileExists(atPath: started))
        model.changePackState("cancel")
        await idle(model)
        precondition(model.retryableCount == 3)
        precondition(model.results.contains(where: { $0.contains("未完成") && $0.contains("4.zip") }))
        for index in model.sources.indices { model.sources[index].password = "updated" }
        model.moveSource(model.sources[1], to: "destination-series")
        precondition(model.selectedSeries == "destination-series" && model.retryableCount == 1,
                     "moved source must remain retryable: \(model.selectedSeries), \(model.retryableCount)")
        model.retryPack()
        await idle(model)
        precondition(model.retryableCount == 0, "retry in destination must succeed: \(model.status) \(model.results)")
        precondition(model.results.count == 1 && model.results[0].hasPrefix("完成"))
        model.switchSeries("source-series", autoRecognize: false)
        precondition(model.retryableCount == 2, "original series must still have two pending sources")
        precondition(!model.results.contains(where: { $0.contains("2.zip") }))
        let firstPending = model.sources.firstIndex { $0.name == "3.zip" }!
        let secondPending = model.sources.firstIndex { $0.name == "4.zip" }!
        model.sources[secondPending].volume = "03"
        model.clearSelection()
        model.retryPack()
        precondition(!model.busy && model.status.contains("同一卷"))
        model.setChosen(model.sources[firstPending].id, true)
        model.retryPack()
        await idle(model)
        precondition(model.retryableCount == 1, "the chosen copy alone should be retried")
        model.sources[secondPending].volume = "4"
        model.retryPack()
        await idle(model)
        let calls = try String(contentsOf: root.appendingPathComponent("calls"), encoding: .utf8)
        precondition(calls.split(separator: "\n") == ["1", "2", "3", "2", "3", "4"])
        precondition(model.retryableCount == 0)
        precondition(model.results.filter { $0.hasPrefix("完成") }.count == 3)
        precondition(!model.results.contains(where: { $0.hasPrefix("未完成") || $0.hasPrefix("失敗") }))
    }
}
'''
            (root / "test.swift").write_text(app + harness)
            compiled = subprocess.run(
                ["swiftc", "-module-cache-path", "/tmp/comic-swift-cache", "-parse-as-library",
                 str(root / "test.swift"), "-o", str(root / "test")], capture_output=True, text=True, timeout=90,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run([str(root / "test"), str(root)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)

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
                        model.title = ""; model.authors = ""; model.publisher = ""; model.edition = ""
                        model.sources[0].volume = "4294967297"
                        precondition(model.target(model.sources[0]) == "Vol.4294967297.rar")
                        model.sources[0].volume = "2"
                        model.sources[0].chosen = true
                        model.pack()
                        let row = model.pendingPack[0]
                        precondition(!model.busy && row.conflict == .source && row.action == .skip)
                        model.setPackAction(.overwrite, for: row.id)
                        precondition(model.pendingPack[0].action == .skip)
                        model.setPackConflicts(.alternate)
                        precondition(model.pendingPack[0].output == path("Vol.02 (3).rar"))
                        model.cancelPackPreview()
                        precondition(model.pendingPack.isEmpty && !FileManager.default.fileExists(atPath: path("Vol.02 (3).rar")))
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
