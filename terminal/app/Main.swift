// Lucy Terminal: a window with main.py running in it, so that nobody has to open Terminal or type a command.
import Cocoa

let resources = Bundle.main.resourceURL!

/// Runs something on the main thread, also while the app waits to quit. DispatchQueue.main can stand still then.
func onMain(_ work: @escaping () -> Void) {
    CFRunLoopPerformBlock(CFRunLoopGetMain(), [CFRunLoopMode.commonModes.rawValue, RunLoop.Mode.modalPanel.rawValue] as CFArray, work)
    CFRunLoopWakeUp(CFRunLoopGetMain())
}

// ---------------- main.py ----------------

/// A program that believes it runs in a terminal.
final class Program {
    private(set) var pid: pid_t = 0
    private var line: Int32 = -1, reading: DispatchSourceRead?, ending: DispatchSourceProcess?
    private let writing = DispatchQueue(label: "keys"), lock = NSLock()
    private var arrived: [UInt8] = []
    var printed: ([UInt8]) -> Void = { _ in }  // on the main thread, like the next one
    var ended: (Bool) -> Void = { _ in }       // whether all went well

    func start(_ words: [String], environment: [String: String], folder: String, columns: Int, rows: Int) -> Bool {
        var size = winsize(ws_row: UInt16(rows), ws_col: UInt16(columns), ws_xpixel: 0, ws_ypixel: 0)
        // Everything is prepared here: after the fork, only the simplest functions are safe to call.
        var arguments = words.map { strdup($0) } + [nil], settings = environment.map { strdup("\($0)=\($1)") } + [nil]
        let place = strdup(folder)
        defer { (arguments + settings + [place]).forEach { free($0) } }
        pid = forkpty(&line, nil, nil, &size)
        if pid == 0 {
            for number in [SIGPIPE, SIGINT, SIGTERM, SIGHUP] { signal(number, SIG_DFL) }
            chdir(place)
            for file in 3..<Int32(256) { close(file) }
            execve(arguments[0], &arguments, &settings)
            _exit(127)
        }
        guard pid > 0 else { return false }

        let source = DispatchSource.makeReadSource(fileDescriptor: line, queue: DispatchQueue(label: "screen", qos: .userInteractive))
        source.setEventHandler { [unowned self] in
            var bytes = [UInt8](repeating: 0, count: 65536)
            let count = read(line, &bytes, bytes.count)
            if count <= 0 { return source.cancel() }
            lock.lock()
            let first = arrived.isEmpty
            arrived.append(contentsOf: bytes[..<count])
            lock.unlock()
            if first { onMain { self.show() } }
        }
        source.resume()
        reading = source

        let end = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: .global())
        end.setEventHandler { [unowned self] in
            var status: Int32 = 0
            waitpid(pid, &status, 0)
            usleep(50_000)  // its last words may still be on the way
            onMain {
                self.show()
                self.pid = 0
                self.reading?.cancel()
                close(self.line)
                self.ended(status == 0)
            }
        }
        end.resume()
        ending = end
        return true
    }

    private func show() {
        lock.lock()
        let bytes = arrived
        arrived = []
        lock.unlock()
        if !bytes.isEmpty { printed(bytes) }
    }

    func send(_ bytes: [UInt8]) {
        guard isRunning else { return }
        writing.async { [line] in
            var sent = 0
            while sent < bytes.count {
                let count = bytes[sent...].withUnsafeBytes { write(line, $0.baseAddress, $0.count) }
                if count < 0, errno != EINTR { return }
                sent += max(0, count)
            }
        }
    }

    func resize(columns: Int, rows: Int) {
        guard isRunning else { return }
        var size = winsize(ws_row: UInt16(rows), ws_col: UInt16(columns), ws_xpixel: 0, ws_ypixel: 0)
        _ = ioctl(line, TIOCSWINSZ, &size)
    }

    var isRunning: Bool { pid > 0 }

    /// Ask it to close, and make sure that it does.
    func stop() {
        let now = pid
        guard now > 0 else { return }
        kill(now, SIGTERM)
        DispatchQueue.global().asyncAfter(deadline: .now() + 12) { [weak self] in if self?.pid == now { kill(now, SIGKILL) } }
    }
}

