import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ProcessOutputTests(unittest.TestCase):
    def test_reads_both_output_streams_without_waiting_on_pipe_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = (ROOT / "ComicOrganizer" / "ComicOrganizer.swift").read_text()
            source = source.replace("@main struct ComicOrganizerApp:", "struct ComicOrganizerApp:")
            harness = r"""
@main struct ProcessOutputCheck {
    static func main() throws {
        let script = "import json, sys; sys.stderr.write('e' * 1000000); print(json.dumps({'payload': 'x' * 1000000}))"
        let args = ["-c", script]
        let plain = try Model.run("/usr/bin/python3", args)
        let bounded = try Model.runIdentify("/usr/bin/python3", args, control: ScanControl(), timeout: 5)
        precondition((plain["payload"] as? String)?.count == 1_000_000)
        precondition((bounded["payload"] as? String)?.count == 1_000_000)
        var polls = 0
        let observed = try Model.run("/usr/bin/python3", ["-c", "import time; time.sleep(.4); print('{}')"]) {
            polls += 1
        }
        precondition(observed.isEmpty && polls >= 2)
        let progress = try JSONDecoder().decode(Model.PackProgress.self, from: Data(
            #"{"stage":"extract","done":12,"total":40}"#.utf8
        ))
        precondition(progress.label.contains("12/40"))
    }
}
"""
            swift_file = directory / "check.swift"
            swift_file.write_text(source + harness)
            binary = directory / "check"
            build = subprocess.run(
                ["swiftc", "-module-cache-path", "/tmp/comic-swift-cache", "-parse-as-library",
                 str(swift_file), "-o", str(binary)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
