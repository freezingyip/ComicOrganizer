import AppKit
import CoreText
import ImageIO
import UniformTypeIdentifiers

struct Block: Decodable {
    let text: String?
    let image: String?
}

struct RenderError: LocalizedError {
    let errorDescription: String?

    init(_ message: String) {
        errorDescription = message
    }
}

enum Content {
    case text(CTFrame)
    case image(CGImage, CGSize)
}

func render(_ blocks: [Block], to output: URL) throws {
    let width = 1200
    let margin = 86.0
    let contentWidth = CGFloat(width) - margin * 2
    let maxHeight = 18_000.0
    var height = margin * 2
    var layout: [(Content, CGFloat)] = []
    let paragraph = NSMutableParagraphStyle()
    paragraph.lineSpacing = 10
    paragraph.paragraphSpacing = 14
    paragraph.lineBreakMode = .byCharWrapping
    let attrs: [NSAttributedString.Key: Any] = [
        .font: NSFont.systemFont(ofSize: 46),
        .paragraphStyle: paragraph,
        .foregroundColor: NSColor.black,
    ]

    for block in blocks {
        if let text = block.text, !text.isEmpty {
            let attributed = NSAttributedString(string: text, attributes: attrs)
            let framesetter = CTFramesetterCreateWithAttributedString(attributed)
            let measured = CTFramesetterSuggestFrameSizeWithConstraints(
                framesetter, CFRange(), nil, CGSize(width: contentWidth, height: .greatestFiniteMagnitude), nil
            )
            let blockHeight = ceil(measured.height) + 18
            guard blockHeight.isFinite, height + blockHeight <= maxHeight else {
                throw RenderError("文字閱讀頁過長，無法在單張圖片完整保留所有內容。")
            }
            let frame = CTFramesetterCreateFrame(
                framesetter, CFRange(), CGPath(rect: CGRect(x: 0, y: 0, width: contentWidth, height: blockHeight), transform: nil), nil
            )
            guard CTFrameGetVisibleStringRange(frame).length == attributed.length else {
                throw RenderError("文字閱讀頁無法完整排版。")
            }
            layout.append((.text(frame), blockHeight))
            height += blockHeight
        } else if let path = block.image {
            let options = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 3000,
            ] as CFDictionary
            guard let imageSource = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
                  let image = CGImageSourceCreateThumbnailAtIndex(imageSource, 0, options) else {
                throw RenderError("無法解碼文字閱讀頁中的插圖。")
            }
            let displayWidth = min(CGFloat(image.width), contentWidth)
            let size = CGSize(width: displayWidth, height: ceil(displayWidth * CGFloat(image.height) / CGFloat(image.width)))
            let blockHeight = size.height + 30
            guard height + blockHeight <= maxHeight else {
                throw RenderError("文字及插圖合併後過長，無法完整保留所有內容。")
            }
            layout.append((.image(image, size), blockHeight))
            height += blockHeight
        }
    }
    guard !layout.isEmpty else { throw RenderError("找不到可轉圖的文字或插圖。") }
    let canvasHeight = Int(max(880, ceil(height)))
    guard let context = CGContext(data: nil, width: width, height: canvasHeight, bitsPerComponent: 8,
                                  bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
        throw RenderError("無法建立轉圖畫布。")
    }
    context.setFillColor(NSColor.white.cgColor)
    context.fill(CGRect(x: 0, y: 0, width: width, height: canvasHeight))
    context.interpolationQuality = .high
    var y = CGFloat(canvasHeight) - margin
    for (block, blockHeight) in layout {
        y -= blockHeight
        switch block {
        case let .text(frame):
            context.saveGState()
            context.translateBy(x: margin, y: y)
            context.textMatrix = .identity
            CTFrameDraw(frame, context)
            context.restoreGState()
        case let .image(image, size):
            context.draw(image, in: CGRect(x: (CGFloat(width) - size.width) / 2, y: y + 30,
                                           width: size.width, height: size.height))
        }
    }
    guard let image = context.makeImage(),
          let destination = CGImageDestinationCreateWithURL(output as CFURL, UTType.png.identifier as CFString, 1, nil) else {
        throw RenderError("無法建立文字閱讀頁的 PNG。")
    }
    CGImageDestinationAddImage(destination, image, nil)
    guard CGImageDestinationFinalize(destination) else { throw RenderError("無法寫入文字閱讀頁的 PNG。") }
}

do {
    guard CommandLine.arguments.count == 3 else { throw RenderError("用法：epub_render description.json page.png") }
    let input = URL(fileURLWithPath: CommandLine.arguments[1])
    let output = URL(fileURLWithPath: CommandLine.arguments[2])
    let blocks = try JSONDecoder().decode([Block].self, from: Data(contentsOf: input))
    try render(blocks, to: output)
} catch {
    FileHandle.standardError.write(Data((error.localizedDescription + "\n").utf8))
    exit(1)
}
