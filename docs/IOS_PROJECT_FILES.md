# Native iOS project inputs and status

This source repo includes two separately supplied native iOS inputs in `ios-source-reference/`: `App.xcodeproj/project.pbxproj` and `AppDelegate.swift`. A complete Capacitor iOS platform was **not** in the uploads and must be scaffolded on a Mac using the documented Capacitor commands.

## Differences found

- The uploaded iOS project uses `PRODUCT_BUNDLE_IDENTIFIER = com.aivala.mobile`, whereas `AIVALA_V3/capacitor.config.json` uses `com.saumi.aivala`.
- The uploaded Xcode workspace referenced Capacitor Swift PM 8.5.2, but the existing frontend locks Capacitor 8.3.4. The old resolved file was deliberately not copied into the finished GitHub package.
- The uploaded AppDelegate configures a `SceneDelegate` that was not included in the uploaded files. Additional native resources, storyboard files, the Info.plist and Swift package source are absent.
- The Xcode project had a developer-team identifier and personal workspace state. The developer-team value is blanked in the reference `project.pbxproj`, and `xcuserdata` is omitted. Set your own team locally when signing.

## Recommended path

Regenerate `AIVALA_V3/ios` with `@capacitor/ios@8.3.4` on macOS, compare the supplied references with the generated native implementation, and merge only the application customizations you verify. Do **not** copy incomplete `.xcodeproj` contents into the new native directory wholesale.

[Complete iOS/IPA instructions](IOS_IPA_GUIDE.md)
