"""Verify filename fallback only after copyright-page checks complete."""
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class FilenameFallbackTests(unittest.TestCase):
    def test_fallback_exhaustion_and_evidence_priority(self):
        with tempfile.TemporaryDirectory(prefix='comic-fallback-gui-') as tmp:
            d = Path(tmp)
            entries = [
                {'name':'[BLUE LOCK][錯誤作者][東立][電子版]Vol.36.rar', 'volume':36, 'series':'BLUE LOCK', 'kind':'rar'},
                {'name':'B', 'volume':None, 'series':'', 'kind':'folder'},
                {'name':'364.2', 'volume':None, 'series':'數字系列', 'kind':'folder', 'chapter':'364.2', 'number_kind':'chapter'},
                {'name':'[錯誤推測][作者][東立]Vol.04.rar', 'volume':4, 'series':'錯誤推測', 'kind':'rar'},
            ]
            for entry in entries:
                entry.update(path=str(d/entry['name']),page_count=7,error=None,encrypted=False)
            scan = json.dumps({'ok':True,'sources':entries},ensure_ascii=False)
            (d/'comic_backend.py').write_text('import json\nprint('+repr(scan)+')\n')
            (d/'comic_identify.py').write_text(textwrap.dedent('''\
                import json,os,sys
                name=os.path.basename(sys.argv[1])
                if name == 'B':
                    result={'ok':True,'identified':True,'confidence':'high','title':'BLUE LOCK','volume':'37',
                            'authors':[{'role':'作者','name':'正確作者'}],'publisher':'青文','warnings':[],'preview_pages':[]}
                elif '錯誤推測' in name:
                    print(json.dumps({'ok':False,'error':'讀取失敗'},ensure_ascii=False)); sys.exit(1)
                else:
                    result={'ok':True,'identified':False,'confidence':'none','title':'','pages_checked':4,
                            'pages_available':4,'fallback_eligible':True,'warnings':[],'preview_pages':[]}
                print(json.dumps(result,ensure_ascii=False))
            '''))
            source=(ROOT/'ComicOrganizer/ComicOrganizer.swift').read_text().replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source += textwrap.dedent('''
            @main struct TestFallback {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<400 { if !m.busy { break }; try? await Task.sleep(nanoseconds: 50_000_000) }
                precondition(!m.busy && m.seriesOptions.count == 3)
                let main=m.seriesOptions.first { $0.title == "BLUE LOCK" }!
                m.switchSeries(main.id,autoRecognize:false)
                precondition(m.sources.count == 2 && m.sources.first(where: { $0.name.contains("36") })!.volume == "36")
                precondition(m.authors == "正確作者" && m.publisher == "青文")
                precondition(m.metadataWarnings.contains { $0.contains("檔名推測的作者") })
                precondition(m.metadataWarnings.contains { $0.contains("檔名或資料夾推測") })
                let chapters=m.seriesOptions.first { $0.title == "數字系列" }!
                precondition(chapters.inferred && !chapters.confident)
                m.switchSeries(chapters.id,autoRecognize:false)
                precondition(m.numberKind == "chapter" && m.sources[0].volume == "364.2")
                let broken=m.seriesOptions.first { $0.label.contains("錯誤推測") }!
                precondition(!broken.confident && !broken.inferred)
                m.switchSeries(broken.id,autoRecognize:false)
                precondition(m.title == "" && m.sources[0].volume == "")
                print("PASS")
              }
            }
            ''')
            (d/'test.swift').write_text(source)
            compiled=subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache','-parse-as-library',str(d/'test.swift'),'-o',str(d/'test')],capture_output=True,text=True)
            self.assertEqual(compiled.returncode,0,compiled.stderr)
            result=subprocess.run([str(d/'test'),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('PASS',result.stdout)

    def test_password_retry_uses_fallback_only_after_exhaustion(self):
        with tempfile.TemporaryDirectory(prefix='comic-fallback-retry-') as tmp:
            d = Path(tmp)
            name = '[作品][作者][東立][電子版]Vol.02.zip'
            row = {'name':name, 'path':str(d/name), 'volume':2, 'series':'作品', 'kind':'zip',
                   'page_count':7, 'error':None, 'encrypted':True}
            payload = json.dumps({'ok':True,'sources':[row]}, ensure_ascii=False)
            (d/'comic_backend.py').write_text("import json,sys\nprint("+repr(payload)+" if sys.argv[1]=='scan' else json.dumps({'ok':True,'pages':[{'path':'/tmp/no-such-preview.png','label':'page'}]}))\n")
            (d/'comic_identify.py').write_text("import json\nprint(json.dumps({'ok':True,'identified':False,'confidence':'none','title':'','pages_checked':4,'pages_available':4,'fallback_eligible':True,'warnings':[],'preview_pages':[{'path':'/tmp/no-such-preview.png','label':'page'}]}))\n")
            source=(ROOT/'ComicOrganizer/ComicOrganizer.swift').read_text().replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source += textwrap.dedent('''
            @main struct RetryFallback {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<400 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.title == "" && m.sources[0].volume == "")
                m.sources[0].password = "password"; m.recognize(m.sources[0])
                for _ in 0..<400 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.title == "作品" && m.authors == "作者" && m.publisher == "東立")
                precondition(m.sources[0].volume == "2" && m.seriesOptions[0].inferred)
                precondition(m.metadataWarnings.contains { $0.contains("推測") })
                print("PASS")
              }
            }
            ''')
            (d/'test.swift').write_text(source)
            compiled=subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache','-parse-as-library',str(d/'test.swift'),'-o',str(d/'test')],capture_output=True,text=True)
            self.assertEqual(compiled.returncode,0,compiled.stderr)
            result=subprocess.run([str(d/'test'),str(d)],capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('PASS',result.stdout)

if __name__ == '__main__': unittest.main()
