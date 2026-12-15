// The Applications window's job list (desktop/apply.js opens /apply?ids=…). The
// window itself fills in the apply pages; this page names the jobs and records
// "applied" once the person has submitted one.
import { api, errorReason } from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
import { parseApplyIds } from '$lib/applyList';
import { failStatus, formId } from '$lib/forms.server';
import { parseFollowup } from '$lib/jobActions.server';
import { fail } from '@sveltejs/kit';
import type { Actions, PageServerLoad } from './$types';

export interface ApplyListJob {
	id: number;
	title: string;
	company: string | null;
	url: string;
	status: string | null;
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
	return { jobs, missing };
};

export const actions: Actions = {
	/** One click after submitting: status "applied" with a follow-up date. */
	markApplied: async ({ request, fetch }) => {
		const form = await request.formData();
		const id = formId(form);
		if (id === null) return fail(400, { error: 'invalid job id' });
		const next_followup_at = parseFollowup(form.get('next_followup_at'));
		if (next_followup_at === null) return fail(400, { error: 'invalid follow-up date' });
		try {
			await api.bulkSetStatus(fetch, serverApiBase(), [id], 'applied', { next_followup_at });
			return { ok: true, id };
		} catch (e) {
			return fail(failStatus(e), { error: errorReason(e) });
		}
	}
};
