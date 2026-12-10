// External links: send third-party http(s) URLs to the OS browser.

const { shell } = require('electron');
const { LOOPBACK_HOST } = require('./util');

// The app itself is served from the loopback host (web port) with PDFs on it
// too (api port); everything else is a third-party URL.
function isInternalUrl(target) {
	try {
		const host = new URL(target).hostname;
		return host === LOOPBACK_HOST || host === 'localhost';
	} catch {
		return false;
	}
}

// Route external http(s) links — "View original posting", links inside a job
// description, doc links in Settings — to the OS default browser instead of a
// bare Electron window. Internal localhost URLs (in-app navigation, PDF
// previews/downloads) keep their normal behavior.
function registerExternalLinks(contents) {
	contents.setWindowOpenHandler(({ url }) => {
		if (/^https?:\/\//i.test(url) && !isInternalUrl(url)) {
			shell.openExternal(url);
			return { action: 'deny' };
		}
		return { action: 'allow' };
	});
	contents.on('will-navigate', (event, url) => {
		if (/^https?:\/\//i.test(url) && !isInternalUrl(url)) {
			event.preventDefault();
			shell.openExternal(url);
		}
	});
}

module.exports = { registerExternalLinks };
