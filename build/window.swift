// Bookbind's window.
//
// The server underneath is the same Python as always. This process exists so the
// app is a Mac app: its own window and Dock icon, and real Finder panels instead
// of a browser tab and a path typed out by hand. It starts the server, points a
// web view at it, and answers three requests from the page -- pick a folder, pick
// files, show something in the Finder.
//
// Build/make_window.sh compiles this into the universal binary at
// Bookbind.app/Contents/MacOS/Bookbind.

import AppKit
import UniformTypeIdentifiers
import WebKit
import CryptoKit

let fm = FileManager.default

enum Where {
    static let resources = Bundle.main.resourcePath ?? ""
    static let macOS = (Bundle.main.executablePath as NSString? ?? "").deletingLastPathComponent

    /// A frozen server, when this copy carries one (the bundled builds).
    static var frozenServer: String? {
        let p = resources + "/bin/BookbindServer"
        return fm.isExecutableFile(atPath: p) ? p : nil
    }

    /// Where app.py is: beside the server in a release, at the checkout root otherwise.
    static var sourceRoot: String? {
        if fm.fileExists(atPath: resources + "/app.py") { return resources }
        // In a checkout the bundle sits inside the repo, three levels down from the
        // executable: MacOS -> Contents -> Bookbind.app -> the repo root.
        let root = URL(fileURLWithPath: macOS)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .deletingLastPathComponent()
            .path
        return fm.fileExists(atPath: root + "/app.py") ? root : nil
    }

    static var userHome: String {
        if let h = ProcessInfo.processInfo.environment["HOME"], h.hasPrefix("/") {
            return h
        }
        return NSHomeDirectory()
    }

    /// Explicit, app-specific virtual environment discovered even under ordinary Finder PATH.
    static var appVenvDir: String {
        (userHome as NSString).appendingPathComponent("Library/Application Support/Bookbind/venv")
    }

    static var appVenvPython: String {
        appVenvDir + "/bin/python3"
    }

    static var requirementsLockPath: String {
        let bundled = resources + "/requirements-qa.lock"
        if fm.fileExists(atPath: bundled) { return bundled }
        if let root = sourceRoot {
            let local = root + "/requirements-qa.lock"
            if fm.fileExists(atPath: local) { return local }
        }
        return "/Applications/Bookbind.app/Contents/Resources/requirements-qa.lock"
    }

    static var logFile: String {
        let dir = (userHome as NSString).appendingPathComponent("Library/Logs/Bookbind")
        try? fm.createDirectory(atPath: dir, withIntermediateDirectories: true)
        return dir + "/Bookbind.log"
    }
}

struct Trouble: Error {
    let text: String
    init(_ t: String) { text = t }
}

// ---------------------------------------------------------------- small tools

final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

func answered(_ port: Int, _ pid: Int32, _ secret: String) -> Bool {
    let conf = URLSessionConfiguration.ephemeral
    conf.connectionProxyDictionary = [:]
    conf.httpShouldSetCookies = false
    conf.urlCredentialStorage = nil
    let session = URLSession(configuration: conf, delegate: NoRedirect(), delegateQueue: nil)
    defer { session.invalidateAndCancel() }
    let url = URL(string: "http://127.0.0.1:\(port)/ready")!
    var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 0.6)
    req.httpShouldUsePipelining = false
    let done = DispatchSemaphore(value: 0)
    let proof = SHA256.hash(data: Data(("Bookbind readiness:" + secret).utf8)).map { String(format:"%02x", $0) }.joined()
    let result = NSMutableData()
    session.dataTask(with: req) { data, res, _ in
        if let res = res as? HTTPURLResponse, res.statusCode == 200, res.url == url,
           let data, data.count < 512 { result.setData(data) }
        done.signal()
    }.resume()
    guard done.wait(timeout: .now()+1) == .success,
          let obj = try? JSONSerialization.jsonObject(with: result as Data) as? [String:Any]
          else { return false }
    return obj["pid"] as? Int32 == pid && obj["proof"] as? String == proof
}

