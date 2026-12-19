// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "ExtractChatApp",
    defaultLocalization: "en",
    platforms: [.macOS(.v14)],
    products: [.executable(name: "ExtractChatApp", targets: ["ExtractChatApp"])],
    targets: [.executableTarget(name: "ExtractChatApp", resources: [.process("Resources")])]
)
