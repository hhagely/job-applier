<script lang="ts">
	// The written questions on a job's application, with answers to draft, edit,
	// save, and (in the Applications window) put into the open form. Used by
	// /jobs/[id] and /apply; the host page provides the answer actions
	// (answerActions in jobActions.server.ts) and the questions from its loader.
	//
	// `questions` may be a promise (the loader streams it: reading the form means a
	// call to the job site). The last list is kept while a reload is in flight, so
	// a refresh doesn't blank the card or throw away edits in progress.
	import { untrack } from 'svelte';
	import { enhance } from '$app/forms';
	import type { SubmitFunction } from '@sveltejs/kit';
	import type { JobQuestion, JobQuestions } from '$lib/api';
	import { actionErrorMessage } from '$lib/actionResult';
	import { createTaskRunner } from '$lib/taskRunner.svelte';
	import JobQuestionRow from '$lib/JobQuestionRow.svelte';

	let {
		jobId,
		questions,
		hasProvider,
		profileId = null,
		onInsert
	}: {
		jobId: number;
		questions: Promise<JobQuestions | null> | JobQuestions | null;
		hasProvider: boolean;
		profileId?: number | null;
		/** Put an answer into the open form; resolves to a problem to show, or null. */
		onInsert?: (question: string, text: string) => Promise<string | null>;
	} = $props();

	let current = $state<JobQuestions | null>(null);
	let loading = $state(true);
	let loadedFor = $state<number | null>(null);

	$effect(() => {
		const source = questions;
		const forJob = jobId;
		let stale = false;
		if (untrack(() => loadedFor) !== forJob) {
			current = null;
			loading = true;
		}
		Promise.resolve(source)
			.then((q) => {
				if (stale) return;
				current = q;
				loadedFor = forJob;
			})
			.catch(() => {
				if (!stale) current = null;
			})
			.finally(() => {
				if (!stale) loading = false;
			});
		return () => {
			stale = true;
		};
	});

	// One answer drafts at a time per job; `draftingQuestion` names which one.
	let draftingQuestion = $state<string | null>(null);
	const draftRun = createTaskRunner({
		kind: 'answer',
		ref: () => String(jobId),
		onSettled: () => {
			draftingQuestion = null;
		},
		failMessage: 'Could not start drafting the answer.'
	});
	// Tracked runs survive navigation; after a reload, read the question back
	// from the running task.
	let activeQuestion = $derived(
		draftRun.busy ? (draftingQuestion ?? draftRun.snap?.results?.[0] ?? null) : null
	);

	// Replace one question in the list after a save, without waiting for a reload.
	function replaceQuestion(question: string, saved: JobQuestion | null) {
		if (!current) return;
		const rows = current.questions;
		const i = rows.findIndex((r) => r.question === question);
		if (i < 0) return;
		const next = [...rows];
		if (saved === null) {
			if (rows[i].on_form) next[i] = { ...rows[i], answer: null, note: null, updated_at: null };
			else next.splice(i, 1);
		} else {
			next[i] = { ...rows[i], ...saved, on_form: rows[i].on_form, multiline: rows[i].multiline, required: rows[i].required };
		}
		current = { ...current, questions: next };
	}

	// Ask about a question that isn't on the form (or on a site the app can't read).
	let asking = $state('');
	let askError = $state<string | null>(null);
	const ask: SubmitFunction = async (input) => {
		askError = null;
		const question = asking.trim();
		if (input.action.search.includes('draftAnswer')) {
			draftingQuestion = question;
			const after = await draftRun.enhance(input);
			return async (opts) => {
				await after?.(opts);
				if (opts.result.type === 'success') {
					addQuestion(question);
					asking = '';
				} else draftingQuestion = null;
			};
		}
		return async ({ result }) => {
			const failed = actionErrorMessage(result, 'Could not add the question.');
			if (failed) {
				askError = failed;
				return;
			}
			const saved = result.type === 'success' ? (result.data?.saved as JobQuestion | undefined) : undefined;
			addQuestion(question, saved);
			asking = '';
		};
	};

	function addQuestion(question: string, saved?: JobQuestion) {
		const base = current ?? { form_read: false, reason: null, questions: [] };
		if (base.questions.some((r) => r.question.toLowerCase() === question.toLowerCase())) return;
		const row: JobQuestion = saved ?? {
			question,
			required: false,
			on_form: false,
			multiline: true,
			answer: null,
			note: null,
			from_saved: false,
			saved_for_later: false,
			updated_at: null
		};
		current = { ...base, questions: [...base.questions, { ...row, on_form: false }] };
	}
</script>

{#if loading && !current}
	<p class="muted small">Reading the application's questions…</p>
{:else}
	{#if current && !current.form_read && current.reason}
		<p class="muted small">{current.reason} You can still ask about a question below.</p>
	{:else if current && current.form_read && current.questions.every((q) => !q.on_form)}
		<p class="muted small">The application form has no written questions beyond the basics.</p>
	{/if}

	{#if current?.questions.length}
		<ul class="questions">
			{#each current.questions as q (q.question)}
				<JobQuestionRow
					{jobId}
					{q}
					{profileId}
					{hasProvider}
					drafting={activeQuestion === q.question}
					draftBusy={draftRun.busy}
					draftEnhance={draftRun.enhance}
					onDraftStart={(question) => (draftingQuestion = question)}
					onSaved={(saved) => replaceQuestion(q.question, saved)}
					{onInsert}
				/>
			{/each}
		</ul>
	{/if}

	{#if draftRun.error}<p class="err-text small">{draftRun.error}</p>{/if}
	{#if draftRun.snap?.status === 'error'}
		<p class="err-text small">
			Couldn't draft the answer: {draftRun.snap.errors.at(-1) ?? 'unknown error'}
			<button type="button" class="btn sm ghost" onclick={draftRun.dismiss}>Dismiss</button>
		</p>
	{/if}

	<form class="ask" method="POST" action="?/saveAnswer" use:enhance={ask}>
		<input type="hidden" name="job_id" value={jobId} />
		{#if profileId !== null}<input type="hidden" name="profile_id" value={profileId} />{/if}
		<label class="muted small" for="ask-{jobId}">Another question from the application</label>
		<div class="ask-row">
			<input
				id="ask-{jobId}"
				class="input"
				name="question"
				maxlength="1000"
				placeholder="Paste the question"
				bind:value={asking}
			/>
			{#if hasProvider}
				<button
					type="submit"
					class="btn sm primary"
					formaction="?/draftAnswer"
					disabled={!asking.trim() || draftRun.busy}
				>
					Draft answer
				</button>
			{/if}
			<button type="submit" class="btn sm" disabled={!asking.trim()}>Add</button>
		</div>
		{#if askError}<p class="err-text small">{askError}</p>{/if}
	</form>

	<p class="muted small fine">
		Drafts use only what's on your resume{hasProvider ? '' : ' (set up AI in Settings to draft)'}. A saved
		answer is filled into the form when the application opens. "Save for later forms" adds it to your
		saved answers in Application details, which fill the same question on other applications.
	</p>
{/if}

<style>
	.questions {
		list-style: none;
		padding: 0;
		margin: 0 0 12px;
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	.ask {
		display: flex;
		flex-direction: column;
		gap: 4px;
	}
	.ask-row {
		display: flex;
		gap: 6px;
	}
	.ask-row .input {
		flex: 1;
		min-width: 0;
	}
	.small {
		font-size: 12px;
		margin: 0;
	}
	.fine {
		margin-top: 10px;
	}
</style>
