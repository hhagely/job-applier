import {
	api,
	BACKUP_KEEP_MAX,
	BACKUP_KEEP_MIN,
	errorReason,
	GHOSTED_DAYS_MAX,
	GHOSTED_DAYS_MIN,
	type BackupFrequency,
	type BackupState
} from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
import { DEFAULT_GHOSTED_AFTER_DAYS } from '$lib/jobFilters';
import { fail } from '@sveltejs/kit';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ fetch }) => {
	const base = serverApiBase();
	const ai = await api.getProviders(fetch, base);
	// Same treatment as the version below: a preferences read that fails should
	// cost you that one card's stored value, not the whole Settings page.
	const prefs = await api
		.getPreferences(fetch, base)
		.catch(() => ({ ghosted_after_days: DEFAULT_GHOSTED_AFTER_DAYS }));
	// Running version for the About card. In the desktop shell the pill/popover use
	// window.desktop.version; this backs the same value in a plain browser.
	let version: string | null = null;
	try {
		version = (await api.getVersion(fetch, base)).version;
	} catch {
		version = null;
	}
	// Same again: an unreadable backup folder costs the Backups card, not the page.
	let backups: BackupState | null = null;
	try {
		backups = await api.getBackups(fetch, base);
	} catch {
		backups = null;
	}
	return { ai, prefs, version, backups };
};

const FREQUENCIES: BackupFrequency[] = ['off', 'daily', 'weekly'];

/** The backup file path posted by a form, or null when it's missing. */
function postedPath(form: FormData): string | null {
	const path = String(form.get('path') ?? '').trim();
	return path || null;
}

export const actions: Actions = {
	select: async ({ request, fetch }) => {
		const form = await request.formData();
		const name = String(form.get('name') ?? '');
		const model = (form.get('model') as string | null)?.trim() || undefined;
		// Present-but-blank ("") clears the override; absent (null) leaves it untouched.
		const scoringRaw = form.get('scoring_model');
		const scoringModel = scoringRaw === null ? undefined : String(scoringRaw).trim();
		if (!name) return fail(400, { error: 'pick a provider' });
		try {
			const ai = await api.selectProvider(fetch, serverApiBase(), name, model, scoringModel);
			return { ok: true, ai, message: `Selected ${name}.` };
		} catch (e) {
			return fail(422, { error: errorReason(e) });
		}
	},

	// One-click recovery from a scoring model the CLI won't accept. The dropdown's
	// "Default" option does the same thing, but only if you know that — this is the
	// action the failure message can point at by name.
	resetScoringModel: async ({ request, fetch }) => {
		const form = await request.formData();
		const name = String(form.get('name') ?? '');
		if (!name) return fail(400, { error: 'pick a provider' });
		try {
			const ai = await api.selectProvider(fetch, serverApiBase(), name, undefined, '');
			return { ok: true, ai, message: 'Scoring model reset to the provider default.' };
		} catch (e) {
			return fail(422, { error: errorReason(e) });
		}
	},

	// Distinct `prefsError` / `prefsMessage` keys rather than the shared
	// `error` / `message`: those are rendered inside the AI provider card, so
	// reusing them would report a saved follow-up setting under the wrong heading.
	savePreferences: async ({ request, fetch }) => {
		const form = await request.formData();
		const days = Number(form.get('ghosted_after_days'));
		if (!Number.isInteger(days) || days < GHOSTED_DAYS_MIN || days > GHOSTED_DAYS_MAX) {
			return fail(400, {
				prefsError: `Enter a whole number of days between ${GHOSTED_DAYS_MIN} and ${GHOSTED_DAYS_MAX}.`
			});
		}
		try {
			const prefs = await api.setPreferences(fetch, serverApiBase(), {
				ghosted_after_days: days
			});
			return {
				ok: true,
				prefs,
				prefsMessage: `Applications are offered up as ghosted after ${prefs.ghosted_after_days} days.`
			};
		} catch (e) {
			return fail(422, { prefsError: errorReason(e) });
		}
	},

	// The Backups card keeps its own `backup*` keys for the same reason as prefs.
	saveBackupSettings: async ({ request, fetch }) => {
		const form = await request.formData();
		const keep = Number(form.get('keep'));
		const frequency = String(form.get('frequency') ?? '') as BackupFrequency;
		if (!Number.isInteger(keep) || keep < BACKUP_KEEP_MIN || keep > BACKUP_KEEP_MAX) {
			return fail(400, {
				backupError: `Keep between ${BACKUP_KEEP_MIN} and ${BACKUP_KEEP_MAX} automatic backups.`
			});
		}
		if (!FREQUENCIES.includes(frequency)) {
			return fail(400, { backupError: 'Pick how often to back up automatically.' });
		}
		try {
			const settings = await api.setBackupSettings(fetch, serverApiBase(), {
				folder: String(form.get('folder') ?? ''),
				frequency,
				keep
			});
			return { ok: true, backupMessage: `Backups go to ${settings.folder}.` };
		} catch (e) {
			return fail(422, { backupError: errorReason(e) });
		}
	},

	backupNow: async ({ fetch }) => {
		try {
			const made = await api.createBackup(fetch, serverApiBase());
			return { ok: true, backupMessage: `Backed up to ${made.path}.` };
		} catch (e) {
			return fail(422, { backupError: errorReason(e) });
		}
	},

	// Step one of a restore: check the file and describe it, so the confirmation
	// can say what's about to replace your data. Nothing changes here.
	inspectBackup: async ({ request, fetch }) => {
		const path = postedPath(await request.formData());
		if (!path) return fail(400, { backupError: 'Choose a backup file to restore.' });
		try {
			const candidate = await api.inspectBackup(fetch, serverApiBase(), path);
			return { ok: true, restoreCandidate: candidate };
		} catch (e) {
			return fail(422, { backupError: errorReason(e) });
		}
	},

	restoreBackup: async ({ request, fetch }) => {
		const path = postedPath(await request.formData());
		if (!path) return fail(400, { backupError: 'Choose a backup file to restore.' });
		try {
			const result = await api.restoreBackup(fetch, serverApiBase(), path);
			const safety = result.safety_backup
				? ` Your previous data was saved to ${result.safety_backup.path}.`
				: '';
			return { ok: true, backupMessage: `Restored ${result.restored.filename}.${safety}` };
		} catch (e) {
			return fail(422, { backupError: errorReason(e) });
		}
	},

	test: async ({ request, fetch }) => {
		const form = await request.formData();
		const prompt = (form.get('prompt') as string | null)?.trim() || undefined;
		try {
			const test = await api.testProvider(fetch, serverApiBase(), prompt);
			return { ok: true, test };
		} catch (e) {
			return fail(400, { error: errorReason(e) });
		}
	}
};
