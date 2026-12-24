import SwiftUI
import UniformTypeIdentifiers

struct LanguageSettingsView: View {
    @AppStorage(AppLanguage.preferenceKey) private var choice = AppLanguage.system

    var body: some View {
        GroupBox(AppLanguage.text("General")) {
            VStack(alignment: .leading, spacing: 12) {
                Picker(AppLanguage.text("App Language"), selection: $choice) {
                    Text(AppLanguage.text("System Default")).tag(AppLanguage.system)
                    ForEach(AppLanguage.supported, id: \.0) { language in
                        Text(verbatim: language.1).tag(language.0)
                    }
                }
                .help(AppLanguage.text("Choose a language for the interface and conversion messages."))
                .accessibilityIdentifier("app-language")
                Text(AppLanguage.text("The language changes the next time you open Extract Chat. Exported files are unchanged."))
                    .font(.callout).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }.frame(maxWidth: .infinity, alignment: .leading).padding(8)
        }.padding(18).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}

struct ExportView: View {
    @ObservedObject var model: ExportModel
    @State private var advanced: Bool
    @State private var showChunkOptions = true
    @State private var contentHeight: CGFloat = 0
    @State private var footerHeight: CGFloat = 50

    init(model: ExportModel, advanced: Bool = false) {
        self.model = model
        _advanced = State(initialValue: advanced)
    }

