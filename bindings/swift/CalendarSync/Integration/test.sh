#!/bin/bash
# Run from Integration/ with Xcode, an iOS simulator runtime and XcodeGen.
set -euo pipefail
xcodegen generate
sim=$(xcrun simctl create CalendarIntegration 'iPhone 16')
trap 'xcrun simctl delete "$sim"' EXIT
xcrun simctl bootstatus "$sim" -b
build=(xcodebuild -project CalendarIntegration.xcodeproj -scheme CalendarIntegration
       -derivedDataPath "$PWD/DerivedData" -destination "platform=iOS Simulator,id=$sim"
       -parallel-testing-enabled NO)
"${build[@]}" build-for-testing
xcrun simctl install "$sim" DerivedData/Build/Products/Debug-iphonesimulator/CalendarTestHost.app
xcrun simctl privacy "$sim" grant calendar org.omarchy.CalendarTestHost
"${build[@]}" test-without-building
