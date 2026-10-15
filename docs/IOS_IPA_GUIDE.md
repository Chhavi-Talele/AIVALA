# iOS setup, iPhone testing, and IPA export

This guide is for the **AIVALA React + TypeScript + Vite frontend packaged with Capacitor for iOS**. It documents the supplied Xcode files accurately and explains how to complete the missing native scaffold on a Mac. It does not claim that an IPA exists or that the app was tested on iOS.

## 1. What's included and what isn't

| Item | Status |
|---|---|
| React web application | Source included in `AIVALA_V3/` |
| Android native project | Already included in `AIVALA_V3/android/` |
| Xcode `project.pbxproj` | Supplied **reference**, in `ios-source-reference/App.xcodeproj/` (developer team removed) |
| `AppDelegate.swift` | Supplied **reference** in `ios-source-reference/` |
| Complete `AIVALA_V3/ios/` native project | **Not supplied**; must be generated using Capacitor and checked against references |
| `@capacitor/ios` dependency | **Not in the provided package lock**; install on the Mac |
| Signed IPA / provisioning profiles | **Not included**; export in Xcode after signing is configured |

The uploaded Xcode project references missing `SceneDelegate.swift`, `Info.plist`, storyboards, assets, local Swift package files, and web assets. It also specifies `com.aivala.mobile`, while the existing Capacitor app ID is `com.saumi.aivala`. Never claim those configurations are interchangeable without review.

## 2. Install the required tools on a Mac

Install **macOS**, **Xcode 26 or newer** (required for Capacitor 8), **Xcode Command Line Tools**, **Node.js 22+**, **Git**, and **Cursor or VS Code**. Launch Xcode once to accept its license, download the iOS SDK/runtime and sign into the Apple Account you intend to use.

Check:

```bash
node --version
npm --version
xcodebuild -version
xcode-select -p
```

If Xcode was installed but not selected, use Xcode → Settings → Locations → Command Line Tools, or choose the installation with `xcode-select` after verifying the actual path. **Building, signing and exporting an iOS IPA require macOS/Xcode.** An ordinary Windows computer cannot run Xcode natively.

