// Shared per-job SvelteKit form actions. Both /jobs/[id] and the queue detail
// pane (/) expose the same status/notes/unemployment/draft mutations — the only
// difference is where the target id comes from: /jobs/[id] reads the route
// param, the queue pane reads a hidden `job_id` field. Everything else was
// duplicated verbatim, so it lives here and each route spreads in one variant.
import { api, APPLICATION_STATUSES, errorReason, type ApplicationStatus } from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
import { failStatus, formId, positiveId } from '$lib/forms.server';
import { fail, type RequestEvent } from '@sveltejs/kit';

/** Where a route locates the target job id. */
export type JobIdSource = 'param' | 'field';

/** The target job id, or null unless it's a positive integer. */
function resolveId(source: JobIdSource, event: RequestEvent, form: FormData): number | null {
	return source === 'param' ? positiveId(event.params.id) : formId(form, 'job_id');
}

/** Parse the optional `next_followup_at` field into an ISO string.
 *  Returns `undefined` when absent/blank, or `null` when present but
 *  unparseable — so callers can `fail(400)` instead of letting a bad date make
 *  `new Date(x).toISOString()` throw a RangeError (an unhandled 500). */
export function parseFollowup(raw: FormDataEntryValue | null): string | null | undefined {
	const s = typeof raw === 'string' ? raw.trim() : '';
	if (!s) return undefined;
	const d = new Date(s);
	return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

/** Wrap one job action: read the form, resolve the target id (400 when it's
 *  invalid), run `fn`, and map an API failure to `fail()` with the API's own
 *  status and reason. `fn` may return a `fail()` of its own for bad input. */
function withJob<T>(
	source: JobIdSource,
	fn: (ctx: { event: RequestEvent; form: FormData; id: number }) => Promise<T>
) {
	return async (event: RequestEvent) => {
		const form = await event.request.formData();
		const id = resolveId(source, event, form);
		if (id === null) return fail(400, { error: 'invalid id' });
		try {
			return await fn({ event, form, id });
		} catch (e) {
			return fail(failStatus(e), { error: errorReason(e) });
		}
	};
}

/** The shared job actions (status, notes, unemployment, drafts, and the
 *  answer actions), wired to read the id from `source`. Spread the
 *  result into a route's `actions` (alongside any route-only actions). */
export function jobActions(source: JobIdSource) {
	return {
		setStatus: withJob(source, async ({ event, form, id }) => {
			const status = String(form.get('status') ?? '') as ApplicationStatus;
			if (!APPLICATION_STATUSES.includes(status)) return fail(400, { error: 'invalid status' });
			const notes = (form.get('notes') as string | null) || undefined;
			const next_followup_at = parseFollowup(form.get('next_followup_at'));
			if (next_followup_at === null) return fail(400, { error: 'invalid follow-up date' });
			await api.setStatus(event.fetch, serverApiBase(), id, status, { notes, next_followup_at });
			return { ok: true };
		}),

		setNotes: withJob(source, async ({ event, form, id }) => {
			await api.setNotes(event.fetch, serverApiBase(), id, String(form.get('notes') ?? ''));
			return { ok: true };
		}),

		setUnemployment: withJob(source, async ({ event, form, id }) => {
			await api.setUnemployment(event.fetch, serverApiBase(), id, form.get('used') === 'true');
			return { ok: true };
		}),

		renderDraft: withJob(source, async ({ event, id }) => {
			await api.renderDraft(event.fetch, serverApiBase(), id);
			return { ok: true };
		}),

		// Start a background tailored-draft run (draft -> render PDFs -> re-score).
		// The mutation stays server-side; the client polls GET /api/ai/tasks/{id}.
		// The API answers 409 when no provider is selected / no active resume.
		generateDraft: withJob(source, async ({ event, id }) => {
			const { task_id } = await api.startDraft(event.fetch, serverApiBase(), id);
			return { ok: true, task_id, kind: 'draft' as const };
		}),

		...answerActions(source)
	};
}

/** The question a form names, trimmed; null when blank. */
function formQuestion(form: FormData): string | null {
	const q = String(form.get('question') ?? '').trim();
	return q || null;
}

/** "Save for later forms" as the form sent it: the ticked box ("on") is true;
 *  the row's hidden "false" alone is false; nothing (the add-a-question form)
 *  is undefined, which leaves the saved list alone. */
function saveForLater(form: FormData): boolean | undefined {
	const sent = form.getAll('save_for_later');
	if (sent.includes('on')) return true;
	return sent.includes('false') ? false : undefined;
}

/** The answer actions (JobQuestionsCard): draft one with the AI, save the
 *  person's text, or drop it. An optional `profile_id` field names the profile
 *  whose answers these are (the Applications window's batch profile). */
export function answerActions(source: JobIdSource) {
	return {
		draftAnswer: withJob(source, async ({ event, form, id }) => {
			const question = formQuestion(form);
			if (question === null) return fail(400, { error: 'Type the question first.' });
			const { task_id } = await api.startAnswer(event.fetch, serverApiBase(), id, {
				question,
				multiline: form.get('multiline') !== 'false',
				profile_id: formId(form, 'profile_id')
			});
			return { ok: true, task_id, kind: 'answer' as const };
		}),

		saveAnswer: withJob(source, async ({ event, form, id }) => {
			const question = formQuestion(form);
			if (question === null) return fail(400, { error: 'Type the question first.' });
			const saved = await api.saveAnswer(event.fetch, serverApiBase(), id, {
				question,
				answer: String(form.get('answer') ?? ''),
				save_for_later: saveForLater(form),
				profile_id: formId(form, 'profile_id')
			});
			return { ok: true, saved };
		}),

		deleteAnswer: withJob(source, async ({ event, form, id }) => {
			const question = formQuestion(form);
			if (question === null) return fail(400, { error: 'invalid question' });
			await api.deleteAnswer(event.fetch, serverApiBase(), id, question, formId(form, 'profile_id'));
			return { ok: true };
		})
	};
}
