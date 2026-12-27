// Captures only the list area of one Finder window. No keystrokes, clipboard
// changes, screen-coordinate clicks or full-screen fallback.
import AppKit
import ApplicationServices
import Foundation

enum Problem: String, Error {
    case screen, accessibility, document, viewMode, layout, changed, window, scroll, capture, locked, range
}
func finish(_ object: [String: Any]) -> Never {
    if let encoded = try? JSONSerialization.data(withJSONObject: object) {
        FileHandle.standardOutput.write(encoded)
    }
    exit(0)
}

typealias AX = AXUIElement
func attr(_ item: AX, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(item, name as CFString, &v) == .success else { return nil }
    return v
}
func element(_ item: AX, _ key: String) -> AX? {
    guard let v = attr(item, key), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
    return (v as! AX)
}
func frame(_ item: AX) -> CGRect? {
    var pt = CGPoint.zero, size = CGSize.zero
    guard let p = attr(item, "AXPosition"), let s = attr(item, "AXSize"),
          CFGetTypeID(p) == AXValueGetTypeID(), CFGetTypeID(s) == AXValueGetTypeID(),
          AXValueGetValue(p as! AXValue, .cgPoint, &pt),
          AXValueGetValue(s as! AXValue, .cgSize, &size) else { return nil }
    return CGRect(origin: pt, size: size)
}
func finder() throws -> (NSRunningApplication, AX) {
    guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.finder").first
    else { throw Problem.window }
    let ax = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(ax, 2)
    return (app, ax)
}
func fileURL(_ item: AX, _ attribute: String) -> URL? {
    let value = attr(item, attribute)
    if let url = value as? URL, url.isFileURL { return url }
    if let text = value as? String, let url = URL(string: text), url.isFileURL { return url }
    return nil
}
func canonical(_ url: URL) -> String {
    url.resolvingSymlinksInPath().standardizedFileURL.path.precomposedStringWithCanonicalMapping
}
func verify(_ window: AX, _ path: String) throws {
    let target = URL(fileURLWithPath: path)
    if let document = fileURL(window, "AXDocument") {
        guard canonical(document) == canonical(target) else { throw Problem.document }
    } else {
        guard let title = attr(window, "AXTitle") as? String, title == target.lastPathComponent ||
                title == FileManager.default.displayName(atPath: path) else { throw Problem.document }
    }
}
// Finder may omit AXDocument. Check the actual URL of every displayed
// row before and after capturing. A window title alone is not sufficient.
func verifiedNames(_ items: [AX], _ window: AX, _ path: String) throws -> [String] {
    let target = canonical(URL(fileURLWithPath: path))
    if items.isEmpty && fileURL(window, "AXDocument") == nil { throw Problem.document }
    return try items.map { item in
        let cell = (attr(item, "AXChildren") as? [AX])?.first
        let field = cell.flatMap { (attr($0, "AXChildren") as? [AX])?.first(where: { attr($0, "AXRole") as? String == "AXTextField" }) }
        guard let url = field.flatMap({ fileURL($0, "AXURL") }) ?? fileURL(item, "AXURL"),
              canonical(url.deletingLastPathComponent()) == target else { throw Problem.document }
        return url.lastPathComponent
    }
}
func matches(_ rect: CGRect, _ box: CGRect) -> Bool {
    abs(rect.minX - box.minX) < 3 && abs(rect.minY - box.minY) < 3 &&
    abs(rect.width - box.width) < 3 && abs(rect.height - box.height) < 3
}
func openWindow(_ path: String) throws -> Int {
    let url = URL(fileURLWithPath: path, isDirectory: true)
    guard try url.resourceValues(forKeys: [.isPackageKey]).isPackage != true,
          let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.finder") else { throw Problem.window }
    let config = NSWorkspace.OpenConfiguration()
    config.activates = true
    NSWorkspace.shared.open([url], withApplicationAt: appURL, configuration: config, completionHandler: nil)
    let (app, ax) = try finder()
    var matched: AX?
    for _ in 0..<35 {
        RunLoop.current.run(until: Date().addingTimeInterval(0.12))
        if let win = element(ax, "AXFocusedWindow"), (try? verify(win, path)) != nil {
            matched = win
            break
        }
    }
    guard let win = matched else { throw Problem.window }
    // Invoke Finder's own View > as List menu item. No keyboard events
    // are posted to whichever app the user may be typing in.
    var listItem: AX?
    if let menuBar = element(ax, "AXMenuBar") {
        for heading in attr(menuBar, "AXChildren") as? [AX] ?? [] {
            guard let menu = (attr(heading, "AXChildren") as? [AX])?.first else { continue }
            for item in attr(menu, "AXChildren") as? [AX] ?? [] {
                if attr(item, "AXMenuItemCmdChar") as? String == "2" &&
                    attr(item, "AXMenuItemCmdModifiers") as? Int == 0 {
                    listItem = item
                    break
                }
            }
            if listItem != nil { break }
        }
    }
    try verify(win, path)
    guard let focused = element(ax, "AXFocusedWindow"), CFEqual(focused, win) else { throw Problem.changed }
    if let item = listItem {
        guard AXUIElementPerformAction(item, "AXPress" as CFString) == .success else { throw Problem.viewMode }
        pause(0.38)
    }
    try verify(win, path)
    guard let rect = frame(win),
          let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as? [[String: Any]]
    else { throw Problem.window }
    let ids = info.compactMap { value -> Int? in
        guard value[kCGWindowOwnerPID as String] as? Int32 == app.processIdentifier,
              let bounds = value[kCGWindowBounds as String] as? NSDictionary,
              let box = CGRect(dictionaryRepresentation: bounds), matches(rect, box) else { return nil }
        return value[kCGWindowNumber as String] as? Int
    }
    guard ids.count == 1 else { throw Problem.window }
    return ids[0]
}
func rows(_ table: AX) -> Int {
    var n: CFIndex = 0
    return AXUIElementGetAttributeValueCount(table, "AXRows" as CFString, &n) == .success ? n : -1
}
func row(_ table: AX, _ index: Int) -> AX? {
    var list: CFArray?
    guard AXUIElementCopyAttributeValues(table, "AXRows" as CFString, index, 1, &list) == .success else { return nil }
    return (list as? [AX])?.first
}
func pause(_ seconds: Double) { Thread.sleep(forTimeInterval: seconds) }

