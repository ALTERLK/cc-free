// cc-free 电脑操控 (macOS helper) - the hands and eyes of gui/computer/computer_mcp.py on a Mac.
//
// A small menu-bar app (no Dock icon) built from this file on the user's own Mac (gui/computer/mac/build.sh: swiftc and
// the system frameworks only, nothing downloaded). It runs as its OWN app (bundle id com.ccfree.computer, started through
// `open`), so macOS asks for 辅助功能 (Accessibility) and 屏幕录制 (Screen Recording) for THIS app only - never for
// Terminal or Python, which would hand those powers to every program run there.
//
// It decides nothing: computer_mcp.py (Python) keeps every rule - which apps were granted, which windows look secret,
// terminals never, password boxes never. The helper only does what it is told over a private Unix socket (0600, in
// cc-free's own config folder), one JSON object per line each way:
//   ping, perms, ask_perms, size, cursor, windows, capture, ocr, click, move, drag, scroll, type, key, secure, launch,
//   activate, ax_tree, ax_press, ax_set, overlay, status, quit
// and it keeps the user's ways to stop: the menu-bar item 「停止电脑操控」, the key ⌃⌥Q, and a red bar at the top of the
// screen that is kept out of every screenshot (NSWindow.sharingType = .none). Once stopped, it stays stopped.
// It quits when the process named by --parent is gone (computer control switched off, or the engine ended).

import AppKit
import ApplicationServices
import Carbon.HIToolbox
import CoreGraphics
import Foundation
import ScreenCaptureKit
import Vision

let VERSION = "1"

// ---- arguments --------------------------------------------------------------------------------------------------------
var socketPath = ""
var parentPid: pid_t = 0
var selftest = false
var noUI = false                                              // tests: no menu-bar item, no bar (nothing on screen)
do {
    var it = CommandLine.arguments.dropFirst().makeIterator()
    while let a = it.next() {
        switch a {
        case "--socket": socketPath = it.next() ?? ""
        case "--parent": parentPid = pid_t(it.next() ?? "0") ?? 0
        case "--selftest": selftest = true
        case "--no-ui": noUI = true
        default: break
        }
    }
}

// ---- small helpers ----------------------------------------------------------------------------------------------------
struct Fail: Error { let msg: String }

func onMain<T>(_ f: () throws -> T) rethrows -> T {
    if Thread.isMainThread { return try f() }
    return try DispatchQueue.main.sync(execute: f)
}

func num(_ v: Any?) -> Double? {
    if let d = v as? Double { return d }
    if let i = v as? Int { return Double(i) }
    if let n = v as? NSNumber { return n.doubleValue }
    if let s = v as? String { return Double(s) }
    return nil
}

func rectArr(_ r: CGRect) -> [Int] {
    [Int(r.minX.rounded()), Int(r.minY.rounded()), Int(r.maxX.rounded()), Int(r.maxY.rounded())]
}

func mainBounds() -> CGRect { CGDisplayBounds(CGMainDisplayID()) }

func backingScale() -> Double {
    onMain { Double(NSScreen.screens.first?.backingScaleFactor ?? 2.0) }
}

// ---- stop state -------------------------------------------------------------------------------------------------------
final class StopState {
    private let lock = NSLock()
    private var why: String? = nil
    func stop(_ reason: String) {
        lock.lock(); let first = why == nil; if first { why = reason }; lock.unlock()
        if first && !noUI { DispatchQueue.main.async { UI.shared.showStopped() } }
    }
    var reason: String? { lock.lock(); defer { lock.unlock() }; return why }
}
let stopState = StopState()

// ---- the menu-bar item, the red bar, the stop key ------------------------------------------------------------------
final class UI: NSObject {
    static let shared = UI()
    var item: NSStatusItem?
    var bar: NSPanel?
    var label: NSTextField?
    var keyMonitor: Any?

