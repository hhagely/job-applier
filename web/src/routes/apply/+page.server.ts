// The Applications window's job list (desktop/apply.js opens /apply?ids=…). The
// window itself fills in the apply pages; this page names the jobs and records
// "applied" once the person has submitted one.
import { api, type ApplicationStatus, type JobQuestions } from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
import { parseApplyIds } from '$lib/applyList';
import { positiveId } from '$lib/forms.server';
import { jobActions } from '$lib/jobActions.server';
import { activeProfile } from '$lib/profiles';
import { fail } from '@sveltejs/kit';
import type { Actions, PageServerLoad } from './$types';

export interface ApplyListJob {
	id: number;
	title: string;
	company: string | null;
	url: string;
	status: ApplicationStatus | null;
}

export const load: PageServerLoad = async ({ url, fetch }) => {
	const base = serverApiBase();
	const ids = parseApplyIds(url.searchParams.get('ids'));
	const results = await Promise.allSettled(ids.map((id) => api.getJob(fetch, base, id)));
	const jobs: ApplyListJob[] = [];
	const missing: number[] = [];
	results.forEach((r, i) => {
		if (r.status === 'fulfilled') {
			const j = r.value;
			jobs.push({
				id: j.id,
				title: j.title,
				company: j.company?.name ?? null,
				url: j.url,
				status: j.application?.status ?? null
			});
		} else {
			missing.push(ids[i]);
		}
	});
	const profileId = batchProfile(url.searchParams.get('profile'));
	// Streamed, one entry per job: each is a call to the job site.
	const questions = Promise.all(
		jobs.map((j) =>
			api
				.getJobQuestions(fetch, base, j.id, profileId)
				.then((q): [number, JobQuestions | null] => [j.id, q])
				.catch((): [number, JobQuestions | null] => [j.id, null])
		)
	).then((pairs) => Object.fromEntries(pairs) as Record<number, JobQuestions | null>);
	return { jobs, missing, profileId, questions };
};

const { setStatus, draftAnswer, saveAnswer, deleteAnswer } = jobActions('field');

/** The batch's profile (`profile` on the window's URL, a hidden field in each
 * form): positive id, or null when the window named none. */
function batchProfile(raw: string | null | FormDataEntryValue): number | null {
	return positiveId(typeof raw === 'string' ? raw : null);
}

export const actions: Actions = {
	/** One click after submitting: the shared setStatus action, posted with
	 * status "applied" and a follow-up date. Refused once the person has switched
	 * profiles since the batch started, since it would record "applied" on the
	 * wrong person's tracker. */
	markApplied: async (event) => {
		const form = await event.request.clone().formData();
		const batch = batchProfile(form.get('profile_id'));
		if (batch !== null) {
			const profiles = await api.listSearchProfiles(event.fetch, serverApiBase()).catch(() => null);
			const active = profiles ? activeProfile(profiles) : null;
			if (active && active.id !== batch) {
				return fail(409, {
					error: `These applications belong to another profile. Switch back to it to mark them applied.`
				});
			}
		}
		return setStatus(event);
	},
	// The answer actions save to the batch's profile (the form's profile_id), so
	// they're safe after a profile switch.
	draftAnswer,
	saveAnswer,
	deleteAnswer
};
