<script lang="ts">
	// Settings -> Backups. Every mutation is a form action on /settings; the
	// desktop shell only contributes native pickers that fill in a path, and the
	// plain-browser (dev) fallback is typing that path.
	import { enhance } from '$app/forms';
	import { onMount } from 'svelte';
	import {
		BACKUP_FREQUENCIES,
		BACKUP_KEEP_MAX,
		BACKUP_KEEP_MIN,
		type Backup,
		type BackupFrequency,
		type BackupState
	} from '$lib/api';
	import ConfirmDialog from '$lib/ConfirmDialog.svelte';
	import { parseApiDate } from '$lib/date';
	import { desktop, type DesktopBridge } from '$lib/desktop';

	let {
		backups,
		form
	}: {
		backups: BackupState | null;
		form: { backupError?: string; backupMessage?: string; restoreCandidate?: Backup } | null;
	} = $props();

	const FREQUENCY_LABEL: Record<BackupFrequency, string> = {
		off: 'Off',
		daily: 'Daily',
		weekly: 'Weekly'
	};
	const KIND_LABEL: Record<Backup['kind'], string> = {
		manual: 'Manual',
		auto: 'Automatic',
		'pre-restore': 'Before restore'
	};

	let pickers = $state<DesktopBridge['backup'] | null>(null);
	onMount(() => {
		pickers = desktop()?.backup ?? null;
	});

	let folderInput = $state<HTMLInputElement | null>(null);
	let fileInput = $state<HTMLInputElement | null>(null);
	let inspectForm = $state<HTMLFormElement | null>(null);
	let restoreForm = $state<HTMLFormElement | null>(null);

	let backingUp = $state(false);
	let restoring = $state(false);
	let pending = $state<Backup | null>(null);

	// A checked file comes back from ?/inspectBackup; that's the cue to confirm.
	$effect(() => {
		if (form?.restoreCandidate) pending = form.restoreCandidate;
	});

	async function chooseFolder() {
		const picked = await pickers?.pickFolder(folderInput?.value || undefined);
		if (picked && folderInput) folderInput.value = picked;
	}

	async function chooseFile() {
		const picked = await pickers?.pickFile(backups?.settings.folder);
		if (picked && fileInput) {
			fileInput.value = picked;
			inspectForm?.requestSubmit();
		}
	}

	function confirmRestore() {
		restoring = true;
		restoreForm?.requestSubmit();
	}

	function when(iso: string | null): string {
		if (!iso) return 'Unknown date';
		const d = parseApiDate(iso);
		return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
	}

	function size(bytes: number): string {
		if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
		return `${Math.max(1, Math.round(bytes / 1024))} KB`;
	}

	function contents(b: Backup): string {
		const parts: string[] = [];
		const c = b.counts;
		if (c.jobs !== undefined) parts.push(`${c.jobs.toLocaleString()} jobs`);
		if (c.profiles !== undefined) parts.push(`${c.profiles} profile${c.profiles === 1 ? '' : 's'}`);
		if (c.resumes !== undefined) parts.push(`${c.resumes} resume${c.resumes === 1 ? '' : 's'}`);
		return parts.join(' · ');
	}

	// A backup of a fresh install (no jobs, no resumes) restores nothing worth
	// having, and looks like any other row, so it's flagged before it's picked by
	// mistake. Only counts the manifest states: a missing count isn't zero.
	function isEmpty(b: Backup): boolean {
		return b.counts.jobs === 0 && (b.counts.resumes ?? 0) === 0;
	}
</script>