    func setUp() {
        let it = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        it.button?.title = "● cc-free"
        it.button?.toolTip = "cc-free 电脑操控"
        let menu = NSMenu()
        let stop = NSMenuItem(title: "停止电脑操控（⌃⌥Q）", action: #selector(menuStop), keyEquivalent: "")
        stop.target = self
        menu.addItem(stop)
        it.menu = menu
        item = it
        // ⌃⌥Q anywhere (a global monitor needs 辅助功能, which computer control needs anyway)
        keyMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { e in
            let f = e.modifierFlags.intersection(.deviceIndependentFlagsMask)
            if e.keyCode == UInt16(kVK_ANSI_Q) && f.contains(.control) && f.contains(.option) {
                stopState.stop("按下了 ⌃⌥Q")
            }
        }
    }

    @objc func menuStop() { stopState.stop("点了菜单栏里的「停止电脑操控」") }

    func showBar(_ text: String) {
        if bar == nil {
            let p = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 420, height: 26),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
            p.level = .statusBar
            p.ignoresMouseEvents = true
            p.hasShadow = false
            p.isOpaque = false
            p.backgroundColor = NSColor(calibratedRed: 0.85, green: 0.18, blue: 0.13, alpha: 0.92)
            p.sharingType = .none                      // never in a screenshot (ours or anyone's)
            p.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
            let l = NSTextField(labelWithString: text)
            l.font = NSFont.boldSystemFont(ofSize: 13)
            l.textColor = .white
            l.alignment = .center
            p.contentView?.addSubview(l)
            bar = p
            label = l
        }
        label?.stringValue = text
        layoutBar()
        bar?.orderFrontRegardless()
    }

    func layoutBar() {
        guard let p = bar, let l = label, let screen = NSScreen.screens.first else { return }
        l.sizeToFit()
        let w = l.frame.width + 36, h: CGFloat = 26
        let vf = screen.visibleFrame
        p.setFrame(NSRect(x: vf.midX - w / 2, y: vf.maxY - h - 4, width: w, height: h), display: true)
        l.frame = NSRect(x: 18, y: (h - l.frame.height) / 2, width: l.frame.width, height: l.frame.height)
        p.contentView?.wantsLayer = true
        p.contentView?.layer?.cornerRadius = 6
    }

    func hideBar() { bar?.orderOut(nil) }

    func showStopped() {
        item?.button?.title = "○ cc-free 已停止"
        if bar != nil {
            bar?.backgroundColor = NSColor(calibratedWhite: 0.42, alpha: 0.92)
            showBar("cc-free 电脑操控已停止")
        }
    }
}

// ---- windows ----------------------------------------------------------------------------------------------------------
func axTitles(pid: pid_t) -> [(CGRect, String)] {
    guard AXIsProcessTrusted() else { return [] }
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.5)
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &v) == .success,
          let wins = v as? [AXUIElement] else { return [] }
    var out: [(CGRect, String)] = []
    for w in wins {
        var t: CFTypeRef?
        let title = (AXUIElementCopyAttributeValue(w, kAXTitleAttribute as CFString, &t) == .success ? t as? String : nil) ?? ""
        if let r = axFrame(w) { out.append((r, title)) }
    }
    return out
}

