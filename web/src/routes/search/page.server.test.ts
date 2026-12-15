import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isRedirect, type RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: {
		createSearchProfile: vi.fn(),
		activateSearchProfile: vi.fn(),
		updateSearchProfileMeta: vi.fn(),
		deleteSearchProfile: vi.fn(),
		saveSearchProfile: vi.fn(),
		getSearchProfile: vi.fn(),
		clearRecommendations: vi.fn(),
		startSuggestRoles: vi.fn(),
		setApplicationInfo: vi.fn(),
		getApplicationInfoFromResume: vi.fn(),
		getApplicationInfo: vi.fn(),
		listSearchProfiles: vi.fn(),
		listResumes: vi.fn(),
		listBlacklist: vi.fn(),
		getCompanyCoverage: vi.fn(),
		listWatchedCompanies: vi.fn(),
		listCountries: vi.fn()
	}
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { ApiError } from '$lib/api';
import { emptyApplicationInfo } from '$lib/applicationInfo';
import { actions, load } from './+page.server';

type Failure = { status: number; data: { profileError?: string; error?: string } };

function event(form: Record<string, string> = {}): RequestEvent {
	const fd = new FormData();
	for (const [k, v] of Object.entries(form)) fd.set(k, v);
	return { request: { formData: async () => fd }, fetch: vi.fn() } as unknown as RequestEvent;
}

// The actions are typed for SvelteKit's generated route types; tests call them
// with a hand-built event.
const run = (name: keyof typeof actions, form: Record<string, string>) =>
	(actions[name] as (e: RequestEvent) => Promise<unknown>)(event(form));

beforeEach(() => {
	for (const fn of Object.values(api)) fn.mockReset();
});

describe('profile actions reject a bad id before calling the API', () => {
	it.each([
		['activateProfile', {}],
		['activateProfile', { id: 'abc' }],
		['updateProfileMeta', { id: '0' }],
		['deleteProfile', { id: '-3' }],
		['deleteProfile', { id: '1.5' }]
	] as const)('%s %j -> 400', async (name, form) => {
		const r = (await run(name, form)) as Failure;
		expect(r.status).toBe(400);
		expect(r.data.profileError).toBe('Bad profile id.');
		expect(Object.values(api).every((fn) => fn.mock.calls.length === 0)).toBe(true);
	});
});

describe('createProfile', () => {
	it('fails 400 on a blank name', async () => {
		const r = (await run('createProfile', { name: '   ' })) as Failure;
		expect(r.status).toBe(400);
		expect(api.createSearchProfile).not.toHaveBeenCalled();
	});

	it('drops an invalid clone_from instead of sending it', async () => {
		api.createSearchProfile.mockResolvedValue({ name: 'Partner' });
		await run('createProfile', { name: ' Partner ', clone_from: 'abc' });
		expect(api.createSearchProfile).toHaveBeenCalledWith(
			expect.anything(),
			'http://test',
			'Partner',
			undefined
		);
	});

	it('passes a valid clone_from through', async () => {
		api.createSearchProfile.mockResolvedValue({ name: 'Copy' });
		await run('createProfile', { name: 'Copy', clone_from: '2' });
		expect(api.createSearchProfile).toHaveBeenCalledWith(expect.anything(), 'http://test', 'Copy', 2);
	});

	it("passes the API's status and reason through", async () => {
		api.createSearchProfile.mockRejectedValue(new ApiError('nope', 404, 'search profile 9 not found'));
		const r = (await run('createProfile', { name: 'X', clone_from: '9' })) as Failure;
		expect(r.status).toBe(404);
		expect(r.data.profileError).toContain('search profile 9 not found');
	});

	it('maps a call that never got an answer to 502', async () => {
		api.createSearchProfile.mockRejectedValue(new TypeError('fetch failed'));
		const r = (await run('createProfile', { name: 'X' })) as Failure;
		expect(r.status).toBe(502);
		expect(r.data.profileError).toContain('fetch failed');
	});
});

