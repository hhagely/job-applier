import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: {
		listJobs: vi.fn(),
		getStatusCounts: vi.fn(),
		bulkSetStatus: vi.fn(),
		bulkSetUnemployment: vi.fn(),
		startDraftBatch: vi.fn()
	}
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { ApiError } from '$lib/api';
import { actions, load } from './+page.server';

const counts = { total: 10, counts: { new: 4, applied: 2, archived: 3 } };

async function runLoad(query = '') {
	const url = new URL(`http://app/${query}`);
	return (await (load as (e: unknown) => Promise<Record<string, unknown>>)({
		url,
		fetch: vi.fn()
	})) as Record<string, unknown>;
}

function listParams() {
	return api.listJobs.mock.calls[0][2] as Record<string, unknown>;
}

type Fail = { status: number; data: { error: string } };
function event(form: [string, string][]): RequestEvent {
	const fd = new FormData();
	for (const [k, v] of form) fd.append(k, v);
	return { request: { formData: async () => fd }, fetch: vi.fn() } as unknown as RequestEvent;
}
const run = (name: keyof typeof actions, form: [string, string][] = []) =>
	(actions[name] as (e: RequestEvent) => Promise<unknown>)(event(form));

beforeEach(() => {
	for (const fn of Object.values(api)) fn.mockReset();
	api.listJobs.mockResolvedValue([]);
	api.getStatusCounts.mockResolvedValue(counts);
});

describe('queue load', () => {
	it("falls back to 'passed' for an unknown filter", async () => {
		const data = await runLoad('?filter=bogus');
		expect(data.filter_status).toBe('passed');
		expect(listParams().filter_status).toBe('passed');
	});

	it('keeps a valid filter', async () => {
		await runLoad('?filter=manual');
		expect(listParams().filter_status).toBe('manual');
	});

	it.each([
		['', true],
		['?archived=1', false],
		['?status=applied', false],
		['?status=applied&archived=1', false]
	])('exclude_archived for %j is %s', async (query, expected) => {
		await runLoad(query);
		expect(listParams().exclude_archived).toBe(expected);
	});

	it('passes the selected statuses through and counts them as matched', async () => {
		const data = await runLoad('?status=applied&status=new');
		expect(listParams().status).toEqual(['applied', 'new']);
		expect(data.matched).toBe(6);
	});

	it('reports matched as null during a search (the counts know nothing of it)', async () => {
		const data = await runLoad('?q=acme');
		expect(listParams().q).toBe('acme');
		expect(data.matched).toBeNull();
	});

	it('degrades to null status counts rather than failing the page', async () => {
		api.getStatusCounts.mockRejectedValue(new Error('down'));
		const data = await runLoad();
		expect(data.statusCounts).toBeNull();
		expect(data.matched).toBeNull();
	});
});

describe('bulkStatus', () => {
	it('rejects an unknown status', async () => {
		const r = (await run('bulkStatus', [['status', 'bogus'], ['ids', '1']])) as Fail;
		expect(r.status).toBe(400);
		expect(api.bulkSetStatus).not.toHaveBeenCalled();
	});

	it('rejects an empty or all-invalid selection', async () => {
		const r = (await run('bulkStatus', [
			['status', 'applied'],
			['ids', '0'],
			['ids', '-2'],
			['ids', '1.5'],
			['ids', 'x']
		])) as Fail;
		expect(r.status).toBe(400);
		expect(r.data.error).toBe('no jobs selected');
	});

	it('rejects a malformed follow-up date', async () => {
		const r = (await run('bulkStatus', [
			['status', 'applied'],
			['ids', '1'],
			['next_followup_at', 'garbage']
		])) as Fail;
		expect(r.status).toBe(400);
		expect(r.data.error).toBe('invalid follow-up date');
	});

	it('sends only the valid ids and reports the count', async () => {
		const r = await run('bulkStatus', [
			['status', 'interested'],
			['ids', '3'],
			['ids', 'nope'],
			['ids', '5']
		]);
		expect(api.bulkSetStatus).toHaveBeenCalledWith(
			expect.anything(),
			'http://test',
			[3, 5],
			'interested',
			{ next_followup_at: undefined }
		);
		expect(r).toEqual({ ok: true, count: 2, status: 'interested' });
	});

	it("keeps the API's status on failure", async () => {
		api.bulkSetStatus.mockRejectedValue(new ApiError('x', 503, 'busy'));
		const r = (await run('bulkStatus', [['status', 'applied'], ['ids', '1']])) as Fail;
		expect(r.status).toBe(503);
		expect(r.data.error).toBe('busy');
	});
});

describe('bulkUnemployment', () => {
	it('rejects an empty selection', async () => {
		const r = (await run('bulkUnemployment', [['used', 'true']])) as Fail;
		expect(r.status).toBe(400);
		expect(api.bulkSetUnemployment).not.toHaveBeenCalled();
	});

	it('flags the selected jobs', async () => {
		const r = await run('bulkUnemployment', [['used', 'true'], ['ids', '4']]);
		expect(api.bulkSetUnemployment).toHaveBeenCalledWith(expect.anything(), 'http://test', [4], true);
		expect(r).toEqual({ ok: true, count: 1 });
	});
});

describe('draftBatch', () => {
	it('rejects an empty draft list', async () => {
		const r = (await run('draftBatch')) as Fail;
		expect(r.status).toBe(400);
		expect(r.data.error).toBe('draft list is empty');
	});

	it('returns the task id on success', async () => {
		api.startDraftBatch.mockResolvedValue({ task_id: 't1' });
		expect(await run('draftBatch', [['ids', '2']])).toEqual({ ok: true, task_id: 't1', kind: 'draft' });
	});

	it("surfaces the API's 409 (no provider / no resume)", async () => {
		api.startDraftBatch.mockRejectedValue(new ApiError('x', 409, 'Pick an AI provider first.'));
		const r = (await run('draftBatch', [['ids', '2']])) as Fail;
		expect(r.status).toBe(409);
		expect(r.data.error).toBe('Pick an AI provider first.');
	});
});