func listWindows() -> [[String: Any]] {
    let opts: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    guard let raw = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] else { return [] }
    let front = NSWorkspace.shared.frontmostApplication?.processIdentifier ?? -1
    let me = ProcessInfo.processInfo.processIdentifier
    var axCache: [pid_t: [(CGRect, String)]] = [:]
    var out: [[String: Any]] = []
    var frontSeen = false
    for w in raw {
        guard (w[kCGWindowLayer as String] as? Int) == 0,
              let pid = (w[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value, pid != me,
              let bd = w[kCGWindowBounds as String] as? NSDictionary,
              let r = CGRect(dictionaryRepresentation: bd), r.width >= 40, r.height >= 30 else { continue }
        let alpha = (w[kCGWindowAlpha as String] as? Double) ?? 1
        if alpha <= 0.01 { continue }
        let app = NSRunningApplication(processIdentifier: pid)
        var title = (w[kCGWindowName as String] as? String) ?? ""
        if title.isEmpty {                                       // no 屏幕录制 yet: ask the app itself (辅助功能)
            if axCache[pid] == nil { axCache[pid] = axTitles(pid: pid) }
            if let m = axCache[pid]?.first(where: { abs($0.0.minX - r.minX) < 2 && abs($0.0.minY - r.minY) < 2 }) {
                title = m.1
            }
        }
        let isFront = pid == front && !frontSeen
        if isFront { frontSeen = true }
        out.append(["wid": (w[kCGWindowNumber as String] as? Int) ?? 0, "pid": Int(pid),
                    "bundle": app?.bundleIdentifier ?? "", "name": app?.localizedName ?? (w[kCGWindowOwnerName as String] as? String ?? ""),
                    "title": title, "rect": rectArr(r), "foreground": isFront])
    }
    return out
}

// ---- capture (ScreenCaptureKit) ---------------------------------------------------------------------------------------
func waitAsync<T>(_ timeout: Double = 15, _ body: @escaping () async throws -> T) throws -> T {
    let sem = DispatchSemaphore(value: 0)
    var result: Result<T, Error>? = nil
    Task.detached {
        do { result = .success(try await body()) } catch { result = .failure(error) }
        sem.signal()
    }
    if sem.wait(timeout: .now() + timeout) == .timedOut { throw Fail(msg: "截图超时") }
    switch result! {
    case .success(let v): return v
    case .failure(let e): throw Fail(msg: "截图失败：\(e.localizedDescription)")
    }
}

// Only the listed windows are in the picture: every other app - not granted, a terminal, a secret-looking window - is
// simply not there (black). `crop` is in screen points; the result is at most `width` pixels wide.
func captureImage(wids: [Int], crop: CGRect?, width: Int) throws -> CGImage {
    guard CGPreflightScreenCaptureAccess() else { throw Fail(msg: "没有「屏幕录制」权限") }
    return try waitAsync {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let display = content.displays.first(where: { $0.displayID == CGMainDisplayID() }) ?? content.displays.first else {
            throw Fail(msg: "找不到显示器")
        }
        let want = Set(wids)
        let windows = content.windows.filter { want.contains(Int($0.windowID)) }
        let filter = SCContentFilter(display: display, including: windows)
        let cfg = SCStreamConfiguration()
        let area = crop ?? CGRect(x: 0, y: 0, width: CGFloat(display.width), height: CGFloat(display.height))
        if crop != nil { cfg.sourceRect = area }
        let w = max(16, min(width, Int(area.width * CGFloat(backingScale()))))
        cfg.width = w
        cfg.height = max(16, Int((CGFloat(w) * area.height / max(1, area.width)).rounded()))
        cfg.showsCursor = true
        cfg.scalesToFit = true
        return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
    }
}

func jpeg(_ img: CGImage, quality: Double) -> String {
    let rep = NSBitmapImageRep(cgImage: img)
    let data = rep.representation(using: .jpeg, properties: [.compressionFactor: quality]) ?? Data()
    return data.base64EncodedString()
}

func cropArg(_ a: Any?) -> CGRect? {
    guard let c = a as? [Any], c.count == 4, let x = num(c[0]), let y = num(c[1]), let w = num(c[2]), let h = num(c[3]),
          w > 0, h > 0 else { return nil }
    return CGRect(x: x, y: y, width: w, height: h)
}

// ---- local text recognition (Vision) ---------------------------------------------------------------------------------
func recognize(_ img: CGImage, area: CGRect) throws -> [[String: Any]] {
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.usesLanguageCorrection = true
    req.recognitionLanguages = ["zh-Hans", "zh-Hant", "en-US"]
    try VNImageRequestHandler(cgImage: img, options: [:]).perform([req])
    var out: [[String: Any]] = []
    for o in req.results ?? [] {
        guard let c = o.topCandidates(1).first else { continue }
        let b = o.boundingBox                                   // normalized, origin bottom-left
        let r = CGRect(x: area.minX + b.minX * area.width, y: area.minY + (1 - b.maxY) * area.height,
                       width: b.width * area.width, height: b.height * area.height)
        out.append(["text": c.string, "rect": rectArr(r), "confidence": Double(c.confidence)])
    }
    return out
}

// ---- mouse and keyboard (CGEvent) ------------------------------------------------------------------------------------
func flags(_ mods: [String]) -> CGEventFlags {
    var f: CGEventFlags = []
    for m in mods {
        switch m {
        case "cmd", "command": f.insert(.maskCommand)
        case "ctrl", "control": f.insert(.maskControl)
        case "alt", "option", "opt": f.insert(.maskAlternate)
        case "shift": f.insert(.maskShift)
        case "fn": f.insert(.maskSecondaryFn)
        default: break
        }
    }
    return f
}

func post(_ e: CGEvent?) { e?.post(tap: .cghidEventTap) }

func mouse(_ type: CGEventType, _ p: CGPoint, _ b: CGMouseButton, clicks: Int = 1, f: CGEventFlags = []) {
    let e = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: p, mouseButton: b)
    e?.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
    if !f.isEmpty { e?.flags = f }
    post(e)
}

