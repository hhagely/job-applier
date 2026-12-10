<script lang="ts">
	// Body of the "Status & tracking" card: application status + follow-up date,
	// the unemployment-claim flag, and notes. Shared by the queue detail pane (/)
	// and /jobs/[id] so the two can't drift; the parent owns the card shell +
	// heading (like TailoredDraftCard). Both hosts define ?/setStatus,
	// ?/setUnemployment, ?/setNotes actions that read the target from the hidden
	// `job_id` field — the /jobs/[id] actions ignore it and use the route param.
	// Refresh-after-change is delegated to `onChange` (each host owns its data).
	import { untrack } from 'svelte';
	import { enhance } from '$app/forms';
	import {
		APPLICATION_STATUSES,
		statusLabel,
		type Application,
		type ApplicationStatus,
		type OtherProfileStatus
	} from '$lib/api';
	import { fmtDate, defaultFollowupDate, calendarDay, fmtCalendarDate } from '$lib/date';
	import { actionErrorMessage } from '$lib/actionResult';
	import { toast } from '$lib/toast.svelte';
	import type { ActionResult } from '@sveltejs/kit';

	let {
		jobId,
		application,
		otherProfiles = [],
		onChange
	}: {
		jobId: number;
		application: Application | null | undefined;
		/** What other profiles did with this posting; status is per profile. */
		otherProfiles?: OtherProfileStatus[];
		/** Called after any mutation succeeds so the host can refresh its data. */
		onChange?: () => void | Promise<void>;
	} = $props();

	const usedUnemp = $derived(application?.used_for_unemployment ?? false);

	function initialFollowup(): string {
		const existing = application?.next_followup_at;
		return existing ? calendarDay(existing) : defaultFollowupDate();
	}

	// Seeded at creation as well as in the effect below: effects don't run during
	// server rendering, so seeding only there painted "new" until hydration.
	let pendingStatus = $state<ApplicationStatus>(untrack(() => application?.status ?? 'new'));
	let followupInput = $state<string>(untrack(initialFollowup));

	// Re-seed the editable fields when the *job* changes — not on every data
	// refresh, so an in-progress edit isn't clobbered when a sibling form
	// triggers a reload.
	let seededFor = untrack(() => jobId);
	$effect(() => {
		if (jobId === seededFor) return;
		seededFor = jobId;
		pendingStatus = application?.status ?? 'new';
		followupInput = initialFollowup();
	});

	const SAVE_FAILED = 'Could not save that change.';

	// Refresh the host's list/loader on success without clearing inputs.
	//
	// Failures are toasted rather than dropped: neither host renders `form.error`,
	// so a rejected mutation used to be completely silent — `update()` would
	// re-invalidate and the control would just snap back to its old value, which
	// reads as "the app ignored my click" rather than "that didn't save".
	function onSaved() {
		return async ({
			result,
			update
		}: {
			result: ActionResult;
			update: (opts?: { reset?: boolean }) => Promise<void>;
		}) => {
			if (result.type === 'success') await onChange?.();
			const message = actionErrorMessage(result, SAVE_FAILED);
			if (message) toast(message);
			await update({ reset: false });
		};
	}
</script>

{#if otherProfiles.length}
	<p class="banner info other-profiles">
		Also under
		{#each otherProfiles as o, i (o.profile_id)}{i > 0 ? ', ' : ' '}<b>{o.name}</b>: {statusLabel(
				o.status
			).toLowerCase()}{/each}. Statuses are kept per profile.
	</p>
{/if}

<form method="POST" action="?/setStatus" class="row-form" use:enhance={onSaved}>
	<input type="hidden" name="job_id" value={jobId} />
	<select class="input" name="status" bind:value={pendingStatus} style="flex:1;min-width:9rem">
		{#each APPLICATION_STATUSES as s (s)}<option value={s}>{statusLabel(s)}</option>{/each}
	</select>
	{#if pendingStatus === 'applied'}
		<input class="input" type="date" name="next_followup_at" bind:value={followupInput} style="width:auto" />
	{/if}
	<button type="submit" class="btn">Update</button>
</form>
{#if application?.next_followup_at}
	<p class="muted small" style="margin-top:8px">
		Next follow-up: {fmtCalendarDate(application.next_followup_at)}
		{#if application.last_contact_at}· last contact {fmtDate(application.last_contact_at)}{/if}
		{#if application.outcome}· outcome: <strong>{application.outcome}</strong>{/if}
	</p>
{/if}

<div class="field-label">Unemployment claim</div>
<form method="POST" action="?/setUnemployment" class="row-form" use:enhance={onSaved}>
	<input type="hidden" name="job_id" value={jobId} />
	<input type="hidden" name="used" value={usedUnemp ? 'false' : 'true'} />
	<button type="submit" class="btn" class:primary={usedUnemp}>
		{usedUnemp ? '✓ Used for unemployment' : 'Mark used for unemployment'}
	</button>
	{#if usedUnemp && application?.used_for_unemployment_at}
		<span class="muted small">marked {fmtDate(application.used_for_unemployment_at)}</span>
	{/if}
</form>

<div class="field-label">Notes</div>
{#key jobId}
	<form method="POST" action="?/setNotes" use:enhance={onSaved}>
		<input type="hidden" name="job_id" value={jobId} />
		<textarea class="input" name="notes" rows="3" placeholder="Personal notes about this role…"
			>{application?.notes ?? ''}</textarea
		>
		<button type="submit" class="btn sm" style="margin-top:8px">Save notes</button>
	</form>
{/key}

<style>
	.other-profiles {
		margin: 0 0 12px;
		font-size: 12.5px;
	}
</style>