References: [Capacitor environment setup](https://capacitorjs.com/docs/getting-started/environment-setup) and [Apple Xcode distribution](https://developer.apple.com/documentation/xcode/distributing-your-app-to-registered-devices).

## 3. Clone the repository and prepare the frontend

Open Terminal on the Mac and run (replace the URL with your own GitHub URL):

```bash
git clone https://github.com/USERNAME/REPOSITORY.git
cd REPOSITORY/AIVALA_V3
npm ci
npm run typecheck
npm run build
```

`npm run build` outputs `dist/`. It does **not** create an IPA. Use the same source for web, Android and iOS. The customer demo screenshots in the root README were recorded from the supplied app demo, not from an iPhone-specific build.

## 4. Add Capacitor iOS exactly once

The checked-in frontend uses Capacitor 8.3.4. Install the matching iOS platform package and generate **one** complete native project:

```bash
npm install --save-exact @capacitor/ios@8.3.4
npx cap add ios
npx cap sync ios
npx cap open ios
```

Run `npx cap add ios` **only while `AIVALA_V3/ios/` is absent**. If it already exists, skip `cap add`, inspect that project, and use only `npx cap sync ios` after rebuilding the web code. The `npm install` command updates `package.json` and `package-lock.json`; commit those changes once verified so future users can run `npm ci` directly. The supplied Xcode project is in `ios-source-reference/` so it does not block this scaffold step.

**Do not overwrite the newly created `ios/App/App.xcodeproj/project.pbxproj` with the reference file.** The reference lacks supporting files and has a mismatched Swift package pin. Compare it for any real custom settings, then merge individually in Xcode if still needed. Similarly, keep the generated AppDelegate unless you intentionally restore the supplied `SceneDelegate` lifecycle and plist support. The supplied AppDelegate contains normal Capacitor URL handling and references a missing `SceneDelegate`.

Use `npx cap open ios` for the generated project; this normally opens the relevant Xcode workspace/project selected by the installed Capacitor version.

## 5. Select the application identity and signing

In Xcode, select the **App target → Signing & Capabilities**. Set an Apple **Team** belonging to you or your organization and choose one unique **Bundle Identifier**. For this existing frontend, `com.saumi.aivala` is in `capacitor.config.json`, while the uploaded older Xcode target used `com.aivala.mobile`. Choose deliberately with the team and ensure any Firebase iOS setup, identifiers, and provisioning use the same final bundle ID.

For running on your own iPhone, Xcode may support automatic development signing with a personal Apple Account (subject to Apple's limitations). **Distributing an IPA to testers or through TestFlight normally requires enrollment in the Apple Developer Program and appropriate signing.** Never commit signing certificates (`.p12`), profiles (`.mobileprovision`), private keys, or Apple credentials.

Review **Deployment Target = iOS 15.0 or later** for Capacitor 8 and choose a current iOS SDK supported by the Xcode installation.

## 6. Camera permissions, Firebase and gateway requirements

AIVALA's actual video recorder uses browser `navigator.mediaDevices.getUserMedia()` and `MediaRecorder` inside the Capacitor WKWebView; it is **not automatically replaced** by native Capacitor Camera plugins. On a physical iPhone, test compatibility, permission prompts, capture, preview, retake, duration and upload. Add an appropriate `NSCameraUsageDescription` explanation to the generated app's **Info.plist**. Add `NSMicrophoneUsageDescription` if an iOS path or plugin records audio; the currently inspected recording flow requests video without audio. Other privacy usage strings should match the plugins actually used.

```xml
<key>NSCameraUsageDescription</key>
<string>AIVALA uses the camera to record vehicle damage evidence for insurance claims.</string>
```

Firebase sign-in and backend analysis require reachable services. `localhost` inside an iPhone is the **iPhone**, not your Mac. Provide a secure HTTPS `VITE_GATEWAY_URL` in `AIVALA_V3/.env` before building, or use a suitable authenticated test gateway. Build-time Vite variables are embedded in `dist`; do not store service-account secrets in frontend environment variables. Review API CORS/origin settings, Firebase app configurations, and TLS/ATS restrictions. A fresh iOS app has different device storage from the desktop browser; earlier local claims won't automatically appear.

## 7. Run the app in the Simulator and on a real iPhone

After `npx cap sync ios`, open the iOS project from `npx cap open ios`. In Xcode choose the **App** scheme and an iOS Simulator. Use **Product → Run** (⌘R). A simulator can check layout/routing, but **camera capture should be tested on a physical iPhone**.

For an actual iPhone: connect it to the Mac, trust the computer, enable Developer Mode if requested, select the device in Xcode, choose valid automatic signing, and run the app. Check Console logs and the Safari Web Inspector for WKWebView failures if necessary.

## 8. Walk through the user interface (demo frames)

The following images are **screenshots from the supplied app demonstration video**, not proof of an iOS installation. Test the equivalent screens on a real iPhone before claiming iOS support.

**Step 1 — Dashboard and new claim**

![AIVALA customer dashboard](screenshots/customer-dashboard.png)

**Step 2 — Record and review vehicle damage**

![AIVALA camera and recording interface](screenshots/vehicle-recording.png)

![AIVALA recorded evidence preview](screenshots/video-preview.png)

**Step 3 — Enter incident information**

![AIVALA incident form](screenshots/incident-details.png)

**Step 4 — View processing and completed analysis**

![AIVALA claim processing](screenshots/claim-processing.png)

![AIVALA analysis completed](screenshots/analysis-complete.png)

**Step 5 — Review verification and cost breakdown**

![AIVALA claim results](screenshots/claim-result.png)

![AIVALA five-stage verification panel](screenshots/security-pipeline.png)

![AIVALA vehicle damage assessment](screenshots/damage-assessment.png)

**Step 6 — Select settlement preference**

![AIVALA settlement preference](screenshots/settlement-options.png)

The last step records a preference; it does not implement a money transfer or booking. The insurer dashboard uses demonstration data and is not represented in the supplied video.

## 9. Export a signed IPA with Xcode

An Xcode simulator build is generally a `.app` for Simulator, **not a distributable `.ipa`**. To export a device IPA:

1. Select **Any iOS Device (arm64)** / **Generic iOS Device** (wording may vary by Xcode) or a registered physical iPhone as the run destination.
2. Verify **Signing & Capabilities** for the app target. For distribution, set up the appropriate Apple Developer Program certificates/profiles or managed signing.
3. Choose **Product → Archive**. Wait for Archive to succeed. Xcode opens **Organizer → Archives**.
4. Select the archive and choose **Distribute App**. Choose the permitted method for your account and intended audience (for example App Store Connect / TestFlight or eligible ad hoc distribution).
5. Complete Apple signing prompts and **Export**. Find the generated `.ipa` inside the chosen export folder if that distribution method exports an IPA locally. Test installing on an authorized device or through TestFlight.

See [Apple: Create an archive](https://help.apple.com/xcode/mac/current/en.lproj/devf37a1db04.html) and [Apple: Export an iOS app](https://help.apple.com/xcode/mac/current/en.lproj/dev23ea8b877.html). **An Archive build or successful `cap sync ios` is not proof that a signed IPA was exported.**

## 10. Update an iOS build after changing React code

From `AIVALA_V3/` on your Mac:

```bash
npm run typecheck
npm run build
npx cap sync ios
npx cap open ios
```

Re-run and test in Xcode. To share a newer IPA, make a new archive and export. Do not commit generated `.ipa`, `.xcarchive`, signing keys, simulator data, `DerivedData` or Xcode user workspace files. Commit checked and reviewed `ios/` native source, `package.json` and `package-lock.json` after the Mac creates them. `npx cap sync ios` copies frontend assets and updates native platform integration; it is **not** offline claim sync.

## 11. Troubleshooting

| Problem | Where to check |
|---|---|
| `@capacitor/ios` not installed | Install same major/compatible version as core: `@capacitor/ios@8.3.4`; then sync |
| `ios/` missing | Run `npx cap add ios` after npm install and frontend build |
| Xcode not found / incorrect version | Xcode 26+, first launch, Command Line Tools selection |
| Can't open `.xcodeproj` reference | The uploaded Xcode ZIP was partial; generate `ios/` instead of using `ios-source-reference/` as a complete project |
| `SceneDelegate` not found | Do not copy the supplied delegate blindly; match the generated app lifecycle or add the required class & scene config intentionally |
| Signing or team error | Confirm Team, unique bundle ID, signing certificate, Apple program status and profile |
| Camera appears blank or is denied | `NSCameraUsageDescription`, iOS Settings permissions, HTTPS secure context, WebView API compatibility, real-device test |
| API works on Mac but not iPhone | Replace desktop `localhost` with a reachable HTTPS URL and check ATS, CORS, TLS and authenticated requests |
| Firebase rejects the iOS app | Review bundle identifier and any Firebase iOS setup / authorized providers |
| `cap sync ios` passed but no IPA | Sync only prepares native project; Xcode Archive and Export create an IPA |

## 12. Validation boundary

**Checked against the uploaded files:** React/Capacitor configuration, `App.xcodeproj` project file, supplied `AppDelegate.swift`, Xcode references, and presence of all 10 screenshot files. **Not executed here:** npm dependency download for `@capacitor/ios`, `cap add ios`, Xcode simulator/device build, signing, archive, export, or iPhone functional tests. Package registry access was unavailable in this environment, and Xcode is not installed here. Do those steps on the Mac and record the results before declaring iOS ready.
