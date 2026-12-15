// Auto-update (electron-updater) and the renderer's updater IPC.
//
// Two-phase, user-driven update (matches the design): check at launch, hourly while
// the app is open, and on wake from sleep (backgroundCheck), show the
// titlebar pill when a release exists, and let the user tap Download → Restart.
// electron-updater reads app-update.yml (generated from the electron-builder
// `publish` block) to find the feed and verifies the installer's sha512 against
// latest.yml. Unsigned on Windows: the NSIS installer shows a one-time SmartScreen
// the README documents. Both Linux targets self-update: AppImage swaps the file,
// and the .deb installs via dpkg behind a polkit prompt (electron-builder marks
// deb as auto-updatable and writes its entry into latest-linux.yml). A machine with
// neither dpkg nor apt is the case that errors: a check the user starts surfaces it
// as a toast, while a background check only logs it.
//
// The main process owns electron-updater and streams typed events to the renderer
// (updater:event), also caching the latest in lastUpdaterEvent so a window that
// mounts after an event can pull current state via updater:state. The renderer
// (web/src/lib/updater.svelte.ts) turns them into the pill + popover + Settings card.

const { app, ipcMain, powerMonitor } = require('electron');
const { autoUpdater } = require('electron-updater');
const { stopBackend } = require('./backend');
const { isDev } = require('./paths');
const { backgroundCheckDue, normalizeNotes, sendsUpdaterEvent } = require('./update-policy');

// Last auto-update event pushed to the renderer, cached so a window that loads
// (or reloads) after an event still gets the current state via `updater:state`.
let lastUpdaterEvent = { type: 'idle' };
// Returns the main window (or null); set by registerUpdaterIpc, since main.js
// owns the window and may replace it.
let getMainWindow = () => null;

// Background checks: launch, then every CHECK_INTERVAL_MS while the app stays open,
// and on wake from sleep once that long has passed (a timer doesn't tick while the
// machine sleeps). electron-updater reads GitHub's releases.atom, not the rate-
// limited API, so hourly is cheap.
const CHECK_INTERVAL_MS = 60 * 60 * 1000;
let lastCheckAt = 0;
// True while a background check runs. Its 'checking' and 'error' events aren't sent:
// being offline for an afternoon mustn't toast "Update error" every hour, and a
// failed check mustn't replace a cached 'available' and hide the pill. A check the
// user asks for clears it, so their check always reports.
let quietCheck = false;
// Checks and downloads the user started that haven't settled. A background check
// waits for them, so it can't share (and silence) their electron-updater promise.
let userOpsInFlight = 0;

async function asUserOp(fn) {
	userOpsInFlight += 1;
	try {
		return await fn();
	} finally {
		userOpsInFlight -= 1;
	}
}

const send = (type, payload = {}) => {
	lastUpdaterEvent = { type, ...payload };
	// The renderer may not have subscribed yet, and a window reload drops its
	// in-memory state — the cache covers both; it backfills via updater:state on
	// mount. webContents can be torn down independently of the window, and send()
	// on a dead one throws; swallowing here matters because one caller is itself a
	// .catch() with no downstream handler (an unhandled rejection kills the app).
	const mainWindow = getMainWindow();
	if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.webContents.isDestroyed()) {
		try {
			mainWindow.webContents.send('updater:event', lastUpdaterEvent);
		} catch {
			/* window tearing down */
		}
	}
};

const errText = (err) => String(err?.message || err);

// Trim electron-updater's UpdateInfo to just what the popover + Settings card show.
function pickInfo(info) {
	return {
		version: info?.version,
		releaseDate: info?.releaseDate,
		sizeBytes: info?.files?.[0]?.size || 0,
		notes: normalizeNotes(info?.releaseNotes)
	};
}

