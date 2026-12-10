// Window controls and the Settings -> Backups pickers, invoked from the renderer
// over IPC (see preload.js). The updater's IPC lives in updater.js.

const { BrowserWindow, dialog, ipcMain } = require('electron');

// Window controls invoked from the custom titlebar. Toggle maximize so the
// titlebar's maximize button also restores.
function registerWindowIpc() {
	ipcMain.on('window:minimize', (e) => BrowserWindow.fromWebContents(e.sender)?.minimize());
	ipcMain.on('window:maximize', (e) => {
		const win = BrowserWindow.fromWebContents(e.sender);
		if (!win) return;
		if (win.isMaximized()) win.unmaximize();
		else win.maximize();
	});
	ipcMain.on('window:close', (e) => BrowserWindow.fromWebContents(e.sender)?.close());
}

// Native pickers for Settings -> Backups. They return a path (or null when
// cancelled); the renderer posts it to a form action and the backend reads or
// writes that path itself, so a backup never travels through the web server.
async function pickPath(e, defaultPath, options) {
	const win = BrowserWindow.fromWebContents(e.sender);
	const result = await dialog.showOpenDialog(win, {
		...options,
		defaultPath: typeof defaultPath === 'string' ? defaultPath : undefined
	});
	return result.canceled ? null : (result.filePaths[0] ?? null);
}

function registerBackupIpc() {
	ipcMain.handle('backup:pickFolder', (e, defaultPath) =>
		pickPath(e, defaultPath, {
			title: 'Choose a backup folder',
			properties: ['openDirectory', 'createDirectory']
		})
	);
	ipcMain.handle('backup:pickFile', (e, defaultPath) =>
		pickPath(e, defaultPath, {
			title: 'Restore from a backup',
			properties: ['openFile'],
			filters: [{ name: 'job-applier backup', extensions: ['zip'] }]
		})
	);
}

module.exports = { registerWindowIpc, registerBackupIpc };
