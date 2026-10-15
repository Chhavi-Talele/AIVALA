# Build the AIVALA Android APK

The repository already contains a native Android project at `AIVALA_V3/android/`. **Do not rerun** `npx cap init` or `npx cap add android`.

## 1. Install prerequisites

Install Node.js 22+, Android Studio and its Android SDK components, including **SDK Platform 36**, Platform-Tools and the build tools Gradle requests. Configure a **JDK 21** for this project (the existing Java source/target level is 21). Enable USB debugging on a physical Android device if installing over USB, or create an Android Virtual Device in Android Studio.

Check your versions:

```bash
node --version
java -version
```

Android's configured Gradle JDK should be 21; for command-line builds set `JAVA_HOME` to that JDK and ensure the SDK is configured using Android Studio's `local.properties` or normal SDK environment variables. Never commit `local.properties`.

## 2. Install and validate the frontend

From the repository root:

```bash
cd AIVALA_V3
npm ci
npm run typecheck
```

## 3. Configure API access on the device

Use a **reachable HTTPS gateway URL** in `AIVALA_V3/.env` via `VITE_GATEWAY_URL` before building. `127.0.0.1` on a physical Android phone refers to that phone; it is not the developer laptop. For an Android emulator, `10.0.2.2` typically points to the host, but HTTP and WebView origin rules can still block requests. Ensure the service permits the mobile origin, receives Firebase tokens and is reachable from your test device. Avoid embedding any secret server credentials in client configuration.

## 4. Bundle React and sync Capacitor

From `AIVALA_V3/`:

```bash
npm run build
npx cap sync android
npx cap open android
```

`npm run build` generates `dist`. `cap sync` copies those assets and updates plugin dependencies in the **existing** Android project. `cap open` launches Android Studio. `cap sync` by itself does **not** create an APK.

## 5. Test in Android Studio

Let Gradle synchronize. Choose a running emulator or USB-connected device and press Run. Check sign-in, navigation, video-recording permissions, preview, incident submission, offline queue, results and gateway access. The current capture flow uses browser `getUserMedia` and `MediaRecorder` in a WebView: test it on the target Android version rather than assuming that the installed native Camera packages guarantee recording.

## 6. Build a debug APK

In Android Studio select **Build → Build Bundle(s) / APK(s) → Build APK(s)**, or use Gradle from the native directory.

Windows PowerShell:

```powershell
cd android
.\gradlew.bat assembleDebug
```

macOS/Linux:

```bash
cd android
./gradlew assembleDebug
```

After a successful build, the expected output is:

`AIVALA_V3/android/app/build/outputs/apk/debug/app-debug.apk`

Install with Android Studio or `adb install -r path/to/app-debug.apk`. The uploaded source does not include a prebuilt APK and this guide does not claim a device test was executed.

## 7. Release build and future updates

For distribution, use Android Studio's **Generate Signed Bundle / APK**, manage your release keystore securely and keep passwords, private keys and signed binaries out of Git. For Google Play, an Android App Bundle (`.aab`) is usually preferred.

After any frontend change, repeat these commands in `AIVALA_V3/` before rebuilding the APK:

```bash
npm run typecheck
npm run build
npx cap sync android
```

## Troubleshooting

- **Blank page:** verify the `dist` bundle exists and `cap sync` ran after the latest web build.
- **Camera unavailable:** check Android app permissions and WebView media permission support on the test device.
- **Backend unreachable:** confirm HTTPS host reachability, CORS/origin behavior and gateway routing; phone localhost is not laptop localhost.
- **Gradle JDK errors:** select JDK 21, matching the project's explicit Java build settings.
- **Missing SDK:** install Android SDK Platform 36 and the tools requested by Gradle.

[Local setup](LOCAL_SETUP.md) · [Troubleshooting](TROUBLESHOOTING.md)