func click(_ p: CGPoint, button: String, count: Int, mods: [String]) {
    let f = flags(mods)
    let (down, up, b): (CGEventType, CGEventType, CGMouseButton) =
        button == "right" ? (.rightMouseDown, .rightMouseUp, .right) :
        button == "middle" ? (.otherMouseDown, .otherMouseUp, .center) : (.leftMouseDown, .leftMouseUp, .left)
    mouse(.mouseMoved, p, b)
    usleep(30_000)
    for i in 1...max(1, min(3, count)) {
        mouse(down, p, b, clicks: i, f: f)
        usleep(20_000)
        mouse(up, p, b, clicks: i, f: f)
        usleep(60_000)
    }
}

func drag(_ a: CGPoint, _ b: CGPoint) {
    mouse(.mouseMoved, a, .left)
    usleep(40_000)
    mouse(.leftMouseDown, a, .left)
    let steps = 20
    for i in 1...steps {
        let t = CGFloat(i) / CGFloat(steps)
        mouse(.leftMouseDragged, CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t), .left)
        usleep(12_000)
    }
    mouse(.leftMouseUp, b, .left)
}

func scroll(_ p: CGPoint, dx: Int, dy: Int) {
    mouse(.mouseMoved, p, .left)
    usleep(30_000)
    let e = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 2, wheel1: Int32(-dy), wheel2: Int32(-dx), wheel3: 0)
    post(e)
}

func keyTap(_ code: CGKeyCode, _ f: CGEventFlags) {
    let d = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true)
    let u = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false)
    d?.flags = f
    u?.flags = f
    post(d)
    usleep(8_000)
    post(u)
}

// An input method (Pinyin, Japanese, Korean ...) catches synthetic key events too and keeps them in its composition
// buffer, so nothing reaches the app. Typing therefore runs on one of the user's own enabled ASCII keyboard layouts
// (ABC, U.S. ...) for the moment and the user's input source is put back right after. Nothing is enabled or changed
// in the user's settings: with no such layout enabled, the keys go through as they are.
func tisString(_ src: TISInputSource, _ key: CFString) -> String? {
    guard let p = TISGetInputSourceProperty(src, key) else { return nil }
    return Unmanaged<CFString>.fromOpaque(p).takeUnretainedValue() as String
}

func tisBool(_ src: TISInputSource, _ key: CFString) -> Bool {
    guard let p = TISGetInputSourceProperty(src, key) else { return false }
    return CFBooleanGetValue(Unmanaged<CFBoolean>.fromOpaque(p).takeUnretainedValue())
}

func plainLayout() -> TISInputSource? {
    let want: [CFString: Any] = [kTISPropertyInputSourceType: kTISTypeKeyboardLayout as Any,
                                 kTISPropertyInputSourceIsASCIICapable: true,
                                 kTISPropertyInputSourceIsSelectCapable: true]
    guard let list = TISCreateInputSourceList(want as CFDictionary, false)?.takeRetainedValue() as? [TISInputSource],
          !list.isEmpty else { return nil }
    if let pref = TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue(),
       let pid = tisString(pref, kTISPropertyInputSourceID),
       let hit = list.first(where: { tisString($0, kTISPropertyInputSourceID) == pid }) {
        return hit
    }
    return list.first
}

func withPlainKeyboard<T>(_ body: () -> T) -> T {
    guard let cur = TISCopyCurrentKeyboardInputSource()?.takeRetainedValue() else { return body() }
    if tisString(cur, kTISPropertyInputSourceType) == (kTISTypeKeyboardLayout as String) && tisBool(cur, kTISPropertyInputSourceIsASCIICapable) {
        return body()                                    // already a plain layout: nothing to switch
    }
    guard let plain = plainLayout(), TISSelectInputSource(plain) == noErr else { return body() }
    usleep(120_000)                                      // the switch reaches the front app asynchronously
    let out = body()
    usleep(60_000)
    TISSelectInputSource(cur)
    return out
}

