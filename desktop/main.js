// Electron main process for the job-applier desktop shell (Phase 6).
//
// Replaces the Phase 1 `app-dev` Python launcher: pick free ports, spawn the
// backend (from source in dev, the PyInstaller sidecar when packaged), run the
// SvelteKit adapter-node handler in-process, health-check the backend, then show
// the window. PDFs render via Electron's printToPDF (an offscreen window), so the
// packaged app ships no Playwright.
//
// This file is the app lifecycle; each piece it starts lives in its own module.

const { app, BrowserWindow, dialog } = require('electron');
const path = require('node:path');
const { registerApplyIpc } = require('./apply');
const { startBackend, stopBackend } = require('./backend');
const { registerBackupIpc, registerWindowIpc } = require('./ipc');
const { registerExternalLinks } = require('./links');
const { startPdfService, stopPdfService } = require('./pdf');
const { initAutoUpdater, registerUpdaterIpc } = require('./updater');
const {
	freePort,
	loopbackUrl,
	pickWebPort,
	PREFERRED_WEB_PORT,
	waitForHealth
} = require('./util');
const { startWebServer, stopWebServer } = require('./web-server');

let mainWindow = null;
// The URL the main window loads, set once boot() has the backend and web server
// up. Null until then, which is how revealWindow() (behind the macOS Dock
// `activate` and the `second-instance` handlers) knows a window can't be made yet.
let appUrl = null;
// The backend's base URL, once boot() has it (the Applications window fetches
// fill plans from it).
let apiBase = null;
// Hot-reload dev mode (`make electron-dev`): an external orchestrator already
// runs the backend (uvicorn --reload) and the Vite dev server, passing their
// locations in via env. Electron then points the window at Vite for renderer
// HMR and reuses the given API base — it does not spawn or own the backend, so
// there's no second, unused backend fighting over the same SQLite file.
const devUrl = process.env.JOB_APPLIER_DEV_URL || null;
const externalApiBase = devUrl ? process.env.JOB_APPLIER_API_BASE || null : null;

// Electron's loadURL() rejects whenever a navigation is aborted or the target
// isn't reachable yet (ERR_ABORTED, ERR_CONNECTION_REFUSED). Against the Vite
// dev server that's routine: when electronmon relaunches us after an edit to
// one of the shell's modules, Vite may be mid-HMR/restart for a beat. Letting
// that rejection escape boot() turns it (under Node's default --unhandled-rejections=throw) into an
// uncaught exception, which the electronmon hook latches as "errored" and then
// refuses to auto-relaunch until the next file change — i.e. the app closes on
// hot-reload and stays closed. So retry transient load failures instead.
async function loadWithRetry(win, url, { attempts = 40, delayMs = 250 } = {}) {
	for (let i = 1; ; i++) {
		try {
			await win.loadURL(url);
			return;
		} catch (err) {
			if (win.isDestroyed() || i >= attempts) throw err;
			await new Promise((resolve) => setTimeout(resolve, delayMs));
		}
	}
}

async function boot() {
	if (externalApiBase) {
		apiBase = externalApiBase;
	} else {
		const apiPort = await freePort();
		apiBase = loopbackUrl(apiPort);
		const pdfBase = await startPdfService();
		startBackend(apiPort, pdfBase);
	}

	const healthy = await waitForHealth(apiBase);
	if (!healthy) {
		dialog.showErrorBox('job-applier', 'Backend did not become healthy in time.');
		app.quit();
		return;
	}

	let loadUrl;
	if (devUrl) {
		loadUrl = devUrl;
	} else {
		const webPort = await pickWebPort(PREFERRED_WEB_PORT);
		await startWebServer(webPort, apiBase);
		loadUrl = loopbackUrl(webPort);
	}

	// Surface the stamped app version (electron reads it from package.json, which
	// `make stamp-version` / the release workflow write from the backend
	// __version__) to the preload bridge. Set before the window spawns so the
	// renderer process inherits it. `npm_package_version` is only present under
	// `npm start`, not in a packaged app, so it can't be relied on there.
	process.env.JOB_APPLIER_APP_VERSION = app.getVersion();

	appUrl = loadUrl;
	await createWindow();

	// Kick off the update check once the window is up so its events have somewhere
	// to land. Packaged-only (see initAutoUpdater in updater.js); a no-op in dev.
	initAutoUpdater();
}