function initAutoUpdater() {
	// electron-updater no-ops in dev ("application is not packed", checkForUpdates
	// resolves null) because there's no app-update.yml, so the whole flow is
	// packaged-only; `make electron` dev runs just skip it.
	if (isDev) return;

	// autoDownload=false is intentional: the UI's two-phase Download → Restart depends
	// on it. autoInstallOnAppQuit is the safety net if they quit instead of restarting.
	autoUpdater.autoDownload = false;
	autoUpdater.autoInstallOnAppQuit = true;

	autoUpdater.on('checking-for-update', () => {
		if (sendsUpdaterEvent('checking', quietCheck)) send('checking');
	});
	autoUpdater.on('update-available', (info) => send('available', { info: pickInfo(info) }));
	autoUpdater.on('update-not-available', (info) => send('not-available', { info: pickInfo(info) }));
	autoUpdater.on('download-progress', (p) => send('progress', { percent: (p && p.percent) || 0 }));
	autoUpdater.on('update-downloaded', (info) => send('downloaded', { info: pickInfo(info) }));
	// Fail soft: a feed error / rate-limit / non-updatable package (.deb) must never
	// crash the app — it surfaces as an error toast and the UI recovers.
	autoUpdater.on('error', (err) => {
		if (sendsUpdaterEvent('error', quietCheck)) send('error', { message: errText(err) });
		else console.warn('[updater] background check failed:', errText(err));
	});

	// The pill only appears on 'available', and the renderer only toasts "you're on
	// the latest version" for a check the user asked for, so these never nag.
	backgroundCheck();
	setInterval(() => backgroundCheck(), CHECK_INTERVAL_MS);
	powerMonitor.on('resume', () => backgroundCheck(CHECK_INTERVAL_MS));
}

// `minGapMs`: see backgroundCheckDue in update-policy.js.
async function backgroundCheck(minGapMs = 0) {
	const due = backgroundCheckDue({
		lastEventType: lastUpdaterEvent.type,
		msSinceLastCheck: Date.now() - lastCheckAt,
		minGapMs,
		busy: userOpsInFlight > 0
	});
	if (!due) return;
	lastCheckAt = Date.now();
	quietCheck = true;
	try {
		await autoUpdater.checkForUpdates();
	} catch {
		/* reported (quietly) by the 'error' listener */
	} finally {
		quietCheck = false;
	}
}

// Renderer-driven controls. `state`/`check`/`download` are request/response (invoke);
// `install` is fire-and-forget (the app is about to quit). `check`/`download`/`install`
// are guarded on isDev (paths.js) so a browser-dev build or an unpacked run can't reach
// downloadUpdate/quitAndInstall; `state` needs no guard (it only reads the cache).
//
// Rejections are deliberately NOT swallowed here: ipcMain.handle forwards them to the
// renderer's invoke(), which is where the recovery lives (reset `downloading`, toast).
function registerUpdaterIpc(mainWindowGetter) {
	getMainWindow = mainWindowGetter;
	ipcMain.handle('updater:state', () => lastUpdaterEvent);
	ipcMain.handle('updater:check', async () => {
		// Not packaged: no listeners are registered, so nothing would ever come back
		// and the UI would sit on "checking…" forever. Answer synthetically instead.
		if (isDev) {
			send('error', { message: 'Updates are only available in the packaged app.' });
			return lastUpdaterEvent;
		}
		quietCheck = false;
		lastCheckAt = Date.now();
		await asUserOp(() => autoUpdater.checkForUpdates());
		return lastUpdaterEvent;
	});
	ipcMain.handle('updater:download', async () => {
		if (isDev) throw new Error('Updates are only available in the packaged app.');
		await asUserOp(() => autoUpdater.downloadUpdate());
	});
	ipcMain.on('updater:install', async () => {
		if (isDev) return;
		// quitAndInstall spawns the installer BEFORE app.quit() runs shutdown(), so the
		// PyInstaller sidecar could still be holding a file lock on resources/backend
		// inside the install dir while NSIS tries to replace it. Stop it and wait first.
		app.isQuitting = true;
		await stopBackend();
		try {
			// isSilent=false shows the installer UI; the relaunch comes from
			// autoRunAppAfterInstall (default true), NOT from the second arg — that one
			// is only honored in silent mode.
			autoUpdater.quitAndInstall(false, true);
		} catch (err) {
			// Install refused (e.g. no dpkg/apt for a .deb). Stay alive and report it,
			// and clear isQuitting or a later backend crash would be silently swallowed.
			app.isQuitting = false;
			send('error', { message: errText(err) });
		}
	});
}

module.exports = { initAutoUpdater, registerUpdaterIpc };