func typeText(_ s: String) {
    var chunk: [UniChar] = []
    func flush() {
        guard !chunk.isEmpty else { return }
        let d = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true)
        let u = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false)
        d?.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
        u?.keyboardSetUnicodeString(stringLength: chunk.count, unicodeString: chunk)
        post(d); usleep(4_000); post(u); usleep(8_000)
        chunk.removeAll()
    }
    for ch in s {
        if ch == "\n" || ch == "\r\n" { flush(); keyTap(CGKeyCode(kVK_Return), []); continue }
        if ch == "\t" { flush(); keyTap(CGKeyCode(kVK_Tab), []); continue }
        chunk.append(contentsOf: Array(String(ch).utf16))
        if chunk.count >= 16 { flush() }
    }
    flush()
}

// ---- password boxes ---------------------------------------------------------------------------------------------------
func focusedElement() -> AXUIElement? {
    let sys = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(sys, 0.5)
    var v: CFTypeRef?
    guard AXUIElementCopyAttributeValue(sys, kAXFocusedUIElementAttribute as CFString, &v) == .success, let el = v else { return nil }
    return (el as! AXUIElement)
}

func attr(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(el, name as CFString, &v) == .success ? v : nil
}

func str(_ el: AXUIElement, _ name: String) -> String? { attr(el, name) as? String }

func isSecure(_ el: AXUIElement) -> Bool {
    (str(el, kAXSubroleAttribute) ?? "") == kAXSecureTextFieldSubrole || (str(el, kAXRoleAttribute) ?? "") == "AXSecureTextField"
}

// Secure input on (a password field anywhere has the keyboard) or the focused element is a password field.
func secureNow() -> [String: Any] {
    let sysSecure = IsSecureEventInputEnabled()
    var focused = false
    if let el = focusedElement() { focused = isSecure(el) }
    return ["secure": sysSecure || focused, "system": sysSecure, "focused": focused]
}

// ---- the accessibility tree ------------------------------------------------------------------------------------------
func axFrame(_ el: AXUIElement) -> CGRect? {
    guard let pv = attr(el, kAXPositionAttribute), let sv = attr(el, kAXSizeAttribute) else { return nil }
    var p = CGPoint.zero, s = CGSize.zero
    guard AXValueGetValue(pv as! AXValue, .cgPoint, &p), AXValueGetValue(sv as! AXValue, .cgSize, &s) else { return nil }
    return CGRect(origin: p, size: s)
}

