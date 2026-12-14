import Foundation
import AppKit
import PDFKit
import Vision
import ImageIO
import UniformTypeIdentifiers
import CoreImage

struct Line: Encodable {
    let text: String
    let x: CGFloat
    let y: CGFloat
    let width: CGFloat
    let height: CGFloat
    let titleCell: Bool?

    init(_ text: String, _ box: CGRect, titleCell: Bool? = nil) {
        self.text = text
        self.titleCell = titleCell
        (x, y, width, height) = (box.minX, box.minY, box.width, box.height)
    }
}

struct SessionReply: Encodable {
    let status: Int32
    let lines: [Line]
}

struct LookupPage: Encodable {
    var text: [Line] = []
    var ocr: [Line] = []
    var incomplete = false
}

func readTitleCell(in image: CGImage, lines: [Line], request: VNRecognizeTextRequest) -> [Line] {
    func label(_ line: Line) -> String { line.text.filter { !$0.isWhitespace } }

    let projectLabels = ["工程名称", "项目名称", "兴建单位", "建设单位"]
    guard let project = projectLabels.lazy.compactMap({ key in
        lines.first { label($0).hasPrefix(key) && $0.y < 0.75 }
    }).first else { return [] }
    let columnLabels = ["设计号", "设计编号", "图别", "图号", "日期"]
    let column = lines.filter {
        columnLabels.contains(label($0)) && $0.x - project.x > 0.10 && $0.x - project.x < 0.55
            && $0.y < project.y && project.y - $0.y < 0.35
    }
    guard let anchor = column.max(by: { $0.y < $1.y }) else { return [] }
    let corroborated = lines.contains {
        $0.x > anchor.x && abs($0.y - anchor.y) < 0.08
            && label($0).range(of: #"[A-Z]*20\d{2}[-–—]\d+"#, options: .regularExpression) != nil
    }
    guard column.count >= 2 || corroborated else { return [] }
    let titleLabel = lines.first {
        ["图名", "图纸名称", "图纸内容"].contains(label($0)) && project.x - 0.03 <= $0.x
            && $0.x < anchor.x && $0.y < project.y
    }
    let left = max(0, (titleLabel.map { $0.x + $0.width + 0.003 }) ?? (project.x - 0.012))
    let right = anchor.x - 0.012
    let lower = max(0.02, titleLabel.map { $0.y - $0.height * 0.63 } ?? (anchor.y - 0.19))
    let top = min(project.y - 0.008, titleLabel.map { $0.y + $0.height * 1.4 } ?? (anchor.y + 0.055))
    guard right > left, top > lower else { return [] }
    let w = CGFloat(image.width), h = CGFloat(image.height)
    let region = CGRect(x: left * w, y: (1 - top) * h,
                        width: (right - left) * w, height: (top - lower) * h).integral
    guard let detail = image.cropping(to: region),
          let enlarged = CGContext(data: nil, width: detail.width * 3, height: detail.height * 3,
              bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return [] }
    let bounds = CGRect(x: 0, y: 0, width: enlarged.width, height: enlarged.height)
    enlarged.setFillColor(CGColor(gray: 1, alpha: 1))
    enlarged.fill(bounds)
    enlarged.draw(detail, in: bounds)
    guard let crop = enlarged.makeImage(),
          (try? VNImageRequestHandler(cgImage: crop).perform([request])) != nil else { return [] }
    return (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first, candidate.confidence >= 0.52 else { return nil }
        return Line(candidate.string, observation.boundingBox, titleCell: true)
    }
}

func readBilingualTitleCell(in image: CGImage, lines: [Line], request: VNRecognizeTextRequest, ciContext: CIContext) -> [Line] {
    func label(_ line: Line) -> String { line.text.filter { !$0.isWhitespace }.uppercased() }

    guard let title = lines.first(where: { ["图纸内容", "图纸名称", "图纸名", "图名"].contains(label($0)) }),
          let english = lines.first(where: {
              label($0) == "TITLE" && abs($0.x - title.x) < title.width * 0.5
                  && 0 < title.y - $0.y && title.y - $0.y < title.height * 2
          }) else { return [] }
    let left = max(title.x + title.width, english.x + english.width) + 0.004
    let right = min(0.995, left + max(title.width * 4.2, 0.19))
    let bottom = max(0, english.y - english.height * 0.7)
    let top = min(1, title.y + title.height * 1.25)
    let w = CGFloat(image.width), h = CGFloat(image.height)
    let box = CGRect(x: left * w, y: (1 - top) * h,
                     width: (right - left) * w, height: (top - bottom) * h).integral
    guard box.width > 0, box.height > 0, let detail = image.cropping(to: box) else { return [] }
    let zoomed = CIImage(cgImage: detail)
        .applyingFilter("CIColorControls", parameters: [kCIInputSaturationKey: 0, kCIInputContrastKey: 2.4])
        .transformed(by: CGAffineTransform(scaleX: 2, y: 2))
    guard let crop = ciContext.createCGImage(zoomed, from: zoomed.extent),
          (try? VNImageRequestHandler(cgImage: crop).perform([request])) != nil else { return [] }
    return (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first, candidate.confidence >= 0.48 else { return nil }
        return Line(candidate.string, observation.boundingBox, titleCell: true)
    }
}

final class PageProcessor {
    let page: PDFPage
    let bounds: CGRect
    let width: CGFloat
    let height: CGFloat
    private let ciContext = CIContext()
    private var baseRendered: CGImage?
    private var pageRendered: CGImage?
    private var rotatedLeft: CGImage?
    private var rotatedRight: CGImage?

    init?(page: PDFPage) {
        let bounds = page.bounds(for: .cropBox)
        guard bounds.width > 0 && bounds.height > 0 else { return nil }
        self.page = page
        self.bounds = bounds
        let rotated = page.rotation % 180 != 0
        self.width = rotated ? bounds.height : bounds.width
        self.height = rotated ? bounds.width : bounds.height
    }

    private func cropRect(for mode: String) -> CGRect {
        switch mode {
        case "portrait-left-title", "portrait-right-title", "vision-left-title", "vision-right-title":
            return CGRect(x: 0.925, y: 0.032, width: 0.074, height: 0.071)
        case "sheet-column", "vision-column": return CGRect(x: 0.918, y: 0.008, width: 0.08, height: 0.24)
        case "catalog-header": return CGRect(x: 0.026, y: 0.63, width: 0.90, height: 0.365)
        case "vision-title": return CGRect(x: 0.76, y: 0.028, width: 0.228, height: 0.18)
        case "vision-corner", "vision-right": return CGRect(x: 0.69, y: 0.015, width: 0.30, height: 0.28)
        case "vision-heading": return CGRect(x: 0.18, y: 0.79, width: 0.64, height: 0.19)
        case "notice-header", "vision-notice": return CGRect(x: 0.05, y: 0.70, width: 0.90, height: 0.28)
        case "corner": return CGRect(x: 0.66, y: 0, width: 0.34, height: 0.28)
        case "bottom": return CGRect(x: 0.20, y: 0, width: 0.80, height: 0.24)
        case "heading": return CGRect(x: 0.16, y: 0.77, width: 0.64, height: 0.23)
        case "caption": return CGRect(x: 0.16, y: 0.03, width: 0.64, height: 0.48)
        case "right-detail": return CGRect(x: 0.70, y: 0.18, width: 0.30, height: 0.60)
        case "title-bottom": return CGRect(x: 0.81, y: 0, width: 0.19, height: 0.24)
        case "page": return CGRect(x: 0, y: 0, width: 1, height: 1)
        default: return CGRect(x: 0.68, y: 0, width: 0.32, height: 1)
        }
    }

    private func renderBitmap(forPageMode: Bool, detailSize: CGFloat = 7200) -> CGImage? {
        if forPageMode {
            if let cached = pageRendered { return cached }
        } else {
            if let cached = baseRendered { return cached }
        }
        let targetMax: CGFloat = forPageMode ? 2600 : detailSize
        let scale = min(5, targetMax / max(width, height))
        let thumbnail = page.thumbnail(of: CGSize(width: width * scale, height: height * scale), for: .cropBox)
        guard let rendered = thumbnail.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return nil }
        if forPageMode {
            pageRendered = rendered
        } else {
            baseRendered = rendered
        }
        return rendered
    }

    private func orientedBitmap(from rendered: CGImage, right: Bool) -> CGImage? {
        if right, let cached = rotatedRight { return cached }
        if !right, let cached = rotatedLeft { return cached }
        let turned = CIImage(cgImage: rendered).oriented(right ? .right : .left)
        guard let upright = ciContext.createCGImage(turned, from: turned.extent) else { return nil }
        if right {
            rotatedRight = upright
        } else {
            rotatedLeft = upright
        }
        return upright
    }

    // Coordinates are fractions of the visible page, measured from the bottom left.
    func lookup() -> LookupPage {
        var result = LookupPage()
        if page.rotation == 0 {
            for selection in page.selection(for: bounds)?.selectionsByLine() ?? [] {
                guard let text = selection.string, !text.isEmpty else { continue }
                let box = selection.bounds(for: page).intersection(bounds)
                guard !box.isEmpty else { continue }
                result.text.append(Line(text, CGRect(x: (box.minX - bounds.minX) / width,
                    y: (box.minY - bounds.minY) / height, width: box.width / width, height: box.height / height)))
            }
        }
        guard let full = renderBitmap(forPageMode: false, detailSize: 7600) else {
            result.incomplete = true
            return result
        }
        // CAD drawings often encode labels as strokes, even when a text layer exists.
        let w = CGFloat(full.width), h = CGFloat(full.height)
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.recognitionLanguages = ["zh-Hans", "en-US"]
        request.usesLanguageCorrection = true
        for y in stride(from: 0, to: full.height, by: 1500) {
            for x in stride(from: 0, to: full.width, by: 1500) {
                autoreleasepool {
                    let area = CGRect(x: x, y: y, width: 1740, height: 1740)
                        .intersection(CGRect(x: 0, y: 0, width: w, height: h))
                    if (x > 0 && area.width <= 240) || (y > 0 && area.height <= 240) { return }
                    guard let tile = full.cropping(to: area),
                          (try? VNImageRequestHandler(cgImage: tile).perform([request])) != nil else {
                        result.incomplete = true
                        return
                    }
                    for observation in request.results ?? [] {
                        guard let candidate = observation.topCandidates(1).first else { continue }
                        let rect = observation.boundingBox
                        result.ocr.append(Line(candidate.string, CGRect(
                            x: (area.minX + rect.minX * area.width) / w,
                            y: 1 - (area.maxY - rect.minY * area.height) / h,
                            width: rect.width * area.width / w, height: rect.height * area.height / h)))
                    }
                }
            }
        }
        return result
    }

    func run(requestedMode: String, outputPath: String?) -> (Int32, [Line]) {
        let titleRegion = requestedMode == "title-region" || requestedMode == "portrait-right"
        let mode = titleRegion ? "corner" : requestedMode
        let visionCrop = mode.hasPrefix("vision-")
        let portraitTitle = ["portrait-left-title", "portrait-right-title", "vision-left-title", "vision-right-title"].contains(mode)

        if mode == "text" {
            var lines: [Line] = []
            if page.rotation == 0 {
                let regions = [
                    CGRect(x: bounds.minX + bounds.width * 0.72, y: bounds.minY,
                           width: bounds.width * 0.28, height: bounds.height),
                    CGRect(x: bounds.minX, y: bounds.minY,
                           width: bounds.width, height: bounds.height * 0.20),
                ]
                for region in regions {
                    for selection in page.selection(for: region)?.selectionsByLine() ?? [] {
                        guard let text = selection.string else { continue }
                        lines.append(Line(text, selection.bounds(for: page)))
                    }
                }
            }
            return (0, lines)
        }

        if (portraitTitle || ["portrait-right", "vision-right", "vision-notice"].contains(requestedMode)) && height <= width {
            return (4, [])
        }
        guard let rendered = renderBitmap(forPageMode: mode == "page") else { return (3, []) }
        let full: CGImage
        if (portraitTitle || titleRegion || mode == "sheet-column" || visionCrop && mode != "vision-notice") && rendered.height > rendered.width {
            // Some CAD exports store a landscape drawing sideways in a portrait page,
            // with no PDF rotation metadata. Rotate only the OCR bitmap.
            let right = ["portrait-right", "vision-right", "portrait-right-title", "vision-right-title"].contains(requestedMode)
            guard let upright = orientedBitmap(from: rendered, right: right) else { return (3, []) }
            full = upright
        } else {
            full = rendered
        }
        let crop = cropRect(for: mode)
        let imageCrop = CGRect(x: crop.minX * CGFloat(full.width),
                               y: (1 - crop.maxY) * CGFloat(full.height),
                               width: crop.width * CGFloat(full.width),
                               height: crop.height * CGFloat(full.height)).integral
        guard let original = full.cropping(to: imageCrop) else { return (3, []) }
        let image: CGImage
        if portraitTitle || ["sheet-column", "vision-column", "catalog-header", "notice-header", "vision-notice"].contains(mode) {
            // The red stamp overlaps some printed headers. The red channel retains
            // the underlying black text while attenuating the red ink.
            let channel = CIVector(x: 1, y: 0, z: 0, w: 0)
            var adjusted = CIImage(cgImage: original).applyingFilter("CIColorMatrix", parameters: [
                "inputRVector": channel, "inputGVector": channel, "inputBVector": channel,
            ])
            if portraitTitle {
                adjusted = adjusted.applyingFilter("CIColorControls", parameters: [
                    kCIInputContrastKey: 2.0, kCIInputBrightnessKey: 0.16,
                ]).transformed(by: CGAffineTransform(scaleX: 2, y: 2))
            }
            image = ciContext.createCGImage(adjusted, from: adjusted.extent) ?? original
        } else if mode == "right-detail" || mode == "title-bottom" {
            let adjusted = CIImage(cgImage: original).applyingFilter("CIColorControls", parameters: [
                kCIInputSaturationKey: 0, kCIInputContrastKey: 1.6,
            ])
            image = ciContext.createCGImage(adjusted, from: adjusted.extent) ?? original
        } else {
            image = original
        }
        if let outPath = outputPath, !outPath.isEmpty,
           let destination = CGImageDestinationCreateWithURL(
               URL(fileURLWithPath: outPath) as CFURL, UTType.png.identifier as CFString, 1, nil
           ) {
            CGImageDestinationAddImage(destination, image, nil)
            let saved = CGImageDestinationFinalize(destination)
            if mode == "page" || visionCrop { return (saved ? 0 : 3, []) }
        }
        if mode == "page" || visionCrop { return (3, []) }

        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.recognitionLanguages = portraitTitle ? ["zh-Hans", "en-US"] : ["zh-Hans", "zh-Hant", "en-US"]
        request.usesLanguageCorrection = !portraitTitle
        do {
            try VNImageRequestHandler(cgImage: image).perform([request])
        } catch {
            return (3, [])
        }
        var lines = (request.results ?? []).compactMap { observation -> Line? in
            // The caller accepts a sideways title only when it aligns with the printed field label.
            guard let candidate = observation.topCandidates(1).first,
                  candidate.confidence >= (portraitTitle ? 0.25 : 0.5) else { return nil }
            return Line(candidate.string, observation.boundingBox)
        }
        if titleRegion || ["title-bottom", "right", "sheet-column"].contains(mode) {
            let bilingual = readBilingualTitleCell(in: image, lines: lines, request: request, ciContext: ciContext)
            if bilingual.isEmpty && titleRegion {
                lines += readTitleCell(in: image, lines: lines, request: request)
            } else {
                lines += bilingual
            }
        }
        // Some title blocks place the value below the label, above the project-number row.
        if mode == "right-detail",
           let label = lines.first(where: { ["图名", "图纸名称", "图纸内容"].contains($0.text.replacingOccurrences(of: " ", with: "")) }),
           let nextRow = lines.filter({ $0.text.replacingOccurrences(of: " ", with: "") == "项目编号"
               && $0.y < label.y && label.y - $0.y < 0.18 }).max(by: { $0.y < $1.y }) {
            let lower = nextRow.y + nextRow.height
            let cell = CGRect(x: (label.x + label.width) * CGFloat(image.width),
                              y: (1 - label.y) * CGFloat(image.height),
                              width: (0.91 - label.x - label.width) * CGFloat(image.width),
                              height: (label.y - lower) * CGFloat(image.height)).integral
            if cell.width > 0, cell.height > 0, let detail = image.cropping(to: cell),
               (try? VNImageRequestHandler(cgImage: detail).perform([request])) != nil {
                for observation in request.results ?? [] {
                    guard let candidate = observation.topCandidates(1).first, candidate.confidence >= 0.65 else { continue }
                    lines.append(Line("图名：" + candidate.string, CGRect(x: label.x, y: label.y, width: label.width, height: label.height)))
                }
            }
        }
        // Small lettering inside the title cell can disappear in a dense drawing crop.
        if let label = lines.first(where: { ["图纸", "图纸内容", "图纸名称", "图名"].contains($0.text.replacingOccurrences(of: " ", with: "")) }),
           let boundary = lines.filter({ ["专业", "阶段", "图号"].contains($0.text) &&
               $0.x > label.x + label.width && abs($0.y - label.y) < label.height * 3 }).map(\.x).min() {
            let left = label.x + label.width + 0.003
            let lower = max(0, label.y - label.height * 2.2)
            let top = min(1, label.y + label.height * 1.7)
            if boundary > left && top > lower {
                let cell = CGRect(x: left * CGFloat(image.width), y: (1 - top) * CGFloat(image.height),
                                  width: (boundary - left) * CGFloat(image.width),
                                  height: (top - lower) * CGFloat(image.height)).integral
                if let detail = image.cropping(to: cell),
                   let large = CGContext(data: nil, width: detail.width * 3, height: detail.height * 3,
                       bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                       bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) {
                    large.setFillColor(CGColor(gray: 1, alpha: 1))
                    let rect = CGRect(x: 0, y: 0, width: detail.width * 3, height: detail.height * 3)
                    large.fill(rect)
                    large.draw(detail, in: rect)
                    if let enlarged = large.makeImage(),
                       (try? VNImageRequestHandler(cgImage: enlarged).perform([request])) != nil {
                        let candidates = (request.results ?? []).compactMap { $0.topCandidates(1).first }
                        if candidates.count == 1, let candidate = candidates.first, candidate.confidence >= 0.6 {
                            lines.append(Line("图名：" + candidate.string, CGRect(x: left, y: lower, width: boundary - left, height: top - lower)))
                        }
                    }
                }
            }
        }
        return (0, lines)
    }
}

