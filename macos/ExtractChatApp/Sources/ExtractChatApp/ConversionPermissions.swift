import AppKit
import Darwin

@MainActor
final class ConversionPermissions {
    private var accessing: [URL] = []
    private let defaults: UserDefaults
    private let bookmarkKey = "output-folder-access-v1"

    init(defaults: UserDefaults = .standard) { self.defaults = defaults }

    static var userHome: URL? {
        guard let entry = getpwuid(getuid()), let path = entry.pointee.pw_dir else { return nil }
        return URL(fileURLWithPath: String(cString: path), isDirectory: true)
    }

    func usesSystemFolderAccess(_ url: URL) -> Bool {
        guard let home = Self.userHome else { return false }
        return contains(home.appendingPathComponent("Downloads", isDirectory: true), url)
    }

    static let privacyAdvice = "For Downloads, check System Settings > Privacy & Security > Files & Folders. Use File > Authorize Working Folders… or extract-chat --grant-access for Documents and other locations. macOS may attribute CLI privacy access to your terminal application."

    static func isAccessFailure(_ text: String) -> Bool {
        let text = text.lowercased()
        return ["operation not permitted", "permission denied", "cannot read", "not writable", "don’t have permission", "don't have permission", "macos denied"].contains { text.contains($0) }
    }

    private func checkInput(_ url: URL) throws {
        if usesSystemFolderAccess(url) {
            // An actual open of the requested input lets macOS handle TCC.
            // access()/isReadableFile alone can fail without showing consent.
            do {
                let file = try FileHandle(forReadingFrom: url)
                try file.close()
            } catch {
                throw failure("Cannot read %1$@: %2$@", url.path, error.localizedDescription)
            }
        } else if !FileManager.default.isReadableFile(atPath: url.path) {
            throw failure("Cannot read %@. Download the file in Finder if needed, or authorize its folder.", url.path)
        }
    }

    var rememberedFolders: [String] { (defaults.dictionary(forKey: bookmarkKey) ?? [:]).keys.sorted() }

    func forget(_ folder: URL) {
        var saved = defaults.dictionary(forKey: bookmarkKey) ?? [:]
        saved.removeValue(forKey: folder.resolvingSymlinksInPath().standardizedFileURL.path)
        defaults.set(saved, forKey: bookmarkKey)
    }

    func restoreRememberedAccess() {
        let saved = defaults.dictionary(forKey: bookmarkKey) ?? [:]
        for key in saved.keys.sorted() {
            guard let data = saved[key] as? Data else { continue }
            do {
                var stale = false
                let folder = try URL(resolvingBookmarkData: data, options: [.withSecurityScope, .withoutUI], relativeTo: nil, bookmarkDataIsStale: &stale)
                acquire(folder)
                if stale { try remember(folder, replacing: key) }
            } catch {
                // Revoked/unavailable bookmarks never authorize another path.
                continue
            }
        }
    }

    func authorizeFolders(suggested: URL? = nil, title: String = "Working Folder Access") throws -> [URL] {
        let panel = NSOpenPanel()
        panel.title = AppLanguage.text(title)
        panel.message = AppLanguage.text("Select folders to authorize, including their subfolders. Access is remembered for the app and CLI. This does not choose an output destination.")
        panel.prompt = AppLanguage.text("Allow Access")
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = suggested == nil
        panel.directoryURL = suggested
        guard panel.runModal() == .OK else {
            throw NSError(domain: NSCocoaErrorDomain, code: NSUserCancelledError, userInfo: [NSLocalizedDescriptionKey: AppLanguage.text("Folder authorization cancelled. No extraction was started.")])
        }
        if let suggested, !panel.urls.contains(where: { contains($0, suggested) }) {
            throw failure("Select the requested folder or a parent that contains it. No permission for the requested path was remembered.")
        }
        for folder in panel.urls {
            acquire(folder)
            try remember(folder)
        }
        return panel.urls
    }

    private func contains(_ folder: URL, _ child: URL) -> Bool {
        let parent = folder.resolvingSymlinksInPath().standardizedFileURL.path
        let path = child.resolvingSymlinksInPath().standardizedFileURL.path
        return parent == path || path.hasPrefix(parent == "/" ? "/" : parent + "/")
    }

    private func remember(_ folder: URL, replacing oldKey: String? = nil) throws {
        // These are permissions, not the selected destination. Remembering a
        // source folder must never switch output away from Beside each input.
        let data = try folder.bookmarkData(options: [.withSecurityScope], includingResourceValuesForKeys: nil, relativeTo: nil)
        var saved = defaults.dictionary(forKey: bookmarkKey) ?? [:]
        if let oldKey { saved.removeValue(forKey: oldKey) }
        saved[folder.resolvingSymlinksInPath().standardizedFileURL.path] = data
        defaults.set(saved, forKey: bookmarkKey)
    }

