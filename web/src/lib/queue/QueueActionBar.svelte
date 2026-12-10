<script lang="ts">
	// The Queue's floating bulk-action bar: set a status (with a follow-up date for
	// "applied") or the unemployment flag on every selected job through the page's
	// form actions, plus the draft-list / copy / clear shortcuts the page owns.
	import { enhance } from '$app/forms';
	import { invalidateAll } from '$app/navigation';
	import { APPLICATION_STATUSES, statusLabel, type ApplicationStatus } from '$lib/api';
	import { defaultFollowupDate } from '$lib/date';
	import Icon from '$lib/Icon.svelte';
	import { toast } from '$lib/toast.svelte';

	let {
		selectedIds,
		allSelectedInCart,
		copied,
		onApplied,
		onToggleDraftCart,
		onCopy,
		onClear
	}: {
		selectedIds: number[];
		allSelectedInCart: boolean;
		copied: boolean;
		/** A bulk change succeeded: the page clears its selection. */
		onApplied: () => void;
		onToggleDraftCart: () => void;
		onCopy: () => void;
		onClear: () => void;
	} = $props();

	// Every status but the default "new" is a bulk target.
	const BULK_STATUSES: ApplicationStatus[] = APPLICATION_STATUSES.filter((s) => s !== 'new');
	let bulkStatus = $state<ApplicationStatus>('interested');
	let followupDate = $state<string>(defaultFollowupDate());
	let submitting = $state(false);

	// Fallback for a bulk action that fails without a reason. Same reasoning as
	// StatusTrackingCard: this page never renders `form.error`, so a rejected
	// bulk apply was completely silent — the button just went back to "Apply"
	// with the selection intact, which reads as "the app ignored my click"
	// rather than "the database is busy, try again".
	const BULK_FAILED = 'Could not apply that to the selected jobs.';
</script>

<form
	method="POST"
	action="?/bulkStatus"
	class="floater action-bar"
	use:enhance={() => {
		submitting = true;
		return async ({ result, update }) => {
			submitting = false;
			if (result.type === 'success') {
				onApplied();
				await invalidateAll();
			} else if (result.type === 'failure') {
				const err = result.data?.error;
				toast(typeof err === 'string' && err ? err : BULK_FAILED);
			} else if (result.type === 'error') {
				toast(result.error instanceof Error ? result.error.message : BULK_FAILED);
			}
			await update({ reset: false });
		};
	}}
>
	<span class="action-count">{selectedIds.length} selected</span>
	{#each selectedIds as id (id)}<input type="hidden" name="ids" value={id} />{/each}
	<label class="action-status">
		Status
		<select class="mini-input" name="status" bind:value={bulkStatus}>
			{#each BULK_STATUSES as s (s)}<option value={s}>{statusLabel(s)}</option>{/each}
		</select>
	</label>
	{#if bulkStatus === 'applied'}
		<label class="action-status">
			Follow up
			<input class="mini-input" type="date" name="next_followup_at" bind:value={followupDate} />
		</label>
	{/if}
	<button type="submit" class="btn sm primary" disabled={submitting}>{submitting ? 'Applying…' : 'Apply'}</button>
	<span class="action-sep" aria-hidden="true"></span>
	<button type="submit" formaction="?/bulkUnemployment" name="used" value="true" class="btn sm" disabled={submitting} title="Mark selected as used for an unemployment claim">✓ Unemployment</button>
	<button type="submit" formaction="?/bulkUnemployment" name="used" value="false" class="btn sm ghost" disabled={submitting} title="Clear the unemployment flag on selected">Unmark</button>
	<span class="action-sep" aria-hidden="true"></span>
	<button type="button" class="btn sm" onclick={onToggleDraftCart} title={allSelectedInCart ? 'Remove the selected jobs from the draft list' : 'Add the selected jobs to the draft list'}>
		<Icon name="doc" size={13} stroke={2} /> {allSelectedInCart ? 'Remove from draft list' : 'Add to draft list'}
	</button>
	<button type="button" class="btn sm" onclick={onCopy}>{copied ? 'Copied!' : 'Copy IDs'}</button>
	<button type="button" class="btn sm ghost" onclick={onClear}>Clear</button>
</form>

<style>
	/* floating bottom bars (above the 27px status bar) */
	.floater {
		position: fixed;
		left: 50%;
		transform: translateX(-50%);
		bottom: 2.5rem;
		display: flex;
		align-items: center;
		gap: 0.7rem;
		padding: 0.55rem 0.85rem;
		background: var(--surface);
		border: 1px solid var(--border-2);
		border-radius: 12px;
		box-shadow: var(--shadow);
		font-size: 12.5px;
		z-index: 40;
		max-width: 92vw;
	}
	.action-bar {
		border-color: var(--accent);
		flex-wrap: wrap;
	}
	.action-count {
		color: var(--accent);
		font-weight: 600;
	}
	.action-status {
		display: inline-flex;
		align-items: center;
		gap: 0.4rem;
		color: var(--muted);
	}
	.action-sep {
		width: 1px;
		align-self: stretch;
		background: var(--border);
	}
</style>
