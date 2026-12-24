#!/bin/bash
set -euo pipefail
repo_dir=$(cd "$(dirname "$0")/.." && pwd)
destination_app="$repo_dir/build/macos-qualification/Extract Chat GUI Acceptance.app"
: "${EXTRACT_CHAT_SIGN_IDENTITY:?Choose a local development signing identity}"
# Never overlay signed code bundles: removed resources would survive ditto and
# invalidate the helper's resource seal. Publish only a freshly verified app.
staging_dir=$(mktemp -d "$repo_dir/build/macos-qualification/acceptance-build.XXXXXX")
cleanup() {
    local status=$?
    trap - EXIT
    if [[ -d "$staging_dir/previous.app" && ! -e "$destination_app" ]]; then
        if ! mv "$staging_dir/previous.app" "$destination_app"; then
            printf 'Could not restore the previous acceptance app; backup kept at %s\n' "$staging_dir/previous.app" >&2
            exit 1
        fi
    fi
    rm -r -- "$staging_dir"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
app="$staging_dir/Extract Chat GUI Acceptance.app"
sources="$repo_dir/macos/ExtractChatApp/Sources/ExtractChatApp"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Helpers" "$app/Contents/Resources"
xcrun xcstringstool compile --output-directory "$app/Contents/Resources" "$sources/Resources/Localizable.xcstrings"
cp "$repo_dir/macos/Tests/GUIAcceptance-Info.plist" "$app/Contents/Info.plist"
xcrun actool "$repo_dir/macos/ExtractChatApp/Assets.xcassets" --compile "$app/Contents/Resources" --platform macosx --minimum-deployment-target 14.0 --app-icon AppIcon --output-partial-info-plist "$staging_dir/acceptance-icon-info.plist"
test -f "$app/Contents/Resources/AppIcon.icns"
ditto "$repo_dir/build/macos-qualification/helper/ExtractChatEngine.app" "$app/Contents/Helpers/ExtractChatEngine.app"
xcrun swiftc -parse-as-library -target arm64-apple-macos14.0 "$sources/ConversionRunner.swift" "$sources/TranscriptPDF.swift" "$sources/ConversionPermissions.swift" "$sources/CLIInstaller.swift" "$sources/CLIRunner.swift" "$sources/ExportModel.swift" "$sources/ExportView.swift" "$repo_dir/macos/Tests/GUIAcceptance.swift" -o "$app/Contents/MacOS/Acceptance"
codesign --force --options runtime --sign "$EXTRACT_CHAT_SIGN_IDENTITY" --entitlements "$repo_dir/macos/ExtractChatApp/ExtractChatApp.entitlements" "$app"
codesign --verify --deep --strict "$app"
if [[ -d "$destination_app" ]]; then
    mv "$destination_app" "$staging_dir/previous.app"
fi
mv "$app" "$destination_app"
echo "Built sandboxed product-view acceptance host: $destination_app"
