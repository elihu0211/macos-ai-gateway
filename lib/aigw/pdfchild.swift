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

private final class PdfiumBackend {
    private let handle: UnsafeMutableRawPointer
    private let initLibrary: @convention(c) () -> Void
    private let loadMemDocument: @convention(c) (UnsafeRawPointer, Int32, UnsafePointer<CChar>?) -> UnsafeMutableRawPointer?
    private let getPageCount: @convention(c) (UnsafeMutableRawPointer) -> Int32
    private let getPageSizeByIndex: @convention(c) (UnsafeMutableRawPointer, Int32, UnsafeMutablePointer<Double>, UnsafeMutablePointer<Double>) -> Int32
    private let loadPage: @convention(c) (UnsafeMutableRawPointer, Int32) -> UnsafeMutableRawPointer?
    private let closePage: @convention(c) (UnsafeMutableRawPointer) -> Void
    private let closeDocument: @convention(c) (UnsafeMutableRawPointer) -> Void
    private let bitmapCreateEx: @convention(c) (Int32, Int32, Int32, UnsafeMutableRawPointer, Int32) -> UnsafeMutableRawPointer?
    private let bitmapFillRect: @convention(c) (UnsafeMutableRawPointer, Int32, Int32, Int32, Int32, UInt64) -> Void
    private let bitmapDestroy: @convention(c) (UnsafeMutableRawPointer) -> Void
    private let renderPageBitmap: @convention(c) (UnsafeMutableRawPointer, UnsafeMutableRawPointer, Int32, Int32, Int32, Int32, Int32, Int32) -> Void
    private let initFormFill: @convention(c) (UnsafeMutableRawPointer, UnsafeMutableRawPointer) -> UnsafeMutableRawPointer?
    private let exitFormFill: @convention(c) (UnsafeMutableRawPointer) -> Void
    private let fflDraw: @convention(c) (UnsafeMutableRawPointer, UnsafeMutableRawPointer, UnsafeMutableRawPointer, Int32, Int32, Int32, Int32, Int32, Int32) -> Void

    private var pinnedData: UnsafeMutableRawPointer? = nil
    private var doc: UnsafeMutableRawPointer? = nil
    private var formInfo: UnsafeMutableRawPointer? = nil
    private var formHandle: UnsafeMutableRawPointer? = nil
    private(set) var pageCount: Int = 0

    init?(libraryPath: String) {
        guard let h = dlopen(libraryPath, RTLD_NOW | RTLD_LOCAL) else {
            return nil
        }
        func sym<T>(_ name: String, as type: T.Type) -> T? {
            guard let ptr = dlsym(h, name) else { return nil }
            return unsafeBitCast(ptr, to: type)
        }
        guard
            let initLib = sym("FPDF_InitLibrary", as: (@convention(c) () -> Void).self),
            let loadMem = sym("FPDF_LoadMemDocument", as: (@convention(c) (UnsafeRawPointer, Int32, UnsafePointer<CChar>?) -> UnsafeMutableRawPointer?).self),
            let getCount = sym("FPDF_GetPageCount", as: (@convention(c) (UnsafeMutableRawPointer) -> Int32).self),
            let getSize = sym("FPDF_GetPageSizeByIndex", as: (@convention(c) (UnsafeMutableRawPointer, Int32, UnsafeMutablePointer<Double>, UnsafeMutablePointer<Double>) -> Int32).self),
            let lPage = sym("FPDF_LoadPage", as: (@convention(c) (UnsafeMutableRawPointer, Int32) -> UnsafeMutableRawPointer?).self),
            let cPage = sym("FPDF_ClosePage", as: (@convention(c) (UnsafeMutableRawPointer) -> Void).self),
            let cDoc = sym("FPDF_CloseDocument", as: (@convention(c) (UnsafeMutableRawPointer) -> Void).self),
            let bCreateEx = sym("FPDFBitmap_CreateEx", as: (@convention(c) (Int32, Int32, Int32, UnsafeMutableRawPointer, Int32) -> UnsafeMutableRawPointer?).self),
            let bFill = sym("FPDFBitmap_FillRect", as: (@convention(c) (UnsafeMutableRawPointer, Int32, Int32, Int32, Int32, UInt64) -> Void).self),
            let bDestroy = sym("FPDFBitmap_Destroy", as: (@convention(c) (UnsafeMutableRawPointer) -> Void).self),
            let rPage = sym("FPDF_RenderPageBitmap", as: (@convention(c) (UnsafeMutableRawPointer, UnsafeMutableRawPointer, Int32, Int32, Int32, Int32, Int32, Int32) -> Void).self),
            let iForm = sym("FPDFDOC_InitFormFillEnvironment", as: (@convention(c) (UnsafeMutableRawPointer, UnsafeMutableRawPointer) -> UnsafeMutableRawPointer?).self),
            let eForm = sym("FPDFDOC_ExitFormFillEnvironment", as: (@convention(c) (UnsafeMutableRawPointer) -> Void).self),
            let drawF = sym("FPDF_FFLDraw", as: (@convention(c) (UnsafeMutableRawPointer, UnsafeMutableRawPointer, UnsafeMutableRawPointer, Int32, Int32, Int32, Int32, Int32, Int32) -> Void).self)
        else {
            dlclose(h)
            return nil
        }
        self.handle = h
        self.initLibrary = initLib
        self.loadMemDocument = loadMem
        self.getPageCount = getCount
        self.getPageSizeByIndex = getSize
        self.loadPage = lPage
        self.closePage = cPage
        self.closeDocument = cDoc
        self.bitmapCreateEx = bCreateEx
        self.bitmapFillRect = bFill
        self.bitmapDestroy = bDestroy
        self.renderPageBitmap = rPage
        self.initFormFill = iForm
        self.exitFormFill = eForm
        self.fflDraw = drawF
        self.initLibrary()
    }

