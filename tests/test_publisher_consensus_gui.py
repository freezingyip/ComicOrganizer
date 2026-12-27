"""Publisher conflicts remain visible when sources are retried or regrouped."""
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class PublisherConsensusTests(unittest.TestCase):
    def test_retry_move_merge_and_manual_override(self):
        with tempfile.TemporaryDirectory(prefix='comic-publisher-gui-') as tmp:
            d = Path(tmp)
            (d / 'comic_identify.py').write_text(textwrap.dedent('''\
                import json
                print(json.dumps({'ok':True,'identified':True,'confidence':'high','title':'作品',
                    'volume':'1','publisher':'東立','credits_verified':True,
                    'warnings':[],'preview_pages':[],'evidence_text':'版權頁'}))
            '''))
            swift = (ROOT / 'ComicOrganizer/ComicOrganizer.swift').read_text().replace(
                '@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:').replace(
                'private var seriesStates:', 'var seriesStates:')
            swift += textwrap.dedent('''
                @main struct PublisherConsensusTest {
                    @MainActor static func idle(_ m: Model) async {
                        for _ in 0..<400 {
                            if !m.busy { return }
                            try? await Task.sleep(nanoseconds: 50_000_000)
                        }
                        preconditionFailure("recognition timed out")
                    }
                    static func item(_ number: String, _ publisher: String) -> Source {
                        var s = Source(path: "/tmp/source-" + number, name: "source-" + number,
                                       kind: "zip", volume: number, count: 1, error: nil, encrypted: false)
                        s.identifiedTitle = "作品"; s.identifiedPublisher = publisher
                        return s
                    }
                    @MainActor static func model(_ first: Source, _ second: Source) -> Model {
                        let m = Model(); let key = "series:" + copyrightSeriesKey("作品") + ":volume"
                        var state = SeriesState(); state.title = "作品"; state.sources = [first,second]
                        m.seriesOptions = [SeriesOption(id:key,label:"作品",confident:true,title:"作品")]
                        m.seriesStates = [key:state]; m.switchSeries(key,autoRecognize:false)
                        return m
                    }
                    @MainActor static func conflict(_ m: Model) -> Bool {
                        m.metadataWarnings.contains { $0.contains("出版社辨識結果不一致") && $0.contains("東立") && $0.contains("青文") && $0.contains("Vol.1") && $0.contains("Vol.2") }
                    }
                    @MainActor static func main() async {
                        let one = item("1", "東立"), two = item("2", "青文")
                        let retry = model(one,two)
                        retry.recognize(retry.sources[0]); await idle(retry)
                        precondition(retry.publisher.isEmpty && conflict(retry), "retry must retain conflict")
                        retry.publisher = "手動出版社"; retry.publisherEdited = true
                        retry.recognize(retry.sources[0]); await idle(retry)
                        precondition(retry.publisher == "手動出版社" && conflict(retry), "manual value must survive retry")
                        let moving = model(one,two)
                        var destination = SeriesState(); destination.title = "另一組"; destination.publisher = "手動出版社"; destination.publisherEdited = true
                        moving.seriesOptions.append(SeriesOption(id:"dest",label:"另一組",confident:false))
                        moving.seriesStates["dest"] = destination
                        moving.moveSource(two, to:"dest")
                        precondition(moving.publisher == "手動出版社")
                        let old = moving.seriesStates.values.first { $0.sources.contains(where: { $0.id == one.id }) }!
                        precondition(old.publisher == "東立")
                        moving.mergeCurrentSeries(to: moving.seriesOptions.first { $0.id != "dest" }!.id)
                        precondition(moving.publisher.isEmpty && conflict(moving), "merge must detect conflict")
                        let unknown = model(one,two)
                        unknown.sources = [one]; unknown.publisher = "東立"
                        var unconfirmed = SeriesState(); unconfirmed.sources = [two]
                        unknown.seriesStates["unknown:2"] = unconfirmed
                        unknown.seriesOptions.append(SeriesOption(id:"unknown:2",label:"未確認",confident:false))
                        unknown.mergeUnknownSources()
                        precondition(unknown.publisher.isEmpty && conflict(unknown), "unknown merge must detect conflict")
                        print("PASS")
                    }
                }
            ''')
            (d / 'test.swift').write_text(swift)
            result = subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache',
                '-parse-as-library',str(d/'test.swift'),'-o',str(d/'test')],capture_output=True,text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(d/'test')],cwd=d,capture_output=True,text=True,timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('PASS',result.stdout)

if __name__ == '__main__': unittest.main()
