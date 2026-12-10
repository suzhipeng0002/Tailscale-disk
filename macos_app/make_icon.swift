import Cocoa

guard CommandLine.arguments.count >= 3 else {
    fputs("Usage: swift make_icon.swift <input_image> <output_png>\n", stderr)
    exit(1)
}

let inputPath = CommandLine.arguments[1]
let outputPath = CommandLine.arguments[2]

guard let srcImage = NSImage(contentsOfFile: inputPath),
      let cgImage = srcImage.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    fputs("Failed to load image: \(inputPath)\n", stderr)
    exit(1)
}

let size: CGFloat = 1024
let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: Int(size),
    pixelsHigh: Int(size),
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
)!

NSGraphicsContext.saveGraphicsState()
let ctx = NSGraphicsContext(bitmapImageRep: rep)!
NSGraphicsContext.current = ctx
let cg = ctx.cgContext
cg.interpolationQuality = .high

// macOS Big Sur / Sequoia icon safe inset & squircle corner radius
let inset: CGFloat = 92
let cardRect = CGRect(x: inset, y: inset, width: size - inset * 2, height: size - inset * 2)
let cornerRadius: CGFloat = 190
let cardPath = NSBezierPath(roundedRect: cardRect, xRadius: cornerRadius, yRadius: cornerRadius)

// Subtle macOS Dock drop shadow
cg.saveGState()
let shadow = NSShadow()
shadow.shadowColor = NSColor(calibratedWhite: 0, alpha: 0.45)
shadow.shadowOffset = NSSize(width: 0, height: -18)
shadow.shadowBlurRadius = 32
shadow.set()
NSColor(calibratedWhite: 0.05, alpha: 1).setFill()
cardPath.fill()
cg.restoreGState()

// Clip to rounded squircle and draw source image slightly overscanned (1.08x) to eliminate any outer JPG border
cg.saveGState()
cardPath.addClip()
let overscan: CGFloat = 1.08
let drawW = cardRect.width * overscan
let drawH = cardRect.height * overscan
let drawRect = CGRect(
    x: cardRect.midX - drawW / 2,
    y: cardRect.midY - drawH / 2,
    width: drawW,
    height: drawH
)
cg.draw(cgImage, in: drawRect)

// Crisp subtle glass edge rim
let rimPath = NSBezierPath(roundedRect: cardRect.insetBy(dx: 2, dy: 2), xRadius: cornerRadius - 2, yRadius: cornerRadius - 2)
rimPath.lineWidth = 4
NSColor(calibratedWhite: 1.0, alpha: 0.14).setStroke()
rimPath.stroke()
cg.restoreGState()

NSGraphicsContext.restoreGraphicsState()

let pngData = rep.representation(using: .png, properties: [:])!
try pngData.write(to: URL(fileURLWithPath: outputPath))
print("Generated \(outputPath)")