func children(_ el: AXUIElement) -> [AXUIElement] { (attr(el, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }

func rootWindow(pid: pid_t) throws -> AXUIElement {
    guard AXIsProcessTrusted() else { throw Fail(msg: "没有「辅助功能」权限") }
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 1.0)
    if let w = attr(app, kAXFocusedWindowAttribute) { return (w as! AXUIElement) }
    if let ws = attr(app, kAXWindowsAttribute) as? [AXUIElement], let w = ws.first { return w }
    throw Fail(msg: "这个应用现在没有窗口")
}

func element(pid: pid_t, path: String) throws -> AXUIElement {
    var el = try rootWindow(pid: pid)
    for part in path.split(separator: ".") where !part.isEmpty {
        guard let i = Int(part) else { throw Fail(msg: "元素编号不对：\(path)") }
        let kids = children(el)
        guard i >= 0 && i < kids.count else { throw Fail(msg: "界面变了，找不到元素 \(path)：请重新读一次界面结构") }
        el = kids[i]
    }
    return el
}

let INTERESTING_ROLES: Set<String> = ["AXButton", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXMenuItem",
    "AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXLink", "AXTab", "AXTabGroup", "AXSlider", "AXIncrementor",
    "AXDisclosureTriangle", "AXRow", "AXCell", "AXStaticText", "AXHeading", "AXImage", "AXList", "AXOutline", "AXTable",
    "AXWebArea", "AXToolbar", "AXGroup", "AXScrollArea", "AXSheet", "AXDialog", "AXMenuBarItem", "AXDateField", "AXColorWell"]

let EDITABLE_ROLES: Set<String> = ["AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"]

func axTree(pid: pid_t, maxNodes: Int) throws -> [String: Any] {
    let win = try rootWindow(pid: pid)
    var rows: [[String: Any]] = []
    var visited = 0
    func walk(_ el: AXUIElement, _ path: String, _ depth: Int) {
        if rows.count >= maxNodes || visited > maxNodes * 8 || depth > 30 { return }
        visited += 1
        let role = str(el, kAXRoleAttribute) ?? ""
        let secure = isSecure(el)
        var row: [String: Any] = ["id": path, "role": role.hasPrefix("AX") ? String(role.dropFirst(2)) : role]
        if let t = str(el, kAXTitleAttribute), !t.isEmpty { row["title"] = String(t.prefix(120)) }
        if let d = str(el, kAXDescriptionAttribute), !d.isEmpty { row["label"] = String(d.prefix(120)) }
        if let p = str(el, kAXPlaceholderValueAttribute), !p.isEmpty { row["placeholder"] = String(p.prefix(80)) }
        if secure {
            row["password"] = true                                  // its value is never read
        } else if let v = attr(el, kAXValueAttribute) {
            if let s = v as? String, !s.isEmpty { row["value"] = s.count > 300 ? String(s.prefix(300)) + "…" : s }
            else if let n = v as? NSNumber { row["value"] = n }
        }
        if let r = axFrame(el), r.width > 0, r.height > 0 { row["rect"] = rectArr(r) }
        if let en = attr(el, kAXEnabledAttribute) as? Bool, !en { row["disabled"] = true }
        if let f = attr(el, kAXFocusedAttribute) as? Bool, f { row["focused"] = true }
        var names: CFArray?
        if AXUIElementCopyActionNames(el, &names) == .success, let acts = names as? [String], acts.contains(kAXPressAction) {
            row["pressable"] = true
        }
        // a text field / area is listed even when empty (a new document): set_value and type need to find it
        var settable: DarwinBoolean = false
        if EDITABLE_ROLES.contains(role), AXUIElementIsAttributeSettable(el, kAXValueAttribute as CFString, &settable) == .success,
           settable.boolValue, !secure {
            row["editable"] = true
        }
        let meaningful = row["title"] != nil || row["label"] != nil || row["value"] != nil || row["placeholder"] != nil
            || row["pressable"] != nil || row["editable"] != nil || secure
        if path.isEmpty || (INTERESTING_ROLES.contains(role) && meaningful) { rows.append(row) }
        for (i, k) in children(el).enumerated() {
            walk(k, path.isEmpty ? "\(i)" : "\(path).\(i)", depth + 1)
            if rows.count >= maxNodes { break }
        }
    }
    walk(win, "", 0)
    let title = str(win, kAXTitleAttribute) ?? ""
    return ["window": title, "elements": rows, "truncated": rows.count >= maxNodes]
}

// ---- requests ---------------------------------------------------------------------------------------------------------
func point(_ r: [String: Any], _ kx: String = "x", _ ky: String = "y") throws -> CGPoint {
    guard let x = num(r[kx]), let y = num(r[ky]) else { throw Fail(msg: "坐标要是数字") }
    return CGPoint(x: x, y: y)
}

func handle(_ r: [String: Any]) throws -> [String: Any] {
    let cmd = r["cmd"] as? String ?? ""
    let acting: Set<String> = ["click", "move", "drag", "scroll", "type", "key", "launch", "activate", "ax_press", "ax_set"]
    if acting.contains(cmd), let why = stopState.reason { throw Fail(msg: "STOPPED:" + why) }
    switch cmd {
    case "ping":
        return ["ok": true, "version": VERSION, "pid": Int(ProcessInfo.processInfo.processIdentifier)]
    case "perms":
        return ["accessibility": AXIsProcessTrusted(), "screen": CGPreflightScreenCaptureAccess()]
    case "ask_perms":
        // ONE permission per ask ("accessibility" or "screen"): two macOS prompts at once and the user opens one,
        // the other gets lost (found in the first real run). The caller asks for the next one once this one is on.
        let which = r["which"] as? String ?? "accessibility"
        return onMain {
            if which == "screen" {
                return ["screen": CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess()]
            }
            let opt = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            return ["accessibility": AXIsProcessTrustedWithOptions(opt)]
        }
    case "size":
        let b = mainBounds()
        return ["w": Int(b.width), "h": Int(b.height), "scale": backingScale()]
    case "cursor":
        let p = CGEvent(source: nil)?.location ?? .zero
        return ["x": Int(p.x), "y": Int(p.y)]
    case "windows":
        return ["windows": listWindows()]
    case "capture":
        let wids = (r["wids"] as? [Any] ?? []).compactMap { num($0).map(Int.init) }
        let crop = cropArg(r["crop"])
        let img = try captureImage(wids: wids, crop: crop, width: Int(num(r["width"]) ?? 1280))
        return ["jpeg": jpeg(img, quality: num(r["quality"]) ?? 0.75), "w": img.width, "h": img.height]
    case "ocr":
        let wids = (r["wids"] as? [Any] ?? []).compactMap { num($0).map(Int.init) }
        let area = cropArg(r["crop"]) ?? mainBounds()
        let img = try captureImage(wids: wids, crop: area, width: 4000)
        return ["lines": try recognize(img, area: area)]
    case "click":
        click(try point(r), button: r["button"] as? String ?? "left", count: Int(num(r["count"]) ?? 1),
              mods: r["mods"] as? [String] ?? [])
        return ["ok": true]
    case "move":
        mouse(.mouseMoved, try point(r), .left)
        return ["ok": true]
    case "drag":
        drag(try point(r, "x1", "y1"), try point(r, "x2", "y2"))
        return ["ok": true]
    case "scroll":
        scroll(try point(r), dx: Int(num(r["dx"]) ?? 0), dy: Int(num(r["dy"]) ?? 0))
        return ["ok": true]
    case "type":
        if (secureNow()["secure"] as? Bool) == true { throw Fail(msg: "PASSWORD:焦点在密码框里") }
        let text = r["text"] as? String ?? ""
        withPlainKeyboard { typeText(text) }
        return ["ok": true]
    case "key":
        guard let code = num(r["code"]) else { throw Fail(msg: "没有键码") }
        let mods = r["mods"] as? [String] ?? []
        if mods.contains("cmd") || mods.contains("ctrl") {
            keyTap(CGKeyCode(code), flags(mods))         // shortcuts pass input methods untouched
        } else {
            withPlainKeyboard { keyTap(CGKeyCode(code), flags(mods)) }
        }
        return ["ok": true]
    case "secure":
        return secureNow()
    case "launch":
        guard let b = r["bundle"] as? String, let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: b) else {
            throw Fail(msg: "找不到这个应用")
        }
        let cfg = NSWorkspace.OpenConfiguration()
        cfg.activates = true
        _ = try waitAsync(20) { try await NSWorkspace.shared.openApplication(at: url, configuration: cfg) }
        return ["ok": true]
    case "activate":
        guard let pid = num(r["pid"]), let app = NSRunningApplication(processIdentifier: pid_t(pid)) else { throw Fail(msg: "这个应用没在运行") }
        _ = onMain { app.activate() }
        return ["ok": true]
    case "ax_tree":
        guard let pid = num(r["pid"]) else { throw Fail(msg: "没有 pid") }
        return try axTree(pid: pid_t(pid), maxNodes: Int(num(r["max"]) ?? 250))
    case "ax_press":
        guard let pid = num(r["pid"]), let path = r["id"] as? String else { throw Fail(msg: "要 pid 和元素编号") }
        let el = try element(pid: pid_t(pid), path: path)
        let err = AXUIElementPerformAction(el, kAXPressAction as CFString)
        if err != .success { throw Fail(msg: "这个元素按不下去（\(err.rawValue)）：试试用 click 点它的位置") }
        return ["ok": true, "role": str(el, kAXRoleAttribute) ?? "", "title": str(el, kAXTitleAttribute) ?? str(el, kAXDescriptionAttribute) ?? ""]
    case "ax_set":
        guard let pid = num(r["pid"]), let path = r["id"] as? String, let value = r["value"] as? String else {
            throw Fail(msg: "要 pid、元素编号和内容")
        }
        let el = try element(pid: pid_t(pid), path: path)
        if isSecure(el) { throw Fail(msg: "PASSWORD:这是密码框") }
        var settable: DarwinBoolean = false
        AXUIElementIsAttributeSettable(el, kAXValueAttribute as CFString, &settable)
        if !settable.boolValue { throw Fail(msg: "这个元素的内容不能直接设置：先 press / click 它，再用 type 输入") }
        let err = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, value as CFString)
        if err != .success { throw Fail(msg: "没能设置内容（\(err.rawValue)）") }
        return ["ok": true]
    case "overlay":
        let on = (r["on"] as? Bool) ?? true
        let text = r["text"] as? String ?? "cc-free 正在操控电脑 · ⌃⌥Q 或菜单栏停止"
        if !noUI { onMain { if on { UI.shared.showBar(text) } else { UI.shared.hideBar() } } }
        return ["ok": true]
    case "status":
        return ["stopped": stopState.reason as Any]
    case "stop":
        stopState.stop(r["why"] as? String ?? "cc-free 停止了电脑操控")
        return ["ok": true]
    case "quit":
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { exit(0) }
        return ["ok": true]
    default:
        throw Fail(msg: "没有这个命令：\(cmd)")
    }
}