<div class="card">
	<div class="card-h"><h2>Backups</h2></div>
	<div class="card-b">
		{#if !backups}
			<p class="err-text">Couldn't read the backup settings. Reload the page to try again.</p>
		{:else}
			<form method="POST" action="?/saveBackupSettings" use:enhance>
				<div class="set-row">
					<div class="sr-main">
						<div class="sr-t">Backup folder</div>
						<div class="sr-d">
							Each backup is one .zip holding your jobs, statuses, scores, resumes, and drafts for
							every profile. Pick a Google Drive, iCloud Drive, or Dropbox folder to keep copies off
							this computer; the sync app uploads them for you.
						</div>
					</div>
				</div>
				<div class="folder-row">
					<input
						class="input mono"
						type="text"
						name="folder"
						value={backups.settings.folder}
						placeholder={backups.settings.default_folder}
						bind:this={folderInput}
						aria-label="Backup folder"
					/>
					{#if pickers}
						<button type="button" class="btn sm" onclick={chooseFolder}>Choose…</button>
					{/if}
				</div>
				<div class="set-row">
					<div class="sr-main">
						<div class="sr-t">Back up automatically</div>
						<div class="sr-d">
							Checked when the app starts.
							{#if backups.settings.last_auto_at}Last automatic backup: {when(backups.settings.last_auto_at)}.{/if}
						</div>
					</div>
					<select
						class="input freq"
						name="frequency"
						value={backups.settings.frequency}
						aria-label="Backup frequency"
					>
						{#each BACKUP_FREQUENCIES as f (f)}
							<option value={f}>{FREQUENCY_LABEL[f]}</option>
						{/each}
					</select>
				</div>
				<div class="set-row">
					<div class="sr-main">
						<div class="sr-t">Automatic backups to keep</div>
						<div class="sr-d">
							After each automatic backup, older automatic ones beyond this number are deleted.
							Backups you make with <strong>Back up now</strong>, and the copy saved before a
							restore, are never deleted.
						</div>
					</div>
					<div class="keep-ctl">
						<input
							class="input keep"
							type="number"
							name="keep"
							value={backups.settings.keep}
							min={BACKUP_KEEP_MIN}
							max={BACKUP_KEEP_MAX}
							step="1"
							aria-label="Automatic backups to keep"
						/>
						<span class="unit">backups</span>
					</div>
				</div>
				<button type="submit" class="btn primary" style="margin-top:12px">Save</button>
			</form>

			<div class="set-row" style="margin-top:14px">
				<div class="sr-main">
					<div class="sr-t">Back up now</div>
					<div class="sr-d">Safe to run while a scrape or scoring run is going.</div>
				</div>
				<form
					method="POST"
					action="?/backupNow"
					use:enhance={() => {
						backingUp = true;
						return async ({ update }) => {
							await update();
							backingUp = false;
						};
					}}
				>
					<button type="submit" class="btn sm" disabled={backingUp}>
						{backingUp ? 'Backing up…' : 'Back up now'}
					</button>
				</form>
			</div>

			{#if form?.backupError}<p class="err-text" style="margin-top:10px">{form.backupError}</p>{/if}
			{#if form?.backupMessage}<p class="banner info" style="margin-top:10px">{form.backupMessage}</p>{/if}

			<div class="sr-t" style="margin-top:18px">Restore</div>
			<div class="sr-d">
				Restoring replaces all of this computer's data with the backup. A copy of the current data is
				saved to the backup folder first.
			</div>

			{#if backups.backups.length}
				<ul class="backups">
					{#each backups.backups as b (b.path)}
						<li>
							<div class="b-main">
								<div class="b-t">
									{when(b.created_at)}
									<span class="pill">{KIND_LABEL[b.kind]}</span>
									{#if !b.error && isEmpty(b)}<span class="pill empty">Empty</span>{/if}
								</div>
								<div class="sr-d mono">
									{b.filename} · {size(b.size_bytes)}{#if !b.error && contents(b)}
										· {contents(b)}{/if}
								</div>
								{#if b.error}<div class="err-text">{b.error}</div>{/if}
							</div>
							<button
								type="button"
								class="btn sm"
								disabled={Boolean(b.error) || restoring}
								onclick={() => (pending = b)}>Restore…</button
							>
						</li>
					{/each}
				</ul>
			{:else}
				<p class="sr-d" style="margin-top:8px">No backups in this folder yet.</p>
			{/if}

			<form method="POST" action="?/inspectBackup" use:enhance bind:this={inspectForm} class="folder-row">
				<input
					class="input mono"
					type="text"
					name="path"
					placeholder="Path to a job-applier backup .zip"
					bind:this={fileInput}
					aria-label="Backup file to restore"
				/>
				{#if pickers}
					<button type="button" class="btn sm" onclick={chooseFile}>Restore from a file…</button>
				{:else}
					<button type="submit" class="btn sm">Check file</button>
				{/if}
			</form>
		{/if}
	</div>
</div>

<form
	method="POST"
	action="?/restoreBackup"
	bind:this={restoreForm}
	hidden
	use:enhance={() => {
		return async ({ update }) => {
			await update();
			// Done either way: clear the candidate so the dialog doesn't reopen
			// over the result (a second confirm would restore it again).
			restoring = false;
			pending = null;
		};
	}}
>
	<input type="hidden" name="path" value={pending?.path ?? ''} />
</form>

<ConfirmDialog
	open={pending !== null && !restoring}
	title="Replace your data with this backup?"
	confirmLabel="Replace my data"
	danger
	onConfirm={() => {
		confirmRestore();
	}}
	onCancel={() => (pending = null)}
>
	{#if pending}
		<p>
			Everything on this computer (jobs, statuses, scores, resumes, and drafts for every profile)
			will be replaced with the backup from <strong>{when(pending.created_at)}</strong>{#if pending.app_version}{' '}(job-applier {pending.app_version}){/if}{#if contents(pending)}: {contents(pending)}{/if}.
		</p>
		{#if isEmpty(pending)}
			<p class="empty-warn">
				<strong>This backup is empty</strong>: it has no jobs and no resumes, so restoring it leaves
				you with a blank app. Check that you picked the right file.
			</p>
		{/if}
		<p>Your current data is saved to the backup folder first, so you can undo this by restoring that copy.</p>
	{/if}
</ConfirmDialog>

{#if restoring}
	<p class="banner info" role="status">Restoring… this can take a moment.</p>
{/if}

<style>
	.folder-row {
		display: flex;
		gap: 8px;
		align-items: center;
		margin-top: 10px;
	}
	.folder-row .input {
		flex: 1;
		min-width: 0;
	}
	.freq {
		width: 130px;
		flex: none;
	}
	.keep-ctl {
		display: inline-flex;
		align-items: center;
		gap: 7px;
	}
	.keep-ctl .keep {
		width: 70px;
	}
	.unit {
		font-size: 12px;
		color: var(--faint);
	}
	.set-row {
		display: flex;
		align-items: center;
		gap: 14px;
		padding: 14px 0;
		border-bottom: 1px solid var(--border);
	}
	.set-row:first-child {
		padding-top: 0;
	}
	.sr-main {
		flex: 1;
		min-width: 0;
	}
	.sr-t {
		font-weight: 600;
		font-size: 13px;
	}
	.sr-d {
		font-size: 12px;
		color: var(--faint);
		margin-top: 3px;
		line-height: 1.5;
	}
	.backups {
		list-style: none;
		margin: 10px 0 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.backups li {
		display: flex;
		align-items: center;
		gap: 12px;
		padding: 8px 10px;
		border: 1px solid var(--border);
		border-radius: 8px;
	}
	.b-main {
		flex: 1;
		min-width: 0;
	}
	.b-main .sr-d {
		overflow-wrap: anywhere;
	}
	.pill.empty {
		color: var(--warn);
		background: var(--good-soft);
		border-color: color-mix(in oklch, var(--warn) 40%, transparent);
	}
	.empty-warn {
		color: var(--warn);
	}
	.b-t {
		display: flex;
		gap: 8px;
		align-items: center;
		font-weight: 500;
	}
</style>
