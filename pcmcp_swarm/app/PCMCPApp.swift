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
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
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
                closing.contentView = nil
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
    @objc func showLog() { NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/PCMCP/server.log")) }
    @objc func quit() { NSApp.terminate(nil) }
    /// A PNG of what the dashboard window shows right now, saved to the Desktop (handy for sharing or reporting a problem).
    @objc func savePicture() {
        web.takeSnapshot(with: nil) { img, _ in
            guard let img = img, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff), let png = rep.representation(using: .png, properties: [:]) else { return }
            let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
            let u = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Desktop/PCMCP Dashboard \(f.string(from: Date())).png")
            let n = UNMutableNotificationContent(); n.title = "PCMCP"
            do { try png.write(to: u); n.body = "Picture saved to your Desktop" } catch { n.body = "Could not save the picture: \(error.localizedDescription)" }
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: n, trigger: nil))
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
    func userContentController(_ c: WKUserContentController, didReceive msg: WKScriptMessage) {
        // Only our own main dashboard webView (main frame, http://127.0.0.1:<port>) may use the bridge; child popups cannot.
        let o = msg.frameInfo.securityOrigin
        guard msg.webView === self.web,
              msg.frameInfo.isMainFrame, o.protocol == "http", o.host == "127.0.0.1", o.port == launch.port,
              let b = msg.body as? [String: Any], let cmd = b["cmd"] as? String else { return }
        switch cmd {
        case "pickFolder", "pickFile":
            let panel = NSOpenPanel(); panel.canChooseDirectories = cmd == "pickFolder"; panel.canChooseFiles = cmd == "pickFile"; panel.allowsMultipleSelection = false
            if cmd == "pickFile" { panel.allowedContentTypes = [.commaSeparatedText, .tabSeparatedText] }
            panel.beginSheetModal(for: window) { r in
                let path = r == .OK ? (panel.url?.path ?? "") : ""
                let id = (b["id"] as? String ?? "").filter { $0.isLetter || $0.isNumber }
                self.web.evaluateJavaScript("window.__pcmcpPicked && window.__pcmcpPicked(\(self.js(id)), \(self.js(path)))")
            }
        case "save":
            let panel = NSSavePanel(); panel.nameFieldStringValue = (b["name"] as? String) ?? "pcmcp.txt"
            panel.beginSheetModal(for: window) { r in if r == .OK, let u = panel.url { try? ((b["data"] as? String) ?? "").write(to: u, atomically: true, encoding: .utf8) } }
        case "openHTML":
            // private folder only this user can read, random name; the page is the report the dashboard built (values escaped)
            let dir = FileManager.default.temporaryDirectory.appendingPathComponent("pcmcp-" + UUID().uuidString)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            let u = dir.appendingPathComponent("PCMCP report.html")
            if let h = b["html"] as? String, h.count < 200_000, !h.lowercased().contains("<script") {
                try? h.write(to: u, atomically: true, encoding: .utf8); NSWorkspace.shared.open(u)
            }
        case "notify":
            let n = UNMutableNotificationContent(); n.title = (b["title"] as? String) ?? "PCMCP"; n.body = (b["body"] as? String) ?? ""
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: n, trigger: nil))
        default: break
        }
    }
    func js(_ s: String) -> String { (try? String(data: JSONSerialization.data(withJSONObject: [s]), encoding: .utf8)).map { String($0.dropFirst().dropLast()) } ?? "\"\"" }

    // Links that open a new window: same-origin /secret, /approve, and initial about:blank popups open in child WebKit windows; external links go to the default browser.
    func isOurs(_ u: URL) -> Bool { u.scheme == "http" && u.host == "127.0.0.1" && u.port == launch.port }
    func isPopupURL(_ u: URL) -> Bool { u.absoluteString == "about:blank" || (isOurs(u) && (u.path == "/approve" || u.path == "/secret")) }
    func handOff(_ u: URL) { if u.scheme == "https" || u.scheme == "http" { NSWorkspace.shared.open(u) } }   // nothing else (no file:, no custom schemes)
    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if let u = a.request.url, u.absoluteString != "about:blank" {
            if !isOurs(u) { handOff(u); return nil }
            guard w === self.web, u.path == "/secret" || u.path == "/approve" else { return nil }
        } else {
            guard w === self.web else { return nil }
        }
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
        let path = a.request.url?.path ?? ""
        popupWin.title = path == "/approve" ? "Allow Access — PCMCP" : "Enter API Key — PCMCP"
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
            }
        }
    }
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler h: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { return h(.cancel) }
        if w !== self.web {
            if isPopupURL(u) {
                if u.path == "/secret" { w.window?.title = "Enter API Key — PCMCP" }
                else if u.path == "/approve" { w.window?.title = "Allow Access — PCMCP" }
                return h(.allow)
            }
            if a.targetFrame?.isMainFrame ?? true { handOff(u) }
            return h(.cancel)
        }
        if isOurs(u) || u.absoluteString == "about:blank" || (a.targetFrame?.isMainFrame == false && u.scheme == "about") { return h(.allow) }
        if a.targetFrame?.isMainFrame ?? true { handOff(u); return h(.cancel) }
        h(.cancel)
    }
    func webView(_ w: WKWebView, runJavaScriptAlertPanelWithMessage m: String, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = m; a.runModal(); completionHandler()
    }

    // MARK: errors
    func fatalOnMain(_ s: String) { DispatchQueue.main.async { self.fatal(s) } }
    func fatal(_ s: String) {
        if window == nil { setupWindow() }
        let esc = s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
        web?.loadHTMLString("<body style='background:#070908;color:#e8e8e8;font:14px -apple-system;padding:40px'><h2>PCMCP could not open</h2><pre style='white-space:pre-wrap;color:#ffb3ad'>\(esc)</pre><p>Use the PCMCP menu-bar icon → Show Server Log for details, or press ⌘R to try again.</p></body>", baseURL: nil)
        showWindow()
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