// ---- the socket -------------------------------------------------------------------------------------------------------
func serveClient(_ fd: Int32) {
    defer { close(fd) }
    var buf = [UInt8](repeating: 0, count: 65536)
    var data = Data()
    while true {
        let n = read(fd, &buf, buf.count)
        if n <= 0 { return }
        data.append(contentsOf: buf[0..<n])
        if data.count > 4_000_000 { return }
        while let nl = data.firstIndex(of: 10) {
            let line = data.subdata(in: data.startIndex..<nl)
            data.removeSubrange(data.startIndex...nl)
            var reply: [String: Any]
            do {
                guard let obj = try JSONSerialization.jsonObject(with: line) as? [String: Any] else { throw Fail(msg: "不是 JSON 对象") }
                reply = try handle(obj)
                reply["ok"] = reply["ok"] ?? true
            } catch let f as Fail {
                reply = ["ok": false, "error": f.msg]
            } catch {
                reply = ["ok": false, "error": "\(error)"]
            }
            var out = (try? JSONSerialization.data(withJSONObject: reply)) ?? Data("{\"ok\":false}".utf8)
            out.append(10)
            out.withUnsafeBytes { p in
                var off = 0
                while off < out.count {
                    let w = write(fd, p.baseAddress!.advanced(by: off), out.count - off)
                    if w <= 0 { return }
                    off += w
                }
            }
        }
    }
}

