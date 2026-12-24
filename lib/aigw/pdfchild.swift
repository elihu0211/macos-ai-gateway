// Native macOS PDF sandbox child process matching lib/aigw/pdfchild.py's JSON-line + RGB protocol.
// Compile: swiftc -O lib/aigw/pdfchild.swift -o lib/aigw/pdfchild-native
import Accelerate
import CoreGraphics
import Darwin
import Foundation
import PDFKit

@_silgen_name("sandbox_init")
private func sandboxInit(
    _ profile: UnsafePointer<CChar>,
    _ flags: UInt64,
    _ errorbuf: UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>
) -> Int32

@_silgen_name("sandbox_free_error")
private func sandboxFreeError(_ errorbuf: UnsafeMutablePointer<CChar>)

private func resolveRealPath(_ path: String) -> String {
    guard let ptr = realpath(path, nil) else {
        return path
    }
    defer { free(ptr) }
    return String(cString: ptr)
}

private func sbplQuote(_ value: String) -> String {
    var out = "\""
    for ch in value {
        if ch == "\\" || ch == "\"" {
            out.append("\\")
        }
        out.append(ch)
    }
    out.append("\"")
    return out
}

private func closeTheSandbox(file: String?) throws {
    let homeFonts = (NSHomeDirectory() as NSString).appendingPathComponent("Library/Fonts")
    let folders = ["/System", "/usr/lib", "/usr/share", "/Library/Fonts", homeFonts]
    var rules: [String] = folders.map { "(subpath \(sbplQuote(resolveRealPath($0))))" }
    if let file = file {
        rules.append("(literal \(sbplQuote(resolveRealPath(file))))")
    }
    let profile = "(version 1)(deny default)(deny process-info*)(allow file-read-metadata)(allow file-read* \(rules.joined(separator: " ")))"
    var errPtr: UnsafeMutablePointer<CChar>? = nil
    let rc = profile.withCString { cstr in
        sandboxInit(cstr, 0, &errPtr)
    }
    if rc != 0 {
        let message: String
        if let errPtr = errPtr {
            message = String(cString: errPtr)
            sandboxFreeError(errPtr)
        } else {
            message = "unknown error"
        }
        throw NSError(domain: "sandbox_init", code: Int(rc), userInfo: [NSLocalizedDescriptionKey: "sandbox_init: \(message)"])
    }
}

private func startParentWatcher(parentPid: pid_t) {
    let thread = Thread {
        while getppid() == parentPid {
            usleep(500_000)
        }
        _exit(1)
    }
    thread.start()
}

private final class StdinReader {
    private var buf: [UInt8] = []
    private var pos: Int = 0
    private var eof: Bool = false

    private func refill() -> Bool {
        if eof { return false }
        var chunk = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = read(STDIN_FILENO, &chunk, chunk.count)
            if n > 0 {
                if pos > 0 {
                    buf.removeFirst(pos)
                    pos = 0
                }
                buf.append(contentsOf: chunk[0..<n])
                return true
            } else if n == 0 {
                eof = true
                return false
            } else if errno == EINTR {
                continue
            } else {
                eof = true
                return false
            }
        }
    }

    func readLine() -> Data? {
        while true {
            if let idx = buf[pos...].firstIndex(of: 0x0A) {
                let line = Data(buf[pos...idx])
                pos = idx + 1
                return line
            }
            if !refill() {
                if pos < buf.count {
                    let rest = Data(buf[pos...])
                    pos = buf.count
                    return rest
                }
                return nil
            }
        }
    }

    func readExact(_ count: Int) -> Data? {
        var out = Data()
        out.reserveCapacity(count)
        while out.count < count {
            let available = buf.count - pos
            if available > 0 {
                let take = min(available, count - out.count)
                out.append(contentsOf: buf[pos..<(pos + take)])
                pos += take
            } else if !refill() {
                return nil
            }
        }
        return out
    }
}

private func writeAll(fd: Int32, data: UnsafeRawPointer, count: Int) {
    var written = 0
    while written < count {
        let n = write(fd, data.advanced(by: written), count - written)
        if n > 0 {
            written += n
        } else if n == -1 && errno == EINTR {
            continue
        } else {
            _exit(1)
        }
    }
}

private func writeAll(fd: Int32, data: Data) {
    data.withUnsafeBytes { raw in
        if let base = raw.baseAddress, raw.count > 0 {
            writeAll(fd: fd, data: base, count: raw.count)
        }
    }
}

private func sendJSON(fd: Int32, _ object: [String: Any], payload: Data? = nil) {
    guard var line = try? JSONSerialization.data(withJSONObject: object) else {
        _exit(1)
    }
    line.append(0x0A)
    writeAll(fd: fd, data: line)
    if let payload = payload, !payload.isEmpty {
        writeAll(fd: fd, data: payload)
    }
}

private var reusableRGBX = [UInt8]()
private var reusableRGB = [UInt8]()

private func sendPageRGB(fd: Int32, page: PDFPage, scale: Double) -> Bool {
    guard let (w, h, rgbCount) = renderPageIntoReusable(page: page, scale: scale) else {
        return false
    }
    sendJSON(fd: fd, ["width": w, "height": h])
    reusableRGB.withUnsafeBytes { raw in
        if let base = raw.baseAddress, rgbCount > 0 {
            writeAll(fd: fd, data: base, count: rgbCount)
        }
    }
    return true
}

