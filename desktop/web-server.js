// The SvelteKit adapter-node handler, served in-process on Electron's Node.

const http = require('node:http');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { isDev, repoRoot } = require('./paths');
const { listenLoopback, loopbackUrl } = require('./util');

let webServer = null;

async function startWebServer(webPort, apiBase) {
	// adapter-node reads these at import time / per request.
	process.env.JOB_APPLIER_API_BASE = apiBase;
	// Must match the URL main.js loads (both come from loopbackUrl), or SvelteKit's
	// CSRF check rejects every form action.
	process.env.ORIGIN = loopbackUrl(webPort);
	process.env.PORT = String(webPort);
	// adapter-node rejects request bodies over 512K by default, which 413s any
	// resume PDF bigger than that before the upload action runs. Keep this above
	// `max_resume_bytes` in config.py (10 MiB) plus room for multipart overhead,
	// so the backend's own size check is the one that speaks.
	process.env.BODY_SIZE_LIMIT ||= '12M';

	const handlerPath = isDev
		? path.join(repoRoot, 'web', 'build', 'handler.js')
		: path.join(process.resourcesPath, 'web', 'handler.js');
	const { handler } = await import(pathToFileURL(handlerPath).href);

	webServer = http.createServer((req, res) =>
		handler(req, res, () => {
			res.statusCode = 404;
			res.end('Not found');
		})
	);
	await listenLoopback(webServer, webPort);
}

function stopWebServer() {
	webServer?.close();
}

module.exports = { startWebServer, stopWebServer };