/// Nothing listening on this port? Then it is ours to take.
func free(_ port: Int) -> Bool {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    var addr = sockaddr_in()
    addr.sin_family = sa_family_t(AF_INET)
    addr.sin_port = in_port_t(UInt16(port).bigEndian)
    addr.sin_addr.s_addr = inet_addr("127.0.0.1")
    let r = withUnsafePointer(to: &addr) { p in
        p.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    return r != 0
}

func runs(_ exe: String, _ args: [String]) -> Bool {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: exe)
    p.arguments = args
    p.standardError = FileHandle.nullDevice
    p.standardOutput = FileHandle.nullDevice
    do { try p.run() } catch { return false }
    p.waitUntilExit()
    return p.terminationStatus == 0
}

struct PythonDiscovery {
    let runnableWithMutagen: String?
    let anyPython: String?
    let appVenvPresent: Bool
}

/// Prefer Bookbind's explicit app-specific virtual environment first so Finder launches
/// work cleanly on PEP 668 externally-managed Homebrew Python without global pip installs.
/// Falls back deterministically to standard Python paths and PATH only if the app venv is
/// absent or does not provide `mutagen`. Never downloads or installs packages automatically.
func findPython() -> PythonDiscovery {
    let appVenvPresent = fm.fileExists(atPath: Where.appVenvDir)
    let appVenvCfg = Where.appVenvDir + "/pyvenv.cfg"
    if appVenvPresent,
       fm.fileExists(atPath: appVenvCfg),
       fm.isExecutableFile(atPath: Where.appVenvPython),
       runs(Where.appVenvPython, ["-c", "import mutagen"]) {
        return PythonDiscovery(runnableWithMutagen: Where.appVenvPython, anyPython: Where.appVenvPython, appVenvPresent: true)
    }

    var candidates = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
    for dir in (ProcessInfo.processInfo.environment["PATH"] ?? "").split(separator: ":") {
        let trimmed = String(dir)
        if !trimmed.isEmpty { candidates.append(trimmed + "/python3") }
    }
    var seen = Set<String>()
    var any: String?
    for c in candidates where seen.insert(c).inserted && fm.isExecutableFile(atPath: c) {
        if any == nil { any = c }
        if runs(c, ["-c", "import mutagen"]) {
            return PythonDiscovery(runnableWithMutagen: c, anyPython: any, appVenvPresent: appVenvPresent)
        }
    }
    return PythonDiscovery(runnableWithMutagen: nil, anyPython: any, appVenvPresent: appVenvPresent)
}

// ------------------------------------------------------------------ the server

// A close during slow startup must cancel exactly the process that this launch
// owns. Publish the child under the same lock as cancellation, including run().
final class StartupTicket {
    private let lock = NSLock()
    private var cancelled = false
    private var child: Process?
    var isCancelled: Bool {
        lock.lock(); defer { lock.unlock() }; return cancelled
    }
    func launch(_ process: Process) throws {
        lock.lock(); defer { lock.unlock() }
        guard !cancelled else { throw CancellationError() }
        try process.run()
        child = process
    }
    func cancel() {
        lock.lock(); defer { lock.unlock() }
        cancelled = true
        if let child, child.isRunning { child.terminate() }
        child = nil
    }
}

final class Server {
    private(set) var process: Process?
    private(set) var owned = false
    private(set) var port = 8765
    private(set) var url = URL(string: "http://127.0.0.1:8765/")!
    private var log: FileHandle?

