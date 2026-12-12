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
    var popupSheet: NSWindow?
    var popupWeb: WKWebView?
    var status: NSStatusItem!
    var server: Process?
    var launch: Launch!
    var reusedPid: Int32 = 0   // an app-started PCMCP left running by a crash/force-quit, adopted on relaunch
    var token = ""
    let background = CommandLine.arguments.contains("--background")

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
        DispatchQueue.global().async { self.ensureServer() }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool { showWindow(); return true }
    func applicationWillTerminate(_ n: Notification) {
        if let p = server, p.isRunning { p.terminate(); p.waitUntilExit() }   // only the PCMCP this app started
        else if reusedPid > 0 { kill(reusedPid, SIGTERM) }                    // or the app-started one it adopted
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
        let out = run(["analytics", "app-info"])
        guard let j = (try? JSONSerialization.jsonObject(with: Data(out.utf8))) as? [String: Any], let f = j["session_file"] as? String else { return nil }
        return URL(fileURLWithPath: f)
    }

    func readSession(_ f: URL) -> (token: String, pid: Int32)? {
        guard let d = try? Data(contentsOf: f), let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
              let t = j["token"] as? String, let pid = j["pid"] as? Int else { return nil }
        return (t, Int32(pid))
    }

    func ensureServer() {
        guard let sf = sessionFile() else { return fatalOnMain("Could not run PCMCP with \(launch.python).\nIf you moved or deleted that Python, reinstall PCMCP and run: pcmcp app") }
        // 1. An app-started PCMCP is already running (e.g. this app was relaunched): reuse it.
        if let h = health(), h["api"] as? String == "pcmcp.analytics", let s = readSession(sf), kill(s.pid, 0) == 0, portOwner() == s.pid {
            token = s.token; reusedPid = s.pid; return DispatchQueue.main.async { self.load() }
        }
        // 2. Start ours. --replace stops an older PCMCP on the port (PCMCP processes only, never anything else).
        try? FileManager.default.removeItem(at: sf)
        let logDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/PCMCP")
        try? FileManager.default.createDirectory(at: logDir, withIntermediateDirectories: true)
        let log = logDir.appendingPathComponent("server.log")
        FileManager.default.createFile(atPath: log.path, contents: nil)
        let p = pcmcp(["analytics", "serve", "--port", String(launch.port), "--allow-manage", "--app-session", "--replace"])
        if let h = try? FileHandle(forWritingTo: log) { p.standardOutput = h; p.standardError = h }
        do { try p.run() } catch { return fatalOnMain("Could not start PCMCP: \(error.localizedDescription)") }
        server = p
        for _ in 0..<80 {
            if !p.isRunning { break }
            if health() != nil, let s = readSession(sf), s.pid == p.processIdentifier { token = s.token; return DispatchQueue.main.async { self.load() } }
            Thread.sleep(forTimeInterval: 0.25)
        }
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

    func load() {
        let u = URL(string: "http://127.0.0.1:\(launch.port)/#pcmcp-session=\(token)&manage=1")!
        web.load(URLRequest(url: u))
    }

    func showWindow() {
        NSApp.setActivationPolicy(.regular)
        window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true)
    }

    func windowWillClose(_ n: Notification) {
        if n.object as? NSWindow === popupSheet {
            closePopup()
            return
        }
        closePopup()
        NSApp.setActivationPolicy(.accessory)   // Dock icon goes away; the menu-bar icon stays and PCMCP keeps counting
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
    @objc func reload() { if token.isEmpty { DispatchQueue.global().async { self.ensureServer() } } else { load() } }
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
        // Only our own main dashboard WebView (main frame, http://127.0.0.1:<port>) may use the bridge; child popups cannot.
        let o = msg.frameInfo.securityOrigin
        guard msg.webView === self.web, msg.frameInfo.isMainFrame, o.protocol == "http", o.host == "127.0.0.1", o.port == launch.port,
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

    // Links that open a new window (release notes, help pages) go to the default browser;
    // same-origin loopback popups (/approve, /secret, initial about:blank) open in a child WKWebView sheet.
    func isOurs(_ u: URL) -> Bool { u.scheme == "http" && u.host == "127.0.0.1" && u.port == launch.port }
    func isPopupURL(_ u: URL) -> Bool { u.absoluteString == "about:blank" || (isOurs(u) && (u.path == "/approve" || u.path == "/secret")) }
    func handOff(_ u: URL) { if u.scheme == "https" || u.scheme == "http" { NSWorkspace.shared.open(u) } }   // nothing else (no file:, no custom schemes)

    @objc func closePopup() {
        guard let sheet = popupSheet else { return }
        popupWeb?.uiDelegate = nil
        popupWeb?.navigationDelegate = nil
        popupWeb = nil
        popupSheet = nil
        sheet.delegate = nil
        sheet.contentView = nil
        window?.endSheet(sheet)
        sheet.orderOut(nil)
    }

    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if w === popupWeb {
            if let u = a.request.url, !isOurs(u) { handOff(u) }
            return nil
        }
        if let u = a.request.url, !isPopupURL(u) {
            if !isOurs(u) { handOff(u) }
            return nil
        }
        closePopup()
        let width = max(420, min(700, f.width?.doubleValue ?? 520))
        let height = max(400, min(680, f.height?.doubleValue ?? 500))
        let sheet = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: height + 40), styleMask: [.titled, .closable], backing: .buffered, defer: false)
        sheet.title = "PCMCP"
        sheet.isReleasedWhenClosed = false
        sheet.delegate = self
        sheet.backgroundColor = NSColor(red: 0.043, green: 0.043, blue: 0.043, alpha: 1)

        let root = NSView(frame: NSRect(x: 0, y: 0, width: width, height: height + 40))
        let bar = NSView()
        bar.translatesAutoresizingMaskIntoConstraints = false
        let titleLabel = NSTextField(labelWithString: "PCMCP")
        titleLabel.translatesAutoresizingMaskIntoConstraints = false
        titleLabel.textColor = NSColor(white: 0.78, alpha: 1)
        titleLabel.font = NSFont.systemFont(ofSize: 13, weight: .semibold)
        let closeBtn = NSButton(title: "Close", target: self, action: #selector(closePopup))
        closeBtn.translatesAutoresizingMaskIntoConstraints = false
        closeBtn.bezelStyle = .rounded
        closeBtn.keyEquivalent = "\u{1b}"
        bar.addSubview(titleLabel)
        bar.addSubview(closeBtn)

        let popup = WKWebView(frame: .zero, configuration: c)
        popup.translatesAutoresizingMaskIntoConstraints = false
        popup.uiDelegate = self
        popup.navigationDelegate = self
        popup.setValue(false, forKey: "drawsBackground")

        root.addSubview(bar)
        root.addSubview(popup)
        NSLayoutConstraint.activate([
            bar.topAnchor.constraint(equalTo: root.topAnchor),
            bar.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            bar.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            bar.heightAnchor.constraint(equalToConstant: 40),
            titleLabel.leadingAnchor.constraint(equalTo: bar.leadingAnchor, constant: 14),
            titleLabel.centerYAnchor.constraint(equalTo: bar.centerYAnchor),
            closeBtn.trailingAnchor.constraint(equalTo: bar.trailingAnchor, constant: -12),
            closeBtn.centerYAnchor.constraint(equalTo: bar.centerYAnchor),
            popup.topAnchor.constraint(equalTo: bar.bottomAnchor),
            popup.leadingAnchor.constraint(equalTo: root.leadingAnchor),
            popup.trailingAnchor.constraint(equalTo: root.trailingAnchor),
            popup.bottomAnchor.constraint(equalTo: root.bottomAnchor),
        ])
        sheet.contentView = root
        popupSheet = sheet
        popupWeb = popup
        window.beginSheet(sheet) { _ in
            if self.popupSheet === sheet {
                self.popupWeb?.uiDelegate = nil
                self.popupWeb?.navigationDelegate = nil
                self.popupWeb = nil
                self.popupSheet = nil
                sheet.delegate = nil
                sheet.contentView = nil
            }
        }
        return popup
    }

    func webViewDidClose(_ w: WKWebView) {
        if w === popupWeb { closePopup() }
    }

    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler h: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { return h(.cancel) }
        if w === popupWeb {
            if isPopupURL(u) { return h(.allow) }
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