// Window chrome per platform. Elsewhere the window is frameless and the SvelteKit
// titlebar draws the brand, command search, theme toggle, and window controls
// (Phase 8), routing min/max/close back over IPC (see registerWindowIpc in
// ipc.js + preload.js). macOS keeps its native traffic lights instead: the title bar is
// hidden so the SvelteKit titlebar still fills the top, the lights are centered
// in its 42px height, and the titlebar hides its own buttons on darwin and pads
// its left edge to clear them.
function windowChrome() {
	if (process.platform === 'darwin') {
		return { titleBarStyle: 'hidden', trafficLightPosition: { x: 16, y: 15 } };
	}
	return { frame: false };
}

async function createWindow() {
	mainWindow = new BrowserWindow({
		width: 1280,
		height: 860,
		minWidth: 940,
		minHeight: 600,
		...windowChrome(),
		backgroundColor: '#16181d',
		webPreferences: { preload: path.join(__dirname, 'preload.js') }
	});
	registerExternalLinks(mainWindow.webContents);
	await loadWithRetry(mainWindow, appUrl);
}

function shutdown() {
	app.isQuitting = true;
	// Fire-and-forget here: 'before-quit' is synchronous, so we can't await. The
	// updater path calls stopBackend() directly and does await it.
	void stopBackend();
	try {
		stopWebServer();
	} catch {
		/* ignore */
	}
	try {
		stopPdfService();
	} catch {
		/* ignore */
	}
}

// Bring the main window forward, or make one if none is open. Does nothing while
// boot is still starting the backend (boot creates the window itself) or while
// the app is quitting.
function revealWindow() {
	if (app.isQuitting || !appUrl) return;
	if (mainWindow && !mainWindow.isDestroyed()) {
		if (mainWindow.isMinimized()) mainWindow.restore();
		mainWindow.show();
		mainWindow.focus();
		return;
	}
	createWindow().catch((err) => {
		dialog.showErrorBox('job-applier', `Could not open the window:\n${err?.stack || err}`);
	});
}

// Only one copy runs at a time: two would each start a backend on the same data
// dir and race its startup migrations, and the loser exits. A copy that doesn't
// get the lock quits before spawning anything. Hot-reload dev (`make
// electron-dev`) skips the lock when it reuses an external backend: it starts
// none of its own, and electronmon's relaunch must never find the old process
// still holding the lock.
if (!externalApiBase && !app.requestSingleInstanceLock()) {
	app.quit();
} else {
	registerWindowIpc();
	registerBackupIpc();
	registerUpdaterIpc(() => mainWindow);
	registerApplyIpc({ apiBase: () => apiBase, appUrl: () => appUrl });
	// Guard the whole boot chain: a rejection here (failed dev-server load, web
	// handler import, etc.) must not surface as an uncaught exception, or the
	// electronmon dev hook latches "errored" and stops auto-relaunching after a
	// hot reload. Fail loudly and quit instead of dying silently mid-restart.
	app.whenReady()
		.then(boot)
		.catch((err) => {
			dialog.showErrorBox('job-applier', `Startup failed:\n${err?.stack || err}`);
			app.quit();
		});
	app.on('before-quit', shutdown);
	// macOS: clicking the Dock icon fires `activate`.
	app.on('activate', revealWindow);
	// A second launch (a double-click on the shortcut while this copy is still
	// starting, or the installer's "Run job-applier" alongside a running copy) has
	// already quit before spawning anything; bring this copy's window forward.
	app.on('second-instance', revealWindow);
	app.on('window-all-closed', () => {
		shutdown();
		app.quit();
	});
}
