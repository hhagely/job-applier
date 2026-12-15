import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: { getJob: vi.fn(), bulkSetStatus: vi.fn() }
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
	const e = { request: { formData: async () => fd }, fetch: vi.fn() } as unknown as RequestEvent;
	return (actions.markApplied as (e: RequestEvent) => Promise<unknown>)(e);
}

beforeEach(() => {
	api.getJob.mockReset();
	api.bulkSetStatus.mockReset();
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
		expect(data).toEqual({ jobs: [], missing: [] });
	});
});

describe('markApplied', () => {
	it('sets applied with the follow-up date', async () => {
		const r = await markApplied([
			['id', '7'],
			['next_followup_at', '2026-12-22']
		]);
		expect(api.bulkSetStatus).toHaveBeenCalledWith(
			expect.anything(),
			'http://test',
			[7],
			'applied',
			{
				next_followup_at: new Date('2026-12-22').toISOString()
			}
		);
		expect(r).toEqual({ ok: true, id: 7 });
	});

	it.each([
		[[['id', 'x']], 'invalid job id'],
		[
			[
				['id', '7'],
				['next_followup_at', 'garbage']
			],
			'invalid follow-up date'
		]
	] as [[string, string][], string][])('refuses bad input %#', async (form, error) => {
		const r = (await markApplied(form)) as Fail;
		expect(r.status).toBe(400);
		expect(r.data.error).toBe(error);
		expect(api.bulkSetStatus).not.toHaveBeenCalled();
	});

	it("keeps the API's status on failure", async () => {
		api.bulkSetStatus.mockRejectedValue(new ApiError('x', 503, 'busy'));
		const r = (await markApplied([['id', '7']])) as Fail;
		expect(r.status).toBe(503);
		expect(r.data.error).toBe('busy');
	});
});
