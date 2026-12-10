// Tests for util.js's loopback helpers. Plain Node (`node --test`), no Electron:
// util.js keeps no Electron state, so it loads here as it does in the shell.

const assert = require('node:assert/strict');
const net = require('node:net');
const { test } = require('node:test');
const { freePort, listenLoopback, LOOPBACK_HOST, loopbackUrl } = require('./util');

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
