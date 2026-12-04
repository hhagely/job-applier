import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Backup, BackupState } from '$lib/api';

// Record each form's enhance callback by its action, so a test can play out
// what SvelteKit does after an action returns.
type AfterSubmit = (opts: { update: () => Promise<void> }) => Promise<void>;
type Submit = () => AfterSubmit | void;
const { submits } = vi.hoisted(() => ({ submits: new Map<string, Submit>() }));
vi.mock('$app/forms', () => ({
	enhance: (node: HTMLFormElement, submit?: Submit) => {
		if (submit) submits.set(node.getAttribute('action') ?? '', submit);
		return {};
	}
}));

import BackupCard from './BackupCard.svelte';

const good: Backup = {
	path: '/drive/job-applier-manual-20261202-120000.zip',
	filename: 'job-applier-manual-20261202-120000.zip',
	kind: 'manual',
	created_at: '2026-12-02T12:00:00+00:00',
	app_version: '0.4.4',
	size_bytes: 3 * 1024 * 1024,
	counts: { jobs: 1200, profiles: 2, resumes: 2 },
	error: null
};
const broken: Backup = {
	...good,
	path: '/drive/job-applier-manual-broken.zip',
	filename: 'job-applier-manual-broken.zip',
	counts: {},
	error: "That file isn't a job-applier backup (no manifest)."
};

const empty: Backup = {
	...good,
	path: '/drive/job-applier-manual-20261202-183317.zip',
	filename: 'job-applier-manual-20261202-183317.zip',
	counts: { jobs: 0, profiles: 1, resumes: 0 },
	size_bytes: 300 * 1024
};

function state(backups: Backup[] = [good, broken]): BackupState {
	return {
		settings: {
			folder: '/drive',
			default_folder: '/data/backups',
			frequency: 'weekly',
			keep: 5,
			last_auto_at: null
		},
		backups
	};
}

afterEach(() => {
	cleanup();
	submits.clear();
	vi.restoreAllMocks();
	delete (window as unknown as { desktop?: unknown }).desktop;
});

