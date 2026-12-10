// The backend sidecar: spawn it (from source in dev, the PyInstaller sidecar when
// packaged) and stop it. The child process is kept here, so main.js and the
// updater only ever call startBackend / stopBackend.

const { app, dialog } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { openBackendLog, backendExitMessage } = require('./backend-log');
const { resolveShellPath } = require('./util');

const isDev = !app.isPackaged;
const repoRoot = path.join(__dirname, '..');

let backendProc = null;

function backendCommand(apiPort, env) {
	if (isDev) {
		return {
			cmd: 'uv',
			args: ['run', 'job-applier', 'serve', '--prod', '--port', String(apiPort)],
			opts: { cwd: repoRoot, env }
		};
	}
	const bin =
		process.platform === 'win32' ? 'job-applier-backend.exe' : 'job-applier-backend';
	return {
		cmd: path.join(process.resourcesPath, 'backend', bin),
		args: [],
		opts: { env }
	};
}

function startBackend(apiPort, pdfBase) {
	const env = {
		...process.env,
		PATH: resolveShellPath(),
		JOB_APPLIER_API_PORT: String(apiPort),
		// Data location precedence:
		//   1. an explicit JOB_APPLIER_DATA_DIR (e.g. a throwaway copy for testing),
		//   2. in dev, the repo's data/ — so the Electron shell, `make api/web`, and
		//      the CLI all share one database (no "why is Electron empty?" surprises),
		//   3. when packaged, the per-user app-data dir (there is no repo to point at).
		JOB_APPLIER_DATA_DIR:
			process.env.JOB_APPLIER_DATA_DIR ||
			(isDev ? path.join(repoRoot, 'data') : app.getPath('userData')),
		JOB_APPLIER_PDF_SERVICE: pdfBase
	};
	const { cmd, args, opts } = backendCommand(apiPort, env);
	// Dev shows the backend's output in the terminal. The packaged app has no
	// terminal (on Windows a GUI process's inherited stdio goes nowhere), so it
	// writes the output to a log file the error dialog can point at.
	const log = isDev ? null : openBackendLog(env.JOB_APPLIER_DATA_DIR);
	const stdio = log ? ['ignore', log.fd, log.fd] : 'inherit';
	// Also named in the env, for a windowed build that starts with no stdout
	// (see desktop/sidecar/entry.py).
	if (log) opts.env = { ...opts.env, JOB_APPLIER_BACKEND_LOG: log.path };
	// windowsHide: never flash a console window when this windowless GUI spawns
	// the sidecar. Belt-and-suspenders with the headless (console=False)
	// PyInstaller build — see desktop/sidecar/job-applier-backend.spec.
	try {
		backendProc = spawn(cmd, args, { stdio, windowsHide: true, ...opts });
	} finally {
		// The child holds its own copy of the descriptor.
		if (log) fs.closeSync(log.fd);
	}
	backendProc.on('exit', (code) => {
		if (code && code !== 0 && !app.isQuitting) {
			dialog.showErrorBox('job-applier', backendExitMessage(code, log?.path));
		}
	});
}

// SIGTERM the sidecar and resolve once it's actually gone (SIGKILL, then give up,
// after `graceMs`). The updater path awaits this before handing off to the installer:
// the sidecar's exe lives inside the install directory, and Windows won't let NSIS
// replace a running image.
function stopBackend(graceMs = 4000) {
	if (!backendProc || backendProc.exitCode !== null) return Promise.resolve();
	const proc = backendProc;
	return new Promise((resolve) => {
		const done = () => {
			clearTimeout(hard);
			clearTimeout(giveUp);
			resolve();
		};
		proc.once('exit', done);
		proc.kill('SIGTERM');
		const hard = setTimeout(() => {
			if (proc.exitCode === null) proc.kill('SIGKILL');
		}, graceMs);
		// Never block quitting forever if the process refuses to die.
		const giveUp = setTimeout(done, graceMs + 1000);
	});
}

module.exports = { startBackend, stopBackend };
