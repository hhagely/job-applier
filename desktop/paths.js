// Where the shell runs from: dev (source checkout) or packaged. Kept apart from
// util.js because it reads Electron's `app`, and util.js stays plain Node.

const { app } = require('electron');
const path = require('node:path');

const isDev = !app.isPackaged;
const repoRoot = path.join(__dirname, '..');

module.exports = { isDev, repoRoot };
