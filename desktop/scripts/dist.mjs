// `npm run dist`: run electron-builder, deciding up front whether a Mac build gets
// signed.
//
// With identity auto-discovery on, electron-builder looks for a "Developer ID
// Application" identity and, when there isn't one, falls back to any identity
// whose name doesn't start with one of its known prefixes. An "Apple Development"
// cert matches that fallback, so a contributor with only a development cert would
// get an app signed for local testing that then fails notarization. Sign only when
// there's a real Developer ID in the keychain or a certificate passed via CSC_LINK
// (CI); otherwise build unsigned so `make dist` works for anyone.
//
// Extra args are passed through to electron-builder (e.g. `--publish never`).

import { execFileSync, spawnSync } from 'node:child_process';

function hasDeveloperId() {
	try {
		const out = execFileSync('/usr/bin/security', ['find-identity', '-v', '-p', 'codesigning'], {
			encoding: 'utf8'
		});
		return out.includes('"Developer ID Application:');
	} catch {
		return false;
	}
}

const env = { ...process.env };
const args = process.argv.slice(2);
if (process.platform === 'darwin' && !env.CSC_LINK && !env.CSC_NAME && !hasDeveloperId()) {
	env.CSC_IDENTITY_AUTO_DISCOVERY = 'false';
	// The dmg signer ignores CSC_IDENTITY_AUTO_DISCOVERY and falls back to any
	// "Mac Developer" identity, so turn it off explicitly too.
	args.push('-c.dmg.sign=false');
	console.warn(
		'dist: no "Developer ID Application" identity or CSC_LINK found; building an unsigned Mac app.'
	);
}

const result = spawnSync('npx', ['electron-builder', ...args], {
	stdio: 'inherit',
	env,
	shell: process.platform === 'win32'
});
process.exit(result.status ?? 1);
