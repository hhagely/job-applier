import { redirect } from '@sveltejs/kit';
import { api } from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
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
	// "Skip for now" and "Finish" both land here: remember the dismissal so the
	// layout redirect doesn't pull the user back in, then go to the dashboard.
	dismiss: async ({ cookies }) => {
		markOnboardingDismissed(cookies);
		redirect(303, '/dashboard');
	}
};
