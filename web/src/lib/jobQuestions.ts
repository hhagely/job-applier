// List updates for the Application questions card (JobQuestionsCard.svelte), kept
// as plain functions so they're tested without rendering the card.
import type { JobQuestion, JobQuestions } from '$lib/api';

/** A question's wording reduced to lowercase words, the way the backend and the
 *  desktop shell key questions ("Why us?*" -> "why us"). */
export function questionKey(question: string): string {
	return question
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, ' ')
		.trim();
}

/** The list after `question` was saved (`saved`, the server's row) or its answer
 *  deleted (`saved` null). A deleted form question stays, emptied; a deleted
 *  hand-asked one goes. A save keeps the row's form facts (on the form, one line
 *  or many, required), which the save response doesn't carry. */
export function withSaved(
	list: JobQuestions,
	question: string,
	saved: JobQuestion | null
): JobQuestions {
	const i = list.questions.findIndex((r) => r.question === question);
	if (i < 0) return list;
	const row = list.questions[i];
	const next = [...list.questions];
	if (saved === null) {
		if (row.on_form) next[i] = { ...row, answer: null, note: null, from_saved: false, updated_at: null };
		else next.splice(i, 1);
	} else {
		next[i] = {
			...row,
			...saved,
			on_form: row.on_form,
			multiline: row.multiline,
			required: row.required
		};
	}
	return { ...list, questions: next };
}

/** Whether the list already has `question`, however it's worded. */
export function isListed(list: JobQuestions | null, question: string): boolean {
	const key = questionKey(question);
	return (list?.questions ?? []).some((r) => questionKey(r.question) === key);
}

/** The list with a hand-asked `question` added at the end (as `saved` when the
 *  server returned its row), unless the list already has it, however worded. */
export function withAsked(
	list: JobQuestions | null,
	question: string,
	saved?: JobQuestion
): JobQuestions {
	const base = list ?? { form_read: false, reason: null, questions: [] };
	if (isListed(base, question)) return base;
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
	return { ...base, questions: [...base.questions, { ...row, on_form: false }] };
}
