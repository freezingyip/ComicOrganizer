"""Exercises inferred chapter grouping and exact chapter naming in the Swift model."""
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class ChapterGuiTests(unittest.TestCase):
    def test_chapter_grouping_and_names(self):
        with tempfile.TemporaryDirectory(prefix="comic-chapter-ui-") as tmp:
            d=Path(tmp)
            rows=[]
            for number in ("347", "364", "364.2"):
                rows.append({"name":number,"path":str(d/number),"volume":None,
                             "number_kind":"chapter","chapter":number,
                             "series":"BLUE LOCK","series_confident":False,
                             "series_inferred":True,"kind":"folder",
                             "page_count":20,"error":None,"encrypted":True})
            rows.append({"name":"volume.zip","path":str(d/"volume.zip"),"volume":1,
                         "number_kind":"volume","kind":"zip","page_count":20,"error":None,"encrypted":True})
            data={"ok":True,"sources":rows}
            (d/"comic_backend.py").write_text("import json\nprint("+repr(json.dumps(data,ensure_ascii=False))+")\n")
            source=(ROOT/"ComicOrganizer/ComicOrganizer.swift").read_text().replace("@main struct ComicOrganizerApp:","struct ComicOrganizerApp:")
            source+=textwrap.dedent('''
            @main struct ChapterTest {
              @MainActor static func main() async {
                let model=Model(); model.scan(CommandLine.arguments[1])
                for _ in 0..<100 { if !model.busy { break }; try? await Task.sleep(nanoseconds: 100_000_000) }
                precondition(!model.busy && model.seriesOptions.count == 4)
                precondition(model.seriesOptions.allSatisfy { !$0.confident && !$0.inferred })
                precondition(model.title == "" && model.numberKind == "chapter")
                let volumeSeries = model.seriesOptions.first { $0.label.contains("volume.zip") }!.id
                model.moveSource(model.sources[0], to: volumeSeries)
                precondition(model.numberKind == "chapter" && model.status.contains("不能合併"))
                model.mergeUnknownSources()
                precondition(model.seriesOptions.count == 2)
                precondition(model.sources.count == 3 && model.sources.allSatisfy { !$0.chosen && $0.encrypted })
                model.title="BLUE LOCK"
                let chapter = model.sources.first { $0.volume == "364.2" }!
                model.authors=""; model.publisher=""; model.edition=""
                precondition(model.target(chapter) == "[BLUE LOCK]Ch.364.2.rar")
                model.edition="電子版"; model.authors="作者"; model.publisher="出版社"
                precondition(model.target(chapter) == "[BLUE LOCK][作者][出版社][電子版]Ch.364.2.rar")
                precondition(model.chapterKey("364") != model.chapterKey("364.2"))
                precondition(model.chapterKey("0364.20") == model.chapterKey("364.2"))
                precondition(model.chapterKey("364/2") == nil && model.chapterKey("364.") == nil)
                model.numberKind="volume"; precondition(chapter.volume == "364.2")
                let v=Source(path:"",name:"",kind:"folder",volume:"4",count:nil,error:nil,encrypted:false)
                precondition(model.target(v) == "[BLUE LOCK][作者][出版社][電子版]Vol.04.rar")
                print("PASS")
              }
            }
            ''')
            (d/"test.swift").write_text(source)
            compiled=subprocess.run(["swiftc","-module-cache-path",str(Path(tempfile.gettempdir())/"comic-swift-cache"),"-parse-as-library",str(d/"test.swift"),"-o",str(d/"test")],capture_output=True,text=True)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result=subprocess.run([str(d/"test"),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS",result.stdout)

if __name__ == "__main__": unittest.main()