describe('activateProfile redirect_to', () => {
	beforeEach(() => {
		api.activateSearchProfile.mockResolvedValue({ name: 'B' });
	});

	it('redirects 303 to a same-origin path', async () => {
		const thrown = await run('activateProfile', { id: '2', redirect_to: '/jobs/3' }).catch((e) => e);
		expect(isRedirect(thrown)).toBe(true);
		expect(thrown).toMatchObject({ status: 303, location: '/jobs/3' });
	});

	it.each(['//evil.com', 'https://evil.com', 'evil.com', ''])(
		'does not redirect to %j',
		async (target) => {
			const r = await run('activateProfile', { id: '2', redirect_to: target });
			expect(r).toEqual({ profileOk: true, profileMessage: 'Switched to "B".' });
		}
	);

	it('does not redirect when activation fails', async () => {
		api.activateSearchProfile.mockRejectedValue(new ApiError('gone', 404, 'search profile 2 not found'));
		const r = (await run('activateProfile', { id: '2', redirect_to: '/' })) as Failure;
		expect(r.status).toBe(404);
	});
});

describe('updateProfileMeta', () => {
	it('renames, refusing a blank name', async () => {
		const r = (await run('updateProfileMeta', { id: '2', name: '  ' })) as Failure;
		expect(r.status).toBe(400);
		expect(api.updateSearchProfileMeta).not.toHaveBeenCalled();

		api.updateSearchProfileMeta.mockResolvedValue({});
		await run('updateProfileMeta', { id: '2', name: ' Sam ' });
		expect(api.updateSearchProfileMeta).toHaveBeenCalledWith(expect.anything(), 'http://test', 2, {
			name: 'Sam'
		});
	});
});

describe('deleteProfile', () => {
	it('passes the API refusal (deleting the active profile) through as 409', async () => {
		api.deleteSearchProfile.mockRejectedValue(
			new ApiError('conflict', 409, "can't delete the active profile")
		);
		const r = (await run('deleteProfile', { id: '1' })) as Failure;
		expect(r.status).toBe(409);
		expect(r.data.profileError).toContain("can't delete the active profile");
	});
});

describe('title keywords', () => {
	const saved = () => api.saveSearchProfile.mock.calls[0][2];

	it('save splits the textarea into title_terms', async () => {
		await run('save', { title_terms: 'project manager\nprogram manager, scrum master' });
		expect(saved().title_terms).toEqual(['project manager', 'program manager', 'scrum master']);
	});

	it('save passes the markets field through, and leaves markets out when absent', async () => {
		const markets = [{ country: 'GB', needs_sponsorship: true, hybrid_cities: ['Edinburgh'] }];
		await run('save', { markets: JSON.stringify(markets) });
		expect(saved().markets).toEqual(markets);

		api.saveSearchProfile.mockReset();
		await run('save', {});
		expect(saved().markets).toBeUndefined();
	});

	it('save reads the minimum salary: a number, blank clears it, absent leaves it', async () => {
		await run('save', { min_salary: '$150,000' });
		expect(saved().min_salary).toBe(150000);

		api.saveSearchProfile.mockReset();
		await run('save', { min_salary: '  ' });
		expect(saved().min_salary).toBeNull();

		api.saveSearchProfile.mockReset();
		await run('save', {});
		expect(saved().min_salary).toBeUndefined();
	});

	it('save refuses a minimum salary that is not a whole dollar amount', async () => {
		for (const bad of ['150k', '9'.repeat(400)]) {
			const r = (await run('save', { min_salary: bad })) as Failure;
			expect(r.status).toBe(400);
			expect(r.data.error).toContain('Minimum salary');
		}
		expect(api.saveSearchProfile).not.toHaveBeenCalled();
	});

	describe('acceptDraft', () => {
		beforeEach(() => {
			api.getSearchProfile.mockResolvedValue({
				role_titles: [],
				title_terms: ['project manager'],
				seniority_terms: [],
				required_tech: [],
				excluded_tech: [],
				extracted_skills: [],
				home_state: 'Missouri',
				recommendations_draft: { title_terms: ['Project Manager', 'program manager'] }
			});
		});

		it('append merges title_terms case-insensitively', async () => {
			await run('acceptDraft', { mode: 'append' });
			expect(saved().title_terms).toEqual(['project manager', 'program manager']);
			expect(saved().home_state).toBe('Missouri');
		});

		it('replace takes the draft title_terms', async () => {
			await run('acceptDraft', { mode: 'replace' });
			expect(saved().title_terms).toEqual(['Project Manager', 'program manager']);
		});
	});
});

