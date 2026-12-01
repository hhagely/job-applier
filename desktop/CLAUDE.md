# Desktop app (Electron)

Loaded when working under [desktop/](.). Moved out of the root `CLAUDE.md` so it isn't resident in every session.

## Build + dev

The desktop app is being built on the long-lived `desktop-app` branch, one PR per phase; specs live in [plans/desktop-app/](../plans/desktop-app/).

`make electron` runs the dev shell (Phase 6) — it builds the web bundle and serves it in-process, so a UI tweak means a full rebuild + restart. For active development use `make electron-dev` instead: it runs the backend (`uvicorn --reload`) + the Vite dev server + Electron under `electronmon` concurrently, so Svelte/CSS edits hot-reload in place and `main.js`/`preload.js` edits auto-restart Electron. That path keys off `main.js` reading `JOB_APPLIER_DEV_URL` (point the window at Vite) + `JOB_APPLIER_API_BASE` (reuse the external backend instead of spawning its own).

External `http(s)` links open in the OS browser via `shell.openExternal` (a window-open + `will-navigate` handler in `main.js`); internal `127.0.0.1`/`localhost` URLs stay in-app.

## Electron version

Pinned to **Electron 43** (`^43.3.0` — Chromium 150 / Node 24). It shipped on 33 (Chromium 130 / Node 20), which was already ~20 months and nine majors stale the day Phase 6 wrote it and long past upstream EOL; 43 clears 33 CVEs, several of them highs that matter here because the renderer displays untrusted scraped JD text (context-isolation bypass, cross-origin reads via custom protocols, ASAR integrity bypass).

Two things that make this a *verify-don't-assume* upgrade, both re-checked on 43:

- **The print-session exfil guard.** Electron 35 changed `WebRequestFilter` semantics; the guard survives only because `main.js` passes **no** filter. See the comment on `PRINT_PARTITION` before touching it.
- **PDF page geometry.** Electron 42 changed the offscreen-rendering device scale factor to 1.0. `printToPDF` with `preferCSSPageSize` is unaffected — output measures 612x792pt (Letter), matching the `@page` rules in [drafts.py](../src/job_applier/drafts.py).

