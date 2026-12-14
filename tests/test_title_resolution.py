"""Keep a full source title when OCR recognizes only its last wrapped line."""
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class TitleResolutionTests(unittest.TestCase):
    def test_title_fragments(self):
        source = (ROOT / 'ComicOrganizer/ComicOrganizer.swift').read_text()
        source = source.replace('@main struct ComicOrganizerApp:', 'struct ComicOrganizerApp:')
        source += r'''
@main struct TitleChecks {
    @MainActor static func main() {
        let full = "鄉下大叔成為劍聖～只是區區鄉下劍術師傅，成大器的弟子們卻不肯放過我～"
        precondition(ocrTitleIsFragment("成大器弟子們卻不肯放過我～", of: full))
        precondition(!ocrTitleIsFragment("黑執事", of: "黑執事"))
        precondition(!ocrTitleIsFragment("賢者之孫", of: "黑執事"))
        precondition(!ocrTitleIsFragment("獵人", of: "HUNTER×HUNTER"))
        precondition(!ocrTitleIsFragment("", of: full))
        print("title checks passed")
    }
}
'''
        with tempfile.TemporaryDirectory(prefix='comic-title-test-') as temp:
            swift = Path(temp) / 'check.swift'; binary = Path(temp) / 'check'
            swift.write_text(source)
            subprocess.run(['swiftc','-module-cache-path','/tmp/comic-swift-cache',
                            '-parse-as-library',str(swift),'-o',str(binary)],
                           check=True, capture_output=True, text=True)
            result = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
            self.assertIn('title checks passed', result.stdout)

if __name__ == '__main__':
    unittest.main()
