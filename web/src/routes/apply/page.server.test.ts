import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: { getJob: vi.fn(), setStatus: vi.fn(), listSearchProfiles: vi.fn() }
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { ApiError } from '$lib/api';
import { actions, load } from './+page.server';

type Fail = { status: number; data: { error: string } };

async function runLoad(query: string) {
	const url = new URL(`http://app/apply${query}`);
	return (await (load as (e: unknown) => Promise<Record<string, unknown>>)({
		url,
		fetch: vi.fn()
	})) as {
		jobs: { id: number; company: string | null; status: string | null }[];
		missing: number[];
	};
}

function markApplied(form: [string, string][]) {
	const fd = new FormData();
	for (const [k, v] of form) fd.append(k, v);
	const request = new Request('http://app/apply?/markApplied', { method: 'POST', body: fd });
	const e = { request, fetch: vi.fn(), params: {} } as unknown as RequestEvent;
	return (actions.markApplied as (e: RequestEvent) => Promise<unknown>)(e);
}

beforeEach(() => {
	for (const fn of Object.values(api)) fn.mockReset();
	api.listSearchProfiles.mockResolvedValue([
		{ id: 1, name: 'Ada', is_active: true },
		{ id: 2, name: 'Grace', is_active: false }
	]);
});

describe('apply load', () => {
	it('loads each listed job and names the ones that failed', async () => {
		api.getJob.mockImplementation(async (_f: unknown, _b: string, id: number) => {
			if (id === 2) throw new ApiError('gone', 404, 'not found');
			return {
				id,
				title: `Role ${id}`,
				url: `https://example.com/${id}`,
				company: id === 1 ? { name: 'Acme' } : null,
				application: id === 1 ? { status: 'drafted' } : null
			};
		});
		const data = await runLoad('?ids=1,2,3,1,junk');
		expect(api.getJob).toHaveBeenCalledTimes(3);
		expect(data.jobs.map((j) => [j.id, j.company, j.status])).toEqual([
			[1, 'Acme', 'drafted'],
			[3, null, null]
		]);
		expect(data.missing).toEqual([2]);
	});

	it('loads nothing without ids', async () => {
		const data = await runLoad('');
		expect(api.getJob).not.toHaveBeenCalled();
		expect(data).toEqual({ jobs: [], missing: [], profileId: null });
	});
});

describe('markApplied', () => {
	const base: [string, string][] = [
		['job_id', '7'],
		['status', 'applied'],
		['next_followup_at', '2026-12-22']
	];

	it('sets applied with the follow-up date for the batch profile', async () => {
		const r = await markApplied([...base, ['profile_id', '1']]);
		expect(api.setStatus).toHaveBeenCalledWith(expect.anything(), 'http://test', 7, 'applied', {
			notes: undefined,
			next_followup_at: new Date('2026-12-22').toISOString()
		});
		expect(r).toEqual({ ok: true });
	});

	it('refuses once the person has switched profiles', async () => {
		const r = (await markApplied([...base, ['profile_id', '2']])) as Fail;
		expect(r.status).toBe(409);
		expect(api.setStatus).not.toHaveBeenCalled();
	});

	it('skips the profile check when the window named no profile', async () => {
		await markApplied(base);
		expect(api.listSearchProfiles).not.toHaveBeenCalled();
		expect(api.setStatus).toHaveBeenCalled();
	});

	it.each([
		[
			[
				['job_id', 'x'],
				['status', 'applied']
			],
			'invalid id'
		],
		[
			[
				['job_id', '7'],
				['status', 'applied'],
				['next_followup_at', 'garbage']
			],
			'invalid follow-up date'
		]
	] as [[string, string][], string][])('refuses bad input %#', async (form, error) => {
		const r = (await markApplied(form)) as Fail;
		expect(r.status).toBe(400);
		expect(r.data.error).toBe(error);
		expect(api.setStatus).not.toHaveBeenCalled();
	});

	it("keeps the API's status on failure", async () => {
		api.setStatus.mockRejectedValue(new ApiError('x', 503, 'busy'));
		const r = (await markApplied(base)) as Fail;
		expect(r.status).toBe(503);
		expect(r.data.error).toBe('busy');
	});
});