    private func restoreAccess(to root: URL) {
        let saved = defaults.dictionary(forKey: bookmarkKey) ?? [:]
        // Activate only grants that can cover this output parent, not every
        // directory ever used by the application.
        for key in saved.keys.sorted(by: { $0.count > $1.count }) {
            guard contains(URL(fileURLWithPath: key), root), let data = saved[key] as? Data else { continue }
            do {
                var stale = false
                let folder = try URL(resolvingBookmarkData: data, options: [.withSecurityScope, .withoutUI], relativeTo: nil, bookmarkDataIsStale: &stale)
                guard contains(folder, root) else { continue }
                acquire(folder)
                guard FileManager.default.isWritableFile(atPath: root.path) else { continue }
                if stale { try remember(folder, replacing: key) }
                return
            } catch {
                // A revoked, corrupt or unavailable grant does not authorize a
                // new folder. Fall through to normal access checking/picking.
                continue
            }
        }
    }

    private func acquire(_ url: URL) {
        guard !accessing.contains(url) else { return }
        if url.startAccessingSecurityScopedResource() { accessing.append(url) }
    }

    func prepare(sources: [URL], destination: URL?, css: URL?) throws {
        restoreRememberedAccess()
        for source in sources {
            acquire(source)
            try checkInput(source)
        }
        if let css {
            acquire(css)
            try checkInput(css)
        }
        let roots = destination.map { [$0] } ?? sources.map { $0.resolvingSymlinksInPath().deletingLastPathComponent() }
        var checked: Set<String> = []
        for root in roots {
            let canonical = root.resolvingSymlinksInPath().standardizedFileURL
            guard checked.insert(canonical.path).inserted else { continue }
            acquire(root)
            // Downloads has a signed entitlement. Let the actual engine
            // write request macOS privacy consent and preserve the destination.
            if usesSystemFolderAccess(root) { continue }
            if !FileManager.default.isWritableFile(atPath: root.path) { restoreAccess(to: root) }
            if FileManager.default.isWritableFile(atPath: root.path) { continue }
            let cancelled = NSError(domain: NSCocoaErrorDomain, code: NSUserCancelledError, userInfo: [NSLocalizedDescriptionKey: AppLanguage.text("Folder access was cancelled. Nothing was extracted. Select Extract to try again, or use Choose Folder to change the destination.")])
            let explanation = NSAlert()
            explanation.icon = NSApp.applicationIconImage
            explanation.alertStyle = .informational
            explanation.messageText = AppLanguage.text("Allow access to the output folder")
            explanation.informativeText = AppLanguage.format("Select “%@” in the next window to let Extract Chat save results there. Access will be remembered.", root.lastPathComponent)
            explanation.addButton(withTitle: AppLanguage.text("Continue"))
            explanation.addButton(withTitle: AppLanguage.text("Cancel"))
            guard explanation.runModal() == .alertFirstButtonReturn else { throw cancelled }
            let panel = NSOpenPanel()
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
            panel.allowsMultipleSelection = false
            panel.directoryURL = root
            panel.title = AppLanguage.text("Select Folder")
            panel.prompt = AppLanguage.text("Select Folder")
            guard panel.runModal() == .OK, let chosen = panel.url else {
                throw cancelled
            }
            guard chosen.resolvingSymlinksInPath().standardizedFileURL == canonical else {
                throw failure("That is a different folder. Use Choose Folder to change the output destination; Extract Chat will not silently redirect your results.")
            }
            acquire(chosen)
            guard FileManager.default.isWritableFile(atPath: root.path) else {
                throw failure("The folder is still not writable: %@. Check its permissions or use Choose Folder.", root.path)
            }
            do { try remember(chosen) }
            catch { throw failure("Could not remember access to %1$@: %2$@. No extraction was started.", root.path, error.localizedDescription) }
        }
    }

    func release() {
        accessing.forEach { $0.stopAccessingSecurityScopedResource() }
        accessing.removeAll()
    }

    private func failure(_ message: String, _ values: CVarArg...) -> NSError {
        NSError(domain: "ExtractChat.Permissions", code: 1, userInfo: [
            NSLocalizedDescriptionKey: AppLanguage.format(message, arguments: values),
            "ExtractChatRawDiagnostic": String(format: message, arguments: values),
        ])
    }
}
