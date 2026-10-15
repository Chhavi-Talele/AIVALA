# Troubleshooting

| Symptom | Check | Recommended action |
|---|---|---|
| `package.json` not found | Running npm in the outer folder | Open `AIVALA_V3/`, then run `npm ci` |
| npm not recognized | Node.js absent or terminal PATH stale | Install Node.js 22+ and restart the terminal |
| `npm.ps1` blocked on Windows | PowerShell execution policy | Use `npm.cmd` or Command Prompt |
| Wrong-platform package error | Copied `node_modules` from another OS | Use clean `npm ci`; never commit `node_modules` |
| Blank web page | Opening unserved `index.html` | Start Vite with `npm run dev` and use the printed URL |
| Login redirects | No authenticated Firebase session | Sign in with an authorized user account |
| Inference request fails | API gateway unavailable, auth or CORS failure | Check `VITE_GATEWAY_URL`, gateway health and headers |
| Offline result missing | No completed response on this origin/account | Verify saved evidence and network; offline AI is not implemented |
| Insurer data does not reflect real claims | The screen uses `mockData.ts` | Integrate authorized operational APIs before production |
| Android camera not working | WebView permissions or media API behavior | Check manifest/runtime permissions and test on actual hardware |
| APK blank after build | Web assets not refreshed | Run `npm run build && npx cap sync android`, then rebuild |
| Gradle Java version error | Wrong JVM for source level 21 | Configure JDK 21 and retry |
| Android SDK errors | SDK Platform 36 or tools missing | Install required platforms/tools in Android Studio |
| Phone cannot reach local API | `localhost` resolves on the phone | Use a secure reachable HTTPS endpoint and verify its auth/origin policy |
| Push rejected | Incorrect permissions or existing remote history | Check the intended remote; never force-push without team approval |

See [Local setup](LOCAL_SETUP.md) and [Android APK guide](ANDROID_APK_GUIDE.md).


## iOS / Xcode / IPA

The original Xcode project upload is incomplete, and its bundle identifier differs from the frontend Capacitor ID. Generate the missing native platform on a Mac, then review any custom Swift configuration before copying it. Use Xcode 26+ for Capacitor 8 and add actual iPhone camera permission descriptions before device testing. See [iOS/IPA guide](IOS_IPA_GUIDE.md) for full troubleshooting.