    func start(ticket: StartupTicket = StartupTicket()) throws {
        let secret = UUID().uuidString + UUID().uuidString
        guard let p = (8765...8774).first(where: free) else {
            throw Trouble("Every port from 8765 to 8774 is taken.\n\nQuit whatever is using them and open Bookbind again.")
        }
        port = p
        url = URL(string: "http://127.0.0.1:\(p)/#session=\(secret)")!

        let pr = Process()
        var env = ProcessInfo.processInfo.environment
        let bin = Where.resources + "/bin"

        if let frozen = Where.frozenServer {
            env["PATH"] = bin + ":/usr/bin:/bin:/usr/sbin:/sbin"
            pr.executableURL = URL(fileURLWithPath: frozen)
        } else if let root = Where.sourceRoot {
            let found = findPython()
            let lock = Where.requirementsLockPath
            guard let py = found.runnableWithMutagen else {
                if found.anyPython == nil {
                    throw Trouble(
                        "Bookbind needs Python 3 and an isolated virtual environment (nothing is downloaded automatically).\n\n" +
                        "Install Python 3 and FFmpeg, then create Bookbind's app environment:\n\n" +
                        "    brew install python3 ffmpeg\n" +
                        "    python3 -m venv \"$HOME/Library/Application Support/Bookbind/venv\"\n" +
                        "    \"$HOME/Library/Application Support/Bookbind/venv/bin/pip\" install --require-hashes --no-deps -r \"\(lock)\""
                    )
                }
                if found.appVenvPresent {
                    throw Trouble(
                        "Bookbind's virtual environment at ~/Library/Application Support/Bookbind/venv is incomplete or missing `mutagen` (nothing is downloaded automatically).\n\n" +
                        "Move the broken folder aside and recreate it with hash verification:\n\n" +
                        "    mv \"$HOME/Library/Application Support/Bookbind/venv\" \"$HOME/.Trash/Bookbind-venv-old\"\n" +
                        "    python3 -m venv \"$HOME/Library/Application Support/Bookbind/venv\"\n" +
                        "    \"$HOME/Library/Application Support/Bookbind/venv/bin/pip\" install --require-hashes --no-deps -r \"\(lock)\""
                    )
                }
                throw Trouble(
                    "Python 3 is here, but Bookbind's isolated `mutagen` virtual environment is not set up yet (nothing is downloaded automatically).\n\n" +
                    "Create it once with hash verification (no global pip or --break-system-packages needed):\n\n" +
                    "    python3 -m venv \"$HOME/Library/Application Support/Bookbind/venv\"\n" +
                    "    \"$HOME/Library/Application Support/Bookbind/venv/bin/pip\" install --require-hashes --no-deps -r \"\(lock)\""
                )
            }
            env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (env["PATH"] ?? "/usr/bin:/bin")
            pr.executableURL = URL(fileURLWithPath: py)
            pr.arguments = [root + "/app.py"]
        } else {
            throw Trouble("Bookbind cannot find its own program files — the app looks incomplete.\n\nDownload it again.")
        }

        env["BOOKBIND_SESSION"] = secret
        env["BOOKBIND_PORT"] = String(p)
        env["PYTHONUNBUFFERED"] = "1"
        // So the server can quit when we do, rather than outliving a force-quit and
        // being re-adopted -- stale code answering on a port the next launch trusts.
        env["BOOKBIND_PARENT"] = String(ProcessInfo.processInfo.processIdentifier)
        pr.environment = env

        let logPath = CommandLine.arguments.contains("--verify-local-startup") ?
            (NSTemporaryDirectory() as NSString).appendingPathComponent("Bookbind-check-" + UUID().uuidString + ".log") : Where.logFile
        fm.createFile(atPath: logPath, contents: nil, attributes:[.posixPermissions:0o600])
        log = try? FileHandle(forWritingTo: URL(fileURLWithPath: logPath))
        if CommandLine.arguments.contains("--verify-local-startup") { try? fm.removeItem(atPath:logPath) }
        log?.seekToEndOfFile()
        if let log {
            pr.standardOutput = log
            pr.standardError = log
        }

        do { try ticket.launch(pr) } catch {
            throw Trouble("The server would not start: \(error.localizedDescription)")
        }
        process = pr
        owned = true

        for _ in 0..<120 {
            guard !ticket.isCancelled else { throw CancellationError() }
            if pr.isRunning && answered(p, pr.processIdentifier, secret) { return }
            if !pr.isRunning { break }
            usleep(250_000)
        }
        guard !ticket.isCancelled else { throw CancellationError() }
        if pr.isRunning && answered(p, pr.processIdentifier, secret) { return }
        throw Trouble("The server stopped on startup.\n\nWhat it said is in:\n\n\(Where.logFile)")
    }

    func stop() {
        if owned, let pr = process, pr.isRunning { pr.terminate() }
        process = nil
        owned = false
        try? log?.close()
        log = nil
    }
}

// ------------------------------------------------------------------- dropping

