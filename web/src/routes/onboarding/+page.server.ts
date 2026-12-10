import { fail, redirect } from '@sveltejs/kit';
import { api, errorReason } from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
import { failStatus } from '$lib/forms.server';
import { markOnboardingDismissed } from '$lib/onboarding.server';
import type { Actions, PageServerLoad } from './$types';

// Seed the wizard with whatever already exists (detected providers, an active
// resume) so a partially-configured user lands on the right step. Every piece is
// defensive: a failure just yields nulls and the client falls back gracefully.
export const load: PageServerLoad = async ({ fetch }) => {
	const base = serverApiBase();

	let providers = null;
	try {
		providers = await api.getProviders(fetch, base);
	} catch {
		providers = null;
	}

	let resume = null;
	try {
		resume = await api.getCurrentResume(fetch, base);
	} catch {
		resume = null;
	}

	// The search profile carries the optional home state the wizard's Fetch-jobs
	// step lets you set. Defensive: a failure just leaves the selector unset.
	let searchProfile = null;
	try {
		searchProfile = await api.getSearchProfile(fetch, base);
	} catch {
		searchProfile = null;
	}

	return { apiBase: base, providers, resume, searchProfile };
};

export const actions: Actions = {
	// Step 1: save the chosen AI CLI (and Ollama's model, the one provider that
	// needs one named up front).
	selectProvider: async ({ request, fetch }) => {
		const form = await request.formData();
		const provider = String(form.get('provider') ?? '');
		if (!provider) return fail(400, { providerError: 'Pick an AI CLI first.' });
		const model = String(form.get('model') ?? '').trim();
		try {
			await api.selectProvider(
				fetch,
				serverApiBase(),
				provider,
				provider === 'ollama' && model ? model : undefined
			);
			return { providerSaved: true };
		} catch (e) {
			return fail(failStatus(e), { providerError: errorReason(e) });
		}
	},

	// Step 2: upload the resume PDF.
	uploadResume: async ({ request, fetch }) => {
		const file = (await request.formData()).get('file');
		if (!(file instanceof File) || file.size === 0) {
			return fail(400, { resumeError: 'Pick a PDF file first.' });
		}
		try {
			const resume = await api.uploadResume(fetch, serverApiBase(), file);
			return { resume };
		} catch (e) {
			return fail(failStatus(e), { resumeError: errorReason(e) });
		}
	},

	// Step 3: the optional home state. The profile PUT replaces the criteria
	// lists, so carry the current ones through; fields it omits (markets, minimum
	// salary) are left as they are.
	saveHomeState: async ({ request, fetch }) => {
		const home_state = String((await request.formData()).get('home_state') ?? '');
		try {
			const cur = await api.getSearchProfile(fetch, serverApiBase());
			await api.saveSearchProfile(fetch, serverApiBase(), {
				role_titles: cur.role_titles,
				title_terms: cur.title_terms,
				seniority_terms: cur.seniority_terms,
				required_tech: cur.required_tech,
				excluded_tech: cur.excluded_tech,
				extracted_skills: cur.extracted_skills,
				home_state: home_state || null
			});
			return { stateSaved: true };
		} catch (e) {
			return fail(failStatus(e), { stateError: errorReason(e) });
		}
	},

	// Step 3: the first scrape, as a background task the wizard watches on the
	// shared task stream. `error` is the key createTaskRunner reads.
	startIngest: async ({ fetch }) => {
		try {
			const { task_id } = await api.startIngest(fetch, serverApiBase());
			return { task_id };
		} catch (e) {
			return fail(failStatus(e), { error: errorReason(e) });
		}
	},

	// "Skip for now" and "Finish" both land here: remember the dismissal so the
	// layout redirect doesn't pull the user back in, then go to the dashboard.
	dismiss: async ({ cookies }) => {
		markOnboardingDismissed(cookies);
		redirect(303, '/dashboard');
	}
};
