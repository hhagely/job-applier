<script lang="ts">
	// The left column of the Applications window (desktop/apply.js). The window
	// shows the selected job's apply page to the right of this column; this page
	// lists the jobs, says what's been filled and what's left for the person, and
	// records "applied" once they've submitted.
	import { onMount } from 'svelte';
	import { enhance } from '$app/forms';
	import { actionErrorMessage } from '$lib/actionResult';
	import { statusLabel } from '$lib/api';
	import { applyStateLabel, canMarkApplied } from '$lib/applyList';
	import { defaultFollowupDate } from '$lib/date';
	import { desktop, type ApplyJob, type ApplySnapshot, type DesktopApply } from '$lib/desktop';
	import type { JobQuestions } from '$lib/api';
	import JobQuestionsCard from '$lib/JobQuestionsCard.svelte';
	import { questionKey } from '$lib/jobQuestions';
	import { toast } from '$lib/toast.svelte';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();

	// The bridge exists only in the desktop app, and only in the browser: read it
	// after mount, so the server render and the first client render agree.
	let bridge = $state<DesktopApply | null>(null);
	let mounted = $state(false);
	let snapshot = $state<ApplySnapshot | null>(null);
	let marking = $state<number | null>(null);

	onMount(() => {
		mounted = true;
		const apply = desktop()?.apply ?? null;
		bridge = apply;
		if (!apply) return;
		const off = apply.onEvent((s) => (snapshot = s));
		apply.getState().then((s) => {
			if (s) snapshot = s;
		});
		return off;
	});

	let byId = $derived(new Map((snapshot?.jobs ?? []).map((j) => [j.id, j])));
	// The window drops a job once it's marked applied or removed; the loader's list
	// still names it until the next load.
	let rows = $derived(snapshot ? data.jobs.filter((j) => byId.has(j.id)) : data.jobs);
	let selectedId = $derived(snapshot?.selectedId ?? null);

	// Each job's written questions, streamed by the loader. Kept from the last
	// load while a reload is in flight, so the open card doesn't blank out.
	let questionsByJob = $state<Record<number, JobQuestions | null> | null>(null);
	$effect(() => {
		let stale = false;
		data.questions.then((q) => {
			if (!stale) questionsByJob = q;
		});
		return () => {
			stale = true;
		};
	});
	const hasProvider = $derived(Boolean(data.aiProvider));

	/** "Left for you", minus the written questions the answers card lists. */
	function leftForYou(job: ApplyJob, questions: JobQuestions | null | undefined) {
		const onCard = new Set(
			(questions?.questions ?? []).filter((q) => q.on_form).map((q) => questionKey(q.question))
		);
		return job.needsYou.filter((q) => !onCard.has(questionKey(q.label)));
	}

	async function insert(jobId: number, question: string, text: string): Promise<string | null> {
		if (!bridge) return 'Open this from the desktop app.';
		const result = await bridge.insert(jobId, question, text);
		return result.ok ? null : result.message;
	}

	function tone(job: ApplyJob | undefined): string {
		if (!job) return 'idle';
		if (job.state === 'submitted') return 'good';
		if (job.state === 'failed') return 'bad';
		if (job.state === 'ready' || job.state === 'unsupported') return 'you';
		return 'busy';
	}
</script>

<svelte:head><title>Applications</title></svelte:head>