struct View {
    let win: AX
    let table: AX
    let area: AX
    let windowFrame: CGRect
    let areaFrame: CGRect
    let count: Int
    var bar: AX? { element(area, "AXVerticalScrollBar") }
    func visible() -> [(index: Int, item: AX, box: CGRect)] {
        var result: [(Int, AX, CGRect)] = []
        if let items = attr(table, "AXVisibleRows") as? [AX], !items.isEmpty {
            for item in items {
                guard let i = attr(item, "AXIndex") as? Int, let box = frame(item),
                      i >= 0, i < count else { result.removeAll(); break }
                if box.height > 0 && box.intersects(areaFrame) { result.append((i, item, box)) }
            }
            if !result.isEmpty { return result.sorted { $0.0 < $1.0 } }
        }
        // Some Finder versions do not expose AXIndex. Locate the visible
        // range by geometry, without fetching every row in a large folder.
        var low = 0, high = count
        while low < high {
            let mid = (low + high) / 2
            guard let item = row(table, mid), let box = frame(item) else { return [] }
            if box.maxY <= areaFrame.minY { low = mid + 1 } else { high = mid }
        }
        for index in low..<min(count, low + 200) {
            guard let item = row(table, index), let box = frame(item), box.minY < areaFrame.maxY else { break }
            if box.height > 0 && box.intersects(areaFrame) { result.append((index, item, box)) }
        }
        return result
    }
}

// Resolve the AX window using the exact Finder window ID and its owner and
// bounds. Reject ambiguous matches, sidebars, document previews and sheets.
func findView(_ id: Int) throws -> View {
    guard let info = (CGWindowListCopyWindowInfo([.optionIncludingWindow], CGWindowID(id)) as? [[String: Any]])?.first,
          let pid = info[kCGWindowOwnerPID as String] as? Int32,
          NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == "com.apple.finder",
          let bounds = info[kCGWindowBounds as String] as? NSDictionary,
          let box = CGRect(dictionaryRepresentation: bounds),
          info[kCGWindowIsOnscreen as String] as? Bool == true else { throw Problem.window }
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 2)
    let windows = (attr(app, "AXWindows") as? [AX] ?? []).filter {
        guard let f = frame($0) else { return false }
        return matches(f, box)
    }
    guard windows.count == 1 else { throw Problem.window }
    var candidates: [View] = []
    func walk(_ item: AX, _ scroll: AX?, _ depth: Int) {
        if depth > 10 { return }
        let role = attr(item, "AXRole") as? String
        if role == "AXOutline" || role == "AXTable" {
            guard attr(item, "AXIdentifier") as? String == "ListView", let area = scroll, let rect = frame(area), rect.width > 180,
                  rect.height > box.height * 0.5, box.insetBy(dx: -2, dy: -2).contains(rect) else { return }
            let count = rows(item)
            if count >= 0 {
                candidates.append(View(win: windows[0], table: item, area: area, windowFrame: box,
                                       areaFrame: rect.intersection(box), count: count))
            }
            return
        }
        if role == "AXToolbar" || role == "AXRow" || role == "AXButton" { return }
        for child in attr(item, "AXChildren") as? [AX] ?? [] {
            walk(child, role == "AXScrollArea" ? item : scroll, depth + 1)
        }
    }
    walk(windows[0], nil, 0)
    guard candidates.count == 1 else { throw Problem.layout }
    return candidates[0]
}

