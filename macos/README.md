# Extract Chat for macOS

Extract Chat 1.1.0 (build 4) requires an Apple silicon Mac running macOS 14 or later. The native app uses Standard Architectures with `x86_64` excluded for the macOS SDK in both Debug and Release, making its effective architecture `arm64`; Intel/universal support is deferred. The Architectures editor may still display Standard Architectures (Apple silicon, Intel): inspect Excluded Architectures and the effective Archive settings before diagnosing that label as an Intel build. Local builds and acceptance tests do not establish behavior on every supported OS/cloud provider. See [App Store preparation](APP-STORE-PREPARATION.md) for current release gates and the known runtime-symbol warnings, and [dependency qualification](DEPENDENCY-AUDIT.md) for the runtime audit.

## Build

Open `ExtractChatApp/ExtractChatApp.xcodeproj` and use the shared ExtractChatApp scheme with My Mac. Retain automatic signing, App Sandbox and Hardened Runtime. Prepare the frozen engine using the same certificate identity as Xcode, in the isolated packaging environment:

```sh
python -m pip install -c macos/constraints.txt '.[mac-app,token-counting]'
EXTRACT_CHAT_SIGN_IDENTITY='Apple Development: Your Name (CERTIFICATEID)' bash scripts/build_macos_helper.sh
```

Run those commands from the repository root. Rebuild the engine after Python/dependency changes; Xcode embeds the prepared runtime rather than downloading packages or using developer-installed Python. Its build phase checks signing, notices, tokenizer data and matching architectures before copying the complete `ExtractChatEngine.app` into Contents/Helpers. The engine has exactly the sandbox/inherit entitlements. It retains a macOS 13 compatibility baseline while the containing application requires macOS 14.

The current engine is arm64 only. A universal archive must fail until a qualified matching Intel engine exists; do not bypass the architecture/signature checks. SwiftPM provides a compilation check, not a signed application bundle:

```sh
swift build --package-path macos/ExtractChatApp \
  --scratch-path "$HOME/Library/Caches/ExtractChat/SwiftPM"
```

Use Xcode's default DerivedData and Organizer archive locations under `~/Library/Developer/Xcode` for regular builds and archives. The ignored helper staging directory is a build input; it is not an alternate DerivedData or archive location.

## Extraction workflow

Add conversation JSON, LGPT or legacy ZIP files through Add Files, File > Open, drag/drop, or Finder Open With. Source adapters recognize ChatGPT/Work, Dots and Hermes Desktop; the [main README](../README.md) describes source-specific boundaries. Commands and tool payloads are rendered as inert text, never executed.

Choose any combination of Markdown, HTML and PDF, then select Extract. Each input produces its own managed result folder beside the source by default. Opening an export from Finder starts with Beside each input, without replacing your saved destination. Choose Folder sets a common parent; Clear restores Beside each input. If macOS has not granted write access to an input's parent folder, the app asks you to authorize that folder. Original inputs are unchanged. Completed results retain the exact source JSON under its original filename, available artifacts/manifests, requested transcripts, and optional inventory/continuity chunks. Reprocessing the retained JSON discovers adjacent artifacts rather than copying old renders or unrelated siblings.

Under **Output → Format** in the Mac app, select **PDF** alone or alongside Markdown and HTML. PDF alone saves one searchable PDF transcript per conversation, without an HTML transcript, Markdown transcript or continuity chunks. The result folder still includes the source JSON and captured artifacts. **Include conversation index** adds the index to the PDF. The app renders locally with page numbers and supported image and chart previews. Interactive controls and custom CSS remain HTML-only. For a PDF of the browser layout, print the HTML from Safari. The command-line preview covers only the selected non-PDF formats.

Under **Output → After extraction**, choose whether to open a single HTML transcript in the default browser, open a PDF in Preview, or reveal result folders in Finder. For multiple inputs, the individual opening options are replaced by a separate **Save and open one HTML results index** option. It creates `Extract Chat Results.html` in the shared destination, numbering the filename if necessary, even when the only transcript format is PDF. The index links to each requested transcript; each HTML transcript links back. Keep the index and its result folders together when moving them. Automatic opening is off by default, remembered when you select Extract, and skipped after cancellation or a failed conversion. These actions are Mac app preferences, not part of the copied CLI command.

Leave Overwrite off for numbered collisions. Overwrite replaces only recognized, intact managed results. Finder's `.DS_Store` metadata does not block replacement, but additional files or folders do. Unfinished staging is not published. Show Results reveals successful outputs. Failures open selectable diagnostics; Details reopens them. After destinations pass preflight, a failed conversion does not stop later inputs.

The footer offers Quit when idle/finished, Cancel for a pending or running operation, and disabled Cancelling during cleanup. Pending Cancel exits without saving changes or starting an extraction. Active Cancel interrupts the engine cooperatively, preserving earlier successes; blocked file-provider operations can delay cleanup. Close on successful completion defaults off and quits only after complete batch success.

## Options and rendering