private func renderPageIntoReusable(page: PDFPage, scale: Double) -> (Int, Int, Int)? {
    let bounds = page.bounds(for: .mediaBox)
    let rotation = ((page.rotation % 360) + 360) % 360
    let pageW = (rotation == 90 || rotation == 270) ? bounds.height : bounds.width
    let pageH = (rotation == 90 || rotation == 270) ? bounds.width : bounds.height
    let width = max(1, Int((Double(pageW) * scale).rounded()))
    let height = max(1, Int((Double(pageH) * scale).rounded()))
    let bytesPerRow = width * 4
    let rgbxCount = bytesPerRow * height
    if reusableRGBX.count < rgbxCount {
        reusableRGBX = [UInt8](repeating: 0, count: rgbxCount)
    }
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let ok = reusableRGBX.withUnsafeMutableBytes { raw -> Bool in
        guard let base = raw.baseAddress,
              let ctx = CGContext(
                data: base,
                width: width,
                height: height,
                bitsPerComponent: 8,
                bytesPerRow: bytesPerRow,
                space: colorSpace,
                bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
              ) else {
            return false
        }
        ctx.setFillColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 1.0)
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        ctx.scaleBy(x: CGFloat(scale), y: CGFloat(scale))
        ctx.saveGState()
        switch rotation {
        case 90:
            ctx.translateBy(x: 0, y: pageH)
            ctx.rotate(by: -.pi / 2)
        case 180:
            ctx.translateBy(x: pageW, y: pageH)
            ctx.rotate(by: .pi)
        case 270:
            ctx.translateBy(x: pageW, y: 0)
            ctx.rotate(by: .pi / 2)
        default:
            break
        }
        ctx.translateBy(x: -bounds.origin.x, y: -bounds.origin.y)
        page.draw(with: .mediaBox, to: ctx)
        ctx.restoreGState()
        return true
    }
    guard ok else { return nil }
    let rgbCount = width * height * 3
    if reusableRGB.count < rgbCount {
        reusableRGB = [UInt8](repeating: 0, count: rgbCount)
    }
    var converted = kvImageNoError
    reusableRGBX.withUnsafeMutableBytes { srcRaw in
        reusableRGB.withUnsafeMutableBytes { dstRaw in
            var srcBuf = vImage_Buffer(data: srcRaw.baseAddress!, height: vImagePixelCount(height),
                                       width: vImagePixelCount(width), rowBytes: bytesPerRow)
            var dstBuf = vImage_Buffer(data: dstRaw.baseAddress!, height: vImagePixelCount(height),
                                       width: vImagePixelCount(width), rowBytes: width * 3)
            converted = vImageConvert_RGBA8888toRGB888(&srcBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
        }
    }
    guard converted == kvImageNoError else { return nil }
    return (width, height, rgbCount)
}

let args = CommandLine.arguments
guard args.count >= 2, let parentPid = Int32(args[1]) else {
    fputs("usage: pdfchild-native PID_OF_PARENT [FILE]\n", stderr)
    exit(2)
}
startParentWatcher(parentPid: parentPid)

let fileArg: String? = args.count > 2 ? resolveRealPath(args[2]) : nil
let outFd = dup(STDOUT_FILENO)
guard outFd >= 0 else { exit(1) }
dup2(STDERR_FILENO, STDOUT_FILENO)

do {
    try closeTheSandbox(file: fileArg)
} catch {
    sendJSON(fd: outFd, ["broken": error.localizedDescription])
    exit(0)
}

private let reader = StdinReader()
let pdfData: Data
if let path = fileArg {
    guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)) else {
        sendJSON(fd: outFd, ["refused": "Unreadable"])
        exit(0)
    }
    pdfData = data
} else {
    guard let lenLine = reader.readLine(),
          let lenStr = String(data: lenLine, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
          let length = Int(lenStr),
          length >= 0,
          let data = reader.readExact(length) else {
        sendJSON(fd: outFd, ["refused": "Unreadable"])
        exit(0)
    }
    pdfData = data
}

guard let document = PDFDocument(data: pdfData), !document.isLocked else {
    sendJSON(fd: outFd, ["refused": "Unreadable"])
    exit(0)
}
let pageCount = document.pageCount
sendJSON(fd: outFd, ["count": pageCount])

while let line = reader.readLine() {
    guard let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
          let pageIndex = obj["page"] as? Int,
          pageIndex >= 0,
          pageIndex < pageCount,
          let page = document.page(at: pageIndex) else {
        sendJSON(fd: outFd, ["refused": "IndexError"])
        continue
    }
    if let scaleNum = obj["scale"] as? NSNumber {
        let scale = scaleNum.doubleValue
        if !scale.isFinite || scale <= 0 {
            sendJSON(fd: outFd, ["refused": "ValueError"])
            continue
        }
        if !sendPageRGB(fd: outFd, page: page, scale: scale) {
            sendJSON(fd: outFd, ["refused": "RenderError"])
        }
    } else {
        let bounds = page.bounds(for: .mediaBox)
        let rotation = ((page.rotation % 360) + 360) % 360
        let w = Double((rotation == 90 || rotation == 270) ? bounds.height : bounds.width)
        let h = Double((rotation == 90 || rotation == 270) ? bounds.width : bounds.height)
        sendJSON(fd: outFd, ["width": w, "height": h])
    }
}
