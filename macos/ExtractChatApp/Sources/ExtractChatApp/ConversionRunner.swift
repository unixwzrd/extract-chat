import Foundation

enum AppLanguage {
    static let preferenceKey = "app-language"
    static let system = "system"
    static let supported = [
        ("en", "English"), ("es", "Español"), ("fr", "Français"),
        ("de", "Deutsch"), ("it", "Italiano"), ("ja", "日本語"),
        ("pt", "Português"), ("zh-Hans", "简体中文"),
    ]

    private static var resources: Bundle {
        #if SWIFT_PACKAGE
        return .module
        #else
        return .main
        #endif
    }

    static func resolved(defaults: UserDefaults, preferred: [String]) -> String {
        let identifiers = supported.map(\.0)
        if let override = defaults.string(forKey: preferenceKey), identifiers.contains(override) { return override }
        return Bundle.preferredLocalizations(from: identifiers, forPreferences: preferred).first ?? "en"
    }

    // Resolve once per launch, including for the menu and subprocess environment.
    static let current = resolved(defaults: .standard, preferred: Locale.preferredLanguages)
    private static let strings: Bundle = {
        resources.url(forResource: current, withExtension: "lproj").flatMap(Bundle.init(url:)) ?? resources
    }()

    static func text(_ message: String) -> String {
        strings.localizedString(forKey: message, value: message, table: nil)
    }

    static func format(_ message: String, _ arguments: CVarArg...) -> String {
        format(message, arguments: arguments)
    }

    static func format(_ message: String, arguments: [CVarArg]) -> String {
        String(format: text(message), locale: Locale(identifier: current), arguments: arguments)
    }
}

struct ConversionEvent: Decodable, Sendable {
    var protocol_version: Int?
    var event: String
    var input: String?
    var stage: String?
    var completed: Int?
    var total: Int?
    var output: String?
    var transcripts: [String: String]?
    var batch_index: String?
    var status: String?
    var error: String?
    var localized_error: String?
    var warnings: Int?
    var notices: [String]?
    var results: [ConversionEvent]?
}

private final class HelperOutput: @unchecked Sendable {
    private let lock = NSLock()
    private var tail = Data()
    private var invalidProtocol = false

    func diagnostic(_ data: Data) {
        lock.lock()
        defer { lock.unlock() }
        tail.append(data)
        if tail.count > 16384 { tail = Data(tail.suffix(16384)) }
    }

    func invalidEvent() {
        lock.lock()
        invalidProtocol = true
        lock.unlock()
    }

    var result: (String, Bool) {
        lock.lock()
        defer { lock.unlock() }
        return (String(decoding: tail, as: UTF8.self), invalidProtocol)
    }
}

/// Only the bundled helper is used in the app. An explicit URL is injectable
/// for focused subprocess tests; there is no environment/PATH CLI fallback.
@MainActor
final class ConversionRunner {
    private let executable: URL
    private var child: Process?
    private var printTask: Task<Void, Never>?
    private var session = UUID()
    private(set) var cancellationRequested = false
    var isRunning: Bool { child != nil }

    init(executable: URL? = nil) {
        self.executable = executable ?? Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/ExtractChatEngine.app/Contents/MacOS/extract-chat")
    }