/// Takes files dropped on the page.
///
/// A web page is deliberately never told where a dropped file lives, and
/// Bookbind cannot work without that: a dropped folder has to become the folder
/// the book is written into, and the originals have to stay findable so they can
/// be moved aside afterwards. So the drop is caught here, in the window, and
/// handed to the page as a list of real paths. Only file URLs are registered, so
/// dragging text into a field still reaches WebKit as it always did.
///
/// There are two catchers on purpose: this view sits above the web view, and the
/// web view's own subclass answers too. WebKit keeps its drag destination on a
/// private subview, so which of the two AppKit asks first is not something this
/// app gets to decide -- but a second call is harmless, because the page checks
/// every path against its own list before adding it, so nothing is listed twice.
final class BookbindDropCatcher: NSView {
    var onFiles: (([URL]) -> Void)?
    var onDrag: ((Bool) -> Void)?
    private var inside = false

    override init(frame: NSRect) {
        super.init(frame: frame)
        registerForDraggedTypes([.fileURL])
    }

    required init?(coder: NSCoder) {
        super.init(coder: coder)
        registerForDraggedTypes([.fileURL])
    }

    /// Clicks, scrolls and everything else belong to the page underneath.
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    /// The dropped paths, minus any that have already gone.
    static func files(_ info: NSDraggingInfo) -> [URL] {
        let urls = info.draggingPasteboard.readObjects(
            forClasses: [NSURL.self],
            options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        return urls.filter { fm.fileExists(atPath: $0.path) }
    }

    private func entering(_ info: NSDraggingInfo) -> NSDragOperation {
        guard !Self.files(info).isEmpty else { return [] }
        if !inside { inside = true; onDrag?(true) }
        return .copy
    }

    override func draggingEntered(_ info: NSDraggingInfo) -> NSDragOperation { entering(info) }
    override func draggingUpdated(_ info: NSDraggingInfo) -> NSDragOperation { entering(info) }

    override func draggingExited(_ info: NSDraggingInfo?) { left() }
    override func draggingEnded(_ info: NSDraggingInfo) { left() }

    override func prepareForDragOperation(_ info: NSDraggingInfo) -> Bool {
        !Self.files(info).isEmpty
    }

    override func performDragOperation(_ info: NSDraggingInfo) -> Bool {
        let urls = Self.files(info)
        left()
        guard !urls.isEmpty else { return false }
        onFiles?(urls)
        return true
    }

    private func left() {
        guard inside else { return }
        inside = false
        onDrag?(false)
    }
}

/// The same catcher, worn by the web view itself.
final class BookbindWebView: WKWebView {
    var onFiles: (([URL]) -> Void)?
    var onDrag: ((Bool) -> Void)?
    private var inside = false

    private func entering(_ info: NSDraggingInfo) -> NSDragOperation {
        guard !BookbindDropCatcher.files(info).isEmpty else { return super.draggingEntered(info) }
        if !inside { inside = true; onDrag?(true) }
        return .copy
    }

    override func draggingEntered(_ info: NSDraggingInfo) -> NSDragOperation { entering(info) }
    override func draggingUpdated(_ info: NSDraggingInfo) -> NSDragOperation { entering(info) }

    override func draggingExited(_ info: NSDraggingInfo?) {
        if inside { inside = false; onDrag?(false) }
        super.draggingExited(info)
    }

    override func performDragOperation(_ info: NSDraggingInfo) -> Bool {
        let urls = BookbindDropCatcher.files(info)
        if inside { inside = false; onDrag?(false) }
        guard !urls.isEmpty else { return super.performDragOperation(info) }
        onFiles?(urls)
        return true
    }
}

// ------------------------------------------------------------------- the window

private final class StartingView: NSView {
    override init(frame: NSRect) {
        super.init(frame: frame)
        let label = NSTextField(labelWithString: "Starting Bookbind…")
        label.font = .systemFont(ofSize: 15)
        label.textColor = NSColor(name: nil) { a in
            a.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
                ? NSColor(srgbRed: 154/255, green: 160/255, blue: 170/255, alpha: 1)
                : NSColor(srgbRed: 107/255, green: 111/255, blue: 118/255, alpha: 1)
        }
        label.translatesAutoresizingMaskIntoConstraints = false
        addSubview(label)
        NSLayoutConstraint.activate([label.centerXAnchor.constraint(equalTo: centerXAnchor),
                                     label.centerYAnchor.constraint(equalTo: centerYAnchor)])
    }
    required init?(coder: NSCoder) { super.init(coder: coder) }
    override func draw(_ dirtyRect: NSRect) {
        let dark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        (dark ? NSColor(srgbRed: 19/255, green: 20/255, blue: 23/255, alpha: 1)
              : NSColor(srgbRed: 246/255, green: 246/255, blue: 247/255, alpha: 1)).setFill()
        dirtyRect.fill()
    }
}

final class MainWindow: NSObject, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate {
    // Only a readiness-verified child is published to the WebKit delegates.
    private var server: Server?
    private var starting: StartupTicket?
    private weak var startingView: StartingView?
    var window: NSWindow?
    var web: WKWebView!