describe('suggest', () => {
	it('returns the started task id for the runner to track', async () => {
		api.startSuggestRoles.mockResolvedValue({ task_id: 't-1' });
		expect(await run('suggest', {})).toEqual({ task_id: 't-1' });
	});

	it('passes the API refusal through as a failure', async () => {
		api.startSuggestRoles.mockRejectedValue(
			new ApiError('409', 409, 'no active resume — upload one on the Resume page')
		);
		const r = (await run('suggest', {})) as Failure;
		expect(r.status).toBe(409);
		expect(r.data.error).toMatch(/no active resume/);
	});
});

describe('application details actions', () => {
	it('saves the parsed form', async () => {
		api.setApplicationInfo.mockResolvedValue({});
		expect(await run('saveDetails', { first_name: ' Ada ', us_work_authorized: 'yes' })).toEqual({
			detailsSaved: true
		});
		const [, , info] = api.setApplicationInfo.mock.calls[0];
		expect(info).toMatchObject({ first_name: 'Ada', us_work_authorized: true, email: null });
	});

	it('hands back what was typed, with the reason, when the API refuses it', async () => {
		api.setApplicationInfo.mockRejectedValue(new ApiError('bad', 422, 'email: not an email address'));
		const r = (await run('saveDetails', { first_name: 'Ada', email: 'nope' })) as {
			status: number;
			data: { detailsError: string; detailsDraft: { first_name: string; email: string } };
		};
		expect(r.status).toBe(422);
		expect(r.data.detailsError).toBe('email: not an email address');
		expect(r.data.detailsDraft).toMatchObject({ first_name: 'Ada', email: 'nope' });
	});

	it('fills only the empty fields from the resume, without saving', async () => {
		api.getApplicationInfoFromResume.mockResolvedValue({
			...emptyApplicationInfo(),
			email: 'resume@example.com',
			city: 'St Louis'
		});
		const r = (await run('fillFromResume', { email: 'typed@example.com' })) as {
			detailsDraft: { email: string; city: string };
			detailsFilled: number;
		};
		expect(r.detailsDraft).toMatchObject({ email: 'typed@example.com', city: 'St Louis' });
		expect(r.detailsFilled).toBe(1);
		expect(api.setApplicationInfo).not.toHaveBeenCalled();
	});

	it('keeps the typed values when there is no resume to read', async () => {
		api.getApplicationInfoFromResume.mockRejectedValue(new ApiError('none', 404, 'no resume'));
		const r = (await run('fillFromResume', { phone: '314 555 0123' })) as {
			status: number;
			data: { detailsDraft: { phone: string } };
		};
		expect(r.status).toBe(404);
		expect(r.data.detailsDraft.phone).toBe('314 555 0123');
	});
});

describe('load', () => {
	it("gives null details, not empty ones, when they can't be read", async () => {
		api.getSearchProfile.mockResolvedValue({ id: 1 });
		api.listSearchProfiles.mockResolvedValue([]);
		api.listResumes.mockResolvedValue([{ id: 1, is_active: true }]);
		api.listBlacklist.mockResolvedValue([]);
		api.getCompanyCoverage.mockResolvedValue({});
		api.listWatchedCompanies.mockResolvedValue([]);
		api.listCountries.mockResolvedValue([]);
		api.getApplicationInfo.mockRejectedValue(new ApiError('down', 503, 'busy'));
		const result = (await (load as (e: unknown) => Promise<unknown>)({ fetch: vi.fn() })) as {
			applicationInfo: unknown;
			hasResume: boolean;
		};
		// Null makes the tab say it couldn't load; an empty set would be saved over the real one.
		expect(result.applicationInfo).toBeNull();
		expect(result.hasResume).toBe(true);
	});
});
