// make_mac_icon.swift - draws cc-free's macOS app icon: the same open ring + dot as gui/web/icon.svg (make_icon.py),
// on the macOS icon grid (1024 canvas, 824 rounded tile, soft shadow). Writes gui/web/icon.icns.
//
//     swift gui/tools/make_mac_icon.swift        (Xcode command line tools; only to regenerate the committed icon.icns)
//
// Every size is drawn from the vectors, not scaled down from the big one. Geometry is make_icon.py's 64-unit box.
import AppKit
import Foundation

let TILE = NSColor(srgbRed: 0xF4 / 255.0, green: 0xEF / 255.0, blue: 0xE6 / 255.0, alpha: 1)
let INK = NSColor(srgbRed: 0xC1 / 255.0, green: 0x5F / 255.0, blue: 0x3C / 255.0, alpha: 1)
let RING_R = 18.0, RING_W = 6.0            // 64-unit box, centre (32, 32)
let START = -55.0, SWEEP = 254.6           // degrees, clockwise from 3 o'clock (y down), as in make_icon.py
let DOT = (x: 33.0, y: 32.0, r: 4.0)

func render(_ px: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = ctx
    let g = ctx.cgContext
    let k = Double(px) / 1024.0
    g.translateBy(x: 0, y: CGFloat(px))      // y down, like the SVG
    g.scaleBy(x: CGFloat(k), y: CGFloat(-k))
    // the tile: 824 x 824 at (100, 100), macOS-style corner radius, a soft shadow below it
    let tile = CGRect(x: 100, y: 100, width: 824, height: 824)
    let shape = CGPath(roundedRect: tile, cornerWidth: 185, cornerHeight: 185, transform: nil)
    g.saveGState()
    g.setShadow(offset: CGSize(width: 0, height: -10 * k), blur: CGFloat(28 * k),
                color: NSColor(white: 0, alpha: 0.28).cgColor)
    g.addPath(shape)
    g.setFillColor(TILE.cgColor)
    g.fillPath()
    g.restoreGState()
    g.addPath(shape)
    g.setStrokeColor(NSColor(white: 0, alpha: 0.07).cgColor)
    g.setLineWidth(2)
    g.strokePath()
    // the mark, from the 64-unit box: its tile 2..62 maps onto 100..924
    let s = 824.0 / 60.0, o = 100.0 - 2 * s
    func P(_ x: Double, _ y: Double) -> CGPoint { CGPoint(x: o + x * s, y: o + y * s) }
    let ring = CGMutablePath()
    let n = 240
    for i in 0...n {
        let a = (START + SWEEP * Double(i) / Double(n)) * .pi / 180
        let p = P(32 + RING_R * cos(a), 32 + RING_R * sin(a))
        if i == 0 { ring.move(to: p) } else { ring.addLine(to: p) }
    }
    g.addPath(ring)
    g.setStrokeColor(INK.cgColor)
    g.setLineWidth(CGFloat(RING_W * s))
    g.setLineCap(.round)
    g.setLineJoin(.round)
    g.strokePath()
    let c = P(DOT.x, DOT.y), r = DOT.r * s
    g.setFillColor(INK.cgColor)
    g.fillEllipse(in: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r))
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

let tools = URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent()
let web = tools.deletingLastPathComponent().appendingPathComponent("web")
let set = FileManager.default.temporaryDirectory.appendingPathComponent("cc-free-\(getpid()).iconset")
try? FileManager.default.removeItem(at: set)
try FileManager.default.createDirectory(at: set, withIntermediateDirectories: true)
for base in [16, 32, 128, 256, 512] {
    try render(base).write(to: set.appendingPathComponent("icon_\(base)x\(base).png"))
    try render(base * 2).write(to: set.appendingPathComponent("icon_\(base)x\(base)@2x.png"))
}
try render(1024).write(to: tools.appendingPathComponent("icon-preview-mac.png"))
let p = Process()
p.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
p.arguments = ["-c", "icns", set.path, "-o", web.appendingPathComponent("icon.icns").path]
try p.run()
p.waitUntilExit()
try? FileManager.default.removeItem(at: set)
guard p.terminationStatus == 0 else { print("iconutil failed"); exit(1) }
print("wrote \(web.appendingPathComponent("icon.icns").path) and tools/icon-preview-mac.png")
