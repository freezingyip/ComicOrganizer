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
            (d/'comic_identify.py').write_text("import json\nprint(json.dumps({'ok':True,'identified':False,'confidence':'none','title':'','pages_checked':4,'pages_available':4,'page_count':7,'fallback_eligible':True,'warnings':[],'preview_pages':[{'path':'/tmp/no-such-preview.png','label':'page'}]}))\n")
            source=(ROOT/'ComicOrganizer/ComicOrganizer.swift').read_text().replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source += textwrap.dedent('''
            @main struct RetryFallback {
              @MainActor static func main() async {
                let m=Model(); m.scan(CommandLine.arguments[1])
                for _ in 0..<400 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.title == "" && m.sources[0].volume == "2" && m.sources[0].encrypted)
                m.sources[0].password = "password"; m.recognize(m.sources[0])
                for _ in 0..<400 { if !m.busy { break }; try? await Task.sleep(nanoseconds:50_000_000) }
                precondition(!m.busy && m.title == "作品" && m.authors == "作者" && m.publisher == "東立")
                precondition(m.sources[0].volume == "2" && !m.sources[0].encrypted && m.seriesOptions[0].inferred)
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

    def test_independent_colophon_credits_survive_unconfirmed_title_and_retry(self):
        with tempfile.TemporaryDirectory(prefix='comic-credits-without-title-') as tmp:
            d = Path(tmp)
            names = ['[作品甲][檔名作者][東立]Vol.01.zip', '未確認來源.zip']
            rows = [dict(name=name, path=str(d / name), volume=i, series='作品甲' if i == 1 else '',
                         kind='zip', page_count=4, error=None, encrypted=i == 2)
                    for i, name in enumerate(names, 1)]
            payload = json.dumps({'ok': True, 'sources': rows}, ensure_ascii=False)
            (d / 'comic_backend.py').write_text(f'print({payload!r})\n')
            (d / 'comic_identify.py').write_text(textwrap.dedent('''\
                import json, pathlib, sys
                name = pathlib.Path(sys.argv[1]).name
                new = '未確認' in name
                print(json.dumps({
                    'ok': True, 'identified': False, 'confidence': 'uncertain',
                    'title': '', 'volume': None, 'credits_verified': True,
                    'authors': [{'role': '原作', 'name': '獨立署名' if new else '版權頁作者'}],
                    'publisher': '尖端', 'fallback_eligible': True,
                    'pages_checked': 4, 'pages_available': 4,
                    'warnings': ['系列尚待確認'],
                    'evidence_path': '/tmp/colophon.png',
                    'preview_pages': [{'path': '/tmp/sample.png', 'label': 'preview'},
                                      {'path': '/tmp/colophon.png', 'label': 'copyright'},
                                      {'path': '/tmp/end.png', 'label': 'last'}],
                }))
            '''))
            source = (ROOT / 'ComicOrganizer/ComicOrganizer.swift').read_text().replace(
                '@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
            source += textwrap.dedent('''
                @main struct CreditsWithoutTitle {
                    @MainActor static func idle(_ model: Model) async {
                        for _ in 0..<400 {
                            if !model.busy { return }
                            try? await Task.sleep(nanoseconds: 50_000_000)
                        }
                        preconditionFailure("Timed out")
                    }
                    @MainActor static func main() async {
                        let m = Model(); m.scan(CommandLine.arguments[1]); await idle(m)
                        precondition(m.seriesOptions.count == 2)
                        precondition(m.seriesOptions.contains { $0.title == "作品甲" && $0.inferred && !$0.confident })
                        precondition(m.title == "作品甲" && m.authors == "版權頁作者" && m.publisher == "尖端")
                        precondition(m.previewPaths[m.previewIndex] == "/tmp/colophon.png")
                        precondition(m.sources[0].identifiedTitle.isEmpty && m.sources[0].volume == "1")
                        m.authors = "我的作者"; m.authorsEdited = true
                        m.publisher = "我的出版社"; m.publisherEdited = true
                        m.recognize(m.sources[0]); await idle(m)
                        precondition(m.authors == "我的作者" && m.publisher == "我的出版社")
                        let unknown = m.seriesOptions.first { !$0.inferred && !$0.confident }!
                        m.switchSeries(unknown.id, autoRecognize: false)
                        m.sources[0].password = "password"
                        m.recognize(m.sources[0]); await idle(m)
                        precondition(m.selectedSeries == unknown.id)
                        precondition(m.title.isEmpty && m.sources[0].volume == "2")
                        precondition(m.authors == "獨立署名" && m.publisher == "尖端")
                        precondition(m.previewPaths[m.previewIndex] == "/tmp/colophon.png")
                        print("PASS")
                    }
                }
            ''')
            (d / 'test.swift').write_text(source)
            compiled = subprocess.run(
                ['swiftc', '-module-cache-path', '/tmp/comic-swift-cache', '-parse-as-library', str(d / 'test.swift'), '-o', str(d / 'test')],
                capture_output=True, text=True)
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run([str(d / 'test'), str(d)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('PASS', result.stdout)

if __name__ == '__main__': unittest.main()