func setScroll(_ view: View, _ value: Double) throws {
    guard let bar = view.bar else { throw Problem.scroll }
    let current = attr(bar, "AXValue") as? Double ?? -1
    if abs(current - value) > 0.00001 {
        guard AXUIElementSetAttributeValue(bar, "AXValue" as CFString, NSNumber(value: value)) == .success
            else { throw Problem.scroll }
        pause(0.24)
    }
}

func capture(_ id: Int, _ view: View) throws -> Data {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    defer { try? FileManager.default.removeItem(at: dir) }
    let file = dir.appendingPathComponent("window.png")
    let proc = Process()
    proc.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    proc.arguments = ["-x", "-o", "-l\(id)", file.path]
    proc.standardError = FileHandle.nullDevice
    try proc.run()
    proc.waitUntilExit()
    guard proc.terminationStatus == 0, let original = NSBitmapImageRep(data: try Data(contentsOf: file))?.cgImage else { throw Problem.capture }
    let frame = view.windowFrame, area = view.areaFrame
    let scale = CGFloat(original.width) / frame.width
    guard abs(CGFloat(original.height) - frame.height * scale) <= 4 else { throw Problem.capture }
    let rect = CGRect(x: (area.minX - frame.minX) * scale, y: (area.minY - frame.minY) * scale,
                      width: area.width * scale, height: area.height * scale)
    guard let image = original.cropping(to: rect),
          let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else { throw Problem.capture }
    return data
}

func run() throws {
    let args = CommandLine.arguments
    if args.count == 2 {
        switch args[1] {
        case "--access":
            let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            finish(["access": AXIsProcessTrustedWithOptions(opts)])
        case "--finder":
            guard AXIsProcessTrusted() else { throw Problem.accessibility }
            _ = try finder()
            finish(["finder": true])
        case "--check": finish(["access": AXIsProcessTrusted(), "screen": CGPreflightScreenCaptureAccess()])
        default: throw Problem.window
        }
    }
    guard args.count == 4, let previous = Int(args[2]), let page = Int(args[3]), page > 0 else { throw Problem.range }
    let path = args[1]
    guard CGPreflightScreenCaptureAccess() else { throw Problem.screen }
    guard AXIsProcessTrusted() else { throw Problem.accessibility }
    if let session = CGSessionCopyCurrentDictionary() as? [String: Any],
       session["CGSSessionScreenIsLocked"] as? Bool == true { throw Problem.locked }
    let id = previous == 0 ? try openWindow(path) : previous
    if previous == 0 { pause(0.45) }
    var result: View?
    for _ in 0..<10 {
        if let v = try? findView(id), v.count > 0 || previous != 0 { result = v; break }
        pause(0.12)
    }
    let view = try result ?? findView(id)
    try verify(view.win, path)
    if view.bar != nil { try setScroll(view, 0) }
    let top = view.visible()
    guard view.count == 0 || top.first?.index == 0 else { throw Problem.scroll }
    let capacity = max(1, top.filter { $0.box.maxY <= view.areaFrame.maxY + 0.5 }.count)
    let stride = max(1, capacity - 2)
    let pages = 1 + Int(ceil(Double(max(0, view.count - capacity)) / Double(stride)))
    guard page <= pages else { throw Problem.range }
    if page > 1 {
        let ratio = min(1, Double((page - 1) * stride) / Double(max(1, view.count - capacity)))
        try setScroll(view, ratio)
    }
    let topEdge = top.first?.box.minY ?? view.areaFrame.minY
    let visible = view.visible().filter {
        $0.box.maxY > topEdge + 1 && $0.box.minY < view.areaFrame.maxY - 1
    }
    let indices = visible.map { $0.index }
    guard view.count == 0 || (!indices.isEmpty && indices.last! - indices.first! + 1 == indices.count &&
          (page < pages || indices.last == view.count - 1)) else { throw Problem.scroll }
    try verify(view.win, path)
    let displayed = try verifiedNames(view.visible().map({ $0.item }), view.win, path)
    let names = try verifiedNames(visible.map({ $0.item }), view.win, path)
    let png = try capture(id, view)
    try verify(view.win, path)
    guard let checked = try? findView(id), checked.windowFrame == view.windowFrame,
          checked.areaFrame == view.areaFrame, CFEqual(checked.table, view.table),
          rows(view.table) == view.count, view.visible().filter({
              $0.box.maxY > topEdge + 1 && $0.box.minY < view.areaFrame.maxY - 1
          }).map({ $0.index }) == indices else { throw Problem.changed }
    guard try verifiedNames(view.visible().map({ $0.item }), view.win, path) == displayed else { throw Problem.changed }
    finish(["window": id, "page": page, "pages": pages, "count": view.count, "names": names,
            "first": (indices.first ?? -1) + 1, "last": (indices.last ?? -1) + 1,
            "png": png.base64EncodedString()])
}

do { try run() }
catch let problem as Problem { finish(["error": problem.rawValue]) }
catch { finish(["error": "capture"]) }
