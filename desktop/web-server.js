// The SvelteKit adapter-node handler, served in-process on Electron's Node.

const { app } = require('electron');
const http = require('node:http');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const isDev = !app.isPackaged;
const repoRoot = path.join(__dirname, '..');

let webServer = null;

async function startWebServer(webPort, apiBase) {
	// adapter-node reads these at import time / per request.
	process.env.JOB_APPLIER_API_BASE = apiBase;
	process.env.ORIGIN = `http://127.0.0.1:${webPort}`;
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
	await new Promise((resolve) => webServer.listen(webPort, '127.0.0.1', resolve));
}

function stopWebServer() {
	webServer?.close();
}

module.exports = { startWebServer, stopWebServer };
