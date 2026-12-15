// Tests for util.js's loopback helpers. Plain Node (`node --test`), no Electron:
// util.js keeps no Electron state, so it loads here as it does in the shell.

const assert = require('node:assert/strict');
const net = require('node:net');
const { test } = require('node:test');
const {
	backgroundCheckDue,
	freePort,
	isPrintableUrl,
	isPrintRequest,
	listenLoopback,
	LOOPBACK_HOST,
	loopbackUrl,
	normalizeNotes,
	sendsUpdaterEvent
} = require('./util');

function close(server) {
	return new Promise((resolve) => server.close(resolve));
}

test('loopbackUrl builds an http URL on the loopback host', () => {
	assert.equal(loopbackUrl(1234), `http://${LOOPBACK_HOST}:1234`);
});

test('listenLoopback binds the loopback host and drops its error listener', async () => {
	const server = net.createServer();
	const port = await freePort();
	await listenLoopback(server, port);
	try {
		assert.deepEqual(
			{ address: server.address().address, port: server.address().port },
			{ address: LOOPBACK_HOST, port }
		);
		assert.equal(server.listenerCount('error'), 0);
	} finally {
		await close(server);
	}
});

test('listenLoopback rejects when the port is taken', async () => {
	const holder = net.createServer();
	const port = await freePort();
	await listenLoopback(holder, port);
	try {
		await assert.rejects(listenLoopback(net.createServer(), port), { code: 'EADDRINUSE' });
	} finally {
		await close(holder);
	}
});

test('isPrintableUrl accepts only the backend draft print pages on loopback', () => {
	const ok = `${loopbackUrl(5000)}/api/jobs/12/draft/resume/print.html?profile_id=1`;
	assert.equal(isPrintableUrl(ok), true);
	assert.equal(isPrintableUrl(`${loopbackUrl(5000)}/api/jobs/12/draft/cover_letter/print.html`), true);
	for (const bad of [
		'https://attacker.example/api/jobs/1/draft/resume/print.html',
		'http://localhost:5000/api/jobs/1/draft/resume/print.html',
		'file:///etc/passwd',
		`${loopbackUrl(5000)}/api/resume/current/pdf`,
		`${loopbackUrl(5000)}/api/jobs/1/draft/resume/print.html/../../x`,
		'not a url',
		undefined
	]) {
		assert.equal(isPrintableUrl(bad), false, String(bad));
	}
});

test('isPrintRequest needs POST, the secret path, and a JSON body', () => {
	const req = (over = {}) => ({
		method: 'POST',
		url: '/s3cret/print',
		headers: { 'content-type': 'application/json; charset=utf-8' },
		...over
	});
	assert.equal(isPrintRequest(req(), '/s3cret/print'), true);
	assert.equal(isPrintRequest(req({ url: '/print' }), '/s3cret/print'), false);
	assert.equal(isPrintRequest(req({ method: 'GET' }), '/s3cret/print'), false);
	assert.equal(
		isPrintRequest(req({ headers: { 'content-type': 'text/plain' } }), '/s3cret/print'),
		false
	);
	assert.equal(isPrintRequest(req({ headers: {} }), '/s3cret/print'), false);
});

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
	for (const type of ['progress', 'downloaded']) assert.equal(backgroundCheckDue(type, 1e12), false);
	for (const type of ['idle', 'available', 'not-available', 'error', 'checking']) {
		assert.equal(backgroundCheckDue(type, 0), true);
	}
});

test('backgroundCheckDue waits out the minimum gap (the wake-from-sleep case)', () => {
	const hour = 60 * 60 * 1000;
	assert.equal(backgroundCheckDue('available', hour - 1, hour), false);
	assert.equal(backgroundCheckDue('available', hour, hour), true);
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