    func open(data: Data) -> Bool {
        let count = data.count
        guard count > 0, count <= Int(Int32.max) else { return false }
        let buf = UnsafeMutableRawPointer.allocate(byteCount: count, alignment: 16)
        data.copyBytes(to: buf.assumingMemoryBound(to: UInt8.self), count: count)
        guard let opened = loadMemDocument(buf, Int32(count), nil) else {
            buf.deallocate()
            return false
        }
        self.pinnedData = buf
        self.doc = opened
        self.pageCount = Int(getPageCount(opened))
        let fi = UnsafeMutableRawPointer.allocate(byteCount: 512, alignment: 16)
        fi.initializeMemory(as: UInt8.self, repeating: 0, count: 512)
        fi.storeBytes(of: Int32(2), as: Int32.self)
        self.formInfo = fi
        self.formHandle = initFormFill(opened, fi)
        return true
    }

    func pageSize(index: Int) -> (Double, Double)? {
        guard let doc = doc, index >= 0, index < pageCount else { return nil }
        var w: Double = 0
        var h: Double = 0
        guard getPageSizeByIndex(doc, Int32(index), &w, &h) != 0 else { return nil }
        return (w, h)
    }

    func sendPageRGB(fd: Int32, index: Int, scale: Double) -> Bool {
        guard let doc = doc,
              let (pageW, pageH) = pageSize(index: index),
              let page = loadPage(doc, Int32(index)) else {
            return false
        }
        defer { closePage(page) }
        let width = max(1, Int((pageW * scale).rounded()))
        let height = max(1, Int((pageH * scale).rounded()))
        let stride = width * 4
        let bgrxCount = stride * height
        if reusableRGBX.count < bgrxCount {
            reusableRGBX = [UInt8](repeating: 0, count: bgrxCount)
        }
        let rgbCount = width * height * 3
        if reusableRGB.count < rgbCount {
            reusableRGB = [UInt8](repeating: 0, count: rgbCount)
        }
        let rendered = reusableRGBX.withUnsafeMutableBytes { raw -> Bool in
            guard let base = raw.baseAddress,
                  let bmp = bitmapCreateEx(Int32(width), Int32(height), 3 /* FPDFBitmap_BGRx */, base, Int32(stride)) else {
                return false
            }
            defer { bitmapDestroy(bmp) }
            bitmapFillRect(bmp, 0, 0, Int32(width), Int32(height), 0xFFFFFFFF)
            renderPageBitmap(bmp, page, 0, 0, Int32(width), Int32(height), 0, 0x01 /* FPDF_ANNOT */)
            if let fh = formHandle {
                fflDraw(fh, bmp, page, 0, 0, Int32(width), Int32(height), 0, 0x01)
            }
            return true
        }
        guard rendered else { return false }
        var converted = kvImageNoError
        reusableRGBX.withUnsafeMutableBytes { srcRaw in
            reusableRGB.withUnsafeMutableBytes { dstRaw in
                var srcBuf = vImage_Buffer(data: srcRaw.baseAddress!, height: vImagePixelCount(height),
                                           width: vImagePixelCount(width), rowBytes: stride)
                var dstBuf = vImage_Buffer(data: dstRaw.baseAddress!, height: vImagePixelCount(height),
                                           width: vImagePixelCount(width), rowBytes: width * 3)
                converted = vImageConvert_BGRA8888toRGB888(&srcBuf, &dstBuf, vImage_Flags(kvImageNoFlags))
            }
        }
        guard converted == kvImageNoError else { return false }
        sendJSON(fd: fd, ["width": width, "height": height])
        reusableRGB.withUnsafeBytes { raw in
            if let base = raw.baseAddress, rgbCount > 0 {
                writeAll(fd: fd, data: base, count: rgbCount)
            }
        }
        return true
    }

    deinit {
        if let fh = formHandle { exitFormFill(fh) }
        if let fi = formInfo { fi.deallocate() }
        if let d = doc { closeDocument(d) }
        if let p = pinnedData { p.deallocate() }
        dlclose(handle)
    }
}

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

// Load libpdfium.dylib before entering the sandbox so no extra file-read rules are needed.
private let pdfium: PdfiumBackend? = {
    guard let libPath = ProcessInfo.processInfo.environment["PDFIUM_LIB"], !libPath.isEmpty else {
        return nil
    }
    return PdfiumBackend(libraryPath: libPath)
}()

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

if let pdfium = pdfium {
    guard pdfium.open(data: pdfData) else {
        sendJSON(fd: outFd, ["refused": "Unreadable"])
        exit(0)
    }
    let pageCount = pdfium.pageCount
    sendJSON(fd: outFd, ["count": pageCount])
    while let line = reader.readLine() {
        guard let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
              let pageIndex = obj["page"] as? Int,
              pageIndex >= 0,
              pageIndex < pageCount else {
            sendJSON(fd: outFd, ["refused": "IndexError"])
            continue
        }
        if let scaleNum = obj["scale"] as? NSNumber {
            let scale = scaleNum.doubleValue
            if !scale.isFinite || scale <= 0 {
                sendJSON(fd: outFd, ["refused": "ValueError"])
                continue
            }
            if !pdfium.sendPageRGB(fd: outFd, index: pageIndex, scale: scale) {
                sendJSON(fd: outFd, ["refused": "RenderError"])
            }
        } else if let (w, h) = pdfium.pageSize(index: pageIndex) {
            sendJSON(fd: outFd, ["width": w, "height": h])
        } else {
            sendJSON(fd: outFd, ["refused": "IndexError"])
        }
    }
    exit(0)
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