let args = CommandLine.arguments
guard args.count >= 3, let document = PDFDocument(url: URL(fileURLWithPath: args[2])),
      !document.isLocked, document.pageCount > 0 else { exit(2) }
let requestedMode = args[1]

if requestedMode == "lookup" {
    let encoder = JSONEncoder()
    for index in 0..<document.pageCount {
        try autoreleasepool {
            let result = document.page(at: index).flatMap { PageProcessor(page: $0) }?.lookup()
                ?? LookupPage(incomplete: true)
            FileHandle.standardOutput.write(try encoder.encode(result))
            FileHandle.standardOutput.write(Data([10]))
        }
    }
    exit(0)
}

if requestedMode == "document" {
    guard document.pageCount > 1, let text = document.page(at: 0)?.string else { exit(2) }
    print(String(text.prefix(900)))
    exit(0)
}
if requestedMode == "split" {
    let count = document.pageCount
    if count > 1 {
        guard count <= 5000, args.count == 4, document.allowsCopying else { exit(2) }
        let directory = URL(fileURLWithPath: args[3], isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        for index in 0..<count {
            let saved = autoreleasepool {
                guard let page = document.page(at: index)?.copy() as? PDFPage else { return false }
                let single = PDFDocument()
                single.insert(page, at: 0)
                return single.write(to: directory.appendingPathComponent("\(index + 1).pdf"))
            }
            guard saved else { exit(3) }
        }
    }
    print(count)
    exit(0)
}

guard let page = document.page(at: 0), document.pageCount == 1,
      let processor = PageProcessor(page: page) else { exit(2) }

if requestedMode == "vision-batch" {
    guard args.count >= 5, (args.count - 3) % 2 == 0 else { exit(2) }
    var idx = 3
    while idx + 1 < args.count {
        let cropMode = args[idx]
        let outPath = args[idx + 1]
        idx += 2
        autoreleasepool {
            _ = processor.run(requestedMode: cropMode, outputPath: outPath)
        }
    }
    exit(0)
}

if requestedMode == "ocr-session" {
    let encoder = JSONEncoder()
    let newline = Data([0x0A])
    while let raw = readLine(strippingNewline: true) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { continue }
        let parts = trimmed.split(separator: "\t", maxSplits: 1, omittingEmptySubsequences: false)
        let mode = String(parts[0])
        let outPath = parts.count > 1 && !parts[1].isEmpty ? String(parts[1]) : nil
        autoreleasepool {
            let (status, lines) = processor.run(requestedMode: mode, outputPath: outPath)
            if let encoded = try? encoder.encode(SessionReply(status: status, lines: lines)) {
                FileHandle.standardOutput.write(encoded)
                FileHandle.standardOutput.write(newline)
            }
        }
    }
    exit(0)
}

let outputPath = args.count > 3 ? args[3] : nil
let (status, lines) = processor.run(requestedMode: requestedMode, outputPath: outputPath)
if status != 0 { exit(status) }
if requestedMode == "page" || requestedMode.hasPrefix("vision-") { exit(0) }
FileHandle.standardOutput.write(try JSONEncoder().encode(lines))
