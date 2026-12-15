<script lang="ts">
	// One written question in JobQuestionsCard: the answer to edit, Draft with AI,
	// Save, "Save for later forms", and (in the Applications window) Insert.
	// Everything posts to the host page's answer actions (answerActions in
	// jobActions.server.ts); a draft runs as a background task the card tracks.
	import { enhance } from '$app/forms';
	import type { SubmitFunction } from '@sveltejs/kit';
	import type { JobQuestion } from '$lib/api';
	import { actionErrorMessage } from '$lib/actionResult';

	let {
		jobId,
		q,
		profileId = null,
		hasProvider,
		drafting,
		draftBusy,
		draftEnhance,
		onDraftStart,
		onSaved,
		onInsert
	}: {
		jobId: number;
		q: JobQuestion;
		profileId?: number | null;
		hasProvider: boolean;
		/** This question's answer is being drafted right now. */
		drafting: boolean;
		/** Some answer for this job is being drafted (one at a time). */
		draftBusy: boolean;
		/** The card's task-runner handler for a draft submit. */
		draftEnhance: SubmitFunction;
		/** Called as this question's draft starts. */
		onDraftStart: (question: string) => void;
		/** After a save: the saved question, so the host can refresh its list. */
		onSaved: (saved: JobQuestion | null) => void;
		/** Put the answer into the open form (Applications window only). */
		onInsert?: (question: string, text: string) => Promise<string | null>;
	} = $props();

	// The text being edited. Reset when the stored answer changes (a draft
	// finished, a save came back), which replaces unsaved edits to this one. The
	// deriveds are plain values, so a reload that brings the same answer back
	// (another question's draft finishing) leaves edits alone.
	let storedAnswer = $derived(q.answer ?? '');
	let storedAt = $derived(q.updated_at);
	let storedLater = $derived(q.saved_for_later);
	let text = $state('');
	let saveForLater = $state(false);
	$effect(() => {
		void storedAt;
		text = storedAnswer;
	});
	$effect(() => {
		saveForLater = storedLater;
	});

	let saving = $state(false);
	let error = $state<string | null>(null);
	let message = $state<string | null>(null);
	let form: HTMLFormElement | undefined = $state();

	let dirty = $derived(text !== storedAnswer || saveForLater !== storedLater);
	let canInsert = $derived(Boolean(onInsert) && q.on_form);

	const submit: SubmitFunction = (input) => {
		error = null;
		message = null;
		const action = input.action.search;
		if (action.includes('draftAnswer')) {
			onDraftStart(q.question);
			return draftEnhance(input);
		}
		const inserting = input.submitter?.getAttribute('data-insert') === 'true';
		saving = true;
		return async ({ result, update }) => {
			saving = false;
			const failed = actionErrorMessage(result, 'Could not save the answer.');
			if (failed) {
				error = failed;
				return;
			}
			if (action.includes('deleteAnswer')) {
				onSaved(null);
				await update({ reset: false });
				return;
			}
			const saved =
				result.type === 'success' ? ((result.data?.saved as JobQuestion | undefined) ?? null) : null;
			onSaved(saved);
			if (inserting && onInsert) {
				let problem: string | null;
				try {
					problem = await onInsert(q.question, text);
				} catch {
					problem = "Saved, but the form didn't take the answer. Paste it in yourself.";
				}
				if (problem) error = problem;
				else message = 'Saved and put in the form.';
			} else {
				message = 'Saved.';
			}
		};
	};
</script>

<li class="question">
	<p class="q">
		{q.question}{#if q.required}<span class="req" title="Required"> *</span>{/if}
		{#if !q.on_form}<span class="tag">asked by you</span>{/if}
	</p>

	<form method="POST" action="?/saveAnswer" bind:this={form} use:enhance={submit}>
		<input type="hidden" name="job_id" value={jobId} />
		<input type="hidden" name="question" value={q.question} />
		<input type="hidden" name="multiline" value={String(q.multiline)} />
		{#if profileId !== null}<input type="hidden" name="profile_id" value={profileId} />{/if}

		{#if drafting}
			<p class="muted small">Drafting an answer from your resume…</p>
		{:else}
			<textarea
				class="input"
				name="answer"
				rows={q.multiline ? 6 : 2}
				maxlength="5000"
				placeholder={hasProvider ? 'Draft with AI, or write your own.' : 'Write your answer.'}
				bind:value={text}
			></textarea>
		{/if}

		{#if q.note}<p class="note"><b>Check:</b> {q.note}</p>{/if}
		{#if q.from_saved && !dirty}<p class="muted small">From your saved answers.</p>{/if}

		<!-- Unticked sends only this: take it out of the saved list. -->
		<input type="hidden" name="save_for_later" value="false" />
		<label class="later">
			<input
				type="checkbox"
				name="save_for_later"
				bind:checked={saveForLater}
				onchange={() => {
					if (text.trim() || !saveForLater) form?.requestSubmit();
				}}
			/>
			Save for later forms
		</label>

		<div class="row-actions">
			<button type="submit" class="btn sm" class:primary={dirty} disabled={saving || drafting}>
				{saving ? 'Saving…' : 'Save'}
			</button>
			{#if canInsert}
				<button
					type="submit"
					class="btn sm"
					data-insert="true"
					disabled={saving || drafting || !text.trim()}
					title="Save this answer and type it into the form"
				>
					Insert into form
				</button>
			{/if}
			{#if hasProvider}
				<button
					type="submit"
					class="btn sm ghost"
					formaction="?/draftAnswer"
					disabled={draftBusy}
					title="Draft an answer from your resume and this job's description"
				>
					{q.answer ? 'Redraft with AI' : 'Draft with AI'}
				</button>
			{/if}
			{#if !q.on_form}
				<button type="submit" class="btn sm ghost" formaction="?/deleteAnswer" disabled={saving}>
					Remove
				</button>
			{/if}
		</div>
		{#if error}<p class="err-text small">{error}</p>{/if}
		{#if message && !dirty}<p class="muted small">{message}</p>{/if}
	</form>
</li>

<style>
	.question {
		border: 1px solid var(--border);
		border-radius: 8px;
		padding: 10px 12px;
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	.q {
		margin: 0;
		font-weight: 600;
		font-size: 13px;
	}
	.q .tag {
		margin-left: 6px;
		font-weight: 400;
	}
	.req {
		color: var(--bad);
	}
	form {
		display: flex;
		flex-direction: column;
		gap: 6px;
	}
	textarea {
		width: 100%;
		resize: vertical;
		font: inherit;
		font-size: 13px;
	}
	.note {
		margin: 0;
		font-size: 12px;
		color: var(--warn);
	}
	.later {
		display: flex;
		align-items: center;
		gap: 6px;
		font-size: 12px;
	}
	.row-actions {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.small {
		font-size: 12px;
		margin: 0;
	}
</style>
