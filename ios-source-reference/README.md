# Supplied iOS Xcode configuration (reference files)

These files came from the iOS inputs supplied for AIVALA and are provided as **reference source**, not as a complete, buildable `ios/` directory. Use the [iOS / IPA guide](../docs/IOS_IPA_GUIDE.md) to create a full Capacitor iOS project on macOS.

| File | Contents |
|---|---|
| `App.xcodeproj/project.pbxproj` | Existing target/build and package references. The personal Apple Development Team identifier was blanked for GitHub safety. |
| `AppDelegate.swift` | Supplied UIKit / Capacitor app delegate and scene configuration. |

The Xcode configuration references `SceneDelegate.swift`, `App/Info.plist`, `App/Base.lproj/Main.storyboard`, `App/Base.lproj/LaunchScreen.storyboard`, `App/Assets.xcassets`, `App/public`, `App/capacitor.config.json`, `App/config.xml`, `debug.xcconfig` and `CapApp-SPM`, none of which were supplied. Do **not** rename this reference directory to `AIVALA_V3/ios`, because then `npx cap add ios` cannot scaffold the required files.

**Configuration differences that need deliberate reconciliation:**

- Uploaded Xcode target bundle ID: `com.aivala.mobile`; existing `AIVALA_V3/capacitor.config.json` app ID: `com.saumi.aivala`.
- Uploaded project pins iOS minimum 15.0 and uses a local `CapApp-SPM` package.
- Uploaded workspace lockfile pinned `capacitor-swift-pm` version **8.5.2**; frontend uses Capacitor **8.3.4**. The reference lockfile and user-specific Xcode workspace state were not included. Let your installed Capacitor iOS version generate compatible package references instead of copying old locks.
- `AppDelegate.swift` explicitly references `SceneDelegate`, so copying it without a matching scene implementation and plist configuration may break compilation.

No iOS project was built, signed, archived, or exported in this environment.
