# Local development setup

These instructions use the existing source structure. Run npm commands from **`AIVALA_V3/`**, not the repository root.

## Prerequisites

- Node.js **22+** with npm, installed from [nodejs.org](https://nodejs.org/)
- Git and Cursor or VS Code
- A browser such as Chrome or Edge
- A Firebase account configured for the project to test authenticated screens
- The verification team's gateway, only if you need live analysis

## 1. Get the source

```bash
git clone <your-repository-url>
cd <repository-folder>
```

Alternatively, extract a source ZIP and open the outer folder containing `AIVALA_V3` in Cursor.

## 2. Install and check the frontend

```bash
cd AIVALA_V3
node --version
npm --version
npm ci
npm run typecheck
```

The project defines `dev`, `typecheck` and `build`; `npm start` is not a script. `npm ci` uses `package-lock.json` to install compatible dependencies for your operating system.

## 3. Start the web application

```bash
npm run dev
```

Open the local URL printed by Vite (typically `http://localhost:5173/`). Example paths:

- Customer login: `http://localhost:5173/#/app/login`
- Registration: `http://localhost:5173/#/app/register`
- Insurer login: `http://localhost:5173/#/web/login`

Changes to React/CSS source appear through Vite's development updates. Stop the server with Ctrl+C.

## 4. Connect the verification gateway (optional)

From `AIVALA_V3/`, copy `.env.example` to `.env` and set `VITE_GATEWAY_URL` to a reachable gateway address. On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

On macOS/Linux:

```bash
cp .env.example .env
```

Edit `.env` with your intended `VITE_GATEWAY_URL`. Restart Vite after editing environment variables. Existing in-app endpoint overrides may take precedence and should be checked separately in Settings. The gateway needs the expected `/`, `/health` and `/verify-claim/` endpoints and the configured Firebase authentication contract. Do not commit `.env` or tokens.

Serving the UI does not automatically start the backend or load large AI models. Those services are separate and have their own dependencies.

## 5. Production web build

```bash
npm run typecheck
npm run build
```

Vite writes generated files under `AIVALA_V3/dist/`. Do not commit `dist` to Git; rebuild it on the destination computer or CI system.

## Common issues

- `ENOENT package.json`: change into `AIVALA_V3`.
- `npm` not recognized: install Node.js and reopen the terminal.
- Windows PowerShell blocks `npm.ps1`: use `npm.cmd ci` and `npm.cmd run dev`, or use Command Prompt.
- Missing Firebase session: sign in using a valid authorized user account.
- Verification cannot connect: check gateway URL, authorization, reachability and CORS; a working web UI is not proof that inference is available.
- The default Vite port may change when in use; open the exact URL printed by the command.

[Android build](ANDROID_APK_GUIDE.md) · [Troubleshooting](TROUBLESHOOTING.md)


## iOS / IPA setup

For iPhone builds, use macOS with Xcode 26+. The uploaded Xcode files are partial references; see the [complete iOS/IPA guide](IOS_IPA_GUIDE.md) to generate the missing native platform, configure signing and export an IPA. Do not expect `npx cap sync ios` to create a signed IPA.
