# Frontend architecture

## Overview

The application uses a **single React SPA** with two navigation areas: `/app/...` for customers (phone-width layout) and `/web/...` for the wider insurer dashboard. Routes use React Router's `createHashRouter`, with shared Firebase authentication guards and nested layouts. The insurer interface currently uses typed demonstration data rather than a separate production-authorized insurer backend.

```mermaid
flowchart TD
  A[React application] --> B[React Router hash routes]
  B --> C[Customer UI]
  B --> D[Insurer demo UI]
  C --> E[Firebase Authentication]
  C --> F[Evidence capture and form]
  F --> G[IndexedDB evidence queue]
  F --> H[Verification gateway API]
  H --> I[Normalized response and result display]
  D --> J[Local mock data and charts]
  A --> K[Capacitor Android WebView]
```

## Important source paths

| File / directory | Responsibility |
|---|---|
| `AIVALA_V3/src/main.tsx` | Application bootstrap and theme provider |
| `AIVALA_V3/src/app/routes.ts` | Hash routes, nested customer and insurer layouts |
| `AIVALA_V3/src/app/components/RequireAuth.tsx` | Firebase-authenticated screen guard |
| `AIVALA_V3/src/app/pages/mobile/` | Customer pages: login, dashboard, evidence, incident details, results |
| `AIVALA_V3/src/app/pages/web/` | Insurer demonstration pages |
| `AIVALA_V3/src/app/utils/securityBackendService.ts` | API communication and response mapping |
| `AIVALA_V3/src/app/utils/offlineStorage.ts` | IndexedDB evidence persistence |
| `AIVALA_V3/src/app/utils/syncManager.ts` | Retry logic for queued evidence |
| `AIVALA_V3/src/app/data/mockData.ts` | Insurer presentation dataset |
| `AIVALA_V3/android/` | Native Android project used by Capacitor |

## Data flow

1. Firebase handles sign-in and the frontend guards protected routes.
2. Users capture a short video using the browser camera and `MediaRecorder`; evidence is stored locally.
3. `ClaimDetails` captures and validates incident fields and starts processing.
4. The service utility sends a multipart `POST /verify-claim/` request, including required incident context and the Firebase token.
5. The app maps the service response into UI-friendly states and displays audit, cost and damage summaries.
6. If submission fails, the saved evidence may remain queued for a retry while the application is open.

## Current boundaries

The insured-party role selector is not server-side role authorization. The insurer dashboards and actions are not connected to operational claim approval. Some repair/settlement values are calculated or chosen locally in the UI. Browser and IndexedDB storage are not encryption or cross-device cloud persistence. Capacitor wraps the frontend in an Android WebView; supported recording, permissions and network access must be tested on the target device.


## iOS packaging boundary

The same Vite `dist/` is intended for the Capacitor iOS WKWebView. The supplied Xcode/Swift inputs are reference-only and do not constitute a complete iOS native project. The [iOS IPA guide](IOS_IPA_GUIDE.md) covers creating the missing platform and checking the difference between the iOS bundle ID and Capacitor app ID.
