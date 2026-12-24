import AppKit
import CoreText
import ImageIO
import PDFKit

/// A paginated, searchable transcript. Never load a web page or resolve remote URLs.
@MainActor
final class TranscriptPDF {
    private struct Block: Decodable {
        let kind: String
        let text: String
        let source: String?
        let legend: String?
    }

    private var paper = CGRect(x: 0, y: 0, width: 612, height: 792)
    private let margin: CGFloat = 42
    private var y: CGFloat = 0
    private var number = 0
    private var width: CGFloat { paper.width - 2 * margin }

    private func newPage(_ context: CGContext) {
        if number > 0 { context.endPDFPage() }
        context.beginPDFPage(nil)
        number += 1
        y = paper.height - margin
        let label = NSAttributedString(string: "\(number)", attributes: [
            .font: NSFont.systemFont(ofSize: 9), .foregroundColor: NSColor.darkGray
        ])
        context.textPosition = CGPoint(x: paper.width - margin - 12, y: 22)
        CTLineDraw(CTLineCreateWithAttributedString(label), context)
    }

    private func drawText(_ block: Block, in context: CGContext) throws {
        let heading = ["h1", "h2", "h3", "h4", "summary"].contains(block.kind)
        let small = ["meta", "tr", "pre"].contains(block.kind)
        let style = NSMutableParagraphStyle()
        style.lineSpacing = 2
        let font: NSFont
        if heading {
            font = .boldSystemFont(ofSize: block.kind == "h1" ? 21 : 14)
        } else if block.kind == "pre" {
            font = .monospacedSystemFont(ofSize: 9.5, weight: .regular)
        } else {
            font = .systemFont(ofSize: small ? 9.5 : 11.5)
        }
        let ink = NSColor(srgbRed: 0.09, green: 0.26, blue: 0.45, alpha: 1)
        let text = NSMutableAttributedString(string: block.text, attributes: [
            .font: font, .paragraphStyle: style, .foregroundColor: heading ? ink : (small ? NSColor.darkGray : NSColor.black)
        ])
        var remaining = NSRange(location: 0, length: text.length)
        for hex in block.legend?.split(separator: ",") ?? [] {
            let dot = (block.text as NSString).range(of: "●", range: remaining)
            guard dot.location != NSNotFound, let rgb = Int(hex, radix: 16) else { break }
            let color = NSColor(srgbRed: CGFloat(rgb >> 16) / 255, green: CGFloat(rgb >> 8 & 255) / 255,
                                blue: CGFloat(rgb & 255) / 255, alpha: 1)
            text.addAttribute(.foregroundColor, value: color, range: dot)
            remaining = NSRange(location: NSMaxRange(dot), length: text.length - NSMaxRange(dot))
        }
        let setter = CTFramesetterCreateWithAttributedString(text)
        if heading { y -= 6 }
        if y < margin + (heading ? 82 : 21) { newPage(context) }
        var start = 0
        while start < text.length {
            try Task.checkCancellation()
            let box = CGRect(x: margin, y: margin, width: width, height: y - margin)
            let frame = CTFramesetterCreateFrame(setter, CFRange(location: start, length: 0), CGPath(rect: box, transform: nil), nil)
            let count = CTFrameGetVisibleStringRange(frame).length
            let lines = CFArrayGetCount(CTFrameGetLines(frame))
            guard count > 0, lines > 0 else {
                if y == paper.height - margin { throw CocoaError(.fileWriteUnknown) }
                newPage(context)
                continue
            }
            CTFrameDraw(frame, context)
            var last = CGPoint.zero
            CTFrameGetLineOrigins(frame, CFRange(location: lines - 1, length: 1), &last)
            y = margin + last.y + font.descender - (block.kind == "meta" ? 3 : 7)
            start += count
            if start < text.length { newPage(context) }
        }
    }

    private func drawImage(_ source: String, root: URL, in context: CGContext) -> Bool {
        let data: Data
        if source.hasPrefix("data:image/"), let comma = source.firstIndex(of: ","),
           source[..<comma].hasSuffix(";base64"), let bytes = Data(base64Encoded: String(source[source.index(after: comma)...])) {
            data = bytes
        } else {
            guard let path = source.removingPercentEncoding, !path.hasPrefix("/"), !path.contains(":"),
                  !path.split(separator: "/").contains("..") else { return false }
            let file = root.appendingPathComponent(path).resolvingSymlinksInPath()
            guard file.path.hasPrefix(root.path + "/"), let bytes = try? Data(contentsOf: file, options: .mappedIfSafe) else { return false }
            data = bytes
        }
        let options = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                       kCGImageSourceCreateThumbnailWithTransform: true,
                       kCGImageSourceThumbnailMaxPixelSize: 1400] as CFDictionary
        let image: CGImage
        if source.hasPrefix("data:image/svg+xml;base64,"), let drawing = NSImage(data: data),
           drawing.size.width > 0, drawing.size.height > 0, max(drawing.size.width, drawing.size.height) <= 4096,
           let bitmap = drawing.cgImage(forProposedRect: nil, context: nil, hints: nil) {
            image = bitmap
        } else if let images = CGImageSourceCreateWithData(data as CFData, nil),
                  let bitmap = CGImageSourceCreateThumbnailAtIndex(images, 0, options) {
            image = bitmap
        } else { return false }
        let w = CGFloat(image.width), h = CGFloat(image.height)
        let scale = min(1, width / w, 310 / h)
        if y < margin + h * scale + 24 { newPage(context) }
        y -= h * scale
        context.draw(image, in: CGRect(x: margin, y: y, width: w * scale, height: h * scale))
        y -= 8
        return true
    }

    func save(html: URL, blocks: URL) async throws {
        let root = html.deletingLastPathComponent()
        guard html.isFileURL, html.pathExtension == "html", root.lastPathComponent == "result",
              root.deletingLastPathComponent().lastPathComponent.hasPrefix(".extract-chat-"),
              blocks.deletingLastPathComponent() == root, blocks.pathExtension == "json",
              blocks.resolvingSymlinksInPath() == blocks, html.resolvingSymlinksInPath() == html else {
            throw CocoaError(.fileReadNoPermission)
        }
        let items = try JSONDecoder().decode([Block].self, from: Data(contentsOf: blocks))
        let output = html.deletingPathExtension().appendingPathExtension("pdf")
        guard !items.isEmpty, let context = CGContext(output as CFURL, mediaBox: &paper, nil) else {
            throw CocoaError(.fileWriteUnknown)
        }
        newPage(context)
        for (index, item) in items.enumerated() {
            if index.isMultiple(of: 16) { await Task.yield() }
            try Task.checkCancellation()
            if let source = item.source, drawImage(source, root: root, in: context) { continue }
            try drawText(item, in: context)
        }
        context.endPDFPage()
        context.closePDF()
        guard let document = PDFDocument(url: output), document.pageCount == number else {
            throw CocoaError(.fileWriteUnknown)
        }
    }
}
