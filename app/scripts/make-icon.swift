#!/usr/bin/env swift
// Render app/Support/AppIcon.svg into app/Support/AppIcon.icns (16 to 512 pt, @1x and @2x) with AppKit's
// SVG support and iconutil. Run again after editing the SVG:
//
//   swift app/scripts/make-icon.swift [PREVIEW_DIR]
//
// With PREVIEW_DIR, it also writes icon_1024.png, icon_128.png and icon_32.png there.
import AppKit

let support = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../Support").standardized
guard let svg = NSImage(contentsOf: support.appendingPathComponent("AppIcon.svg")) else {
    fatalError("cannot read AppIcon.svg")
}

func png(_ px: Int, to url: URL) throws {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    NSGraphicsContext.current?.imageInterpolation = .high
    svg.draw(in: NSRect(x: 0, y: 0, width: px, height: px))
    NSGraphicsContext.restoreGraphicsState()
    try rep.representation(using: .png, properties: [:])!.write(to: url)
}

let iconset = FileManager.default.temporaryDirectory.appendingPathComponent("AppIcon.iconset")
try? FileManager.default.removeItem(at: iconset)
try FileManager.default.createDirectory(at: iconset, withIntermediateDirectories: true)
for pt in [16, 32, 128, 256, 512] {
    try png(pt, to: iconset.appendingPathComponent("icon_\(pt)x\(pt).png"))
    try png(pt * 2, to: iconset.appendingPathComponent("icon_\(pt)x\(pt)@2x.png"))
}

let iconutil = Process()
iconutil.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
iconutil.arguments = ["-c", "icns", iconset.path, "-o", support.appendingPathComponent("AppIcon.icns").path]
try iconutil.run()
iconutil.waitUntilExit()
guard iconutil.terminationStatus == 0 else { fatalError("iconutil failed") }
print("Wrote \(support.appendingPathComponent("AppIcon.icns").path)")

if CommandLine.arguments.count > 1 {
    let dir = URL(fileURLWithPath: CommandLine.arguments[1])
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    for px in [1024, 128, 32] { try png(px, to: dir.appendingPathComponent("icon_\(px).png")) }
    print("Previews in \(dir.path)")
}
