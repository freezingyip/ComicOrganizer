"""Exercises the real Swift Model with a local stub scan response."""
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class SeriesGuiTests(unittest.TestCase):
    def test_series_isolation_and_user_regrouping(self):
        with tempfile.TemporaryDirectory(prefix="comic-series-ui-test-") as tmp:
            d = Path(tmp)
            data = [
                {"name":"[第一套][作者甲][東立][電子版]Vol.01.zip","series":"第一套","series_confident":True,"volume":1,"kind":"zip","encrypted":False},
                {"name":"[第一套][作者甲][東立][電子版]Vol.02.zip","series":"第一套","series_confident":True,"volume":2,"kind":"zip","encrypted":False},
                {"name":"[第一套][作者甲][東立][電子版]Vol.02.rar","series":"第一套","series_confident":True,"volume":2,"kind":"rar"},
                {"name":"[第二套][作者乙][尖端][電子版]Vol.01.rar","series":"第二套","series_confident":True,"volume":1,"kind":"rar"},
                {"name":"01.zip","series":"","series_confident":False,"volume":1,"kind":"zip","encrypted":True},
                {"name":"02.zip","series":"","series_confident":False,"volume":2,"kind":"zip","encrypted":True},
            ]
            # B's title and volume come from its copyright page, despite its name.
            data.insert(1, {"name":"B","series":"WRONG-FILENAME-GUESS","series_confident":True,"volume":None,"kind":"folder"})
            for item in data:
                item.update(path=str(d / item['name']),page_count=5,error=None)
            (d / "comic_backend.py").write_text("import json,sys\n" +
                "data=" + repr(json.dumps({"ok": True, "sources":data},ensure_ascii=False)) + "\n" +
                "print(data if sys.argv[1] == 'scan' else json.dumps({'ok':True,'pages':[{'path':'/tmp/not-an-image','label':'版權頁'}]}))\n")
            (d / "comic_identify.py").write_text(textwrap.dedent('''\
                import json,sys
                name=sys.argv[1].rsplit('/',1)[-1]
                second='第二套' in name
                title='第二套' if second else '第一套'
                author='作者乙' if second else '作者甲'
                number='37' if name == 'B' else ('2' if 'Vol.02' in name else '1')
                print(json.dumps({'ok':True,'identified':True,'confidence':'high','title':title,
                    'volume':number,'authors':[{'role':'作者','name':author}],
                    'publisher':'尖端' if second else '東立','evidence_page':'版權頁','warnings':[]},ensure_ascii=False))
            '''))
            source = (ROOT / "ComicOrganizer/ComicOrganizer.swift").read_text().replace("@main struct ComicOrganizerApp:","struct ComicOrganizerApp:")
            source += textwrap.dedent('''
            @main struct SeriesTest {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<100 { if !m.busy { break }; try? await Task.sleep(nanoseconds: 100_000_000) }
                precondition(!m.busy && m.seriesOptions.count == 4)
                precondition(m.title == "第一套" && m.sources.count == 4)
                precondition(m.sources.first(where: { $0.name == "B" })!.volume == "37")
                precondition(m.sources.first(where: { $0.volume == "1" })!.chosen)
                precondition(m.sources.filter { $0.volume == "2" }.allSatisfy { !$0.chosen })
                let first=m.selectedSeries; m.authors="我修改的作者"; m.authorsEdited=true
                let second=m.seriesOptions.first { $0.label == "第二套" }!.id
                m.switchSeries(second, autoRecognize:false)
                precondition(m.title == "第二套" && m.authors == "作者乙")
                precondition(m.sources.count == 1 && !m.sources[0].chosen)
                m.selectAllSources()
                precondition(m.sources[0].chosen)
                m.clearSelection()
                precondition(!m.sources[0].chosen)
                m.selectAllSources()
                m.switchSeries(first, autoRecognize:false)
                precondition(m.title == "第一套" && m.authors == "我修改的作者")
                m.clearSelection()
                m.selectAllSources()
                precondition(m.sources.filter { $0.chosen }.count == 2)
                let rar = m.sources.firstIndex { $0.kind == "rar" }!
                m.sources[rar].volume = "02"
                precondition(m.duplicateSummary.contains("待選：2"))
                m.setChosen(m.sources[rar].id, true)
                precondition(m.duplicateSummary.contains("已各選一份"))
                let zip = m.sources.first { $0.volume == "2" }!
                m.setChosen(zip.id, true)
                precondition(!m.sources[rar].chosen)
                m.setChosen(m.sources[rar].id, true)
                m.selectAllSources()
                precondition(m.sources[rar].chosen && m.sources.filter { $0.chosen }.count == 3)
                m.switchSeries(second, autoRecognize:false)
                precondition(m.sources[0].chosen)
                m.switchSeries(first, autoRecognize:false)
                precondition(m.sources.first(where: { $0.volume == "1" })!.chosen)
                let unknown=m.seriesOptions.first { !$0.confident }!.id
                m.switchSeries(unknown,autoRecognize:false)
                precondition(m.sources.count == 1)
                m.mergeUnknownSources()
                precondition(m.sources.count == 2 && m.seriesOptions.count == 3)
                precondition(m.sources.allSatisfy { !$0.chosen && $0.encrypted })
                precondition(Set(m.sources.map { $0.volume }) == Set(["1", "2"]))
                m.sources[0].volume = "1"; m.sources[0].chosen = true
                let moved=m.sources[0]; m.moveSource(moved,to:second)
                precondition(m.selectedSeries == second && m.sources.count == 2)
                precondition(!m.sources.first(where: { $0.id == moved.id })!.chosen)
                precondition(m.sources.allSatisfy { !$0.chosen })
                m.separateSource(moved)
                precondition(m.sources.count == 1 && m.sources[0].id == moved.id && !m.sources[0].chosen)
                print("PASS")
              }
            }
            ''')
            (d / "test.swift").write_text(source)
            subprocess.run(["swiftc","-module-cache-path","/tmp/comic-swift-cache","-parse-as-library",str(d / "test.swift"),"-o",str(d / "test")],check=True,capture_output=True,text=True)
            result=subprocess.run([str(d / "test"),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS",result.stdout)

if __name__ == '__main__': unittest.main()