- Reset to Defaults keeps the selected queue. Extract saves accepted settings; Cancel before extraction quits without saving. During extraction, Cancel stops the batch, keeps earlier results, and leaves the app open with Quit after cleanup. An interrupted conversion cannot resume; Extract starts a new run. Resetting conversion settings does not revoke permissions.
- Local display time is the default. The optional override accepts IANA zones, UTC or a fixed UTC offset; timestamps include their zone while source epochs and UTC-derived filenames remain unchanged.
- Conversation index optionally adds compact turn navigation. HTML links to external pages/files open separately while same-page citations and index anchors remain local.
- Transcript options apply to both Markdown and HTML. Set Tool Payload Display to None to hide recorded activity and diagnostic payloads while keeping messages, references, and artifacts. The other modes show a readable view plus captured payload, indented JSON, or captured payload only. The readable view decodes strings for display and may not be valid JSON; the source file is not altered.
- Turn on Create continuity chunks in the Continuity Chunks section to reveal the options directly below it. Chunks default to conversation messages and compact file references. Add details in Include in Chunks or select Full transcript (legacy). The optional offline tokenizer uses bundled data; cache misses fail rather than download assets.
- Custom CSS can be selected, viewed read-only, copied and saved. The bundled default can also be viewed/saved. No CSS editor or generated JavaScript is required. Code/output blocks use ordinary CSS horizontal scrolling.

The window adapts vertically to advanced options and command wrapping, within the screen's visible bounds. Only overflow scrolls; the footer stays available. Equivalent command(s), Install CLI and Copy share their own group. The preview omits private GUI progress-protocol options.

Use **Extract Chat → Settings… (⌘,)** to select the interface language. The change takes effect the next time you open the app. Conversation text, filenames, and continuity chunks stay unchanged; HTML page language and the reading-view navigation use the selected locale. To update translations, edit `Localizable.xcstrings` for Swift and the gettext `.po` catalogs in `src/extract_chat/locale` for the helper. Regenerate each matching `.mo` with `msgfmt --check-format -o extract_chat.mo extract_chat.po` in its `LC_MESSAGES` directory. Tests check that catalogs, compiled resources, and placeholders agree.

## App-installed command line

Place the app in its final location, then use Install CLI to save an executable script named `extract-chat` in a writable directory on PATH. Save As grants permission to write that script only. The installer refuses existing files/symlinks, requests no administrator access, and does not edit shell profiles or strip quarantine. The app's executable-writing entitlement permits saving the selected launcher.

The script invokes this app's actual executable with its internal CLI dispatch switch and forwards arguments unchanged. Updating the app in place updates its CLI; moving/removing it requires saving a new launcher. A missing app returns 127. No separately installed companion or Python is needed; never run the inherited engine directly from Terminal.

The CLI uses ordinary arguments/defaults, not GUI conversion preferences. stdin/stdout, diagnostic bytes, exit status and INT/TERM/HUP forwarding are retained. App Sandbox changes cwd before Swift main, so the launcher captures its physical caller directory. The existing Python parser resolves file/glob, output, CSS, artifact, log and batch paths against it while internal libraries run in an accessible container. No caller-directory listing grant is required merely to launch an absolute-path command, and outputs must never be silently redirected into the app container. Plain Python CLI runs leave this private launcher contract unset and retain normal cwd behavior. See the [CLI reference](../docs/extract_chat.md) for options.

## File access and System Settings

The app uses the standard Downloads read/write entitlement and macOS Files & Folders privacy consent. Help > File Access Settings… opens the system privacy settings. For the CLI, macOS may attribute Downloads consent to the launcher or terminal.

For Documents and other working locations, use File > Authorize Working Folders… or `extract-chat --grant-access [FOLDER]`. The macOS picker remembers security-scoped folder grants shared by the GUI and CLI. For JSON exports with adjacent artifacts, authorize their enclosing folder. With a path, select it or an ancestor. Without a path, select one or more folders. Cancellation returns status 130. `--list-access` shows remembered folders and `--forget-access FOLDER` removes the specified bookmark. Existing grants survive conversion resets.

For example, once the output folder exists, select it in the authorization panel and then extract into it:

```sh
extract-chat --grant-access "$HOME/Documents/Extract Chat"
extract-chat --format both --managed-output \
  --output-dir "$HOME/Documents/Extract Chat" \
  "$HOME/Downloads/conversation.lgpt"
```

Normal CLI runs never open our configuration window or folder picker. macOS may ask on first protected-folder access; establish consent interactively before scheduling background jobs. Denial returns nonzero with recovery guidance. Revoked/stale grants, POSIX permissions, ACLs, symlinks, cloud providers and other system protections can still limit access. Missing glob matches can also indicate a typo or unavailable cloud file.

## Validation and release

The Python suite includes cross-platform packaging/assets and Markdown/HTML semantic parity checks. Native option, execution, window-sizing and CLI smoke tests live under `macos/Tests/`. `scripts/build_macos_gui_acceptance.sh` builds a signed, isolated-preferences host using the actual product view/model/runner. Keep this regression harness; obsolete packaging-only probes and standalone-companion builds are retired.

Private fixtures and review extracts remain outside Git. The single maintained review root is the existing compact preview, not a second source-check tree. Set `EXTRACT_CHAT_REVIEW_DIR` for optional private parity checks; never commit exported conversations or artifacts. Generated runtimes, dependency audits, evidence, caches and screenshots stay under ignored build/output paths.

The active icon master/provenance and all ten required macOS catalog slots are retained as source. Build outputs contain the MIT license and qualified third-party notices. About/Help point to the product support and policy pages; policy publication, clean-distribution consent/revocation, supported OS/architectures, privacy-manifest/reason-API review, final runtime compliance, signing/export and user acceptance remain release gates. See the submission checklist before archiving or uploading.