    func open() {
        guard window == nil else { return }
        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "bookbind")
        // Tells the page it is in the app, so it can offer Finder panels instead of
        // the fallback path box and Talk to the server itself.
        config.userContentController.addUserScript(WKUserScript(
            source: "window.__bookbindNative = true;", injectionTime: .atDocumentStart,
            forMainFrameOnly: true))

        let container = NSView(frame: NSRect(x: 0, y: 0, width: 1180, height: 820))
        web = BookbindWebView(frame: container.bounds, configuration: config)
        web.autoresizingMask = [.width, .height]
        web.navigationDelegate = self
        web.uiDelegate = self
        (web as? BookbindWebView)?.onDrag = { [weak self] on in self?.dragHighlight(on) }
        (web as? BookbindWebView)?.onFiles = { [weak self] urls in self?.dropped(urls) }
        container.addSubview(web)

        // Over the page, and out of the way of every click: see BookbindDropCatcher.
        let catcher = BookbindDropCatcher(frame: container.bounds)
        catcher.autoresizingMask = [.width, .height]
        catcher.onDrag = { [weak self] on in self?.dragHighlight(on) }
        catcher.onFiles = { [weak self] urls in self?.dropped(urls) }
        container.addSubview(catcher)

        let w = NSWindow(contentRect: container.frame,
                         styleMask: [.titled, .closable, .miniaturizable, .resizable],
                         backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        w.title = "Bookbind"
        w.minSize = NSSize(width: 880, height: 560)
        w.contentView = container
        w.setFrameAutosaveName("BookbindWindow")
        w.center()
        w.makeKeyAndOrderFront(nil)
        window = w

        // A native placeholder paints while readiness is pending, without
        // allocating/navigating a second WebKit document just to show one line.
        let placeholder = StartingView(frame: container.bounds)
        placeholder.autoresizingMask = [.width, .height]
        container.addSubview(placeholder)
        startingView = placeholder

        let ticket = StartupTicket()
        starting = ticket
        // Process discovery and authenticated readiness can take seconds. Never
        // wait on AppKit: the starting page must paint and Quit must still work.
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let candidate = Server()
            let result = Result { try candidate.start(ticket: ticket) }
            DispatchQueue.main.async { [weak self] in
                guard let self, self.starting === ticket else {
                    candidate.stop()
                    return
                }
                self.starting = nil
                switch result {
                case .success:
                    self.server = candidate
                    var u = candidate.url
                    if let f = Bookbind.folderArgument(),
                       var c = URLComponents(url: u, resolvingAgainstBaseURL: false) {
                        c.queryItems = [URLQueryItem(name: "folder", value: f)]
                        u = c.url ?? u
                    }
                    self.web.load(URLRequest(url: u))
                case .failure(let error):
                    candidate.stop()
                    self.alert((error as? Trouble)?.text ?? String(describing: error),
                               "Bookbind cannot start")
                }
            }
        }
    }

    func close() {
        starting?.cancel()
        starting = nil
        server?.stop()
        server = nil
        // WKUserContentController retains its script handler. Disconnect before
        // dropping the web view, otherwise a closed reader still owns WebKit.
        web?.configuration.userContentController.removeScriptMessageHandler(forName: "bookbind")
        web?.navigationDelegate = nil
        web?.uiDelegate = nil
        web?.stopLoading()
        window?.close()
        window?.contentView = nil
        window = nil
        web = nil
    }

