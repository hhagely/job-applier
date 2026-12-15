// Small helpers shared by the shell's modules: the loopback host and its URLs,
// ports, the login shell's PATH, and waiting for the backend's health check.
// Plain Node, no Electron state.

const { execSync } = require('node:child_process');
const http = require('node:http');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');

// The web server and PDF service bind here, and the shell builds every loopback
// URL from it, the backend's included. The backend sidecar binds on its own
// (config.api_host in the Python app), which must stay this same host. The web
// server's ORIGIN must match the URL the window loads, or SvelteKit's CSRF origin
// check rejects form actions, so build every such URL with loopbackUrl().
const LOOPBACK_HOST = '127.0.0.1';

function loopbackUrl(port) {
	return `http://${LOOPBACK_HOST}:${port}`;
}

// Start `server` listening on the loopback host; resolves once it's bound.
function listenLoopback(server, port) {
	return new Promise((resolve, reject) => {
		server.once('error', reject);
		server.listen(port, LOOPBACK_HOST, () => {
			server.off('error', reject);
			resolve();
		});
	});
}

function freePort() {
	return new Promise((resolve, reject) => {
		const srv = net.createServer();
		srv.unref();
		srv.on('error', reject);
		srv.listen(0, LOOPBACK_HOST, () => {
			const { port } = srv.address();
			srv.close(() => resolve(port));
		});
	});
}

// The renderer's localStorage (theme override, queue filters, draft cart) is
// keyed to the window's origin. A random web port every launch means a new
// origin and therefore empty localStorage each run, so prefer a fixed port and
// only fall back to a free one if it's actually taken.
const PREFERRED_WEB_PORT = 43117;

function pickWebPort(preferred) {
	return new Promise((resolve) => {
		const probe = net.createServer();
		probe.once('error', () => resolve(freePort()));
		probe.listen(preferred, LOOPBACK_HOST, () => probe.close(() => resolve(preferred)));
	});
}

// GUI apps don't inherit the login-shell PATH, so `shutil.which("claude")` in the
// backend would fail. Merge the login shell's PATH (+ common bins) into our env
// before spawning the sidecar. No-op on Windows (GUI inherits PATH there).
function resolveShellPath() {
	const common = [
		'/usr/local/bin',
		'/opt/homebrew/bin',
		'/home/linuxbrew/.linuxbrew/bin',
		path.join(os.homedir(), '.local', 'bin'),
		path.join(os.homedir(), '.bun', 'bin')
	];
	let merged = process.env.PATH || '';
	if (process.platform !== 'win32') {
		try {
			const shell = process.env.SHELL || '/bin/bash';
			const out = execSync(`${shell} -ilc 'printf %s "$PATH"'`, {
				timeout: 5000,
				encoding: 'utf8'
			});
			if (out && out.trim()) merged = out.trim();
		} catch {
			// login-shell probe failed — fall back to inherited PATH + common bins
		}
	}
	const parts = merged.split(path.delimiter);
	for (const dir of common) if (!parts.includes(dir)) parts.push(dir);
	return parts.filter(Boolean).join(path.delimiter);
}

function waitForHealth(base, timeoutMs = 30000) {
	const deadline = Date.now() + timeoutMs;
	return new Promise((resolve) => {
		const tick = () => {
			const req = http.get(`${base}/api/health`, (res) => {
				res.resume();
				if (res.statusCode === 200) return resolve(true);
				retry();
			});
			req.on('error', retry);
			req.setTimeout(1000, () => req.destroy());
		};
		const retry = () => {
			if (Date.now() > deadline) return resolve(false);
			setTimeout(tick, 250);
		};
		tick();
	});
}

// The PDF print service (pdf.js) loads whatever URL it's handed, so it only
// accepts the backend's own draft print pages: plain http on the loopback host,
// path /api/jobs/<id>/draft/<kind>/print.html. Anything else (another host, a
// file: URL, some other local page) is refused before a window is opened.
const PRINT_PATH = /^\/api\/jobs\/\d+\/draft\/[a-z_]+\/print\.html$/;

function isPrintableUrl(raw) {
	let url;
	try {
		url = new URL(raw);
	} catch {
		return false;
	}
	return url.protocol === 'http:' && url.hostname === LOOPBACK_HOST && PRINT_PATH.test(url.pathname);
}

// Whether a request to the print service should be served: a POST of JSON to the
// secret path. The unguessable path keeps out any other local process or page;
// requiring application/json means a browser page can't send it as a "simple"
// cross-origin request (that needs a preflight, which the service never answers).
function isPrintRequest(req, secretPath) {
	const type = String(req.headers?.['content-type'] ?? '').split(';')[0].trim().toLowerCase();
	return req.method === 'POST' && req.url === secretPath && type === 'application/json';
}

const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };

// Decode the HTML entities GitHub's rendered release text carries ("don&#39;t").
function decodeEntities(s) {
	return s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
		if (e[0] === '#') {
			const code = e[1] === 'x' || e[1] === 'X' ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
			return Number.isFinite(code) ? String.fromCodePoint(code) : m;
		}
		return ENTITIES[e.toLowerCase()] ?? m;
	});
}

const stripTags = (s) => decodeEntities(String(s).replace(/<[^>]+>/g, '')).replace(/\s+/g, ' ').trim();

// electron-updater's releaseNotes, as the plain string[] the update popover's
// "What's new" list renders. It's the release's rendered HTML (or, with
// fullChangelog, an array of {version, note}). Only the list items are kept: the
// release body is CHANGELOG.md's section, whose bullets are the user-facing notes,
// and its headings ("New", "Fixed") and closing install line aren't changes.
// A body with no list falls back to its non-heading lines.
function normalizeNotes(rn) {
	if (!rn) return [];
	if (Array.isArray(rn)) return rn.flatMap((r) => normalizeNotes(r && r.note));
	const html = String(rn);
	const items = [...html.matchAll(/<li\b[^>]*>([\s\S]*?)<\/li>/gi)].map((m) => stripTags(m[1]));
	if (items.length) return items.filter(Boolean);
	return html
		.replace(/<h[1-6]\b[^>]*>[\s\S]*?<\/h[1-6]>/gi, '\n')
		.replace(/<\/(p|div)>|<br\s*\/?>/gi, '\n')
		.split('\n')
		.map(stripTags)
		.filter(Boolean);
}

// Whether a background update check should run now. Not once an update is
// downloading or downloaded (the next step is install, and a newer release is
// offered after that restart), and not until `minGapMs` has passed since the last
// check: the hourly timer passes 0, wake-from-sleep passes the interval.
function backgroundCheckDue(lastEventType, msSinceLastCheck, minGapMs = 0) {
	if (lastEventType === 'progress' || lastEventType === 'downloaded') return false;
	return msSinceLastCheck >= minGapMs;
}

// Whether an updater event reaches the renderer. A background check keeps its
// 'checking' and 'error' to itself: being offline mustn't toast every hour, and a
// failed check mustn't replace a cached 'available' and hide the pill.
function sendsUpdaterEvent(type, quiet) {
	return !(quiet && (type === 'checking' || type === 'error'));
}

module.exports = {
	backgroundCheckDue,
	freePort,
	isPrintableUrl,
	isPrintRequest,
	listenLoopback,
	LOOPBACK_HOST,
	loopbackUrl,
	normalizeNotes,
	PREFERRED_WEB_PORT,
	pickWebPort,
	resolveShellPath,
	sendsUpdaterEvent,
	waitForHealth
};
