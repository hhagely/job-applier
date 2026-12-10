import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isRedirect } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: {
		getCurrentResume: vi.fn(),
		getSelectedProvider: vi.fn(),
		listSearchProfiles: vi.fn(),
		listJobs: vi.fn(),
		getFollowups: vi.fn()
	}
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { ONBOARDING_DISMISSED_COOKIE } from '$lib/onboarding.server';
import { load } from './+layout.server';
import { actions as onboardingActions } from './onboarding/+page.server';

function cookieJar(initial: Record<string, string> = {}) {
	const store = { ...initial };
	return {
		store,
		get: vi.fn((k: string) => store[k]),
		set: vi.fn((k: string, v: string) => {
			store[k] = v;
		})
	};
}

async function runLoad(path = '/', cookies = cookieJar()) {
	return (load as (e: unknown) => Promise<Record<string, unknown>>)({
		fetch: vi.fn(),
		url: new URL(`http://app${path}`),
		cookies
	});
}

async function redirectOf(p: Promise<unknown>) {
	try {
		await p;
	} catch (e) {
		if (isRedirect(e)) return e;
		throw e;
	}
	return null;
}

const resume = { id: 1, original_filename: 'me.pdf' };

beforeEach(() => {
	for (const fn of Object.values(api)) fn.mockReset();
	api.getSelectedProvider.mockResolvedValue({ selected: 'claude' });
	api.listSearchProfiles.mockResolvedValue([]);
	api.listJobs.mockResolvedValue([]);
	api.getFollowups.mockResolvedValue([]);
});

describe('onboarding gate', () => {
	it('redirects a resume-less install to /onboarding', async () => {
		api.getCurrentResume.mockResolvedValue(null);
		const r = await redirectOf(runLoad('/'));
		expect(r?.location).toBe('/onboarding');
	});

	it('fails open when the resume check itself fails', async () => {
		api.getCurrentResume.mockRejectedValue(new Error('down'));
		expect(await redirectOf(runLoad('/'))).toBeNull();
	});

	it('honors the dismissed cookie', async () => {
		api.getCurrentResume.mockResolvedValue(null);
		const cookies = cookieJar({ [ONBOARDING_DISMISSED_COOKIE]: '1' });
		expect(await redirectOf(runLoad('/', cookies))).toBeNull();
	});

	it('never redirects from /onboarding itself', async () => {
		api.getCurrentResume.mockResolvedValue(null);
		expect(await redirectOf(runLoad('/onboarding'))).toBeNull();
	});

	it('marks an established install so it stops re-checking', async () => {
		api.getCurrentResume.mockResolvedValue(resume);
		const cookies = cookieJar();
		await runLoad('/', cookies);
		expect(cookies.store[ONBOARDING_DISMISSED_COOKIE]).toBe('1');
	});

	it('the wizard dismiss action sets the same cookie the gate reads', async () => {
		const cookies = cookieJar();
		const r = await redirectOf(
			(onboardingActions.dismiss as (e: unknown) => Promise<unknown>)({ cookies })
		);
		expect(r?.location).toBe('/dashboard');
		api.getCurrentResume.mockResolvedValue(null);
		expect(await redirectOf(runLoad('/', cookies))).toBeNull();
	});
});

describe('shell counts', () => {
	it('degrade to null when the queue fetch fails', async () => {
		api.getCurrentResume.mockResolvedValue(resume);
		api.listJobs.mockRejectedValue(new Error('down'));
		const data = await runLoad();
		expect(data.counts).toEqual({ jobs: null, queue: null, followups: null, strong: null });
	});

	it('count live, unreviewed, strong and due jobs', async () => {
		api.getCurrentResume.mockResolvedValue(resume);
		api.listJobs.mockResolvedValue([
			{ id: 1, application: null, score: { score: 85 } },
			{ id: 2, application: { status: 'applied' }, score: { score: 50 } }
		]);
		api.getFollowups.mockResolvedValue([{ id: 2 }]);
		const data = await runLoad();
		expect(data.counts).toEqual({ jobs: 2, queue: 1, followups: 1, strong: 1 });
	});
});
