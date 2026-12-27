// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "CalendarSync",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "CalendarSync", targets: ["CalendarSync"])],
    targets: [
        .target(name: "CalendarSync"),
        .testTarget(name: "CalendarSyncTests", dependencies: ["CalendarSync"])
    ]
)
