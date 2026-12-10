// The PDF print service: a loopback HTTP endpoint the backend posts draft URLs to
// (JOB_APPLIER_PDF_SERVICE), printed with Electron's printToPDF in an offscreen
// window, so the packaged app ships no Playwright.

const { BrowserWindow, session } = require('electron');
const http = require('node:http');
const crypto = require('node:crypto');
const { freePort, isPrintableUrl, isPrintRequest, listenLoopback, loopbackUrl } = require('./util');

let pdfServer = null;

// Draft PDFs print from trusted local HTML (inline CSS, no subresources), but the
// draft text itself is derived from an untrusted job description. A prompt-injected
// draft could embed an <img>/<link> at an attacker URL to exfiltrate the resume's PII
// when the page renders. Print in an isolated session that cancels every request other
// than the top-document navigation, so no such subresource is ever fetched. Mirrors the
// Playwright guard in src/job_applier/pdf.py. JS is disabled too (the HTML needs none).
//
// The no-filter onBeforeRequest(listener) form is load-bearing: Electron 35 changed
// WebRequestFilter so `urls: []` no longer means "all URLs" (it needs an explicit
// <all_urls>). Passing no filter at all still means every request, so do NOT "tidy"
// this by adding a filter object — an empty one would silently stop intercepting
// subresources and reopen the exfil channel. Re-verified against Electron 43 /
// Chromium 150 by printing a page with <img>/<link>/background-image at a canary
// host: zero requests reached it, while the same page without this guard fetched
// all three.
const PRINT_PARTITION = 'print-isolated';

function configurePrintSession() {
	const printSession = session.fromPartition(PRINT_PARTITION);
	printSession.webRequest.onBeforeRequest((details, callback) => {
		callback({ cancel: details.resourceType !== 'mainFrame' });
	});
	return printSession;
}

// Note for anyone reproducing this in a standalone script: printToPDF spawns a
// short-lived BrowserWindow, and on the default (no handler) behavior Electron
// quits once the last window closes. In the app that never bites because the main
// window outlives every print window, but a harness with no main window will see
// its FIRST print succeed and every later one fail with ERR_FAILED (-2) as the app
// tears down. Add a no-op window-all-closed handler there; it is not an
// Electron-version regression.
async function printUrlToPdf(url) {
	const win = new BrowserWindow({
		show: false,
		webPreferences: {
			offscreen: true,
			javascript: false,
			partition: PRINT_PARTITION,
			contextIsolation: true,
			nodeIntegration: false
		}
	});
	try {
		await win.loadURL(url);
		return await win.webContents.printToPDF({
			printBackground: true,
			preferCSSPageSize: true
		});
	} finally {
		win.destroy();
	}
}

// The service lives under a random per-launch path, and the base URL handed to
// the backend (JOB_APPLIER_PDF_SERVICE) includes it, so only the backend we spawn
// knows where to post. pdf.py appends "/print" to that base unchanged.
async function startPdfService() {
	configurePrintSession();
	const port = await freePort();
	const secret = crypto.randomBytes(16).toString('hex');
	const printPath = `/${secret}/print`;
	pdfServer = http.createServer((req, res) => {
		if (!isPrintRequest(req, printPath)) {
			res.statusCode = 404;
			return res.end();
		}
		let body = '';
		req.on('data', (c) => (body += c));
		req.on('end', async () => {
			try {
				const { url } = JSON.parse(body || '{}');
				if (!isPrintableUrl(url)) {
					res.statusCode = 400;
					return res.end('not a draft print URL');
				}
				const pdf = await printUrlToPdf(url);
				res.setHeader('content-type', 'application/pdf');
				res.end(pdf);
			} catch (err) {
				res.statusCode = 500;
				res.end(String(err));
			}
		});
	});
	await listenLoopback(pdfServer, port);
	return `${loopbackUrl(port)}/${secret}`;
}

function stopPdfService() {
	pdfServer?.close();
}

module.exports = { startPdfService, stopPdfService };
