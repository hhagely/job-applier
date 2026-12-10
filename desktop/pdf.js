// The PDF print service: a loopback HTTP endpoint the backend posts draft URLs to
// (JOB_APPLIER_PDF_SERVICE), printed with Electron's printToPDF in an offscreen
// window, so the packaged app ships no Playwright.

const { BrowserWindow, session } = require('electron');
const http = require('node:http');
const { freePort } = require('./util');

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

async function startPdfService() {
	configurePrintSession();
	const port = await freePort();
	pdfServer = http.createServer((req, res) => {
		if (req.method !== 'POST' || req.url !== '/print') {
			res.statusCode = 404;
			return res.end();
		}
		let body = '';
		req.on('data', (c) => (body += c));
		req.on('end', async () => {
			try {
				const { url } = JSON.parse(body || '{}');
				const pdf = await printUrlToPdf(url);
				res.setHeader('content-type', 'application/pdf');
				res.end(pdf);
			} catch (err) {
				res.statusCode = 500;
				res.end(String(err));
			}
		});
	});
	await new Promise((resolve) => pdfServer.listen(port, '127.0.0.1', resolve));
	return `http://127.0.0.1:${port}`;
}

function stopPdfService() {
	pdfServer?.close();
}

module.exports = { startPdfService, stopPdfService };
