// PCMCP.app — the dashboard as a real Mac app (Dock window + menu-bar icon). PCMCP 1.5.0.
// Built by: pcmcp_swarm/app/build.sh (universal arm64 + x86_64). Installed by: `pcmcp app` (assembles ~/Applications/PCMCP.app).
// What it does: starts your PCMCP (the Python that installed it, read from Resources/launch.json) if it isn't running,
// opens the dashboard with an already-approved session, keeps running in the menu bar when the window closes
// (so daily counts keep being saved), and stops the PCMCP it started when you Quit. Nothing else runs.
import Cocoa
import WebKit
import UserNotifications

struct Launch: Decodable { let python: String; let config: String?; let port: Int; let version: String }

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKUIDelegate, WKNavigationDelegate, NSWindowDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var childWindows: [NSWindow] = []
    var status: NSStatusItem!
    var server: Process?
    var launch: Launch!
    var reusedPid: Int32 = 0   // an app-started PCMCP left running by a crash/force-quit, adopted on relaunch
    var token = ""
    var showingRecovery = false
    var recoveryNonce = ""
    let background = CommandLine.arguments.contains("--background")
    let serverQueue = DispatchQueue(label: "io.pcmcp.app.server")
    let stateLock = NSLock()
    var isStartingServer = false
    var isTerminating = false
    var restartCount = 0
    let maxAutoRestarts = 3
    var lastServerStartTime: Date?
    var cachedSessionFile: URL?

    // MARK: start
    func applicationDidFinishLaunching(_ n: Notification) {
        let res = Bundle.main.resourceURL!
        guard let data = try? Data(contentsOf: res.appendingPathComponent("launch.json")),
              let l = try? JSONDecoder().decode(Launch.self, from: data) else {
            launch = Launch(python: "", config: nil, port: 8765, version: "?")
            setupWindow(); fatal("PCMCP.app is damaged (launch.json missing). Reinstall it with: pcmcp app"); return }
        launch = l
        setupMenuBar()
        setupWindow()
        if !background { showWindow() } else { NSApp.setActivationPolicy(.accessory) }
        requestServerStart(resetRestartBudget: true, forceRestart: false)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool { showWindow(); return true }
    func applicationWillTerminate(_ n: Notification) {
        stateLock.lock()
        isTerminating = true
        stateLock.unlock()
        serverQueue.sync {
            if let p = server {
                terminateProcess(p)                         // only the PCMCP this app started
                server = nil
            } else if reusedPid > 0 {
                kill(reusedPid, SIGTERM)                    // or the app-started one it adopted
                reusedPid = 0
            }
            token = ""
        }
    }

    // MARK: server
    func pcmcp(_ args: [String]) -> Process {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: launch.python)
        p.arguments = ["-m", "pcmcp_swarm"] + args
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (env["PATH"] ?? "/usr/bin:/bin")
        if let c = launch.config { env["PCMCP_CONFIG"] = c }
        p.environment = env
        return p
    }

    func run(_ args: [String]) -> String {
        let p = pcmcp(args); let pipe = Pipe(); p.standardOutput = pipe; p.standardError = Pipe()
        do { try p.run() } catch { return "" }
        let d = pipe.fileHandleForReading.readDataToEndOfFile(); p.waitUntilExit()
        return String(data: d, encoding: .utf8) ?? ""
    }

    func health() -> [String: Any]? {
        let sem = DispatchSemaphore(value: 0); var out: [String: Any]?
        var req = URLRequest(url: URL(string: "http://127.0.0.1:\(launch.port)/v1/health")!); req.timeoutInterval = 2
        URLSession.shared.dataTask(with: req) { d, r, _ in
            if let d = d, (r as? HTTPURLResponse)?.statusCode == 200 { out = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any] }
            sem.signal() }.resume()
        _ = sem.wait(timeout: .now() + 3); return out
    }

    func sessionFile() -> URL? {
        if let cached = cachedSessionFile { return cached }
        let out = run(["analytics", "app-info"])
        guard let j = (try? JSONSerialization.jsonObject(with: Data(out.utf8))) as? [String: Any], let f = j["session_file"] as? String else { return nil }
        let u = URL(fileURLWithPath: f)
        cachedSessionFile = u
        return u
    }

    func readSession(_ f: URL) -> (token: String, pid: Int32)? {
        guard let d = try? Data(contentsOf: f), let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
              let t = j["token"] as? String, let pid = j["pid"] as? Int else { return nil }
        return (t, Int32(pid))
    }

    func isAppTerminating() -> Bool {
        stateLock.lock()
        let v = isTerminating
        stateLock.unlock()
        return v
    }

    func terminateProcess(_ p: Process) {
        p.terminationHandler = nil
        guard p.isRunning else { return }
        p.terminate()
        for _ in 0..<20 {
            if !p.isRunning { break }
            Thread.sleep(forTimeInterval: 0.1)
        }
        if p.isRunning {
            kill(p.processIdentifier, SIGKILL)
        }
        p.waitUntilExit()
    }

    func isTrackedServerHealthy() -> Bool {
        guard !token.isEmpty else { return false }
        guard let h = health(), h["api"] as? String == "pcmcp.analytics" else { return false }
        let expectedPid: Int32
        if let p = server {
            guard p.isRunning else { return false }
            expectedPid = p.processIdentifier
        } else if reusedPid > 0 {
            guard kill(reusedPid, 0) == 0 else { return false }
            expectedPid = reusedPid
        } else {
            return false
        }
        guard portOwner() == expectedPid else { return false }
        guard let sf = sessionFile(), let s = readSession(sf), s.pid == expectedPid, s.token == token else { return false }
        return true
    }

    func requestServerStart(resetRestartBudget: Bool = false, forceRestart: Bool = false) {
        stateLock.lock()
        if isTerminating { stateLock.unlock(); return }
        if resetRestartBudget { restartCount = 0 }
        if isStartingServer { stateLock.unlock(); return }
        isStartingServer = true
        stateLock.unlock()

        serverQueue.async {
            defer {
                self.stateLock.lock()
                self.isStartingServer = false
                self.stateLock.unlock()
            }
            if self.isAppTerminating() { return }
            self.ensureServer(forceRestart: forceRestart)
        }
    }

    func scheduleAutoRecovery(reason: String) {
        stateLock.lock()
        if isTerminating || isStartingServer {
            stateLock.unlock()
            return
        }
        let nextCount = restartCount + 1
        let allowed = nextCount <= maxAutoRestarts
        if allowed {
            restartCount = nextCount
            isStartingServer = true
        }
        stateLock.unlock()

        if allowed {
            serverQueue.async {
                defer {
                    self.stateLock.lock()
                    self.isStartingServer = false
                    self.stateLock.unlock()
                }
                if self.isAppTerminating() { return }
                self.ensureServer(forceRestart: true)
            }
        } else {
            fatalOnMain("\(reason) Press ⌘R to try again.")
        }
    }

    func handleServerExit(_ proc: Process) {
        serverQueue.async {
            guard self.server === proc else { return }
            self.server = nil
            self.token = ""
            if self.isAppTerminating() { return }
            if let startedAt = self.lastServerStartTime, Date().timeIntervalSince(startedAt) >= 30 {
                self.stateLock.lock()
                self.restartCount = 0
                self.stateLock.unlock()
            }
            self.scheduleAutoRecovery(reason: "PCMCP server stopped unexpectedly (status \(proc.terminationStatus)).")
        }
    }

    func ensureServer(forceRestart: Bool = false) {
        if isAppTerminating() { return }
        guard let sf = sessionFile() else { return fatalOnMain("Could not run PCMCP with \(launch.python).\nIf you moved or deleted that Python, reinstall PCMCP and run: pcmcp app") }
        // 1. An app-started PCMCP is already running (e.g. this app was relaunched): reuse it.
        if !forceRestart, let h = health(), h["api"] as? String == "pcmcp.analytics", let s = readSession(sf), kill(s.pid, 0) == 0, portOwner() == s.pid {
            token = s.token; reusedPid = s.pid; lastServerStartTime = Date()
            let currentToken = s.token
            return DispatchQueue.main.async { self.load(token: currentToken) }
        }
        // 2. Start ours. --replace stops an older PCMCP on the port (PCMCP processes only, never anything else).
        if let old = server {
            terminateProcess(old)
            server = nil
        }
        token = ""
        reusedPid = 0
        try? FileManager.default.removeItem(at: sf)
        let logDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/PCMCP")
        try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
        let log = logDir.appendingPathComponent("server.log")
        FileManager.default.createFile(atPath: log.path, contents: nil)
        let p = pcmcp(["analytics", "serve", "--port", String(launch.port), "--allow-manage", "--app-session", "--replace"])
        if let h = try? FileHandle(forWritingTo: log) { p.standardOutput = h; p.standardError = h }
        p.terminationHandler = { [weak self] proc in
            self?.handleServerExit(proc)
        }
        do { try p.run() } catch {
            p.terminationHandler = nil
            return fatalOnMain("Could not start PCMCP: \(error.localizedDescription)")
        }
        server = p
        for _ in 0..<80 {
            if isAppTerminating() || !p.isRunning { break }
            if health() != nil, let s = readSession(sf), s.pid == p.processIdentifier {
                token = s.token
                reusedPid = 0
                lastServerStartTime = Date()
                let currentToken = s.token
                return DispatchQueue.main.async { self.load(token: currentToken) }
            }
            Thread.sleep(forTimeInterval: 0.25)
        }
        terminateProcess(p)
        if server === p { server = nil }
        token = ""
        if isAppTerminating() { return }
        let text = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
        fatalOnMain("PCMCP did not start.\n\n" + String(text.suffix(1500)))
    }

    /// PID listening on our port (lsof). The saved token is only used if the server holding the port is the one that wrote it.
    func portOwner() -> Int32? {
        let p = Process(); p.executableURL = URL(fileURLWithPath: "/usr/sbin/lsof")
        p.arguments = ["-nP", "-iTCP:\(launch.port)", "-sTCP:LISTEN", "-t"]
        let pipe = Pipe(); p.standardOutput = pipe; p.standardError = Pipe()
        do { try p.run() } catch { return nil }
        let d = pipe.fileHandleForReading.readDataToEndOfFile(); p.waitUntilExit()
        return (String(data: d, encoding: .utf8) ?? "").split(separator: "\n").first.flatMap { Int32($0.trimmingCharacters(in: .whitespaces)) }
    }

    // MARK: window
    func setupWindow() {
        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "pcmcp")
        cfg.userContentController.add(self, name: "pcmcpRecovery")
        cfg.applicationNameForUserAgent = "PCMCPApp/\(launch.version)"
        web = WKWebView(frame: .zero, configuration: cfg)
        web.uiDelegate = self; web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1400, height: 900), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "PCMCP"; window.minSize = NSSize(width: 1180, height: 700); window.center()
        window.setFrameAutosaveName("PCMCPMain"); window.isReleasedWhenClosed = false; window.delegate = self
        window.backgroundColor = NSColor(red: 0.03, green: 0.035, blue: 0.03, alpha: 1)
        window.contentView = web
        web.loadHTMLString("<body style='background:#070908;color:#9aa59d;font:15px -apple-system;display:grid;place-items:center;height:90vh'>Starting PCMCP…</body>", baseURL: nil)
    }

    func load(token: String) {
        showingRecovery = false
        recoveryNonce = ""
        let u = URL(string: "http://127.0.0.1:\(launch.port)/#pcmcp-session=\(token)&manage=1")!
        web.load(URLRequest(url: u))
    }

    func showWindow() {
        NSApp.setActivationPolicy(.regular)
        window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
    }

    func windowWillClose(_ n: Notification) {
        guard let closing = n.object as? NSWindow else { return }
        if closing === window {
            let children = childWindows
            childWindows.removeAll()
            for child in children { child.close() }
            NSApp.setActivationPolicy(.accessory)   // Dock icon goes away; the menu-bar icon stays and PCMCP keeps counting
        } else {
            if let popupWeb = closing.contentView as? WKWebView {
                popupWeb.uiDelegate = nil
                popupWeb.navigationDelegate = nil
            }
            childWindows.removeAll { $0 === closing }
        }
    }

    // MARK: menu bar
    func setupMenuBar() {
        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let img = NSImage(contentsOf: Bundle.main.resourceURL!.appendingPathComponent("menubar.png")) { img.isTemplate = true; img.size = NSSize(width: 18, height: 18); status.button?.image = img }
        else if let img = NSImage(systemSymbolName: "waveform.path.ecg.rectangle", accessibilityDescription: "PCMCP") { img.isTemplate = true; status.button?.image = img }
        else { status.button?.title = "P" }
        let m = NSMenu()
        m.addItem(withTitle: "Open PCMCP Dashboard", action: #selector(openDash), keyEquivalent: "o")
        m.addItem(withTitle: "Open in Web Browser", action: #selector(openBrowser), keyEquivalent: "")
        m.addItem(withTitle: "Save Picture of Dashboard to Desktop", action: #selector(savePicture), keyEquivalent: "")
        m.addItem(.separator())
        let login = NSMenuItem(title: "Start PCMCP When I Log In", action: #selector(toggleLogin), keyEquivalent: "")
        login.state = loginInstalled() ? .on : .off; m.addItem(login)
        m.addItem(withTitle: "Show Server Log", action: #selector(showLog), keyEquivalent: "")
        m.addItem(.separator())
        m.addItem(withTitle: "Quit PCMCP (stops counting)", action: #selector(quit), keyEquivalent: "q")
        m.items.forEach { $0.target = self }
        status.menu = m
        // App menu so Cmd-Q / Cmd-W / copy-paste work in the window
        let main = NSMenu(); let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        appMenu.addItem(withTitle: "Quit PCMCP", action: #selector(quit), keyEquivalent: "q").target = self
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        let viewItem = NSMenuItem(); main.addItem(viewItem)
        let view = NSMenu(title: "View"); view.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r").target = self
        view.addItem(withTitle: "Save Picture of Dashboard to Desktop", action: #selector(savePicture), keyEquivalent: "s").target = self
        viewItem.submenu = view
        NSApp.mainMenu = main
    }

    @objc func openDash() { showWindow() }
    @objc func reload() {
        serverQueue.async {
            if self.isAppTerminating() { return }
            if self.isTrackedServerHealthy() {
                let currentToken = self.token
                DispatchQueue.main.async { self.load(token: currentToken) }
                return
            }
            self.token = ""
            self.reusedPid = 0
            self.requestServerStart(resetRestartBudget: true, forceRestart: false)
        }
    }
    // The browser gets the plain address and pairs with the normal Allow button: the app's own token never leaves the app.
    @objc func openBrowser() { NSWorkspace.shared.open(URL(string: "http://127.0.0.1:\(launch.port)/")!) }
    var serverLogURL: URL { FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/PCMCP/server.log") }
    @objc func showLog() { NSWorkspace.shared.open(serverLogURL) }
    @objc func quit() { NSApp.terminate(nil) }
    /// A PNG of what the dashboard window shows right now, saved to the Desktop (handy for sharing or reporting a problem).
    @objc func savePicture() {
        web.takeSnapshot(with: nil) { img, err in
            if let err = err {
                self.showNativeToast("Could not capture a picture of the dashboard: \(err.localizedDescription)", isError: true)
                return
            }
            guard let img = img, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) else {
                self.showNativeToast("Could not encode the dashboard picture as PNG.", isError: true)
                return
            }
            let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
            let u = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Desktop/PCMCP Dashboard \(f.string(from: Date())).png")
            do {
                try png.write(to: u)
                self.showNativeToast("Picture saved to your Desktop", isError: false)
            } catch {
                self.showNativeToast("Could not save the picture: \(error.localizedDescription)", isError: true)
            }
        }
    }

    func showNativeToast(_ message: String, isError: Bool) {
        DispatchQueue.main.async {
            if let win = self.window, win.isVisible, !self.showingRecovery, let web = self.web {
                let script = "typeof window.__pcmcpToast === 'function' ? (window.__pcmcpToast(\(self.js(message)), \(isError ? "true" : "false")), true) : false"
                web.evaluateJavaScript(script) { result, error in
                    if error != nil || (result as? Bool) != true {
                        self.showAlert(message, isError: isError)
                    }
                }
            } else {
                self.showAlert(message, isError: isError)
            }
        }
    }

    func showAlert(_ message: String, isError: Bool) {
        DispatchQueue.main.async {
            let a = NSAlert()
            a.messageText = isError ? "PCMCP Error" : "PCMCP"
            a.informativeText = message
            a.alertStyle = isError ? .warning : .informational
            a.runModal()
        }
    }

    var agent: URL { FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/LaunchAgents/io.pcmcp.app.plist") }
    func loginInstalled() -> Bool { FileManager.default.fileExists(atPath: agent.path) }
    @objc func toggleLogin(_ item: NSMenuItem) {
        if loginInstalled() { try? FileManager.default.removeItem(at: agent); item.state = .off; return }
        let plist: [String: Any] = ["Label": "io.pcmcp.app", "ProgramArguments": [Bundle.main.executablePath!, "--background"], "RunAtLoad": true]
        try? FileManager.default.createDirectory(at: agent.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let d = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) { try? d.write(to: agent); item.state = .on }
    }

    // MARK: page bridge (folder/file picker, save, notifications, open)
    func sendBridgeResult(id: String, ok: Bool, status: String, message: String? = nil, path: String? = nil) {
        let cleanId = id.filter { $0.isLetter || $0.isNumber }
        guard !cleanId.isEmpty else { return }
        var payload: [String: Any] = ["ok": ok, "status": status]
        if let message = message { payload["message"] = message }
        if let path = path { payload["path"] = path }
        guard let data = try? JSONSerialization.data(withJSONObject: payload),
              let json = String(data: data, encoding: .utf8) else { return }
        DispatchQueue.main.async {
            self.web?.evaluateJavaScript("window.__pcmcpResult && window.__pcmcpResult(\(self.js(cleanId)), \(json))")
        }
    }

    func userContentController(_ c: WKUserContentController, didReceive msg: WKScriptMessage) {
        if msg.name == "pcmcpRecovery" {
            guard msg.webView === self.web, showingRecovery, msg.frameInfo.isMainFrame,
                  let b = msg.body as? [String: Any],
                  let nonce = b["nonce"] as? String, !recoveryNonce.isEmpty, nonce == recoveryNonce,
                  let action = b["action"] as? String else { return }
            switch action {
            case "restart": reload()
            case "showLog": showLog()
            default: break
            }
            return
        }
        // Only our own main dashboard webView (main frame, http://127.0.0.1:<port>) may use the bridge.
        let o = msg.frameInfo.securityOrigin
        guard msg.webView === self.web,
              msg.frameInfo.isMainFrame, o.protocol == "http", o.host == "127.0.0.1", o.port == launch.port,
              let b = msg.body as? [String: Any], let cmd = b["cmd"] as? String else { return }
        let reqId = (b["id"] as? String) ?? ""
        switch cmd {
        case "pickFolder", "pickFile":
            let panel = NSOpenPanel(); panel.canChooseDirectories = cmd == "pickFolder"; panel.canChooseFiles = cmd == "pickFile"; panel.allowsMultipleSelection = false
            if cmd == "pickFile" { panel.allowedContentTypes = [.commaSeparatedText, .tabSeparatedText] }
            panel.beginSheetModal(for: window) { r in
                let path = r == .OK ? (panel.url?.path ?? "") : ""
                let id = reqId.filter { $0.isLetter || $0.isNumber }
                self.web.evaluateJavaScript("window.__pcmcpPicked && window.__pcmcpPicked(\(self.js(id)), \(self.js(path)))")
            }
        case "save":
            let panel = NSSavePanel(); panel.nameFieldStringValue = (b["name"] as? String) ?? "pcmcp.txt"
            panel.beginSheetModal(for: window) { r in
                guard r == .OK else {
                    self.sendBridgeResult(id: reqId, ok: false, status: "canceled")
                    return
                }
                guard let u = panel.url else {
                    self.sendBridgeResult(id: reqId, ok: false, status: "error", message: "No destination file was selected.")
                    return
                }
                do {
                    try ((b["data"] as? String) ?? "").write(to: u, atomically: true, encoding: .utf8)
                    self.sendBridgeResult(id: reqId, ok: true, status: "saved", path: u.path)
                } catch {
                    self.sendBridgeResult(id: reqId, ok: false, status: "error", message: error.localizedDescription)
                }
            }
        case "openHTML":
            guard let h = b["html"] as? String, !h.isEmpty else {
                sendBridgeResult(id: reqId, ok: false, status: "error", message: "Report HTML was empty.")
                return
            }
            if h.lowercased().contains("<script") {
                sendBridgeResult(id: reqId, ok: false, status: "error", message: "Report HTML was blocked because it contains a script tag.")
                return
            }
            if h.count >= 200_000 {
                sendBridgeResult(id: reqId, ok: false, status: "error", message: "Report is too large to open for printing (\(h.count) characters; limit is 200,000). Use Download HTML instead.")
                return
            }
            // private folder only this user can read, random name; the page is the report the dashboard built (values escaped)
            let dir = FileManager.default.temporaryDirectory.appendingPathComponent("pcmcp-" + UUID().uuidString)
            let u = dir.appendingPathComponent("PCMCP report.html")
            do {
                try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
                try h.write(to: u, atomically: true, encoding: .utf8)
                if NSWorkspace.shared.open(u) {
                    sendBridgeResult(id: reqId, ok: true, status: "opened", path: u.path)
                } else {
                    sendBridgeResult(id: reqId, ok: false, status: "error", message: "Could not open the report in your default browser.")
                }
            } catch {
                sendBridgeResult(id: reqId, ok: false, status: "error", message: error.localizedDescription)
            }
        case "requestNotifications":
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { granted, error in
                if let error = error {
                    self.sendBridgeResult(id: reqId, ok: false, status: "error", message: error.localizedDescription)
                } else if granted {
                    self.sendBridgeResult(id: reqId, ok: true, status: "granted")
                } else {
                    self.sendBridgeResult(id: reqId, ok: false, status: "denied", message: "Notifications are turned off for PCMCP in macOS System Settings.")
                }
            }
        case "notify":
            let n = UNMutableNotificationContent(); n.title = (b["title"] as? String) ?? "PCMCP"; n.body = (b["body"] as? String) ?? ""
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: n, trigger: nil))
        default: break
        }
    }
    func js(_ s: String) -> String { (try? String(data: JSONSerialization.data(withJSONObject: [s]), encoding: .utf8)).map { String($0.dropFirst().dropLast()) } ?? "\"\"" }

    // Links that open a new window: same-origin /secret and /approve open in child WebKit windows; external links go to the default browser.
    func isOurs(_ u: URL) -> Bool { u.scheme == "http" && u.host == "127.0.0.1" && u.port == launch.port }
    func handOff(_ u: URL) { if u.scheme == "https" || u.scheme == "http" { NSWorkspace.shared.open(u) } }   // nothing else (no file:, no custom schemes)
    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        guard let u = a.request.url else { return nil }
        if !isOurs(u) { handOff(u); return nil }
        guard w === self.web, u.path == "/secret" || u.path == "/approve" else { return nil }
        let width = max(CGFloat(f.width?.doubleValue ?? 520), 420)
        let height = max(CGFloat(f.height?.doubleValue ?? 480), 360)
        let popupWeb = WKWebView(frame: NSRect(x: 0, y: 0, width: width, height: height), configuration: c)
        popupWeb.uiDelegate = self
        popupWeb.navigationDelegate = self
        popupWeb.setValue(false, forKey: "drawsBackground")
        let popupWin = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: width, height: height),
            styleMask: [.titled, .closable, .resizable],
            backing: .buffered,
            defer: false
        )
        popupWin.title = u.path == "/secret" ? "Enter API Key — PCMCP" : "Allow Access — PCMCP"
        popupWin.isReleasedWhenClosed = false
        popupWin.delegate = self
        popupWin.backgroundColor = NSColor(red: 0.03, green: 0.035, blue: 0.03, alpha: 1)
        popupWin.contentView = popupWeb
        popupWin.center()
        childWindows.append(popupWin)
        popupWin.makeKeyAndOrderFront(nil)
        return popupWeb
    }
    func webViewDidClose(_ w: WKWebView) {
        guard w !== self.web else { return }
        if let win = w.window {
            win.close()
        } else if let idx = childWindows.firstIndex(where: { $0.contentView === w }) {
            childWindows[idx].close()
        }
    }
    func webView(_ w: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard w === self.web else { return }
        let nsError = error as NSError
        if nsError.domain == NSURLErrorDomain && nsError.code == NSURLErrorCancelled { return }
        if isAppTerminating() { return }
        serverQueue.async {
            if self.isAppTerminating() { return }
            if !self.isTrackedServerHealthy() {
                self.token = ""
                self.reusedPid = 0
                self.scheduleAutoRecovery(reason: "Could not reach PCMCP (\(error.localizedDescription)).")
            } else {
                DispatchQueue.main.async {
                    self.showRecovery(detail: error.localizedDescription)
                }
            }
        }
    }
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler h: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { return h(.cancel) }
        if isOurs(u) || u.absoluteString == "about:blank" || (a.targetFrame?.isMainFrame == false && u.scheme == "about") { return h(.allow) }
        if a.targetFrame?.isMainFrame ?? true { handOff(u); return h(.cancel) }
        h(.cancel)
    }
    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        guard w === self.web else { return }
        if let u = w.url, isOurs(u) {
            showingRecovery = false
            recoveryNonce = ""
        }
    }
    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError error: Error) {
        guard w === self.web else { return }
        if (error as NSError).code == NSURLErrorCancelled { return }
        showRecovery(detail: error.localizedDescription)
    }
    func webViewWebContentProcessDidTerminate(_ w: WKWebView) {
        guard w === self.web else { return }
        showRecovery(detail: "The dashboard web view stopped unexpectedly.")
    }
    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = m; a.runModal(); completionHandler()
    }

    // MARK: errors
    func escapeHTML(_ s: String) -> String {
        s.replacingOccurrences(of: "&", with: "&amp;")
         .replacingOccurrences(of: "<", with: "&lt;")
         .replacingOccurrences(of: ">", with: "&gt;")
         .replacingOccurrences(of: "\"", with: "&quot;")
         .replacingOccurrences(of: "'", with: "&#39;")
    }
    func readServerLogTail() -> String {
        guard let text = try? String(contentsOf: serverLogURL, encoding: .utf8), !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return "No server log entries recorded yet."
        }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
        return lines.suffix(20).joined(separator: "\n")
    }
    func recoveryHTML(title: String, subtitle: String, detail: String, logText: String, nonce: String) -> String {
        let escTitle = escapeHTML(title)
        let escSub = escapeHTML(subtitle)
        let escDetail = escapeHTML(detail)
        let escLog = escapeHTML(logText)
        let jsNonce = js(nonce)
        return """
        <!DOCTYPE html>
        <html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
        <title>PCMCP — Server Recovery</title>
        <style>
        *{box-sizing:border-box}
        html,body{margin:0;padding:0;min-height:100vh;background:#111316;color:#e2e2e6;font-family:-apple-system,BlinkMacSystemFont,"Inter","SF Pro Text",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
        body{display:flex;align-items:center;justify-content:center;padding:24px}
        .wrap{width:100%;max-width:480px;display:flex;flex-direction:column;align-items:center}
        .card{width:100%;background:#1a1c1f;border:1px solid #424936;border-radius:12px;padding:24px;display:flex;flex-direction:column;gap:20px}
        .head{display:flex;flex-direction:column;gap:12px}
        .icon{width:40px;height:40px;border-radius:8px;background:rgba(147,0,10,0.25);border:1px solid #424936;display:flex;align-items:center;justify-content:center;color:#ffb4ab}
        h1{margin:0;font-size:20px;line-height:26px;letter-spacing:-0.015em;font-weight:600;color:#e2e2e6}
        .sub{margin:6px 0 0;font-size:13px;line-height:19px;color:#c2cab0}
        .errbox{background:#0c0e11;border:1px solid #424936;border-radius:8px;padding:16px}
        .errbox pre{margin:0;font-family:ui-monospace,"SF Mono","JetBrains Mono",Menlo,monospace;font-size:12px;line-height:18px;color:#ffb4ab;white-space:pre-wrap;word-break:break-word}
        .actions{display:flex;flex-wrap:wrap;align-items:center;gap:12px;padding-top:4px}
        button{font-family:inherit;font-size:13px;line-height:18px;font-weight:500;border-radius:8px;padding:10px 16px;cursor:pointer;transition:background-color 150ms ease,opacity 150ms ease}
        button:disabled{opacity:0.65;cursor:default}
        .primary{display:inline-flex;align-items:center;justify-content:center;gap:10px;background:#a3e635;color:#121f00;border:1px solid transparent}
        .primary:hover:not(:disabled){background:#b2f746}
        .primary:focus-visible{outline:2px solid #ccff80;outline-offset:2px}
        .primary kbd{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:11px;line-height:16px;background:rgba(18,31,0,0.15);color:#121f00;padding:2px 6px;border-radius:4px}
        .secondary{display:inline-flex;align-items:center;justify-content:center;background:#1e2023;border:1px solid #424936;color:#e2e2e6}
        .secondary:hover{background:#282a2d}
        .secondary:focus-visible{outline:2px solid #8c947c;outline-offset:2px}
        .drawer{border-top:1px solid #424936;padding-top:16px}
        .drawer[hidden]{display:none}
        .drawer-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px}
        .drawer-path{font-size:11px;line-height:14px;letter-spacing:0.02em;font-weight:500;color:#c2cab0}
        .link-btn{background:transparent;border:none;padding:2px 6px;font-size:11px;color:#ccff80;border-radius:4px}
        .link-btn:hover{background:rgba(204,255,128,0.12)}
        .logbox{background:#0c0e11;border:1px solid #424936;border-radius:8px;padding:12px;max-height:180px;overflow:auto}
        .logbox pre{margin:0;font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:11px;line-height:16px;color:#c2cab0;white-space:pre-wrap;word-break:break-word}
        .foot{margin:16px 0 0;font-size:12px;line-height:16px;color:#c2cab0;text-align:center}
        </style></head>
        <body><main class="wrap"><section class="card" role="alert">
        <div class="head">
        <div class="icon" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg></div>
        <div><h1>\(escTitle)</h1><p class="sub">\(escSub)</p></div>
        </div>
        <div class="errbox"><pre>\(escDetail)</pre></div>
        <div class="actions">
        <button class="primary" id="restartBtn" type="button"><span id="restartBtnLabel">Restart Server and Retry</span><kbd>⌘R</kbd></button>
        <button class="secondary" id="logBtn" type="button" aria-expanded="false" aria-controls="logDrawer">Show Server Log</button>
        </div>
        <div class="drawer" id="logDrawer" hidden>
        <div class="drawer-head"><span class="drawer-path">~/Library/Logs/PCMCP/server.log</span><button class="link-btn" id="openLogBtn" type="button">Open log file</button></div>
        <div class="logbox"><pre>\(escLog)</pre></div>
        </div>
        </section><p class="foot">Your local data is safe on this computer.</p></main>
        <script>
        (function(){
          var nonce = \(jsNonce);
          var restartBtn = document.getElementById('restartBtn');
          var restartLabel = document.getElementById('restartBtnLabel');
          var logBtn = document.getElementById('logBtn');
          var logDrawer = document.getElementById('logDrawer');
          var openLogBtn = document.getElementById('openLogBtn');
          function post(action){
            var h = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.pcmcpRecovery;
            if (h) h.postMessage({ action: action, nonce: nonce });
          }
          function triggerRestart(){
            if (restartBtn.disabled) return;
            restartBtn.disabled = true;
            restartLabel.textContent = 'Restarting Server…';
            post('restart');
          }
          restartBtn.addEventListener('click', triggerRestart);
          logBtn.addEventListener('click', function(){
            var opening = logDrawer.hasAttribute('hidden');
            if (opening) { logDrawer.removeAttribute('hidden'); } else { logDrawer.setAttribute('hidden', ''); }
            logBtn.setAttribute('aria-expanded', opening ? 'true' : 'false');
            logBtn.textContent = opening ? 'Hide Server Log' : 'Show Server Log';
          });
          openLogBtn.addEventListener('click', function(){ post('showLog'); });
          document.addEventListener('keydown', function(e){
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'r') { e.preventDefault(); triggerRestart(); }
          });
        })();
        </script></body></html>
        """
    }
    func showRecovery(title: String = "PCMCP could not reach your local server", subtitle: String? = nil, detail: String, forceShowWindow: Bool = false) {
        if window == nil { setupWindow() }
        let port = launch?.port ?? 8765
        let sub = subtitle ?? "The local PCMCP server stopped or is not responding on port \(port). Restart it to reconnect your dashboard."
        let nonce = UUID().uuidString
        showingRecovery = true
        recoveryNonce = nonce
        let html = recoveryHTML(title: title, subtitle: sub, detail: detail, logText: readServerLogTail(), nonce: nonce)
        web?.loadHTMLString(html, baseURL: nil)
        if forceShowWindow || !background { showWindow() }
    }
    func fatalOnMain(_ s: String) { DispatchQueue.main.async { self.fatal(s) } }
    func fatal(_ s: String) {
        showRecovery(
            title: "PCMCP could not open",
            subtitle: "The local PCMCP server could not be started on port \(launch?.port ?? 8765). Check the server log or try restarting.",
            detail: s,
            forceShowWindow: true
        )
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