    var body: some View {
        GeometryReader { viewport in
            VStack(spacing: 0) {
                ScrollView(.vertical) {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text(AppLanguage.text("Files to convert")).font(.headline)
                            Spacer()
                            Button(AppLanguage.text("Add Files…"), action: model.chooseFiles).disabled(model.isRunning)
                            Button(AppLanguage.text("Remove")) { model.files.removeAll { model.selection.contains($0.id) }; model.selection = [] }.disabled(model.selection.isEmpty || model.isRunning)
                        }
                        Table(model.files, selection: $model.selection) {
                            TableColumn(AppLanguage.text("Conversation")) { row in Text(row.url.lastPathComponent).help(row.url.path) }
                            TableColumn(AppLanguage.text("Status")) { row in Text(AppLanguage.text(row.status)).foregroundStyle(.secondary).lineLimit(1).help(row.error ?? row.notice ?? AppLanguage.text(row.status)) }.width(145)
                            TableColumn(AppLanguage.text("Progress")) { row in
                                if let progress = row.progress { ProgressView(value: progress) }
                                else if row.active { ProgressView().controlSize(.small) }
                                else { Text(verbatim: "—").foregroundStyle(.secondary) }
                            }.width(110)
                        }
                        .frame(height: 140)
                        .onDrop(of: [.fileURL], isTargeted: nil) { providers in
                            guard !model.isRunning else { return false }
                            let group = DispatchGroup()
                            var loaded: [Int: URL] = [:]
                            for (index, provider) in providers.enumerated() {
                                group.enter()
                                _ = provider.loadObject(ofClass: URL.self) { url, _ in
                                    DispatchQueue.main.async {
                                        if let url { loaded[index] = url }
                                        group.leave()
                                    }
                                }
                            }
                            group.notify(queue: .main) { model.addFiles(loaded.keys.sorted().compactMap { loaded[$0] }) }
                            return true
                        }
                        VStack(alignment: .leading, spacing: 16) {
                            optionGroup("Output") {
                                VStack(alignment: .leading, spacing: 10) {
                                    HStack {
                                        Text(AppLanguage.text("Destination:"))
                                        Text(model.destination?.path ?? AppLanguage.text(model.destinationNeedsSelection ? "Saved folder unavailable — choose again" : "Beside each input")).lineLimit(1).truncationMode(.middle).help(model.destination?.path ?? AppLanguage.text("A separate result folder beside each original archive"))
                                        Spacer()
                                        Button(AppLanguage.text("Choose Folder…"), action: model.chooseDestination)
                                        Button(AppLanguage.text("Clear"), action: model.clearDestination).disabled(model.destination == nil && !model.destinationNeedsSelection)
                                    }
                                    HStack(spacing: 16) {
                                        Text(AppLanguage.text("Format"))
                                        Toggle("Markdown", isOn: $model.saveMarkdown).accessibilityIdentifier("save-markdown")
                                        Toggle("HTML", isOn: $model.saveHTML).accessibilityIdentifier("save-html")
                                        Toggle("PDF", isOn: $model.savePDF)
                                            .accessibilityIdentifier("save-pdf")
                                            .help(AppLanguage.text("Save one PDF per conversation in its result folder."))
                                    }.toggleStyle(.checkbox)
                                    Toggle(AppLanguage.text("Include conversation index"), isOn: $model.turnIndex)
                                    HStack {
                                        Toggle(AppLanguage.text("Use a specific time zone"), isOn: $model.adjustTimeZone)
                                        TimeZoneField(value: $model.timeZoneIdentifier).frame(maxWidth: 320).disabled(!model.adjustTimeZone)
                                    }
                                    guidance("Times default to this Mac’s local zone. Choose America/Chicago for CST/CDT, UTC, or a fixed offset such as UTC+05:30. Original timestamps and filenames are unchanged.")
                                    Toggle(AppLanguage.text("Overwrite previous managed results"), isOn: $model.settings.overwrite)
                                    guidance("Otherwise a numbered result folder is created. Original input files are never replaced.")
                                    Divider()
                                    Text(AppLanguage.text("After extraction")).font(.headline)
                                    if model.files.count > 1 {
                                        Toggle(AppLanguage.text("Save and open one HTML results index in the default browser"), isOn: $model.openBatchIndex)
                                            .accessibilityIdentifier("open-batch-index")
                                    } else {
                                        ViewThatFits(in: .horizontal) {
                                            HStack(spacing: 18) { documentActions }
                                            VStack(alignment: .leading, spacing: 8) { documentActions }
                                        }
                                    }
                                    ViewThatFits(in: .horizontal) {
                                        HStack(spacing: 18) { completionActions }
                                        VStack(alignment: .leading, spacing: 8) { completionActions }
                                    }
                                }.padding(6)
                            }
                            optionGroup("Continuity Chunks") {
                                Toggle(AppLanguage.text("Create continuity chunks for a new conversation"), isOn: Binding(get: { model.effectiveChunks }, set: { model.settings.chunks = $0 }))
                                    .disabled(!model.saveMarkdown)
                                    .accessibilityIdentifier("continuity-enabled")
                                if !model.saveMarkdown {
                                    guidance("Chunks require Markdown. Saved chunk settings are retained but inactive.")
                                } else if model.effectiveChunks {
                                    DisclosureGroup(AppLanguage.text("Chunk options"), isExpanded: $showChunkOptions) {
                                        chunkOptions.padding(.top, 8)
                                    }
                                }
                            }
                            optionGroup("Artifacts") {
                                Toggle(AppLanguage.text("Derive TSV files from embedded tables"), isOn: $model.settings.emitTSV)
                                Toggle(AppLanguage.text("Write media inventory"), isOn: $model.settings.mediaIndex)
                            }
                            GroupBox {
                              DisclosureGroup(AppLanguage.text("Advanced options"), isExpanded: $advanced) {
                                VStack(alignment: .leading, spacing: 12) {
                                    optionGroup("Transcript (HTML & Markdown)") {
                                        Picker(AppLanguage.text("Tool Payload Display"), selection: $model.toolJSON) {
                                            Text(AppLanguage.text("Readable view + captured payload")).tag("readable")
                                            Text(AppLanguage.text("Indented JSON")).tag("pretty")
                                            Text(AppLanguage.text("Captured payload only")).tag("raw")
                                            Text(AppLanguage.text("None")).tag("none")
                                        }
                                        .help(AppLanguage.text("Choose how JSON tool calls and results appear in the transcript."))
                                        guidance(model.toolJSON == "none"
                                            ? "Hides tool calls, results, and recorded activity. Visible messages and artifacts are kept."
                                            : "The readable view decodes strings and may not be valid JSON. The captured payload is the tool text available in the export, not the whole source file.")
                                        Picker(AppLanguage.text("Reference style"), selection: $model.referenceStyle) {
                                            Text(AppLanguage.text("APA-style")).tag("apa")
                                            Text(AppLanguage.text("Compact")).tag("compact")
                                        }
                                        .help(AppLanguage.text("Both styles keep numbered citations and show short excerpts when the export provides them."))
                                    }
                                    optionGroup("HTML Styling") {
                                        HStack {
                                            Toggle(AppLanguage.text("Custom HTML styling"), isOn: Binding(get: { model.saveHTML && model.settings.useCSS }, set: { model.settings.useCSS = $0 }))
                                                .help(AppLanguage.text("Apply a stylesheet to HTML only."))
                                            Text(model.css?.lastPathComponent ?? AppLanguage.text("No CSS selected")).foregroundStyle(.secondary)
                                            Spacer()
                                            Button(AppLanguage.text("Choose CSS…"), action: model.chooseCSS)
                                            Button(AppLanguage.text("View CSS…"), action: model.viewCSS)
                                                .help(AppLanguage.text("View, copy or save the stylesheet currently selected for HTML output."))
                                        }.disabled(!model.saveHTML)
                                    }
                                    optionGroup("Diagnostics") {
                                        HStack {
                                            Picker(AppLanguage.text("Schema warnings"), selection: $model.settings.schemaDetail) { Text(AppLanguage.text("Summary")).tag("summary"); Text(AppLanguage.text("Full details")).tag("full") }
                                                .help(AppLanguage.text("Choose how much detail to show about unfamiliar export fields."))
                                            Toggle(AppLanguage.text("Verbose diagnostics"), isOn: $model.settings.verbose)
                                                .help(AppLanguage.text("Include more technical detail in the extraction log."))
                                        }
                                    }
                                }.padding(.top, 8).padding(.leading, 10)
                              }.padding(6)
                            }
                        }.disabled(model.isRunning)
                        GroupBox {
                            VStack(alignment: .leading, spacing: 10) {
                                HStack {
                                    if model.pdfOnly {
                                        Text(model.commands).foregroundStyle(.secondary)
                                    } else {
                                        Text(AppLanguage.text(model.savePDF ? "Command(s) without PDF (app only)" : "Equivalent command(s)")).font(.headline)
                                    }
                                    Spacer()
                                    Button(AppLanguage.text("Install CLI…"), action: model.installCLI).disabled(model.isRunning)
                                        .accessibilityLabel(AppLanguage.text("Install command-line launcher")).accessibilityIdentifier("install-cli")
                                        .help(AppLanguage.text("Save an extract-chat launcher for this app. Downloads uses macOS privacy permissions. Authorize Documents and other working folders as needed."))
                                    if !model.pdfOnly {
                                        Button(AppLanguage.text("Copy"), action: model.copyCommands).disabled(model.validation != nil)
                                    }
                                }
                                if !model.pdfOnly {
                                    Text(model.commands)
                                        .font(.system(.body, design: .monospaced))
                                        .textSelection(.enabled)
                                        .fixedSize(horizontal: false, vertical: true)
                                        .frame(maxWidth: .infinity, minHeight: 40, alignment: .topLeading)
                                        .padding(8).background(Color.primary.opacity(0.04)).cornerRadius(6)
                                }
                                if let message = model.cliInstallationMessage {
                                    Text(message).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                                }
                            }.padding(6)
                        }
                        Text(model.validation ?? model.status).font(.body).foregroundStyle(.secondary).textSelection(.enabled)
                        if model.isRunning { ProgressView(AppLanguage.format("Files finished: %1$lld of %2$lld", model.finishedCount, model.files.count), value: Double(model.finishedCount), total: Double(max(1, model.files.count))) }
                    }
                    .padding(18).frame(maxWidth: .infinity, alignment: .leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .background(measureHeight("content"))
                }
                .scrollDisabled(contentHeight <= max(0, viewport.size.height - footerHeight) + 0.5)
                HStack {
                    Button(AppLanguage.text("Reset to Defaults"), action: model.resetToDefaults)
                        .disabled(model.isRunning)
                        .help(AppLanguage.text("Restore first-run conversion settings, destination and CSS selection. Selected inputs are kept. Select Extract to save, or exit without saving."))
                    Button(AppLanguage.text("Show Results"), action: model.showResults).disabled(model.resultURLs.isEmpty)
                    Button(AppLanguage.text("Details…")) { model.showDetails = true }.disabled(model.errorMessage == nil && model.failureDetails.isEmpty)
                    Spacer()
                    Button(AppLanguage.text(model.cancelButtonTitle), action: model.cancel).keyboardShortcut(.cancelAction).disabled(model.isCancelling)
                        .help(AppLanguage.text(model.isRunning ? "Cancel the extraction and keep the app open." : model.cancelButtonTitle == "Quit" ? "Close the Extract Chat app." : "Quit without extracting or saving pending changes."))
                    Button(AppLanguage.text("Extract"), action: model.startExport).keyboardShortcut(.defaultAction).disabled(model.validation != nil || model.isRunning)
                }.padding(.horizontal, 18).padding(.top, 8).padding(.bottom, 18)
                    .background(measureHeight("footer"))
            }
            .onPreferenceChange(ContentHeights.self) { heights in
                guard let content = heights["content"], let footer = heights["footer"] else { return }
                if abs(contentHeight - content) > 0.5 { contentHeight = content }
                if abs(footerHeight - footer) > 0.5 { footerHeight = footer }
                model.resizeConfiguration?(content + footer)
            }
        }.frame(minWidth: 720)
        .sheet(item: $model.stylesheetPreview) { preview in
            StylesheetPreviewView(preview: preview)
        }
        .sheet(isPresented: $model.showDetails) {
            VStack(alignment: .leading) {
                HStack(spacing: 12) {
                    Image(nsImage: NSApp.applicationIconImage).resizable().scaledToFit().frame(width: 48, height: 48).accessibilityHidden(true)
                    Text(model.errorMessage == nil ? "Extraction details" : "Extraction was not successful").font(.headline)
                }
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(model.errorMessage ?? model.status).textSelection(.enabled)
                        if !model.failureDetails.isEmpty {
                            Text(model.failureDetails)
                                .font(.system(.body, design: .monospaced)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
                HStack {
                    if model.hasAccessFailure { Button(AppLanguage.text("Open System Settings…"), action: model.openFileAccessSettings) }
                    Spacer()
                    Button(AppLanguage.text("Close")) { model.showDetails = false }.keyboardShortcut(.cancelAction)
                }
            }.padding(20).frame(minWidth: 600, minHeight: 350)
        }
    }

    private func measureHeight(_ name: String) -> some View {
        GeometryReader { geometry in Color.clear.preference(key: ContentHeights.self, value: [name: geometry.size.height]) }
    }

    private func optionGroup<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 8, content: content)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(4)
        } label: {
            Text(AppLanguage.text(title)).font(.headline).accessibilityAddTraits(.isHeader)
        }
    }

    private func guidance(_ message: String) -> some View {
        Text(AppLanguage.text(message)).font(.callout).foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private var documentActions: some View {
        Toggle(AppLanguage.text("Open HTML in the default browser"), isOn: Binding(get: { model.saveHTML && model.openHTML }, set: { model.openHTML = $0 }))
            .disabled(!model.saveHTML).accessibilityIdentifier("open-html")
        Toggle(AppLanguage.text("Open PDF in Preview"), isOn: Binding(get: { model.savePDF && model.openPDF }, set: { model.openPDF = $0 }))
            .disabled(!model.savePDF).accessibilityIdentifier("open-pdf")
    }

    @ViewBuilder private var completionActions: some View {
        Toggle(AppLanguage.text("Show results in Finder"), isOn: $model.revealResults).accessibilityIdentifier("reveal-results")
        Toggle(AppLanguage.text("Close on successful completion"), isOn: $model.closeOnSuccess)
            .help(AppLanguage.text("Quit Extract Chat after every file succeeds. Failures and cancellations keep the app open. Remembered when you select Extract."))
    }

    private var chunkOptions: some View {
        VStack(alignment: .leading, spacing: 10) {
            Picker(AppLanguage.text("Chunk content"), selection: $model.chunkContent) {
                Text(AppLanguage.text("Conversation only")).tag("conversation")
                Text(AppLanguage.text("Full transcript (legacy)")).tag("transcript")
            }
            .help(AppLanguage.text("Choose lean conversation chunks or keep the previous full-detail format."))
            .accessibilityIdentifier("continuity-content")
            guidance("Conversation chunks keep messages and artifact references. Upload any linked local files separately.")
            if model.chunkContent == "conversation" {
                DisclosureGroup(AppLanguage.text("Include in Chunks")) {
                    VStack(alignment: .leading, spacing: 6) {
                        chunkDetail("Source citations and excerpts", "citations", help: "Keep exported source references and any available excerpts.")
                        chunkDetail("Image-generation prompts", "image-prompts", help: "Keep prompts actually recorded for generated images.")
                        chunkDetail("Tool calls and results", "tools", help: "Keep recorded tool arguments and output, which can be large.")
                        chunkDetail("Exported reasoning", "reasoning", help: "Keep reasoning text from the export, when available.")
                        chunkDetail("Timestamps and model details", "metadata", help: "Keep timestamps and model names for visible messages.")
                    }.padding(.top, 6)
                }
            }
            Picker(AppLanguage.text("Chunk boundaries"), selection: $model.settings.strategy) { Text(AppLanguage.text("Hybrid")).tag("hybrid"); Text(AppLanguage.text("Turn")).tag("turn"); Text(AppLanguage.text("Heading")).tag("heading"); Text(AppLanguage.text("Paragraph")).tag("paragraph"); Text(AppLanguage.text("Fixed")).tag("fixed") }
                .help(AppLanguage.text("Choose where to split a long conversation into separate files."))
            HStack(alignment: .top, spacing: 24) {
                numeric("Maximum bytes", value: $model.settings.maxBytes)
                numeric("Line limit (optional)", value: $model.settings.maxLines, placeholder: "No limit")
                numeric("Token limit (optional)", value: $model.settings.maxTokens, placeholder: "No limit")
            }
            HStack(alignment: .top, spacing: 24) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(AppLanguage.text("Overlap")).font(.body)
                    HStack(spacing: 8) {
                        Picker(AppLanguage.text("Overlap units"), selection: $model.settings.overlap) { Text(AppLanguage.text("None")).tag("none"); Text(AppLanguage.text("Turns")).tag("turns"); Text(AppLanguage.text("Lines")).tag("lines"); Text(AppLanguage.text("Bytes")).tag("bytes") }
                            .labelsHidden().frame(width: 100)
                        TextField(AppLanguage.text("Amount"), text: $model.settings.overlapValue)
                            .textFieldStyle(.roundedBorder).font(.system(.body, design: .monospaced))
                            .frame(width: 80).accessibilityLabel(AppLanguage.text("Overlap amount")).disabled(model.settings.overlap == "none")
                    }
                }
                numeric("Files per upload batch", value: $model.settings.uploadBatch)
            }
            Picker(AppLanguage.text("Token encoding (bundled offline)"), selection: $model.settings.encoding) { Text("o200k_base").tag("o200k_base"); Text("cl100k_base").tag("cl100k_base") }.disabled(model.settings.maxTokens.isEmpty)
        }
    }

    private func chunkDetail(_ title: String, _ key: String, help: String) -> some View {
        Toggle(isOn: Binding(get: { model.chunkIncludes.contains(key) }, set: { enabled in
            if enabled { model.chunkIncludes.insert(key) }
            else { model.chunkIncludes.remove(key) }
        })) { Text(AppLanguage.text(title)) }
        .help(AppLanguage.text(help))
    }

    private func numeric(_ title: String, value: Binding<String>, placeholder: String = "") -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(AppLanguage.text(title)).font(.body).fixedSize(horizontal: false, vertical: true)
            TextField(AppLanguage.text(placeholder), text: value).textFieldStyle(.roundedBorder)
                .font(.system(.body, design: .monospaced)).frame(width: 112)
                .accessibilityLabel(AppLanguage.text(title))
        }
    }
}

