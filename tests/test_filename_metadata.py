"""Exercise the actual Swift parser and filename construction with varied names."""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class FilenameMetadataTests(unittest.TestCase):
    def test_comic_filename_parsing(self):
        source = (ROOT / 'ComicOrganizer/ComicOrganizer.swift').read_text()
        source = source.replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
        source += r'''
@main struct MetadataRegressionChecks {
    @MainActor static func main() {
        let tagged = "[Comic][Haikyu!! 排球少年！！][古舘春一][01][東立電子版].rar"
        let parsed = metadataFromFilename(tagged)!
        precondition(parsed.title == "Haikyu!! 排球少年！！" && parsed.authors == "古舘春一")
        precondition(parsed.publisher == "東立" && parsed.edition == "電子版")
        var one = Source(path:"", name:tagged, kind:"rar", volume:"1", count:192, error:nil, encrypted:false)
        one.identifiedAuthors = "古舘春一"
        var two = one
        two.name = tagged.replacingOccurrences(of:"[01]", with:"[02]")
        two.identifiedAuthors = "古館春一"
        precondition(seriesAuthors([one,two]).value == "古舘春一")
        two.name = "[排球少年][另一人][02].rar"
        precondition(seriesAuthors([one,two]).value.isEmpty)
        let source = metadataFromFilename("[獵人][富坚义博][Vol.38][東立].zip")!
        precondition(source.title == "獵人" && source.authors == "富坚义博")
        precondition(source.publisher == "東立" && source.edition == nil)
        let wrongOldOutput = metadataFromFilename("[獵人][冨樫義博][東立][東立]Vol.38.rar")!
        precondition(wrongOldOutput.publisher == "東立" && wrongOldOutput.edition == nil)
        let standard = metadataFromFilename("[賢者之孫][吉岡剛×緒方俊輔×菊池政治][角川][電子版]Vol.13.rar")!
        precondition(standard.publisher == "角川" && standard.edition == "電子版")
        let scan = metadataFromFilename("[漫畫][作者][Vol.3][東立][掃描版].zip")!
        precondition(scan.publisher == "東立" && scan.edition == "掃描版")
        let unknown = metadataFromFilename("[漫畫][作者][Vol.3][未知名稱].zip")!
        precondition(unknown.publisher == nil && unknown.edition == nil)
        precondition(metadataFromFilename("[漫畫][Vol.3][東立].zip") == nil)
        let dbNames = ["[DRAGON BALL超 七龍珠超][鳥山明×とよたろう][東立][電子版]Vol.01.rar", "[DRAGON BALL超 七龍珠超][鳥山明×とよたろう][東立][電子版]Vol.02.rar"]
        precondition(filenameAuthorsAreConsistent(dbNames, with: "鳥山明×とよたろう"))
        precondition(!filenameAuthorsAreConsistent(Array(dbNames.prefix(1)), with: "鳥山明×とよたろう"))
        precondition(!filenameAuthorsAreConsistent(dbNames + ["[漫畫][另一位作者][東立]Vol.03.rar"], with: "鳥山明×とよたろう"))
        let ocrVariant = "鳥山明 Akira Toriyama×とよたろう"
        let saved = authorResolution(existing: "鳥山明×とよたろう", recognized: ocrVariant, manuallyEdited: false, filenameConsensus: true)
        precondition(saved.value == "鳥山明×とよたろう" && saved.warning != nil)
        let updated = authorResolution(existing: "鳥山明×とよたろう", recognized: ocrVariant, manuallyEdited: false, filenameConsensus: false)
        precondition(updated.value == ocrVariant && updated.warning == nil)
        let manual = authorResolution(existing: "自行輸入", recognized: ocrVariant, manuallyEdited: true, filenameConsensus: true)
        precondition(manual.value == "自行輸入" && manual.warning != nil)
        let same = authorResolution(existing: "鳥山明 × とよたろう", recognized: "鳥山明×とよたろう", manuallyEdited: false, filenameConsensus: true)
        precondition(same.warning == nil)
        precondition(!hasConflictingEditionLabels(["[漫畫][作者][東立][電子版]Vol.01.rar", "[漫畫][作者][東立][電子版]Vol.02.rar"]))
        precondition(!hasConflictingEditionLabels(["[漫畫][作者][東立][電子版]Vol.01.rar", "[漫畫][作者][Vol.02][東立].zip"]))
        precondition(hasConflictingEditionLabels(["[漫畫][作者][東立][電子版]Vol.01.rar", "[漫畫][作者][東立][掃描版]Vol.02.rar"]))
        let model = Model(); model.title = "獵人"; model.authors = "冨樫義博"; model.publisher = "東立"
        let item = Source(path:"", name:"", kind:"zip", volume:"38", count:nil, error:nil, encrypted:false)
        precondition(model.edition == "電子版")
        precondition(model.target(item) == "[獵人][冨樫義博][東立][電子版]Vol.38.rar")
        model.edition = ""
        precondition(model.target(item) == "[獵人][冨樫義博][東立]Vol.38.rar")
        model.edition = "掃描版"
        precondition(model.target(item) == "[獵人][冨樫義博][東立][掃描版]Vol.38.rar")
        print("filename parsing passed")
    }
}
'''
        with tempfile.TemporaryDirectory(prefix='comic-filename-test-') as temp:
            directory = Path(temp)
            swift_file = directory / 'check.swift'
            binary = directory / 'check'
            swift_file.write_text(source)
            subprocess.run(['swiftc', '-module-cache-path', '/tmp/comic-swift-cache',
                            '-parse-as-library', str(swift_file), '-o', str(binary)],
                           check=True, capture_output=True, text=True)
            result = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
            self.assertIn('filename parsing passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
