import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: {
		getFollowups: vi.fn(),
		getPreferences: vi.fn(),
		setFollowup: vi.fn(),
		setStatus: vi.fn(),
		bulkSetStatus: vi.fn()
	}
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { DAY_MS } from '$lib/date';
import { DEFAULT_GHOSTED_AFTER_DAYS } from '$lib/jobFilters';
import { actions, load } from './+page.server';

const NOW = Date.UTC(2026, 11, 9, 12);

function job(id: number, status: string, appliedDaysAgo: number) {
	return {
		id,
		application: {
			status,
			applied_at: new Date(NOW - appliedDaysAgo * DAY_MS).toISOString(),
			last_contact_at: null,
			next_followup_at: new Date(NOW - DAY_MS).toISOString(),
			outcome: null
		}
	};
}

type Fail = { status: number; data: { error: string } };
function event(form: [string, string][]): RequestEvent {
	const fd = new FormData();
	for (const [k, v] of form) fd.append(k, v);
	return { request: { formData: async () => fd }, fetch: vi.fn() } as unknown as RequestEvent;
}
const run = (name: keyof typeof actions, form: [string, string][] = []) =>
	(actions[name] as (e: RequestEvent) => Promise<unknown>)(event(form));
const runLoad = () =>
	(load as (e: unknown) => Promise<Record<string, unknown>>)({ fetch: vi.fn() });

beforeEach(() => {
	vi.useFakeTimers();
	vi.setSystemTime(NOW);
	for (const fn of Object.values(api)) fn.mockReset();
});
afterEach(() => vi.useRealTimers());

describe('followups load', () => {
	it('splits ghosted from due using the preference cut-off', async () => {
		api.getFollowups.mockResolvedValue([
			job(1, 'applied', 20),
			job(2, 'applied', 5),
			job(3, 'interviewing', 60)
		]);
		api.getPreferences.mockResolvedValue({ ghosted_after_days: 14 });
		const data = await runLoad();
		expect((data.ghosted as { id: number }[]).map((j) => j.id)).toEqual([1]);
		expect((data.due as { id: number }[]).map((j) => j.id)).toEqual([2, 3]);
		expect(data.ghostedAfterDays).toBe(14);
	});

	it('falls back to the default cut-off when preferences fail to load', async () => {
		api.getFollowups.mockResolvedValue([job(1, 'applied', DEFAULT_GHOSTED_AFTER_DAYS + 1)]);
		api.getPreferences.mockRejectedValue(new Error('down'));
		const data = await runLoad();
		expect(data.ghostedAfterDays).toBe(DEFAULT_GHOSTED_AFTER_DAYS);
		expect((data.ghosted as unknown[]).length).toBe(1);
	});
});

describe('followups actions', () => {
	it.each(['snooze', 'contacted', 'rejected', 'noResponse', 'setOutcome'] as const)(
		'%s rejects a missing or invalid id',
		async (name) => {
			for (const id of [undefined, '0', 'x']) {
				const r = (await run(name, id ? [['id', id]] : [])) as Fail;
				expect(r.status).toBe(400);
			}
			expect(api.setFollowup).not.toHaveBeenCalled();
			expect(api.setStatus).not.toHaveBeenCalled();
		}
	);

	it('snooze defaults to 7 days for a non-numeric value', async () => {
		await run('snooze', [['id', '5'], ['days', 'soon']]);
		expect(api.setFollowup).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, {
			next_followup_at: new Date(NOW + 7 * DAY_MS).toISOString()
		});
	});

	it('contacted records the contact and pushes the follow-up a week out', async () => {
		await run('contacted', [['id', '5']]);
		expect(api.setFollowup).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, {
			last_contact_at: new Date(NOW).toISOString(),
			next_followup_at: new Date(NOW + 7 * DAY_MS).toISOString()
		});
	});

	it("rejected sends status and outcome 'rejected'", async () => {
		await run('rejected', [['id', '5']]);
		expect(api.setStatus).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, 'rejected', {
			outcome: 'rejected'
		});
	});

	it("noResponse is no_response, never 'rejected'", async () => {
		await run('noResponse', [['id', '5']]);
		expect(api.setStatus).toHaveBeenCalledWith(
			expect.anything(),
			'http://test',
			5,
			'no_response',
			{ outcome: 'no response' }
		);
	});

	it('noResponseAll closes out exactly the posted ids', async () => {
		await run('noResponseAll', [
			['ids', '1'],
			['ids', '2'],
			['ids', 'junk']
		]);
		expect(api.bulkSetStatus).toHaveBeenCalledWith(
			expect.anything(),
			'http://test',
			[1, 2],
			'no_response',
			{ outcome: 'no response' }
		);
	});

	it('noResponseAll rejects an empty list', async () => {
		const r = (await run('noResponseAll')) as Fail;
		expect(r.status).toBe(400);
		expect(api.bulkSetStatus).not.toHaveBeenCalled();
	});

	it('setOutcome requires a non-blank outcome', async () => {
		const r = (await run('setOutcome', [['id', '5'], ['outcome', '   ']])) as Fail;
		expect(r.status).toBe(400);
		expect(r.data.error).toBe('outcome required');
		await run('setOutcome', [['id', '5'], ['outcome', 'offer']]);
		expect(api.setFollowup).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, {
			outcome: 'offer'
		});
	});
});
