# AIVALA

**AIVALA Mobile — React + Capacitor source for Android (APK) and iOS (IPA)**

AIVALA provides customer-facing screens for vehicle evidence recording, incident details, claim progress and verification results. This guide covers the mobile frontend and native app builds in the larger AIVALA repository, which also includes the Python gateway and AI service source. Screenshots were captured from the supplied application demo video.

For backend setup, model-file requirements, and the full repository layout, see the [main README](README.md).

**Build status:** The Android native project is included, and the uploaded iOS Swift/Xcode files are partial references (not a complete iOS project).

## Application walkthrough

The images below are **frames from the supplied AIVALA customer demo recording**, not illustrations or simulated screenshots. They show the user-facing screens available in that recording. Login, registration and the insurer dashboard are not shown, so screenshots for those views have not been invented. The screenshots demonstrate UI states, not independently verified backend processing or payment execution.

### Step 1 — Open the customer dashboard

After authentication, the customer can view saved claims, inspect summary counts, and select **Start New Claim**.

![AIVALA customer dashboard with claim summaries and Start New Claim action](docs/screenshots/customer-dashboard.png)

### Step 2 — Record vehicle damage

Choose the auto insurance claim flow and record a short video of the vehicle with the camera interface.

![AIVALA vehicle evidence recording screen](docs/screenshots/vehicle-recording.png)

### Step 3 — Preview the recorded evidence

Review the captured clip before proceeding. The UI provides a recording confirmation and the next action.

![AIVALA recorded evidence preview with Continue action](docs/screenshots/video-preview.png)

### Step 4 — Complete incident details

Enter the required incident and vehicle information, select damage types and parts, and start analysis. The displayed example contains sample values from the video.

![AIVALA incident form with damage selection and Start AI Analysis](docs/screenshots/incident-details.png)

### Step 5 — Follow claim processing

The progress interface reports the verification workflow while the application is awaiting and handling analysis results. The stages shown are user-facing status indicators, not independently measured progress percentages.

![AIVALA processing screen showing verification stages](docs/screenshots/claim-processing.png)

### Step 6 — Receive the analysis completion state

Once processing finishes, the frontend displays a completion message and recorded verification stages.

![AIVALA analysis complete screen](docs/screenshots/analysis-complete.png)

### Step 7 — Review the claim result

The result screen summarizes the displayed settlement estimate, assessment outcome, and verification status. Amounts shown come from the recorded demo session.

![AIVALA result screen showing an example estimate](docs/screenshots/claim-result.png)

### Step 8 — Inspect verification details

Expand the security verification panel to review the stages and returned audit information. This screenshot is from the supplied demo recording and may show an older UI than the current four-layer gateway.

![AIVALA verification panel captured in the demo recording](docs/screenshots/security-pipeline.png)

### Step 9 — Check damage and cost breakdown

Inspect the detected damage category and a breakdown of the estimate provided in the demo session.

![AIVALA damage assessment and repair cost breakdown](docs/screenshots/damage-assessment.png)

### Step 10 — Select a settlement preference

The customer can view repair coordination and cash-payment choices. **This screen records a preference; it does not execute a real payment or garage booking.**

![AIVALA repair coordination and cash payout preference screen](docs/screenshots/settlement-options.png)

## Mobile technology stack

- **Shared frontend:** React 18, TypeScript, Vite, Tailwind CSS, React Router
- **Authentication:** Firebase Authentication (requires configured credentials/account)
- **Evidence and history:** in-browser video recording, localStorage, IndexedDB, and API uploads
- **Android:** Capacitor 8 and the included Android Gradle project
- **iOS:** Capacitor 8 with Xcode; the supplied Xcode sources are references, not a complete buildable iOS project

The application calls the AIVALA verification API; its gateway source is in this repository. Large AI model weights are **not included in Git** and must be supplied separately for live inference. The insurer pages show demo data and are not a production claims management system.


## Run the frontend in Cursor or a terminal

Use Node.js 22+ and npm:

```bash
cd AIVALA_V3
npm ci
npm run typecheck
npm run dev
```

Open the local address printed by Vite (normally `http://localhost:5173`). To exercise authenticated claims or live verification, configure the team's supported Firebase account and verification gateway as described in [`docs/LOCAL_SETUP.md`](docs/LOCAL_SETUP.md). Never commit credentials or local `.env` files.

## Build Android APK

The source already includes `AIVALA_V3/android`. **Do not run `npx cap add android` again.**

```bash
cd AIVALA_V3
npm ci
npm run typecheck
npm run build
npx cap sync android
npx cap open android
```

Use Android Studio with the project's required Android SDK and JDK to build or sign an APK. Expected debug output after a successful build: `AIVALA_V3/android/app/build/outputs/apk/debug/app-debug.apk`.

See [`docs/ANDROID_APK_GUIDE.md`](docs/ANDROID_APK_GUIDE.md). No device/APK functionality is represented as tested by this package.

## Prepare iOS project and export an IPA

**Requires a Mac with Xcode and Apple signing.** The files under `ios-source-reference/` are **not** a complete `AIVALA_V3/ios` directory. Start from a generated Capacitor iOS platform rather than copying the incomplete project over it.

```bash
cd AIVALA_V3
npm ci
npm run typecheck
npm run build
npm install --save-exact @capacitor/ios@8.3.4
npx cap add ios       # once only, when no complete ios/ directory exists
npx cap sync ios
npx cap open ios
```

Reconcile the bundle ID and iOS project settings, test on an iPhone, and use Xcode **Product → Archive → Distribute App** with authorized signing to export an IPA. After a successful iOS scaffold, commit the new iOS source and updated package lockfile to make the repo reproducible.

See [`docs/IOS_IPA_GUIDE.md`](docs/IOS_IPA_GUIDE.md) and [`docs/IOS_PROJECT_FILES.md`](docs/IOS_PROJECT_FILES.md). No signed IPA is present.

## Repository files

```text
AIVALA_V3/
  src/                    # frontend pages, components and utilities
  android/                # existing native Android source (combined/Android bundle)
  package.json
  package-lock.json
  capacitor.config.json
  vite.config.ts
  .env.example
ios-source-reference/        # supplied partial Xcode / Swift references
docs/
  screenshots/            # actual demo video frames used above
  LOCAL_SETUP.md
  ANDROID_APK_GUIDE.md
  IOS_IPA_GUIDE.md
  IOS_PROJECT_FILES.md
  USER_WORKFLOW.md
  GITHUB_UPLOAD.md
.gitignore
README.md
```

Only source and documentation are provided. Generated bundles (`dist/`, `node_modules/`), local databases and recordings, signing certificates/keystores, secret configuration, and developer prep material are excluded.

## Documentation

- [Application steps and screenshots](docs/USER_WORKFLOW.md)
- [Local frontend setup](docs/LOCAL_SETUP.md)
- [Android APK guide](docs/ANDROID_APK_GUIDE.md)
- [iOS IPA guide](docs/IOS_IPA_GUIDE.md)
- [Uploaded iOS reference file details](docs/IOS_PROJECT_FILES.md)
- [Exactly what to upload to GitHub](docs/GITHUB_UPLOAD.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)

## Privacy and verification

Screenshots are real demonstration frames and show sample on-screen data, not evidence of a signed native build or completed live verification. Do not commit private insurance evidence, access tokens, test accounts or signing files.
