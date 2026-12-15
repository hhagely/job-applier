import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isHttpError } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: { getJob: vi.fn(), getDraft: vi.fn(), getScoreHistory: vi.fn(), getJobQuestions: vi.fn() }
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { ApiError } from '$lib/api';
import { actions, load } from './+page.server';

const runLoad = (id: string) =>
	(load as (e: unknown) => Promise<Record<string, unknown>>)({ params: { id }, fetch: vi.fn() });

async function statusOf(p: Promise<unknown>): Promise<number | null> {
	try {
		await p;
		return null;
	} catch (e) {
		if (isHttpError(e)) return e.status;
		throw e;
	}
}

beforeEach(() => {
	for (const fn of Object.values(api)) fn.mockReset();
	api.getDraft.mockResolvedValue(null);
	api.getScoreHistory.mockResolvedValue([]);
	api.getJobQuestions.mockResolvedValue({ form_read: false, reason: 'n/a', questions: [] });
});

describe('/jobs/[id] load', () => {
	it.each(['abc', '0', '-1', '1.5'])('400s on id %j without calling the API', async (id) => {
		expect(await statusOf(runLoad(id))).toBe(400);
		expect(api.getJob).not.toHaveBeenCalled();
	});

	it('passes an upstream status through (a busy DB is not "gone")', async () => {
		api.getJob.mockRejectedValue(new ApiError('x', 503, 'busy'));
		expect(await statusOf(runLoad('7'))).toBe(503);
	});

	it('keeps a real 404', async () => {
		api.getJob.mockRejectedValue(new ApiError('x', 404, 'not found'));
		expect(await statusOf(runLoad('7'))).toBe(404);
	});

	it('maps a status-less failure to 500', async () => {
		api.getJob.mockRejectedValue(new Error('ECONNREFUSED'));
		expect(await statusOf(runLoad('7'))).toBe(500);
	});

	it('loads the canonical posting for a duplicate', async () => {
		api.getJob.mockImplementation(async (_f: unknown, _b: string, id: number) =>
			id === 7 ? { id: 7, duplicate_of: 3 } : { id: 3, duplicate_of: null }
		);
		const data = await runLoad('7');
		expect((data.canonical as { id: number }).id).toBe(3);
	});

	it('has no canonical for an original posting', async () => {
		api.getJob.mockResolvedValue({ id: 7, duplicate_of: null });
		expect((await runLoad('7')).canonical).toBeNull();
		expect(api.getJob).toHaveBeenCalledTimes(1);
	});

	it("streams the form's questions, and a failure leaves them empty", async () => {
		api.getJob.mockResolvedValue({ id: 7, duplicate_of: null });
		api.getJobQuestions.mockRejectedValue(new ApiError('x', 502, 'unreachable'));
		const data = await runLoad('7');
		expect(await data.questions).toBeNull();
	});
});

describe('/jobs/[id] actions', () => {
	it('carries the answer actions', () => {
		expect(Object.keys(actions)).toEqual(
			expect.arrayContaining(['draftAnswer', 'saveAnswer', 'deleteAnswer'])
		);
	});
});
