"""Exercise actual Swift Model using deterministic copyright-page results."""
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class CopyrightGroupingGuiTests(unittest.TestCase):
    def test_source_grouping_and_stop_keep_unconfirmed_separate(self):
        with tempfile.TemporaryDirectory(prefix="comic-copyright-gui-") as tmp:
            d = Path(tmp)
            rows = []
            for name in ("B", "[錯誤的資料夾名][作者]Vol.36.rar", "[BLUE LOCK][作者]Vol.01.rar", "[BLUE LOCK][作者]Vol.02.rar", "[BLUE LOCK][作者]Vol.99.rar"):
                rows.append({"name":name,"path":str(d/name),"volume":None if name == "B" else 1,
                             "number_kind":"volume","series":"錯誤名稱","series_confident":True,
                             "kind":"folder" if name == "B" else "rar","page_count":1,"error":None,"encrypted":False})
            scan = {"ok":True,"sources":rows}
            (d/'comic_backend.py').write_text("import json\nprint("+repr(json.dumps(scan,ensure_ascii=False))+")\n")
            (d/'comic_identify.py').write_text(textwrap.dedent('''\
                import json,sys,os
                name=os.path.basename(sys.argv[1])
                if 'Vol.99' in name:
                    print(json.dumps({'ok':True,'identified':False,'confidence':'none','title':'','warnings':[]}))
                else:
                    title='BLUE LOCK 藍色監獄 EPISODE 凪' if 'Vol.01' in name else ('BLUE LOCK 藍色監獄 EPISODE 止' if 'Vol.02' in name else ('BLUE LOCK藍色監獄' if 'Vol.36' in name else 'BLUE LOCK 藍色監獄'))
                    vol='37' if name == 'B' else ('36' if 'Vol.36' in name else ('2' if 'Vol.02' in name else '1'))
                    print(json.dumps({'ok':True,'identified':True,'confidence':'high','title':title,'volume':vol,'authors':[{'role':'作者','name':'金城宗幸'}],'publisher':'東立','warnings':[],'evidence_text':name,'preview_pages':[]}))
            '''))
            source = (ROOT/'ComicOrganizer/ComicOrganizer.swift').read_text().replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source += textwrap.dedent('''
            @main struct CopyrightGroupingChecks {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<200 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.seriesOptions.count == 4)
                precondition(m.title == "BLUE LOCK 藍色監獄")
                precondition(m.sources.count == 2 && m.sources.first(where: { $0.name == "B" })?.volume == "37")
                precondition(m.sources.first(where: { $0.volume == "36" })?.chosen == false)
                precondition(m.authors == "金城宗幸" && m.publisher == "東立")
                let distinct = m.seriesOptions.first { $0.label.contains("EPISODE 凪") }!
                let possibleTypo = m.seriesOptions.first { $0.label.contains("EPISODE 止") }!
                let original = m.selectedSeries
                let possiblePreview = m.sources.first { $0.name == "B" }!
                precondition(m.selectedSource == possiblePreview.id && m.previewText == "B")
                m.moveSource(possiblePreview, to: distinct.id)
                m.switchSeries(original, autoRecognize: false)
                precondition(m.sources.count == 1 && m.selectedSource == m.sources[0].id)
                precondition(m.previewText == m.sources[0].name)
                m.switchSeries(distinct.id, autoRecognize: false)
                m.moveSource(possiblePreview, to: original)
                m.switchSeries(possibleTypo.id, autoRecognize:false)
                precondition(m.metadataWarnings.contains { $0.contains("相近") })
                m.mergeCurrentSeries(to: distinct.id)
                precondition(m.sources.count == 2 && m.selectedSeries == distinct.id)
                precondition(m.sources.allSatisfy { !$0.chosen })
                precondition(m.sources.first(where: { $0.volume == "2" })!.manuallyGrouped)
                let unknown = m.seriesOptions.first { !$0.confident }!
                m.switchSeries(unknown.id, autoRecognize:false)
                precondition(m.sources.count == 1 && m.sources[0].volume == "" && m.title == "")
                precondition(!m.sources[0].chosen)
                print("PASS")
              }
            }
            ''')
            (d/'test.swift').write_text(source)
            result=subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache','-parse-as-library',str(d/'test.swift'),'-o',str(d/'test')],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            result=subprocess.run([str(d/'test'),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('PASS',result.stdout)

    def test_stop_keeps_already_identified_sources(self):
        with tempfile.TemporaryDirectory(prefix="comic-copyright-stop-") as tmp:
            d=Path(tmp)
            rows=[{"name":name,"path":str(d/name),"volume":None,"kind":"folder","page_count":1,"error":None,"encrypted":False} for name in ("B","C","D")]
            (d/"comic_backend.py").write_text("import json\nprint("+repr(json.dumps({"ok":True,"sources":rows},ensure_ascii=False))+")\n")
            (d/"comic_identify.py").write_text(textwrap.dedent('''\
                import json,sys,os,time
                if os.path.basename(sys.argv[1]) != 'B': time.sleep(10)
                print(json.dumps({'ok':True,'identified':True,'confidence':'high','title':'BLUE LOCK 藍色監獄','volume':'37','authors':[],'publisher':'東立','warnings':[],'preview_pages':[]}))
            '''))
            source=(ROOT/'ComicOrganizer/ComicOrganizer.swift').read_text().replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source+=textwrap.dedent('''
            @main struct StopChecks {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<200 { if m.status.contains("2/3") { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(m.identifying && m.status.contains("2/3"))
                m.stopIdentifying()
                for _ in 0..<200 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && !m.identifying && m.seriesOptions.count == 3)
                precondition(m.title == "BLUE LOCK 藍色監獄" && m.sources[0].volume == "37")
                precondition(m.seriesOptions.filter { !$0.confident }.count == 2)
                print("PASS")
              }
            }
            ''')
            (d/'test.swift').write_text(source)
            r=subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache','-parse-as-library',str(d/'test.swift'),'-o',str(d/'test')],capture_output=True,text=True)
            self.assertEqual(r.returncode,0,r.stderr)
            r=subprocess.run([str(d/'test'),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertIn('PASS',r.stdout)

    def test_retry_with_password_regroups_from_verified_colophon(self):
        with tempfile.TemporaryDirectory(prefix='comic-copyright-retry-') as tmp:
            d=Path(tmp)
            rows=[{'name':name,'path':str(d/name),'volume':None,'kind':kind,'page_count':1,'error':None,'encrypted':False} for name,kind in [('B','zip'),('existing.rar','rar')]]
            payload=json.dumps({'ok':True,'sources':rows},ensure_ascii=False)
            (d/'comic_backend.py').write_text("import json,sys\nprint("+repr(payload)+" if sys.argv[1]=='scan' else json.dumps({'ok':True,'pages':[{'path':'/tmp/no-such-preview.png','label':'page'}]}))\n")
            (d/'comic_identify.py').write_text(textwrap.dedent('''\
                import sys,json,os
                if 'failed-recognition' in sys.argv:
                    print(json.dumps({'ok':False,'error':'無法讀取測試卷'}))
                    sys.exit(1)
                if os.path.basename(sys.argv[1]) == 'B' and '--password' not in sys.argv:
                    out={'ok':True,'identified':False,'confidence':'none','title':'','warnings':[]}
                else:
                    out={'ok':True,'identified':True,'confidence':'high','title':'BLUE LOCK 藍色監獄','volume':'37','authors':[],'publisher':'東立','warnings':[],'evidence_page':'page','preview_pages':[{'path':'/tmp/no-such-preview.png','label':'page'}]}
                print(json.dumps(out,ensure_ascii=False))
            '''))
            source=(ROOT/'ComicOrganizer/ComicOrganizer.swift').read_text().replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source+=textwrap.dedent('''
            @main struct RetryChecks {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<200 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.seriesOptions.count == 2 && m.title == "")
                precondition(m.sources[0].volume == "")
                m.sources[0].password = "example"; let item=m.sources[0]; m.recognize(item)
                for _ in 0..<200 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.seriesOptions.count == 1 && m.title == "BLUE LOCK 藍色監獄")
                precondition(m.sources.count == 2 && m.sources.first(where: { $0.name == "B" })?.volume == "37")
                precondition(m.sources.allSatisfy { !$0.chosen })
                let previousPreview = m.selectedSource
                let previousPaths = m.previewPaths
                let failing = m.sources.firstIndex { $0.id != previousPreview }!
                m.sources[failing].password = "failed-recognition"
                m.recognize(m.sources[failing])
                for _ in 0..<200 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(m.status.contains("無法讀取測試卷"))
                precondition(m.selectedSource == previousPreview && m.previewPaths == previousPaths)
                print("PASS")
              }
            }
            ''')
            (d/'test.swift').write_text(source)
            r=subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache','-parse-as-library',str(d/'test.swift'),'-o',str(d/'test')],capture_output=True,text=True)
            self.assertEqual(r.returncode,0,r.stderr)
            r=subprocess.run([str(d/'test'),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertIn('PASS',r.stdout)
