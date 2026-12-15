// Tests for update-policy.js: the updater's release-notes parsing and background
// check rules. Plain Node (`node --test`), no Electron.

const assert = require('node:assert/strict');
const { test } = require('node:test');
const { backgroundCheckDue, normalizeNotes, sendsUpdaterEvent } = require('./update-policy');

test('normalizeNotes keeps only the list items of the release HTML', () => {
	const html =
		'<h3>New</h3>\n<ul>\n<li>Application details tab</li>\n<li>Search has <strong>tabs</strong></li>\n</ul>\n' +
		'<h3>Fixed</h3>\n<ul>\n<li>Dates don&#39;t shift &amp; stay put</li>\n</ul>\n' +
		'<p>Download the installer for your system below.</p>';
	assert.deepEqual(normalizeNotes(html), [
		'Application details tab',
		'Search has tabs',
		"Dates don't shift & stay put"
	]);
});

test('normalizeNotes falls back to non-heading lines when there is no list', () => {
	assert.deepEqual(normalizeNotes('<h2>Changes</h2><p>One fix.</p><p>Another.</p>'), ['One fix.', 'Another.']);
	assert.deepEqual(normalizeNotes('plain line\n\nsecond'), ['plain line', 'second']);
});

test('normalizeNotes flattens the fullChangelog array form and tolerates empties', () => {
	assert.deepEqual(normalizeNotes([{ version: '1', note: '<ul><li>A</li></ul>' }, null, { note: '' }]), ['A']);
	assert.deepEqual(normalizeNotes(null), []);
});

test('backgroundCheckDue skips once an update is downloading or downloaded', () => {
	for (const type of ['progress', 'downloaded']) assert.equal(backgroundCheckDue({ lastEventType: type, msSinceLastCheck: 1e12 }), false);
	for (const type of ['idle', 'available', 'not-available', 'error', 'checking']) {
		assert.equal(backgroundCheckDue({ lastEventType: type, msSinceLastCheck: 0 }), true);
	}
});

test('backgroundCheckDue waits out the minimum gap (the wake-from-sleep case)', () => {
	const hour = 60 * 60 * 1000;
	assert.equal(backgroundCheckDue({ lastEventType: 'available', msSinceLastCheck: hour - 1, minGapMs: hour }), false);
	assert.equal(backgroundCheckDue({ lastEventType: 'available', msSinceLastCheck: hour, minGapMs: hour }), true);
});

test('sendsUpdaterEvent hides only a quiet check\'s checking and error events', () => {
	assert.equal(sendsUpdaterEvent('checking', true), false);
	assert.equal(sendsUpdaterEvent('error', true), false);
	for (const type of ['available', 'not-available', 'progress', 'downloaded']) {
		assert.equal(sendsUpdaterEvent(type, true), true);
	}
	assert.equal(sendsUpdaterEvent('checking', false), true);
	assert.equal(sendsUpdaterEvent('error', false), true);
});

test('normalizeNotes decodes hex and any-case named entities, and leaves unknown ones', () => {
	assert.deepEqual(normalizeNotes('<ul><li>it&#x27;s &AMP; &bogus; ok</li></ul>'), ["it's & &bogus; ok"]);
});

test('normalizeNotes leaves a numeric entity past the last code point as written', () => {
	assert.deepEqual(normalizeNotes('<ul><li>a &#99999999; b &#x110000;</li></ul>'), ['a &#99999999; b &#x110000;']);
});

test('backgroundCheckDue waits while a check or download the user started is in flight', () => {
	assert.equal(backgroundCheckDue({ lastEventType: 'available', msSinceLastCheck: 1e12, busy: true }), false);
});