<div class="column">
	<header>
		<h1>Applications</h1>
		<p class="hint">
			The basics are filled in for you. Review each page, answer what's left, and click Submit
			yourself.
		</p>
	</header>

	{#if mounted && !bridge}
		<p class="empty">Open this from the Queue in the desktop app.</p>
	{:else if mounted && rows.length === 0}
		<p class="empty">No applications open. Pick jobs on the Queue and click Fill applications.</p>
	{/if}

	<ul class="jobs">
		{#each rows as row (row.id)}
			{@const job = byId.get(row.id)}
			{@const selected = row.id === selectedId}
			<li class:selected>
				<button type="button" class="row" onclick={() => bridge?.select(row.id)}>
					<span class="dot {tone(job)}" aria-hidden="true"></span>
					<span class="text">
						<span class="company">{row.company ?? 'Unknown company'}</span>
						<span class="title">{row.title}</span>
						<span class="state">{applyStateLabel(job)}</span>
					</span>
				</button>

				{#if selected && job}
					{@const left = leftForYou(job, questionsByJob?.[row.id])}
					<div class="detail">
						{#if job.message}<p class="message">{job.message}</p>{/if}
						{#if job.hasDraft === false && job.state !== 'unsupported'}
							<p class="message">
								No tailored draft for this job, so no resume was attached.
							</p>
						{/if}
						{#if left.length}
							<p class="label">Left for you</p>
							<ul class="questions">
								{#each left as q, i (i)}
									<li>{q.label}{#if q.required}<span class="req" title="Required"> *</span>{/if}</li>
								{/each}
							</ul>
						{/if}

						<p class="label">Written questions</p>
						{#if questionsByJob === null}
							<p class="message">Reading the application's questions…</p>
						{:else}
							<JobQuestionsCard
								jobId={row.id}
								questions={questionsByJob[row.id] ?? null}
								{hasProvider}
								profileId={data.profileId}
								onInsert={job.state === 'ready' || job.state === 'filling'
									? (question, text) => insert(row.id, question, text)
									: undefined}
							/>
						{/if}

						<div class="actions">
							{#if row.status !== null && !canMarkApplied(row.status)}
								<span class="pill">Already {statusLabel(row.status).toLowerCase()}</span>
							{:else}
								<form
									method="POST"
									action="?/markApplied"
									use:enhance={() => {
										marking = row.id;
										return async ({ result }) => {
											marking = null;
											if (result.type === 'success') {
												toast(`Marked ${row.company ?? 'the job'} applied.`);
												bridge?.remove(row.id);
											}
											const message = actionErrorMessage(result, 'Could not mark it applied.');
											if (message) toast(message);
										};
									}}
								>
									<input type="hidden" name="job_id" value={row.id} />
									<input type="hidden" name="status" value="applied" />
									{#if data.profileId !== null}
										<input type="hidden" name="profile_id" value={data.profileId} />
									{/if}
									<input type="hidden" name="next_followup_at" value={defaultFollowupDate()} />
									<button
										type="submit"
										class="btn sm"
										class:primary={job.state === 'submitted'}
										disabled={marking === row.id}
									>
										{marking === row.id ? 'Saving…' : 'Mark applied'}
									</button>
								</form>
							{/if}
							{#if job.state === 'failed' || job.state === 'ready' || job.state === 'unsupported'}
								<button
									type="button"
									class="btn sm ghost"
									onclick={() => bridge?.retry(row.id)}
									title="Reload the page and fill it in again"
								>
									{job.state === 'failed' ? 'Retry' : 'Start over'}
								</button>
							{/if}
							<button
								type="button"
								class="btn sm ghost"
								onclick={() => bridge?.remove(row.id)}
								title="Close this application without marking it"
							>
								Close
							</button>
						</div>
					</div>
				{/if}
			</li>
		{/each}
	</ul>

	{#if data.missing.length}
		<p class="hint">
			{data.missing.length === 1 ? 'One job' : `${data.missing.length} jobs`} could not be loaded.
		</p>
	{/if}
</div>

<style>
	/* Matches LIST_WIDTH in desktop/apply.js: the apply page covers the rest. */
	.column {
		width: 400px;
		height: 100vh;
		overflow-y: auto;
		box-sizing: border-box;
		padding: 1rem 0.85rem;
		border-right: 1px solid var(--border);
		background: var(--surface);
	}
	h1 {
		font-size: 1.05rem;
		margin: 0 0 0.35rem;
	}
	.hint,
	.empty {
		color: var(--muted);
		font-size: 12.5px;
		line-height: 1.45;
		margin: 0 0 0.85rem;
	}
	.jobs {
		list-style: none;
		margin: 0;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: 0.35rem;
	}
	.jobs > li {
		border: 1px solid transparent;
		border-radius: var(--radius-sm);
	}
	.jobs > li.selected {
		border-color: var(--accent);
		background: var(--surface-2);
	}
	.row {
		all: unset;
		box-sizing: border-box;
		width: 100%;
		display: flex;
		gap: 0.6rem;
		align-items: flex-start;
		padding: 0.55rem 0.6rem;
		cursor: pointer;
		border-radius: var(--radius-sm);
	}
	.row:hover {
		background: var(--surface-2);
	}
	.row:focus-visible {
		outline: 2px solid var(--accent);
	}
	.text {
		display: flex;
		flex-direction: column;
		min-width: 0;
		gap: 0.1rem;
	}
	.company {
		font-weight: 600;
		font-size: 13px;
	}
	.title {
		font-size: 12.5px;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.state {
		font-size: 12px;
		color: var(--muted);
	}
	.dot {
		flex: none;
		width: 8px;
		height: 8px;
		margin-top: 0.35rem;
		border-radius: 50%;
		background: var(--faint);
	}
	.dot.busy {
		background: var(--accent);
	}
	.dot.you {
		background: var(--warn);
	}
	.dot.good {
		background: var(--strong);
	}
	.dot.bad {
		background: var(--bad);
	}
	.detail {
		padding: 0 0.6rem 0.6rem 1.6rem;
		font-size: 12.5px;
	}
	.message {
		margin: 0 0 0.5rem;
		color: var(--muted);
	}
	.label {
		margin: 0 0 0.25rem;
		font-weight: 600;
	}
	.questions {
		margin: 0 0 0.6rem;
		padding-left: 1rem;
	}
	.req {
		color: var(--bad);
	}
	.actions {
		margin-top: 0.75rem;
		display: flex;
		flex-wrap: wrap;
		gap: 0.4rem;
	}
</style>