func startServer(_ path: String) -> Bool {
    unlink(path)
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    if fd < 0 { return false }
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8)
    guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return false }
    withUnsafeMutableBytes(of: &addr.sun_path) { p in
        for (i, b) in bytes.enumerated() { p[i] = b }
        p[bytes.count] = 0
    }
    let old = umask(0o077)                                     // the socket is only ever ours (0600)
    let ok = withUnsafePointer(to: &addr) {
        $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
    }
    umask(old)
    if ok != 0 || listen(fd, 8) != 0 { return false }
    chmod(path, 0o600)
    Thread.detachNewThread {
        while true {
            let c = accept(fd, nil, nil)
            if c < 0 { continue }
            Thread.detachNewThread { serveClient(c) }
        }
    }
    return true
}

// ---- main ---------------------------------------------------------------------------------------------------------------
if selftest {
    let b = mainBounds()
    let w = listWindows()
    let report: [String: Any] = ["version": VERSION, "accessibility": AXIsProcessTrusted(),
                                 "screen": CGPreflightScreenCaptureAccess(), "w": Int(b.width), "h": Int(b.height),
                                 "windows": w.count, "secure": secureNow()["secure"] as Any]
    let d = (try? JSONSerialization.data(withJSONObject: report)) ?? Data()
    print(String(data: d, encoding: .utf8) ?? "{}")
    exit(0)
}

guard !socketPath.isEmpty, startServer(socketPath) else {
    FileHandle.standardError.write("cc-free computer helper: --socket PATH is needed (and must be usable)\n".data(using: .utf8)!)
    exit(2)
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)                            // no Dock icon, no menu of its own
if !noUI { UI.shared.setUp() }
if parentPid > 0 {
    Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { _ in
        if kill(parentPid, 0) != 0 && errno == ESRCH {         // computer control switched off / the engine ended
            unlink(socketPath)
            exit(0)
        }
    }
}
app.run()