    func alert(_ text: String, _ title: String) {
        // The alert is modal and blocks before the run loop is up, so if nobody is
        // there to click it the process just sits there. Say it on stderr too.
        FileHandle.standardError.write(Data("\(title): \(text)\n".utf8))
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.alertStyle = .warning
        a.addButton(withTitle: "OK")
        a.runModal()
        window?.close()
    }

    // MARK: what the page asks for

    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        let origin = message.frameInfo.securityOrigin
        guard message.frameInfo.isMainFrame, origin.protocol == "http", origin.host == "127.0.0.1",
              let server, origin.port == server.port, server.process?.isRunning == true else { return }
        guard let body = message.body as? [String: Any],
              let cmd = body["cmd"] as? String else { return }
        let id = body["id"] as? Int ?? 0
        switch cmd {
        case "pickFolder":  pickFolder(id)
        case "pickFiles":   pickFiles(id)
        case "reveal":      reveal(id, body["path"] as? String)
        case "openURL":     openURL(id, body["url"] as? String)
        default:            reply(id, ["error": "unknown command"])
        }
    }

    private func reply(_ id: Int, _ payload: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        // The payload is JSON, and a JSON object is a valid JavaScript object literal.
        web?.evaluateJavaScript("window.__bookbindReply(\(id), \(json))", completionHandler: nil)
    }

    // MARK: what a drop means

    /// Says to the page "files are over you" (or have gone again), which is what
    /// draws and clears the veil.
    private func dragHighlight(_ on: Bool) {
        web?.evaluateJavaScript("window.bookbindDrag(\(on))", completionHandler: nil)
    }

    /// Hands the dropped paths to the page, which decides what each one is: a
    /// folder is a book folder, an audio file is a chapter, anything else is left
    /// alone.
    private func dropped(_ urls: [URL]) {
        let paths = urls.map { $0.path }
        guard let data = try? JSONSerialization.data(withJSONObject: paths),
              let json = String(data: data, encoding: .utf8) else { return }
        web?.evaluateJavaScript("window.bookbindDrop(\(json))", completionHandler: nil)
    }

    private func panel() -> NSOpenPanel {
        let p = NSOpenPanel()
        p.treatsFilePackagesAsDirectories = false
        p.canCreateDirectories = false
        p.resolvesAliases = true
        return p
    }

    private func pickFolder(_ id: Int) {
        let p = panel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        p.allowsMultipleSelection = false
        p.prompt = "Choose"
        p.message = "Pick the folder that holds the audio files."
        p.beginSheetModal(for: window!) { answer in
            if answer == .OK, let u = p.url { self.reply(id, ["path": u.path]) }
            else { self.reply(id, ["cancelled": true]) }
        }
    }

    private func pickFiles(_ id: Int) {
        let p = panel()
        p.canChooseFiles = true
        p.canChooseDirectories = false
        p.allowsMultipleSelection = true
        p.allowsOtherFileTypes = true          // flac and opus are not in every type list
        p.allowedContentTypes = [.audio, .audiovisualContent]
        p.prompt = "Add"
        p.message = "Pick audio files. Hold ⌘ to add more, or ⇧ for a run of them."
        p.beginSheetModal(for: window!) { answer in
            if answer == .OK {
                self.reply(id, ["paths": p.urls.map { $0.path }])
            } else {
                self.reply(id, ["cancelled": true])
            }
        }
    }

    private func reveal(_ id: Int, _ path: String?) {
        guard let path, fm.fileExists(atPath: path) else {
            reply(id, ["error": "that is not there any more"]); return
        }
        var isDir: ObjCBool = false
        fm.fileExists(atPath: path, isDirectory: &isDir)
        let u = URL(fileURLWithPath: path)
        NSWorkspace.shared.activateFileViewerSelecting([u])
        reply(id, ["ok": true])
    }

    private func openURL(_ id: Int, _ url: String?) {
        guard let url, let u = URL(string: url), Self.external(u) else { reply(id, ["error":"Not a web link"]);return }; NSWorkspace.shared.open(u)
        reply(id, ["ok": true])
    }

    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        if view === web, let server, view.url?.port == server.port {
            startingView?.removeFromSuperview()
        }
    }

    // MARK: keeping the window for Bookbind only

    func webView(_ w: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = action.request.url else { decisionHandler(.cancel);return }
        if u.absoluteString == "about:blank" || (u.scheme == "http" && u.host == "127.0.0.1" &&
            u.port == server?.port && u.user == nil && u.password == nil &&
            (u.path == "/" || u.path == "/index.html") && server?.process?.isRunning == true) {
            decisionHandler(.allow);return
        }
        if action.navigationType == .linkActivated && Self.external(u) { NSWorkspace.shared.open(u) }
        decisionHandler(.cancel)
    }

    static func external(_ url: URL) -> Bool {
        url.scheme == "https" && url.host == "github.com" && url.user == nil && url.password == nil && url.port == nil
    }

    func webView(_ w: WKWebView, createWebViewWith config: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if action.navigationType == .linkActivated, let u = action.request.url, Self.external(u) { NSWorkspace.shared.open(u) }
        return nil
    }

}

