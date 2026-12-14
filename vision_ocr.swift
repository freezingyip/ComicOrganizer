import Foundation
import Vision
import ImageIO

// A tiny local-only Vision OCR helper. JSON input/output is used instead of
// printing recognized book text to the terminal.
struct Line: Encodable {
    let text: String
    let confidence: Float
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}
struct Pass: Encodable { let language: String; let lines: [Line]; let error: String? }
struct Page: Encodable { let path: String; let passes: [Pass] }

func recognize(_ url: URL, language: String) -> Pass {
    do {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            return Pass(language: language, lines: [], error: "無法讀取圖片")
        }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        // Names and titles are often proper nouns. Chinese correction is not
        // supported and applying Japanese correction can alter those names.
        request.usesLanguageCorrection = false
        let supported = try request.supportedRecognitionLanguages()
        guard supported.contains(language) else {
            return Pass(language: language, lines: [], error: "此 macOS 版本不支援 \(language)")
        }
        request.recognitionLanguages = [language] + (supported.contains("en-US") ? ["en-US"] : [])
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        try handler.perform([request])
        let lines = (request.results ?? []).compactMap { observation -> Line? in
            guard let candidate = observation.topCandidates(1).first else { return nil }
            let rect = observation.boundingBox
            return Line(text: candidate.string, confidence: candidate.confidence,
                        x: rect.origin.x, y: rect.origin.y,
                        width: rect.width, height: rect.height)
        }.sorted { a, b in
            // Vision coordinates have their origin at the bottom left.
            if abs(a.y - b.y) > 0.012 { return a.y > b.y }
            return a.x < b.x
        }
        return Pass(language: language, lines: lines, error: nil)
    } catch {
        return Pass(language: language, lines: [], error: error.localizedDescription)
    }
}

let args = Array(CommandLine.arguments.dropFirst())
if args.isEmpty {
    FileHandle.standardError.write(Data("Usage: vision_ocr IMAGE...\n".utf8))
    exit(2)
}
let pages = args.map { path -> Page in
    let url = URL(fileURLWithPath: path)
    return Page(path: path, passes: [recognize(url, language: "zh-Hant"), recognize(url, language: "ja-JP")])
}
do {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    FileHandle.standardOutput.write(try encoder.encode(pages))
} catch {
    FileHandle.standardError.write(Data("OCR output error: \(error)\n".utf8))
    exit(1)
}
