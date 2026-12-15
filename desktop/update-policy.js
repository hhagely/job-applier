// The auto-updater's pure decisions, kept free of Electron so `node --test` covers
// them: turning a release's notes into the popover's "What's new" list, and when a
// background check runs and what it may tell the renderer. updater.js does the
// wiring.

const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ' };
const MAX_CODE_POINT = 0x10ffff;

// Decode the HTML entities GitHub's rendered release text carries ("don&#39;t",
// "it&#x27;s"). One that isn't a real character is left as written: this runs in
// the main process's update listeners, where a throw would keep the pill hidden.
function decodeEntities(s) {
	return s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
		if (e[0] === '#') {
			const hex = e[1] === 'x' || e[1] === 'X';
			const code = hex ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
			return Number.isFinite(code) && code <= MAX_CODE_POINT ? String.fromCodePoint(code) : m;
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

// Whether a background update check should run now. Not while a check or download
// the user started is in flight (`busy`): electron-updater would hand the
// background check the same promise, and its quiet mode would swallow the user's
// error. Not once an update is downloading or downloaded (the next step is install,
// and a newer release is offered after that restart). And not until `minGapMs` has
// passed since the last check: the hourly timer passes 0, wake-from-sleep passes
// the interval.
function backgroundCheckDue({ lastEventType, msSinceLastCheck, minGapMs = 0, busy = false }) {
	if (busy) return false;
	if (lastEventType === 'progress' || lastEventType === 'downloaded') return false;
	return msSinceLastCheck >= minGapMs;
}

// Whether an updater event reaches the renderer. A background check keeps its
// 'checking' and 'error' to itself: being offline mustn't toast every hour, and a
// failed check mustn't replace a cached 'available' and hide the pill.
function sendsUpdaterEvent(type, quiet) {
	return !(quiet && (type === 'checking' || type === 'error'));
}

module.exports = { backgroundCheckDue, normalizeNotes, sendsUpdaterEvent };
