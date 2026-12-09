// The packaged app's backend log: where the sidecar's stdout/stderr go (a GUI
// process has no terminal to show them), and the text of the "backend exited"
// dialog that points at it. Plain Node, no Electron state, so main.js stays the
// app's lifecycle and these stay testable on their own.

const fs = require('node:fs');
const path = require('node:path');

const BACKEND_LOG_TAIL_LINES = 20;

// The last `bytes` of a file as text; the log of a long session can be large.
function readFileTail(file, bytes) {
	const fd = fs.openSync(file, 'r');
	try {
		const start = Math.max(0, fs.fstatSync(fd).size - bytes);
		const buf = Buffer.alloc(bytes);
		const read = fs.readSync(fd, buf, 0, bytes, start);
		return buf.toString('utf8', 0, read);
	} finally {
		fs.closeSync(fd);
	}
}

// Open a fresh logs/backend.log under the data dir, keeping the previous run's
// as backend.prev.log, so the logs never hold more than two runs. Returns null
// if the file can't be opened: the backend then runs with no log rather than
// not at all.
function openBackendLog(dataDir) {
	const dir = path.join(dataDir, 'logs');
	const file = path.join(dir, 'backend.log');
	try {
		fs.mkdirSync(dir, { recursive: true });
		if (fs.existsSync(file)) fs.renameSync(file, path.join(dir, 'backend.prev.log'));
		return { path: file, fd: fs.openSync(file, 'w') };
	} catch (err) {
		console.error(`Could not open the backend log at ${file}:`, err);
		return null;
	}
}

// The text for the "backend exited" dialog: the exit code, the log's path, and
// the last lines of the log, which is where a startup traceback ends up.
function backendExitMessage(code, logPath) {
	let message = `Backend exited unexpectedly (code ${code}).`;
	if (!logPath) return message;
	message += `\n\nLog: ${logPath}`;
	try {
		const tail = readFileTail(logPath, 16 * 1024)
			.trimEnd()
			.split(/\r?\n/)
			.slice(-BACKEND_LOG_TAIL_LINES)
			.join('\n');
		if (tail) message += `\n\n${tail}`;
	} catch {
		/* the path alone still helps */
	}
	return message;
}

module.exports = { openBackendLog, backendExitMessage };