`electron-builder` 25.1.8 packages Electron 43 with no changes, so that bump is independent (it's wanted separately for its own CVEs).

**Gotcha when scripting Electron directly:** this repo is often driven from inside a VS Code-hosted terminal, which exports `ELECTRON_RUN_AS_NODE=1`. That makes `require('electron')` return the binary path string instead of the API object (`app` is `undefined`). Unset it for the launch: `env -u ELECTRON_RUN_AS_NODE ...`. `make electron` from a normal shell is unaffected. Packaged builds ignore the variable (see Fuses).

## Fuses

[scripts/fuses.mjs](scripts/fuses.mjs), the `afterPack` hook, flips five of Electron's fuses in every packaged build: `RunAsNode`, `EnableNodeOptionsEnvironmentVariable` and `EnableNodeCliInspectArguments` off, `EnableEmbeddedAsarIntegrityValidation` and `OnlyLoadAppFromAsar` on. With the defaults, other code on the machine could run under the app's signed identity via `ELECTRON_RUN_AS_NODE`, `NODE_OPTIONS=--require`, or `--inspect`, or swap in a modified `app.asar`. electron-builder 25.1.8 has no `electronFuses` option, hence the hook. It runs before macOS signing so the Developer ID signature covers the flipped binary, and it re-applies an ad-hoc signature first so unsigned Apple Silicon builds still launch. `OnlyLoadAppFromAsar` only governs where Electron finds the app's entry point; `main.js` still imports the SvelteKit `handler.js` from `resources/web/` and spawns the sidecar from `resources/backend/`.

What this rules out on a **packaged** build: `--inspect` (so main-process debugging) and Playwright's `_electron.launch`, which depends on it. Dev runs use the unmodified Electron in `node_modules`, so both still work there. To inspect a packaged build, launch it with `env -u ELECTRON_RUN_AS_NODE open -n job-applier.app --args --remote-debugging-port=9333` (a Chromium switch, not a fuse) and attach over CDP. Read the fuses of a build with `npx electron-fuses read --app <path>`.

## Auto-update (electron-updater)

The packaged app checks GitHub Releases on launch and, when one exists, shows an **Update** pill in the titlebar that opens a popover (what's-new + a two-phase **Download & install** → **Restart to install**); the same controls live in **Settings → About & updates** and a ⌘/Ctrl-K "Check for updates" command. `autoDownload` is **off** — the download is user-initiated (`downloadUpdate` then `quitAndInstall`). It's **packaged-only** (guarded on `app.isPackaged` — a no-op in `make electron`/dev), and fail-soft (feed errors surface a toast and recover). Windows and Linux builds are unsigned (Windows shows the same one-time SmartScreen); the macOS build is signed with a Developer ID and notarized, which Squirrel.Mac requires to apply an update, and it updates from the `-mac.zip` listed in `latest-mac.yml`. Both Linux targets self-update (the `.deb` via `dpkg` behind a polkit prompt); only a box with neither `dpkg` nor `apt` errors.

Main-process electron-updater streams typed events over IPC (`updater:event`) into the [updater store](../web/src/lib/updater.svelte.ts) — the single source of truth for the [pill](../web/src/lib/shell/UpdatePill.svelte) + [popover](../web/src/lib/shell/UpdatePopover.svelte) + Settings card, whose DOM ids/classes mirror the Open Design prototype exactly.

**Release gotchas:**

- The release workflow must upload `latest*.yml` (the update feed) or the check finds nothing; `*.blockmap` only enables differential downloads. On macOS it must also upload the `.zip`: electron-updater can't apply a dmg.
- **The macOS release job needs repo secrets** the author adds by hand: `CSC_LINK` (base64 of the Developer ID Application `.p12`), `CSC_KEY_PASSWORD`, and the App Store Connect API key as `APPLE_API_KEY_P8` (the `.p8` file's contents), `APPLE_API_KEY_ID`, `APPLE_API_ISSUER`. The job fails before building if any is missing, and builds with `forceCodeSigning` and checks the staple afterwards, so a missing cert can never ship an unsigned or unnotarized Mac build. The job imports the `.p12` into its own temporary keychain and gives electron-builder `CSC_KEYCHAIN`, not `CSC_LINK`: electron-builder 25.1.8's own import passes the `.p12` password to `set-key-partition-list`, which fails with "The user name or passphrase you entered is not correct."
- **macOS signing is decided by [scripts/dist.mjs](scripts/dist.mjs), not electron-builder's auto-discovery.** Left alone, electron-builder's "Developer ID Application" lookup falls back to any identity without a known prefix, and an "Apple Development" cert matches, so a machine with only a dev cert would ship a dev-signed app that fails notarization. The wrapper sets `CSC_IDENTITY_AUTO_DISCOVERY=false` unless the keychain has a Developer ID or `CSC_LINK`/`CSC_NAME` is set, so `make dist` without a cert builds unsigned. Notarization runs only when the `APPLE_API_KEY`/`APPLE_API_KEY_ID`/`APPLE_API_ISSUER` (or `APPLE_ID`/`APPLE_APP_SPECIFIC_PASSWORD`/`APPLE_TEAM_ID`) env vars are set. The first signing run on a new machine shows a keychain prompt per key; `codesign` hangs on it until you click **Always Allow**.
- **The dmg is signed by electron-builder but notarized by the workflow.** `dmg.sign` signs it with the Developer ID, but electron-builder 25.1.8 notarizes only the `.app`, so the release job runs `notarytool submit --wait` + `stapler staple` on the dmg and then verifies it like the app. Stapling rewrites the file, so `dmg.writeUpdateInfo` is off: the dmg isn't listed in `latest-mac.yml` and has no blockmap, since a build-time hash would be stale. The updater only uses the zip. `scripts/dist.mjs` passes `-c.dmg.sign=false` when it builds unsigned, because the dmg signer ignores `CSC_IDENTITY_AUTO_DISCOVERY`.
- **The only Mac entitlement is `allow-jit`.** A dev-signed hardened build ran the sidecar (API, AI CLI spawn, HTTPS) without `disable-library-validation` or `allow-unsigned-executable-memory`; see [build/entitlements.mac.plist](build/entitlements.mac.plist). Add one only after a signed build shows it's needed.
- **Electron and electron-builder's helper binaries are cached and their downloads retried.** Every build fetches the Electron zip plus appimage/fpm (Linux) or nsis/winCodeSign (Windows) from GitHub Releases, and app-builder tries each file once: a failed redirect (`cannot resolve <url>: status code 618`) fails the build with `ERR_ELECTRON_BUILDER_CANNOT_EXECUTE`. The release job points `ELECTRON_CACHE` / `ELECTRON_BUILDER_CACHE` (and `electron_config_cache`, which electron's own postinstall reads) at `.electron-cache/` and caches it per OS on the `desktop/package-lock.json` hash, so only a version bump downloads anything. Both build steps run through [scripts/build_with_retry.sh](scripts/build_with_retry.sh), which retries (3 attempts, 15s then 45s) only when the log shows a download failure; any other error fails at once. On macOS it also refuses to retry once a `• signing` line has appeared, so a retry can never re-sign or re-notarize.
- `nsis.artifactName` must stay space-free — GitHub rewrites spaces to dots on upload while electron-updater rewrites them to hyphens, so the default `${productName} Setup ${version}.${ext}` makes every Windows download 404.

This **replaces** the earlier "no background auto-update (needs code signing)" decision. The server-side [updates.py](../src/job_applier/updates.py) `/api/update` check is retained as an API but is no longer wired into the UI.

## Redesign source

The desktop **redesign** (Phase 8) source is in Open Design (Windows), project id `b0919236-9bed-4b67-bcad-e57c0d35b867`; reference copies are in [plans/desktop-app/redesign/](../plans/desktop-app/redesign/) — from WSL, re-pull via `"/mnt/c/Users/Herb/AppData/Roaming/Open Design/namespaces/release-stable-win/data/projects/b0919236-9bed-4b67-bcad-e57c0d35b867"` (see `redesign/HANDOFF.md`).
