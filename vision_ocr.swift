import Foundation
import Vision
import ImageIO
import CoreGraphics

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

func recognize(_ image: CGImage, language: String) -> Pass {
    do {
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

var args = Array(CommandLine.arguments.dropFirst())
var creditRegion: CGRect?
if args.first == "--credit-region" {
    let bounds = args.dropFirst().prefix(4).compactMap(Double.init)
    guard args.count == 6, bounds.count == 4, bounds.allSatisfy({ $0.isFinite }),
          bounds[0] >= 0, bounds[1] >= 0, bounds[2] > 0, bounds[3] > 0,
          bounds[0] + bounds[2] <= 1.000001, bounds[1] + bounds[3] <= 1.000001 else { exit(2) }
    creditRegion = CGRect(x: bounds[0], y: bounds[1], width: bounds[2], height: bounds[3])
    args.removeFirst(5)
}
if args.isEmpty {
    FileHandle.standardError.write(Data("Usage: vision_ocr IMAGE...\n".utf8))
    exit(2)
}

func enlargedRegion(_ region: CGRect, from image: CGImage) -> CGImage? {
    // Vision uses a bottom-left origin and CGImage cropping uses top-left.
    let rect = CGRect(x: region.minX * CGFloat(image.width),
                      y: (1 - region.maxY) * CGFloat(image.height),
                      width: region.width * CGFloat(image.width),
                      height: region.height * CGFloat(image.height)).integral
    guard let crop = image.cropping(to: rect),
          let canvas = CGContext(data: nil, width: crop.width * 2, height: crop.height * 2,
                                 bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                 bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
    canvas.interpolationQuality = .high
    canvas.draw(crop, in: CGRect(x: 0, y: 0, width: canvas.width, height: canvas.height))
    return canvas.makeImage()
}

let pages = args.map { path -> Page in
    let url = URL(fileURLWithPath: path)
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        return Page(path: path, passes: [Pass(language: "zh-Hant", lines: [], error: "無法讀取圖片")])
    }
    if let region = creditRegion {
        guard let enlarged = enlargedRegion(region, from: image) else {
            return Page(path: path, passes: [Pass(language: "zh-Hant", lines: [], error: "無法擷取署名區")])
        }
        return Page(path: path, passes: [recognize(enlarged, language: "zh-Hant")])
    }
    return Page(path: path, passes: [recognize(image, language: "zh-Hant"), recognize(image, language: "ja-JP")])
}
do {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    FileHandle.standardOutput.write(try encoder.encode(pages))
} catch {
    FileHandle.standardError.write(Data("OCR output error: \(error)\n".utf8))
    exit(1)
}
