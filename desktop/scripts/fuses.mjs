// electron-builder `afterPack` hook: flip Electron's fuses in the packaged binary.
//
// Fuses are switches compiled into the Electron binary. Their defaults leave
// debug and escape hatches open that a shipped app doesn't need, and on macOS the
// binary carries the Developer ID signature, so each hatch would let other code on
// the machine run under the app's identity:
//   - RunAsNode: ELECTRON_RUN_AS_NODE=1 turns the app into a plain Node interpreter.
//   - EnableNodeOptionsEnvironmentVariable: NODE_OPTIONS=--require injects code.
//   - EnableNodeCliInspectArguments: --inspect attaches a debugger to the main process.
//   - EnableEmbeddedAsarIntegrityValidation + OnlyLoadAppFromAsar: refuse a modified
//     or replaced app.asar. electron-builder embeds the integrity hash on macOS
//     (Info.plist ElectronAsarIntegrity) and Windows; Electron has no check on Linux.
// The other fuses keep Electron's defaults.
//
// afterPack runs before electron-builder signs the Mac app, so the Developer ID
// signature covers the flipped binary. Flipping invalidates the ad-hoc signature
// Electron ships with, which Apple Silicon needs to launch anything, so the hook
// re-applies an ad-hoc one; signed builds then replace it with the real signature.
//
// Dev runs (`make electron`, `make electron-dev`) use the unmodified Electron from
// node_modules, so --inspect and Playwright's _electron.launch still work there. On
// a packaged build, inspect the renderer with --remote-debugging-port instead (a
// Chromium switch, not a fuse).

import path from 'node:path';
import { flipFuses, FuseV1Options, FuseVersion } from '@electron/fuses';

const FUSES = {
	[FuseV1Options.RunAsNode]: false,
	[FuseV1Options.EnableNodeOptionsEnvironmentVariable]: false,
	[FuseV1Options.EnableNodeCliInspectArguments]: false,
	[FuseV1Options.EnableEmbeddedAsarIntegrityValidation]: true,
	[FuseV1Options.OnlyLoadAppFromAsar]: true
};

// The packaged Electron binary for each platform electron-builder produces.
function electronBinary({ appOutDir, electronPlatformName, packager }) {
	switch (electronPlatformName) {
		case 'darwin':
		case 'mas':
			return path.join(appOutDir, `${packager.appInfo.productFilename}.app`);
		case 'win32':
			return path.join(appOutDir, `${packager.appInfo.productFilename}.exe`);
		default:
			return path.join(appOutDir, packager.executableName);
	}
}

export default async function afterPack(context) {
	const binary = electronBinary(context);
	await flipFuses(binary, {
		version: FuseVersion.V1,
		resetAdHocDarwinSignature: context.electronPlatformName === 'darwin',
		...FUSES
	});
	console.log(`fuses: flipped ${Object.keys(FUSES).length} fuses in ${binary}`);
}