private struct StylesheetPreviewView: View {
    let preview: StylesheetPreview
    @Environment(\.dismiss) private var dismiss
    @State private var saveError: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(preview.title).font(.headline)
            Text(preview.source.path).font(.callout).foregroundStyle(.secondary).lineLimit(2).textSelection(.enabled)
            ScrollView([.horizontal, .vertical]) {
                Text(preview.content)
                    .font(.system(size: 12, design: .monospaced))
                    .textSelection(.enabled)
                    .fixedSize(horizontal: true, vertical: true)
                    .padding(10)
            }.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .background(Color.primary.opacity(0.04)).cornerRadius(6)
            Text(AppLanguage.text("Read-only. Save a copy, edit it in your preferred editor, then use Choose CSS to select it."))
                .font(.callout).foregroundStyle(.secondary)
            if let saveError { Text(saveError).foregroundStyle(.red).textSelection(.enabled) }
            HStack {
                Button(AppLanguage.text("Copy")) {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(preview.content, forType: .string)
                }
                Button(AppLanguage.text("Save As…"), action: save)
                Spacer()
                Button(AppLanguage.text("Close")) { dismiss() }.keyboardShortcut(.cancelAction)
            }
        }.padding(20).frame(width: 720, height: 500)
    }

    private func save() {
        let panel = NSSavePanel()
        panel.title = "Save Stylesheet"
        panel.nameFieldStringValue = preview.suggestedFilename
        panel.allowedContentTypes = [UTType(filenameExtension: "css") ?? .plainText]
        panel.canCreateDirectories = true
        guard panel.runModal() == .OK, let url = panel.url else { return }
        do {
            try preview.save(to: url)
            saveError = nil
        } catch { saveError = AppLanguage.format("Could not save the stylesheet: %@", error.localizedDescription) }
    }
}

private struct TimeZoneField: View {
    @Binding var value: String
    var body: some View {
        Picker(AppLanguage.text("Display time zone"), selection: $value) {
            // Keep a valid custom offset saved by a previous version selectable.
            if !ExportModel.timeZoneChoices.contains(value) {
                Text(verbatim: value).tag(value)
            }
            ForEach(ExportModel.timeZoneChoices, id: \.self) { zone in
                Text(verbatim: zone).tag(zone)
            }
        }
        .pickerStyle(.menu)
        .labelsHidden()
        .accessibilityIdentifier("display-time-zone")
    }
}

private struct ContentHeights: PreferenceKey {
    static var defaultValue: [String: CGFloat] = [:]
    static func reduce(value: inout [String: CGFloat], nextValue: () -> [String: CGFloat]) {
        value.merge(nextValue(), uniquingKeysWith: { _, latest in latest })
    }
}
