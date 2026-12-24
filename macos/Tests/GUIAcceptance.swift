// A sandboxed host for the actual product view/model/runner, with isolated
// preferences so acceptance testing never changes the user's saved options.
import AppKit
import PDFKit
import SwiftUI

@main
@MainActor
final class GUIAcceptance: NSObject, NSApplicationDelegate {
    private let model = ExportModel()
    private var window: NSWindow!

    static func main() {
        if CommandLine.arguments.dropFirst().first == "--cli" {
            exit(CLIRunner.run(arguments: Array(CommandLine.arguments.dropFirst(2))))
        }
        let app = NSApplication.shared
        let delegate = GUIAcceptance()
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        app.run()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if let mode = CommandLine.arguments.dropFirst().first, ["--pdf-smoke", "--pdf-only-smoke", "--open-smoke"].contains(mode) {
            runPDFSmoke(only: mode == "--pdf-only-smoke", open: mode == "--open-smoke")
            return
        }
        if let url = Bundle.main.url(forResource: "AppIcon", withExtension: "icns"), let icon = NSImage(contentsOf: url) { NSApp.applicationIconImage = icon }
        let applicationMenu = NSMenu()
        applicationMenu.addItem(withTitle: "Quit Acceptance Host", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let menu = NSMenu(), item = NSMenuItem()
        item.submenu = applicationMenu
        menu.addItem(item)
        NSApp.mainMenu = menu
        let fileItem = NSMenuItem(), fileMenu = NSMenu(title: "File")
        fileMenu.addItem(withTitle: "Authorize Working Folders…", action: #selector(authorizeWorkingFolders), keyEquivalent: "").target = self
        fileItem.submenu = fileMenu
        menu.addItem(fileItem)
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 880, height: 900), styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        window.title = "Extract Chat — Acceptance"
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: ExportView(model: model))
        window.center()
        model.showConfiguration = { [weak self] in self?.window?.makeKeyAndOrderFront(nil) }
        model.dismissConfiguration = { NSApp.terminate(nil) }
        model.closeAfterSuccessfulExport = { NSApp.terminate(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func authorizeWorkingFolders() { model.authorizeWorkingFolders() }

    private func runPDFSmoke(only: Bool, open: Bool) {
        let inputs = CommandLine.arguments.dropFirst(2).map { URL(fileURLWithPath: $0) }
        guard !inputs.isEmpty else { exit(2) }
        let suite = "pdf-smoke-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        let batch = ExportModel(defaults: defaults)
        batch.resetToDefaults()
        batch.addFiles(inputs)
        batch.savePDF = true
        var actions: [ResultAction] = []
        batch.performResultAction = { actions.append($0) }
        batch.openHTML = open
        batch.openPDF = open
        batch.revealResults = open
        batch.openBatchIndex = open
        if only {
            batch.saveMarkdown = false
            batch.saveHTML = false
            batch.settings.useCSS = true
        }
        batch.turnIndex = true
        batch.settings.chunks = true
        batch.conversionDidFinish = {
            defaults.removePersistentDomain(forName: suite)
            guard batch.errorMessage == nil, batch.completedCount == inputs.count, batch.resultURLs.count == inputs.count else {
                NSLog("PDF export failed: %@", batch.failureDetails + batch.status)
                exit(1)
            }
            if !open { precondition(actions.isEmpty) }
            else if inputs.count > 1 {
                guard actions.count == 2, case .browser(let index) = actions[0],
                      index.lastPathComponent.hasPrefix("Extract Chat Results"),
                      actions[1] == .finder(batch.resultURLs) else { exit(5) }
            } else {
                guard actions.count == 3, case .browser(let html) = actions[0], case .preview(let pdf) = actions[1],
                      html.pathExtension == "html", html.deletingPathExtension().appendingPathExtension("pdf") == pdf,
                      actions[2] == .finder(batch.resultURLs) else { exit(6) }
            }
            for result in batch.resultURLs {
                let urls = try! FileManager.default.contentsOfDirectory(at: result, includingPropertiesForKeys: nil)
                let pdfs = urls.filter { $0.pathExtension == "pdf" }
                guard pdfs.count == 1, let pdf = PDFDocument(url: pdfs[0]), pdf.pageCount > 0,
                      let text = pdf.string, text.contains("Turn:"), text.contains("Conversation index") else { exit(3) }
                if only {
                    guard !urls.contains(where: { ["md", "html"].contains($0.pathExtension) }) else { exit(4) }
                } else {
                    guard let html = try? String(contentsOf: pdfs[0].deletingPathExtension().appendingPathExtension("html"), encoding: .utf8),
                          html.components(separatedBy: "class=\"turn-metadata\"").count == text.components(separatedBy: "Turn:").count,
                          urls.contains(where: { $0.pathExtension == "md" }) else { exit(3) }
                }
                NSLog("PDF verified: %d pages, %d characters", pdf.pageCount, text.count)
            }
            exit(0)
        }
        batch.startExport()
    }

    func application(_ sender: NSApplication, openFiles filenames: [String]) {
        model.addFiles(filenames.map { URL(fileURLWithPath: $0) }, fromFinder: true)
        sender.reply(toOpenOrPrint: .success)
    }
}
