#!/usr/bin/env swift
// Turns the (full-bleed, OS-masks-itself) iOS icon artwork into a macOS-style
// template icon: the same artwork shrunk onto a squircle body sized and
// padded the way every other icon in the Dock is, with a soft drop shadow
// underneath it. macOS does not mask app icons itself — an icon shipped
// full-bleed to the edge of its canvas (as iOS wants it) looks like a stray
// square tile among the rounded ones next to it in the Dock.
//
// Usage: swift gen-macos-icon.swift <source-1024.png> <dest-1024.png>

import AppKit
import CoreGraphics
import Foundation

let args = CommandLine.arguments
guard args.count == 3 else {
    FileHandle.standardError.write("usage: gen-macos-icon.swift <source.png> <dest.png>\n".data(using: .utf8)!)
    exit(1)
}
let sourcePath = args[1]
let destPath = args[2]

let canvas: CGFloat = 1024
// The standard macOS "squircle safe area": roughly 80% of the canvas, so the
// icon reads at the same visual size as the system's own rounded-square
// icons once the padding and shadow are in place.
let bodySize: CGFloat = 824
let inset = (canvas - bodySize) / 2

guard let sourceImage = NSImage(contentsOfFile: sourcePath) else {
    FileHandle.standardError.write("could not load \(sourcePath)\n".data(using: .utf8)!)
    exit(1)
}

// A true superellipse (|x/a|^n + |y/a|^n = 1, n = 5) rather than a
// quarter-circle rounded rect — that continuous corner curvature is what
// makes Apple's own icons ("squircles") read differently from a plain
// rounded-rect mask at this size.
func superellipsePath(rect: CGRect, exponent n: CGFloat, samples: Int = 720) -> CGPath {
    let cx = rect.midX
    let cy = rect.midY
    let a = rect.width / 2
    let b = rect.height / 2
    let path = CGMutablePath()
    for i in 0...samples {
        let t = CGFloat(i) / CGFloat(samples) * 2 * .pi
        let cosT = cos(t)
        let sinT = sin(t)
        let x = cx + a * copysign(pow(abs(cosT), 2 / n), cosT)
        let y = cy + b * copysign(pow(abs(sinT), 2 / n), sinT)
        if i == 0 {
            path.move(to: CGPoint(x: x, y: y))
        } else {
            path.addLine(to: CGPoint(x: x, y: y))
        }
    }
    path.closeSubpath()
    return path
}

let bodyRect = CGRect(x: inset, y: inset, width: bodySize, height: bodySize)
let squirclePath = superellipsePath(rect: bodyRect, exponent: 5)

let colorSpace = CGColorSpaceCreateDeviceRGB()
guard let ctx = CGContext(
    data: nil,
    width: Int(canvas),
    height: Int(canvas),
    bitsPerComponent: 8,
    bytesPerRow: 0,
    space: colorSpace,
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
) else {
    FileHandle.standardError.write("could not create bitmap context\n".data(using: .utf8)!)
    exit(1)
}

// Pass 1: cast the shadow by filling the squircle with an opaque shape while
// a shadow is armed. Pass 2 (below, shadow off) draws the real artwork over
// the top of this fill, so only the soft edge that pokes out past the body
// survives — exactly what "a subtle shadow under the icon" means in practice.
ctx.saveGState()
ctx.setShadow(offset: CGSize(width: 0, height: -10), blur: 28, color: CGColor(red: 0, green: 0, blue: 0, alpha: 0.45))
ctx.addPath(squirclePath)
ctx.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1))
ctx.fillPath()
ctx.restoreGState()

// Pass 2: clip to the squircle and draw the source artwork scaled to fill it.
ctx.saveGState()
ctx.addPath(squirclePath)
ctx.clip()

var rect = CGRect(x: 0, y: 0, width: sourceImage.size.width, height: sourceImage.size.height)
guard let cgSource = sourceImage.cgImage(forProposedRect: &rect, context: nil, hints: nil) else {
    FileHandle.standardError.write("could not rasterize source image\n".data(using: .utf8)!)
    exit(1)
}
ctx.draw(cgSource, in: bodyRect)
ctx.restoreGState()

guard let outputImage = ctx.makeImage() else {
    FileHandle.standardError.write("could not render output image\n".data(using: .utf8)!)
    exit(1)
}

let rep = NSBitmapImageRep(cgImage: outputImage)
guard let pngData = rep.representation(using: .png, properties: [:]) else {
    FileHandle.standardError.write("could not encode PNG\n".data(using: .utf8)!)
    exit(1)
}

do {
    try pngData.write(to: URL(fileURLWithPath: destPath))
} catch {
    FileHandle.standardError.write("could not write \(destPath): \(error)\n".data(using: .utf8)!)
    exit(1)
}

print("wrote \(destPath)")
