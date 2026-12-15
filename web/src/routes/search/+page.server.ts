import {
	api,
	errorReason,
	type ApplicationInfo,
	type Market,
	type SearchProfileBody
} from '$lib/api';
import { applicationInfoFromForm, mergeSuggestions } from '$lib/applicationInfo';
import { serverApiBase } from '$lib/apiBase.server';
import { failStatus, formId } from '$lib/forms.server';
import { fail, redirect } from '@sveltejs/kit';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ fetch }) => {
	const [profile, profiles, resumes, blacklist, coverage, watched, countries, applicationInfo] =
		await Promise.all([
			api.getSearchProfile(fetch, serverApiBase()),
			api.listSearchProfiles(fetch, serverApiBase()),
			api.listResumes(fetch, serverApiBase()),
			api.listBlacklist(fetch, serverApiBase()),
			api.getCompanyCoverage(fetch, serverApiBase()),
			api.listWatchedCompanies(fetch, serverApiBase()),
			api.listCountries(fetch, serverApiBase()),
			// Null on a failed read, so the tab says so instead of offering an empty
			// form whose Save would wipe the stored details.
			api.getApplicationInfo(fetch, serverApiBase()).catch((): ApplicationInfo | null => null)
		]);
	const hasResume = resumes.some((r) => r.is_active);
	return {
		profile,
		profiles,
		resumes,
		hasResume,
		blacklist,
		coverage,
		watched,
		countries,
		applicationInfo
	};
};

function splitList(raw: FormDataEntryValue | null): string[] {
	if (typeof raw !== 'string') return [];
	return raw
		.split(/[\n,]/)
		.map((s) => s.trim())
		.filter(Boolean);
}

// The markets editor posts its rows as one JSON field. Absent (or unreadable)
// leaves the profile's countries as they are: the PUT treats undefined as "keep".
function readMarkets(raw: FormDataEntryValue | null): Market[] | undefined {
	if (typeof raw !== 'string') return undefined;
	try {
		const parsed: unknown = JSON.parse(raw);
		return Array.isArray(parsed) ? (parsed as Market[]) : undefined;
	} catch {
		return undefined;
	}
}

// The minimum-salary input: blank clears it (null), a field the form didn't post
// leaves it as it is (undefined), and anything that isn't a whole, non-negative
// dollar amount is rejected (NaN) so the action can say so. That includes a digit
// string too long for a safe integer: JSON would turn Infinity into null, quietly
// clearing the minimum.
function readMinSalary(raw: FormDataEntryValue | null): number | null | undefined {
	if (typeof raw !== 'string') return undefined;
	const cleaned = raw.replace(/[$,\s]/g, '');
	if (!cleaned) return null;
	const value = Number(cleaned);
	return /^\d+$/.test(cleaned) && Number.isSafeInteger(value) ? value : NaN;
}

function readProfile(form: FormData): SearchProfileBody {
	const homeState = form.get('home_state');
	return {
		role_titles: splitList(form.get('role_titles')),
		title_terms: splitList(form.get('title_terms')),
		seniority_terms: splitList(form.get('seniority_terms')),
		required_tech: splitList(form.get('required_tech')),
		excluded_tech: splitList(form.get('excluded_tech')),
		extracted_skills: splitList(form.get('extracted_skills')),
		home_state: typeof homeState === 'string' && homeState.trim() ? homeState.trim() : null,
		markets: readMarkets(form.get('markets')),
		min_salary: readMinSalary(form.get('min_salary'))
	};
}