describe('BackupCard', () => {
	it('shows the settings and lists backups, disabling unreadable ones', () => {
		render(BackupCard, { props: { backups: state(), form: null } });

		expect(screen.getByLabelText('Backup folder')).toHaveValue('/drive');
		expect(screen.getByLabelText('Backup frequency')).toHaveValue('weekly');
		expect(screen.getByLabelText('Automatic backups to keep')).toHaveValue(5);
		expect(
			screen.getByText(/older automatic ones beyond this number are deleted/)
		).toBeInTheDocument();
		expect(screen.getByText(/1,200 jobs · 2 profiles · 2 resumes/)).toBeInTheDocument();
		expect(screen.getByText(broken.error!)).toBeInTheDocument();
		const [restoreGood, restoreBroken] = screen.getAllByRole('button', {
			name: 'Restore…'
		});
		expect(restoreGood).toBeEnabled();
		expect(restoreBroken).toBeDisabled();
	});

	it('asks before restoring, naming what gets replaced', async () => {
		render(BackupCard, { props: { backups: state(), form: null } });
		expect(screen.queryByRole('button', { name: 'Replace my data' })).not.toBeInTheDocument();

		await fireEvent.click(screen.getAllByRole('button', { name: 'Restore…' })[0]);

		expect(screen.getByRole('button', { name: 'Replace my data' })).toBeInTheDocument();
		expect(screen.getByText(/undo this by restoring that copy/)).toBeInTheDocument();
		await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
		expect(screen.queryByRole('button', { name: 'Replace my data' })).not.toBeInTheDocument();
	});

	it('flags an empty backup in the list and warns before restoring it', async () => {
		render(BackupCard, { props: { backups: state([good, empty, broken]), form: null } });

		// Only the backup with no jobs and no resumes is marked; an unreadable
		// one has no counts at all, which isn't the same as empty.
		expect(screen.getAllByText('Empty')).toHaveLength(1);
		expect(screen.getByText('Empty').closest('li')).toHaveTextContent(empty.filename);

		await fireEvent.click(screen.getAllByRole('button', { name: 'Restore…' })[1]);
		expect(screen.getByText('This backup is empty')).toBeInTheDocument();
		await fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

		await fireEvent.click(screen.getAllByRole('button', { name: 'Restore…' })[0]);
		expect(screen.queryByText('This backup is empty')).not.toBeInTheDocument();
	});

	it('warns when a checked file is empty', () => {
		render(BackupCard, {
			props: { backups: state([]), form: { restoreCandidate: empty } }
		});
		expect(screen.getByText('This backup is empty')).toBeInTheDocument();
	});

	it('opens the confirmation for a checked file', () => {
		render(BackupCard, {
			props: { backups: state([]), form: { restoreCandidate: good } }
		});
		expect(screen.getByRole('button', { name: 'Replace my data' })).toBeInTheDocument();
	});

	it('shows results and errors from the actions', () => {
		render(BackupCard, {
			props: {
				backups: state([]),
				form: { backupError: "Can't write to /nope" }
			}
		});
		expect(screen.getByText("Can't write to /nope")).toBeInTheDocument();
		expect(screen.getByText('No backups in this folder yet.')).toBeInTheDocument();
	});

	it('offers a typed path in the browser and native pickers in the desktop app', async () => {
		render(BackupCard, { props: { backups: state([]), form: null } });
		expect(screen.getByRole('button', { name: 'Check file' })).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Choose…' })).not.toBeInTheDocument();
		cleanup();

		const pickFolder = vi.fn().mockResolvedValue('/Users/me/Google Drive/backups');
		(window as unknown as { desktop: unknown }).desktop = {
			isElectron: true,
			backup: { pickFolder, pickFile: vi.fn() }
		};
		render(BackupCard, { props: { backups: state([]), form: null } });
		await fireEvent.click(await screen.findByRole('button', { name: 'Choose…' }));
		await vi.waitFor(() =>
			expect(screen.getByLabelText('Backup folder')).toHaveValue('/Users/me/Google Drive/backups')
		);
		expect(screen.getByRole('button', { name: 'Restore from a file…' })).toBeInTheDocument();
	});

	it('submits the restore on confirm, and the dialog stays closed once it finishes', async () => {
		const requestSubmit = vi
			.spyOn(HTMLFormElement.prototype, 'requestSubmit')
			.mockImplementation(() => {});
		render(BackupCard, { props: { backups: state(), form: null } });

		await fireEvent.click(screen.getAllByRole('button', { name: 'Restore…' })[0]);
		await fireEvent.click(screen.getByRole('button', { name: 'Replace my data' }));

		const restoreForm = requestSubmit.mock.contexts[0] as HTMLFormElement;
		expect(restoreForm.getAttribute('action')).toBe('?/restoreBackup');
		expect(new FormData(restoreForm).get('path')).toBe(good.path);
		expect(screen.getByRole('status')).toHaveTextContent('Restoring');

		const after = submits.get('?/restoreBackup')!() as AfterSubmit;
		await after({ update: async () => {} });
		await tick();

		expect(screen.queryByRole('button', { name: 'Replace my data' })).not.toBeInTheDocument();
		expect(screen.queryByRole('status')).not.toBeInTheDocument();
	});

	it('a file picked in the desktop app is checked before anything is restored', async () => {
		const requestSubmit = vi
			.spyOn(HTMLFormElement.prototype, 'requestSubmit')
			.mockImplementation(() => {});
		const pickFile = vi.fn().mockResolvedValue('/Volumes/USB/job-applier-manual-1.zip');
		(window as unknown as { desktop: unknown }).desktop = {
			isElectron: true,
			backup: { pickFolder: vi.fn(), pickFile }
		};
		render(BackupCard, { props: { backups: state([]), form: null } });

		await fireEvent.click(await screen.findByRole('button', { name: 'Restore from a file…' }));

		// Opens in the backup folder, then submits the path to the inspect step.
		expect(pickFile).toHaveBeenCalledWith('/drive');
		await vi.waitFor(() => expect(requestSubmit).toHaveBeenCalledTimes(1));
		const form = requestSubmit.mock.contexts[0] as HTMLFormElement;
		expect(form.getAttribute('action')).toBe('?/inspectBackup');
		expect(new FormData(form).get('path')).toBe('/Volumes/USB/job-applier-manual-1.zip');
	});

	it('cancelling the desktop file picker submits nothing', async () => {
		const requestSubmit = vi
			.spyOn(HTMLFormElement.prototype, 'requestSubmit')
			.mockImplementation(() => {});
		(window as unknown as { desktop: unknown }).desktop = {
			isElectron: true,
			backup: { pickFolder: vi.fn(), pickFile: vi.fn().mockResolvedValue(null) }
		};
		render(BackupCard, { props: { backups: state([]), form: null } });

		await fireEvent.click(await screen.findByRole('button', { name: 'Restore from a file…' }));
		await tick();

		expect(requestSubmit).not.toHaveBeenCalled();
		expect(screen.getByLabelText('Backup file to restore')).toHaveValue('');
	});

	it('says so when the backup state could not be read', () => {
		render(BackupCard, { props: { backups: null, form: null } });
		expect(screen.getByText(/Couldn't read the backup settings/)).toBeInTheDocument();
	});
});
