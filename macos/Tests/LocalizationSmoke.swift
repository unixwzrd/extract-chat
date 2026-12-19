import AppKit
import CoreGraphics
import SwiftUI

@main
struct LocalizationSmoke {
    @MainActor static func main() throws {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        let delegate = ApplicationDelegate()
        delegate.applicationDidFinishLaunching(Notification(name: NSApplication.didFinishLaunchingNotification))

        let menu = app.mainMenu!.items[0].submenu!
        let settings = menu.items.first { $0.keyEquivalent == "," }!
        precondition(settings.title == AppLanguage.text("Settings…"))
        precondition(settings.keyEquivalentModifierMask == [.command])
        let shortcut = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [.command],
                                        timestamp: 0, windowNumber: 0, context: nil, characters: ",",
                                        charactersIgnoringModifiers: ",", isARepeat: false, keyCode: 43)!
        precondition(menu.performKeyEquivalent(with: shortcut))
        let settingsWindow = app.windows.first { $0.title == AppLanguage.text("Extract Chat Settings") }!
        precondition(settingsWindow.contentView?.bounds.size == NSSize(width: 480, height: 190))

        guard let directory = ProcessInfo.processInfo.environment["EXTRACT_CHAT_SMOKE_IMAGES"] else { return }
        precondition(CGPreflightScreenCaptureAccess(), "Screen capture permission is required only for visual smoke tests.")
        app.setActivationPolicy(.accessory)
        let destination = URL(fileURLWithPath: directory, isDirectory: true)
        let model = ExportModel()
        model.settings.format = "both"
        model.settings.chunks = false
        try capture(ExportView(model: model), size: NSSize(width: 760, height: 625), destination: destination, name: "chunks-off")
        model.settings.chunks = true
        try capture(ExportView(model: model, advanced: true), size: NSSize(width: 760, height: 625), destination: destination, name: "extract", scroll: true)
        try capture(LanguageSettingsView(), size: NSSize(width: 480, height: 190), destination: destination, name: "settings")
        print("\(AppLanguage.current): \(settings.title), \(AppLanguage.text("Extract"))")
    }

    @MainActor private static func capture<Content: View>(_ content: Content, size: NSSize, destination: URL, name: String,
                                                         scroll: Bool = false) throws {
        let window = NSWindow(contentRect: NSRect(origin: .zero, size: size), styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: .darkAqua)
        let host = NSHostingView(rootView: content)
        host.sizingOptions = []
        window.contentView = host
        host.frame = NSRect(origin: .zero, size: size)
        window.center()
        window.orderFrontRegardless()
        defer { window.orderOut(nil) }
        RunLoop.main.run(until: Date().addingTimeInterval(0.25))
        precondition(window.contentView?.bounds.size == size)
        func snapshot(_ suffix: String) throws {
            let url = destination.appendingPathComponent("\(AppLanguage.current)-\(name)\(suffix).png")
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
            process.arguments = ["-x", "-o", "-l", String(window.windowNumber), url.path]
            try process.run()
            process.waitUntilExit()
            precondition(process.terminationStatus == 0)
        }
        try snapshot("")
        if scroll {
            let view = scrollViews(host).max { $0.frame.height < $1.frame.height }!
            let offset = max(0, (view.documentView?.frame.height ?? 0) - view.contentView.bounds.height)
            precondition(offset > 0, "The minimum-size extraction view must be able to scroll.")
            view.contentView.scroll(to: NSPoint(x: 0, y: min(500, offset)))
            view.reflectScrolledClipView(view.contentView)
            RunLoop.main.run(until: Date().addingTimeInterval(0.15))
            try snapshot("-advanced")
        }
    }

    private static func scrollViews(_ root: NSView) -> [NSScrollView] {
        let current = (root as? NSScrollView).map { [$0] } ?? []
        return current + root.subviews.flatMap(scrollViews)
    }
}