    func start(arguments: [String], savePDF: Bool = false, batchIndex: Bool = false, events: @escaping @MainActor ([ConversionEvent]) -> Void,
               completion: @escaping @MainActor (Int32, String) -> Void) throws {
        guard child == nil else { throw CocoaError(.executableLoad) }
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            throw NSError(domain: "ExtractChat", code: 1, userInfo: [NSLocalizedDescriptionKey: AppLanguage.text("The bundled conversion engine is missing. Rebuild the application in Xcode; no external Python or CLI will be used.")])
        }
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        process.environment = ["PATH": "/usr/bin:/bin", "HOME": NSHomeDirectory(), "TMPDIR": NSTemporaryDirectory(), "PYTHONUNBUFFERED": "1", "EXTRACT_CHAT_LANGUAGE": AppLanguage.current]
        if batchIndex { process.environment?["EXTRACT_CHAT_INDEX_TITLE"] = AppLanguage.text("Results index") }
        let stdout = Pipe(), stderr = Pipe()
        let replies = savePDF ? Pipe() : nil
        if let replies {
            process.standardInput = replies
            process.environment?["EXTRACT_CHAT_NATIVE_PDF"] = "1"
            _ = fcntl(replies.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
        }
        process.standardOutput = stdout
        process.standardError = stderr
        let output = HelperOutput()
        let drained = DispatchGroup()
        drained.enter()
        drained.enter()
        cancellationRequested = false
        let run = UUID()
        session = run
        process.terminationHandler = { [weak self] process in
            // Both streams are drained concurrently; never wait for the child
            // on the main thread or finish before the final JSON line arrives.
            drained.notify(queue: .global(qos: .userInitiated)) {
                DispatchQueue.main.async {
                    guard let self, self.session == run else { return }
                    self.printTask?.cancel()
                    self.printTask = nil
                    try? replies?.fileHandleForWriting.close()
                    self.child = nil
                    let (diagnostic, invalid) = output.result
                    let message = invalid ? diagnostic + "\nThe engine returned an invalid progress event." : diagnostic
                    completion(invalid && process.terminationStatus == 0 ? 1 : process.terminationStatus, message)
                }
            }
        }
        child = process
        do { try process.run() }
        catch {
            child = nil
            process.terminationHandler = nil
            throw error
        }
        try? stdout.fileHandleForWriting.close()
        try? stderr.fileHandleForWriting.close()
        DispatchQueue.global(qos: .userInitiated).async {
            defer { try? stderr.fileHandleForReading.close(); drained.leave() }
            while true {
                let data = stderr.fileHandleForReading.availableData
                if data.isEmpty { break }
                output.diagnostic(data)
            }
        }
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            defer { try? stdout.fileHandleForReading.close(); drained.leave() }
            var buffer = Data()
            func decode(_ line: Data) -> ConversionEvent? {
                guard !line.isEmpty else { return nil }
                guard let event = try? JSONDecoder().decode(ConversionEvent.self, from: line), event.protocol_version == 1 else {
                    output.invalidEvent()
                    return nil
                }
                return event
            }
            while true {
                let data = stdout.fileHandleForReading.availableData
                if data.isEmpty { break }
                buffer.append(data)
                var batch: [ConversionEvent] = []
                while let end = buffer.firstIndex(of: 10) {
                    if let event = decode(Data(buffer[..<end])) {
                        if event.event == "progress", batch.last?.event == "progress", batch.last?.input == event.input {
                            batch[batch.count - 1] = event
                        } else { batch.append(event) }
                    }
                    buffer.removeSubrange(...end)
                }
                if buffer.count > 8 * 1024 * 1024 { output.invalidEvent(); buffer.removeAll() }
                if !batch.isEmpty {
                    let delivered = batch
                    DispatchQueue.main.async { [weak self] in
                        guard let self, self.session == run else { return }
                        events(delivered)
                        if let replies, let request = delivered.first(where: { $0.event == "print-pdf" }) {
                            self.printTask = Task {
                                var reply = "ok"
                                do {
                                    guard let path = request.output, let input = request.input else { throw CocoaError(.fileReadInvalidFileName) }
                                    try await TranscriptPDF().save(html: URL(fileURLWithPath: path), blocks: URL(fileURLWithPath: input))
                                } catch {
                                    reply = AppLanguage.format("Could not save PDF: %@", error.localizedDescription)
                                }
                                guard !Task.isCancelled else { return }
                                let line = reply.components(separatedBy: .newlines).joined(separator: " ") + "\n"
                                try? replies.fileHandleForWriting.write(contentsOf: Data(line.utf8))
                            }
                        }
                    }
                }
            }
            if let event = decode(buffer) { DispatchQueue.main.async { events([event]) } }
        }
    }

    func cancel() {
        guard let child, child.isRunning, !cancellationRequested else { return }
        cancellationRequested = true
        printTask?.cancel()
        // The Python job catches KeyboardInterrupt and unwinds its staging
        // directory before reporting cancellation. Do not kill it mid-cleanup.
        child.interrupt()
    }
}