export const actions: Actions = {
	// --- Application details (the Application details tab). Both actions post the
	// whole form, so a failed save or a fill from the resume hands back what was
	// typed (`detailsDraft`) rather than losing unsaved edits.
	saveDetails: async ({ request, fetch }) => {
		const info = applicationInfoFromForm(await request.formData());
		try {
			await api.setApplicationInfo(fetch, serverApiBase(), info);
		} catch (e) {
			return fail(failStatus(e), { detailsError: errorReason(e), detailsDraft: info });
		}
		return { detailsSaved: true };
	},

	// Fill the empty fields from the resume. Nothing is saved: the person reviews
	// the result and clicks Save.
	fillFromResume: async ({ request, fetch }) => {
		const typed = applicationInfoFromForm(await request.formData());
		let found;
		try {
			found = await api.getApplicationInfoFromResume(fetch, serverApiBase());
		} catch (e) {
			return fail(failStatus(e), { detailsError: errorReason(e), detailsDraft: typed });
		}
		const { info, filled } = mergeSuggestions(typed, found);
		return { detailsDraft: info, detailsFilled: filled };
	},

	// --- Profiles: only one is active, the one the UI shows; it owns the resume in use.
	createProfile: async ({ request, fetch }) => {
		const form = await request.formData();
		const name = String(form.get('name') ?? '').trim();
		if (!name) return fail(400, { profileError: 'Give the profile a name.' });
		try {
			const created = await api.createSearchProfile(
				fetch,
				serverApiBase(),
				name,
				formId(form, 'clone_from') ?? undefined
			);
			return { profileOk: true, profileMessage: `Created "${created.name}". Switch to it to edit its criteria.` };
		} catch (e) {
			return fail(failStatus(e), { profileError: errorReason(e) });
		}
	},

	// Also posted to by the sidebar switcher from any page, which passes
	// `redirect_to` so the user lands back where they were.
	activateProfile: async ({ request, fetch }) => {
		const form = await request.formData();
		const id = formId(form);
		if (id === null) return fail(400, { profileError: 'Bad profile id.' });
		let active;
		try {
			active = await api.activateSearchProfile(fetch, serverApiBase(), id);
		} catch (e) {
			return fail(failStatus(e), { profileError: errorReason(e) });
		}
		const back = String(form.get('redirect_to') ?? '');
		// Same-origin paths only: never bounce to an arbitrary URL from a form field.
		if (back.startsWith('/') && !back.startsWith('//')) redirect(303, back);
		return { profileOk: true, profileMessage: `Switched to "${active.name}".` };
	},

	updateProfileMeta: async ({ request, fetch }) => {
		const form = await request.formData();
		const id = formId(form);
		if (id === null) return fail(400, { profileError: 'Bad profile id.' });
		const name = String(form.get('name') ?? '').trim();
		if (!name) return fail(400, { profileError: 'Give the profile a name.' });
		try {
			await api.updateSearchProfileMeta(fetch, serverApiBase(), id, { name });
			return { profileOk: true, profileMessage: 'Profile renamed.' };
		} catch (e) {
			return fail(failStatus(e), { profileError: errorReason(e) });
		}
	},

	deleteProfile: async ({ request, fetch }) => {
		const id = formId(await request.formData());
		if (id === null) return fail(400, { profileError: 'Bad profile id.' });
		try {
			await api.deleteSearchProfile(fetch, serverApiBase(), id);
			return { profileOk: true, profileMessage: 'Profile deleted.' };
		} catch (e) {
			return fail(failStatus(e), { profileError: errorReason(e) });
		}
	},

	save: async ({ request, fetch }) => {
		const form = await request.formData();
		const body = readProfile(form);
		if (Number.isNaN(body.min_salary)) {
			return fail(400, { error: 'Minimum salary must be a whole dollar amount, like 150000.' });
		}
		try {
			const profile = await api.saveSearchProfile(fetch, serverApiBase(), body);
			return { ok: true, profile, message: 'Saved.' };
		} catch (e) {
			return fail(failStatus(e), { error: errorReason(e) });
		}
	},

	// Start analyzing the resume in the background. The run writes
	// recommendations_draft (never the live fields), and the layout's settle-time
	// invalidateAll reloads the profile with it.
	suggest: async ({ fetch }) => {
		try {
			const { task_id } = await api.startSuggestRoles(fetch, serverApiBase());
			return { task_id };
		} catch (e) {
			// 409 when no provider / no resume.
			return fail(failStatus(e), { error: errorReason(e) });
		}
	},

	acceptDraft: async ({ request, fetch }) => {
		// Merge the LLM draft into the active fields. The draft is then cleared
		// so the UI doesn't keep nagging. The whole body is inside the try so an
		// API failure (or a draft missing an expected list) returns fail(), not 500.
		try {
			const current = await api.getSearchProfile(fetch, serverApiBase());
			const draft = current.recommendations_draft;
			if (!draft) {
				return fail(409, { error: 'no draft to accept' });
			}
			const form = await request.formData();
			const mode = String(form.get('mode') ?? 'replace');
			// The PUT is a full replace, so carry home_state through unchanged —
			// accepting role suggestions must not wipe the user's configured state.
			const merged: SearchProfileBody =
				mode === 'append'
					? {
							role_titles: dedupe([...(current.role_titles ?? []), ...(draft.role_titles ?? [])]),
							title_terms: dedupe([...(current.title_terms ?? []), ...(draft.title_terms ?? [])]),
							seniority_terms: dedupe([
								...(current.seniority_terms ?? []),
								...(draft.seniority_terms ?? [])
							]),
							required_tech: dedupe([
								...(current.required_tech ?? []),
								...(draft.required_tech ?? [])
							]),
							excluded_tech: dedupe([
								...(current.excluded_tech ?? []),
								...(draft.excluded_tech ?? [])
							]),
							extracted_skills: dedupe([
								...(current.extracted_skills ?? []),
								...(draft.extracted_skills ?? [])
							]),
							home_state: current.home_state
						}
					: {
							role_titles: draft.role_titles ?? [],
							title_terms: draft.title_terms ?? [],
							seniority_terms: draft.seniority_terms ?? [],
							required_tech: draft.required_tech ?? [],
							excluded_tech: draft.excluded_tech ?? [],
							extracted_skills: draft.extracted_skills ?? [],
							home_state: current.home_state
						};
			await api.saveSearchProfile(fetch, serverApiBase(), merged);
			const profile = await api.clearRecommendations(fetch, serverApiBase());
			return { ok: true, profile, message: 'Recommendations applied.' };
		} catch (e) {
			return fail(failStatus(e), { error: errorReason(e) });
		}
	},

	rejectDraft: async ({ fetch }) => {
		try {
			const profile = await api.clearRecommendations(fetch, serverApiBase());
			return { ok: true, profile, message: 'Recommendations dismissed.' };
		} catch (e) {
			return fail(failStatus(e), { error: errorReason(e) });
		}
	},

	addBlacklist: async ({ request, fetch }) => {
		const form = await request.formData();
		const name = (form.get('company') as string | null)?.trim() ?? '';
		const reason = (form.get('reason') as string | null)?.trim() || undefined;
		if (!name) return fail(400, { blacklistError: 'Enter a company name.' });
		try {
			await api.addBlacklist(fetch, serverApiBase(), name, reason);
			return { blacklistOk: true, blacklistMessage: `Blacklisted ${name}.` };
		} catch (e) {
			return fail(failStatus(e), { blacklistError: errorReason(e) });
		}
	},

	// Kick off a background pass that finds company job boards we aren't watching.
	// Mutation stays server-side per convention; progress arrives over the shared
	// task stream, same as the dashboard's scrape.
	refreshCompanies: async ({ request, fetch }) => {
		const form = await request.formData();
		const reverify = form.get('reverify') === 'on';
		try {
			const { task_id } = await api.startCompanyRefresh(fetch, serverApiBase(), reverify);
			return { ok: true, task_id };
		} catch (e) {
			return fail(failStatus(e), { coverageError: errorReason(e) });
		}
	},

	// Add one company to the searched list. The backend probes the live ATS APIs,
	// so this action is seconds-slow by nature — the UI shows a busy state.
	addCompany: async ({ request, fetch }) => {
		const form = await request.formData();
		const query = (form.get('query') as string | null)?.trim() ?? '';
		if (!query) return fail(400, { companyError: 'Enter a company name or job-board URL.' });
		try {
			const result = await api.addWatchedCompany(fetch, serverApiBase(), query);
			// "already searched" is a 200 with a notice, not a failure — the company
			// is in the list either way, so the user just needs telling.
			return {
				companyOk: true,
				companyAlready: result.status === 'already_searched',
				companyMessage: result.message
			};
		} catch (e) {
			return fail(failStatus(e), { companyError: errorReason(e) });
		}
	},

	removeCompany: async ({ request, fetch }) => {
		const form = await request.formData();
		const id = formId(form);
		if (id === null) return fail(400, { companyError: 'Bad company id.' });
		try {
			await api.removeWatchedCompany(fetch, serverApiBase(), id);
			return { companyOk: true, companyAlready: false, companyMessage: '' };
		} catch (e) {
			return fail(failStatus(e), { companyError: errorReason(e) });
		}
	},

	removeBlacklist: async ({ request, fetch }) => {
		const form = await request.formData();
		const id = formId(form);
		if (id === null) return fail(400, { blacklistError: 'Bad entry id.' });
		try {
			await api.removeBlacklist(fetch, serverApiBase(), id);
			return { blacklistOk: true };
		} catch (e) {
			return fail(failStatus(e), { blacklistError: errorReason(e) });
		}
	}
};

function dedupe(items: string[]): string[] {
	const seen = new Set<string>();
	const out: string[] = [];
	for (const item of items) {
		const key = item.toLowerCase();
		if (seen.has(key)) continue;
		seen.add(key);
		out.push(item);
	}
	return out;
}