// ------------------------------------------------------------------- the app

final class BookbindApp: NSObject, NSApplicationDelegate {
    let main = MainWindow()

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        main.open()
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationWillTerminate(_ note: Notification) {
        main.close()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    @objc func openLog() {
        NSWorkspace.shared.open(URL(fileURLWithPath: Where.logFile))
    }

    private func buildMenu() {
        let bar = NSMenu()

        let appItem = NSMenuItem()
        bar.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Bookbind",
                        action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
                        keyEquivalent: "")
        appMenu.addItem(.separator())
        let logItem = NSMenuItem(title: "Show the Log",
                                 action: #selector(openLog), keyEquivalent: "")
        logItem.target = self
        appMenu.addItem(logItem)
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Bookbind",
                        action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Bookbind",
                        action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        // Without an Edit menu the text fields in the page have no ⌘C/⌘V at all.
        let editItem = NSMenuItem()
        bar.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)),
                     keyEquivalent: "a")
        editItem.submenu = edit

        NSApp.mainMenu = bar
    }
}

@main
struct Bookbind {
    static let usage = """
    bookbind — one folder of loose audio in, one chaptered .m4b out

      bookbind              open the window
      bookbind PATH         open it already looking at PATH
      bookbind --help       this

    The window keeps everything: the file list, the chapter titles, the checks.
    For the same engine with no window at all -- a script, a big pile, a cron job:

      python3 \(Where.sourceRoot ?? "/Applications/Bookbind.app/Contents/Resources")/bookbind_cli.py PATH --author … --title …
    """

    /// A folder named on the command line, so the window opens on it. Flags and
    /// anything that is not a directory are ignored -- `open -a Bookbind` hands
    /// the app its own bookkeeping arguments too.
    static func folderArgument() -> String? {
        for a in CommandLine.arguments.dropFirst() where !a.hasPrefix("-") {
            var isDir: ObjCBool = false
            if FileManager.default.fileExists(atPath: a, isDirectory: &isDir), isDir.boolValue {
                return URL(fileURLWithPath: a).standardizedFileURL.path
            }
        }
        return nil
    }

    static func main() {
        if CommandLine.arguments.contains(where: { $0 == "-h" || $0 == "--help" }) {
            FileHandle.standardOutput.write(Data(usage.utf8))
            exit(0)
        }
        if CommandLine.arguments.contains("--verify-local-startup") {
            let probe = Server()
            do {
                try probe.start()
                guard probe.process?.isRunning == true, probe.owned, probe.url.fragment?.hasPrefix("session=") == true else {
                    throw Trouble("Readiness did not match the owned child.")
                }
                probe.stop()
                print("Verified owned Bookbind child PID and readiness proof.")
                return
            } catch let t as Trouble {
                probe.stop()
                FileHandle.standardError.write(Data((t.text + "\n").utf8))
                exit(1)
            } catch {
                probe.stop()
                FileHandle.standardError.write(Data("Owned child startup failed.\n".utf8))
                exit(1)
            }
        }
        let app = NSApplication.shared
        let delegate = BookbindApp()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.run()
    }
}