// ---------------- the app ----------------

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private var program = Program(), window: NSWindow!, view: TextScreen!, screen: Screen!
    private var busy = false, quitting = false, setup = false, failed = false
    private var activity: NSObjectProtocol?

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGPIPE, SIG_IGN)
        makeMenu()
        screen = Screen(widths: Widths((try? String(contentsOf: resources.appendingPathComponent("widths.txt"), encoding: .utf8)) ?? ""))
        view = TextScreen(screen: screen)
        screen.answer = { [unowned self] in program.send(Array($0.utf8)) }
        screen.working = { [unowned self] in setBusy($0) }
        screen.copy = {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString($0, forType: .string)
        }
        view.send = { [unowned self] in failed ? again($0) : program.send($0) }
        view.resized = { [unowned self] in program.resize(columns: screen.columns, rows: screen.rows) }

        window = NSWindow(contentRect: NSRect(origin: .zero, size: view.room(columns: 128, rows: 38)),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Lucy Terminal"
        window.titlebarAppearsTransparent = true
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(srgbRed: 0x22 / 255, green: 0x22 / 255, blue: 0x22 / 255, alpha: 1)
        window.minSize = NSSize(width: 560, height: 380)
        window.isReleasedWhenClosed = false
        window.tabbingMode = .disallowed
        window.delegate = self
        window.contentView = view
        window.center()
        window.setFrameAutosaveName("Lucy Terminal")
        #if TESTING
        startTestDriver(window, view)
        #else
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(view)
        #endif
        start()
    }

    private func start() {
        let python = resources.appendingPathComponent("python")
        var words = [python.appendingPathComponent("bin/python3").path, "-B", "-X", "utf8", resources.appendingPathComponent("lucy/terminal/main.py").path]
        if setup { words.append("--setup") }

        // Only what is needed: whatever else was set where the app was opened has no say in what runs here.
        let mine = ProcessInfo.processInfo.environment
        var environment = mine.filter { ["HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "__CF_USER_TEXT_ENCODING"].contains($0.key) }
        var home = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Lucy Terminal")
        #if TESTING
        home = URL(fileURLWithPath: mine["LUCY_TEST_HOME"]!)
        if let other = mine["LUCY_TEST_PROGRAM"] { words = other.components(separatedBy: "\n") + (setup ? ["--setup"] : []) }
        #endif
        try? FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
        environment["LANG"] = environment["LANG"] ?? "en_US.UTF-8"
        environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
        environment["TERM"] = "xterm-256color"
        environment["COLORTERM"] = "truecolor"
        environment["TERM_PROGRAM"] = "Lucy"
        environment["PYTHONNOUSERSITE"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["LUCY_HOME"] = home.path
        environment["LUCY_NAME"] = "Lucy Terminal"
        environment["LUCY_APP"] = Bundle.main.bundleIdentifier
        environment["SSL_CERT_FILE"] = python.appendingPathComponent("lib/python3.11/site-packages/certifi/cacert.pem").path

        (failed, setup) = (false, false)
        screen.reset()
        program = Program()
        program.printed = { [unowned self] in
            screen.take($0)
            view.refresh()
        }
        program.ended = { [unowned self] in ended($0) }
        if !program.start(words, environment: environment, folder: NSHomeDirectory(), columns: screen.columns, rows: screen.rows) { ended(false) }
    }

    private func ended(_ well: Bool) {
        setBusy(false)
        if quitting {
            NSApp.reply(toApplicationShouldTerminate: true)
        } else if setup {
            start()
        } else if well {
            NSApp.terminate(nil)
        } else {
            failed = true  // what went wrong is on the screen
            screen.take(Array("\u{1B}[?1049l\u{1B}[0m\r\n\r\n\u{1B}[91mLucy stopped.\u{1B}[0m Press Enter to start her again.\r\n".utf8))
            view.refresh()
        }
    }

    private func again(_ keys: [UInt8]) { if keys.first == 13 { start() } }

    /// Goes through what macOS has to allow, also if that was finished or skipped before.
    @objc func setUp(_ sender: Any?) {
        window.makeKeyAndOrderFront(nil)
        if busy, !confirmed("Lucy is still working. Stop and set up permissions?", "Set Up") { return }
        setup = true
        if program.isRunning { program.stop() } else { start() }
    }

    private func confirmed(_ question: String, _ yes: String) -> Bool {
        let alert = NSAlert()
        alert.messageText = question
        alert.informativeText = "You can go on with the task when you open her again."
        alert.addButton(withTitle: yes)
        alert.addButton(withTitle: "Cancel")
        return alert.runModal() == .alertFirstButtonReturn
    }

    /// macOS slows down apps nobody looks at. Not this one while it works.
    private func setBusy(_ on: Bool) {
        busy = on
        if on, activity == nil {
            activity = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep, reason: "Working on a task")
        } else if !on, let now = activity {
            ProcessInfo.processInfo.endActivity(now)
            activity = nil
        }
    }

    // ---------------- the window, and closing ----------------

    func windowDidBecomeKey(_ notification: Notification) { view.focus(true) }
    func windowDidResignKey(_ notification: Notification) { view.focus(false) }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        NSApp.terminate(nil)  // which asks first if Lucy is working
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if quitting { return .terminateLater }
        // No question when the Mac shuts down or the user logs out: that would hold it up, and Lucy keeps what she was doing.
        let why = NSAppleEventManager.shared().currentAppleEvent?.attributeDescriptor(forKeyword: AEKeyword(kAEQuitReason))
        if busy, why == nil, !confirmed("Lucy is still working. Quit anyway?", "Quit") { return .terminateCancel }
        guard program.isRunning else { return .terminateNow }
        quitting = true
        window.orderOut(nil)
        program.stop()
        return .terminateLater
    }

    // ---------------- menus ----------------

    @objc func bigger(_ sender: Any?) { view.setSize(view.size + 1) }
    @objc func smaller(_ sender: Any?) { view.setSize(view.size - 1) }
    @objc func usual(_ sender: Any?) { view.setSize(0) }

    private func makeMenu() {
        func menu(_ title: String, _ items: [NSMenuItem]) -> NSMenuItem {
            let holder = NSMenuItem(), menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            holder.submenu = menu
            return holder
        }
        func item(_ title: String, _ action: String, _ key: String = "", _ held: NSEvent.ModifierFlags = .command) -> NSMenuItem {
            let item = NSMenuItem(title: title, action: Selector(action), keyEquivalent: key)
            item.keyEquivalentModifierMask = held
            return item
        }
        let bar = NSMenu()
        let windows = menu("Window", [item("Minimize", "performMiniaturize:", "m"), item("Zoom", "performZoom:"), item("Close", "performClose:", "w")])
        [
            menu("Lucy Terminal", [item("About Lucy Terminal", "orderFrontStandardAboutPanel:"), .separator(), item("Set Up Permissions…", "setUp:"), .separator(),
                                   item("Hide Lucy Terminal", "hide:", "h"), item("Hide Others", "hideOtherApplications:", "h", [.command, .option]),
                                   item("Show All", "unhideAllApplications:"), .separator(), item("Quit Lucy Terminal", "terminate:", "q")]),
            menu("Edit", [item("Undo", "undo:", "z"), item("Redo", "redo:", "z", [.command, .shift]), .separator(), item("Cut", "cut:", "x"),
                          item("Copy", "copy:", "c"), item("Paste", "paste:", "v"), item("Select All", "selectAll:", "a")]),
            menu("View", [item("Bigger", "bigger:", "+"), item("Smaller", "smaller:", "-"), item("Actual Size", "usual:", "0"), .separator(),
                          item("Enter Full Screen", "toggleFullScreen:", "f", [.command, .control])]),
            windows,
        ].forEach(bar.addItem)
        NSApp.mainMenu = bar
        NSApp.windowsMenu = windows.submenu
    }
}

@main
enum Lucy {
    static let app = App()

    static func main() {
        #if TESTING
        NSApplication.shared.setActivationPolicy(.accessory)
        #else
        NSApplication.shared.setActivationPolicy(.regular)
        #endif
        NSApplication.shared.delegate = app
        NSApplication.shared.run()
    }
}
