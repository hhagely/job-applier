import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: {
		getJob: vi.fn(),
		setStatus: vi.fn(),
		listSearchProfiles: vi.fn(),
		getJobQuestions: vi.fn(),
		saveAnswer: vi.fn(),
		startAnswer: vi.fn(),
		deleteAnswer: vi.fn()
	}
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
		profileId: number | null;
		questions: Promise<Record<number, unknown>>;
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
	api.getJobQuestions.mockResolvedValue({ form_read: true, reason: null, questions: [] });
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
		expect(data).toMatchObject({ jobs: [], missing: [], profileId: null });
		expect(await data.questions).toEqual({});
	});

	it("streams each job's questions for the batch's profile, a failure as null", async () => {
		api.getJob.mockImplementation(async (_f: unknown, _b: string, id: number) => ({
			id,
			title: `Role ${id}`,
			url: `https://example.com/${id}`,
			company: null,
			application: null
		}));
		const listed = { form_read: true, reason: null, questions: [] };
		api.getJobQuestions.mockImplementation(async (_f: unknown, _b: string, id: number) => {
			if (id === 2) throw new ApiError('down', 502, 'unreachable');
			return listed;
		});
		const data = await runLoad('?ids=1,2&profile=4');
		expect(await data.questions).toEqual({ 1: listed, 2: null });
		expect(api.getJobQuestions).toHaveBeenCalledWith(expect.anything(), 'http://test', 1, 4);
	});
});

function post(action: string, form: [string, string][]) {
	const fd = new FormData();
	for (const [k, v] of form) fd.append(k, v);
	const request = new Request(`http://app/apply?/${action}`, { method: 'POST', body: fd });
	const e = { request, fetch: vi.fn(), params: {} } as unknown as RequestEvent;
	return (actions[action] as (e: RequestEvent) => Promise<unknown>)(e);
}

describe('answer actions', () => {
	it("saves an answer to the batch's profile", async () => {
		api.saveAnswer.mockResolvedValue({ question: 'Why us?', answer: 'Because.' });
		const result = await post('saveAnswer', [
			['job_id', '5'],
			['question', ' Why us? '],
			['answer', 'Because.'],
			['save_for_later', 'on'],
			['profile_id', '2']
		]);
		expect(api.saveAnswer).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, {
			question: 'Why us?',
			answer: 'Because.',
			save_for_later: true,
			profile_id: 2
		});
		expect(result).toMatchObject({ ok: true, saved: { answer: 'Because.' } });
	});

	it('takes a question out of the saved list when the box is unticked', async () => {
		api.saveAnswer.mockResolvedValue({ question: 'Why us?' });
		await post('saveAnswer', [
			['job_id', '5'],
			['question', 'Why us?'],
			['answer', 'Because.'],
			['save_for_later', 'false']
		]);
		expect(api.saveAnswer.mock.calls[0][3].save_for_later).toBe(false);
	});

	it('leaves the saved list alone when the form says nothing (adding a question)', async () => {
		api.saveAnswer.mockResolvedValue({ question: 'Why us?' });
		await post('saveAnswer', [
			['job_id', '5'],
			['question', 'Why us?']
		]);
		expect(api.saveAnswer.mock.calls[0][3].save_for_later).toBeUndefined();
	});

	it('deletes an answer for the batch profile', async () => {
		api.deleteAnswer.mockResolvedValue(undefined);
		const result = await post('deleteAnswer', [
			['job_id', '5'],
			['question', ' Why us? '],
			['profile_id', '2']
		]);
		expect(api.deleteAnswer).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, 'Why us?', 2);
		expect(result).toEqual({ ok: true });
	});

	it('refuses to delete without a question', async () => {
		const result = (await post('deleteAnswer', [
			['job_id', '5'],
			['question', ' ']
		])) as Fail;
		expect(result.status).toBe(400);
		expect(api.deleteAnswer).not.toHaveBeenCalled();
	});

	it("passes a failed delete's status through", async () => {
		api.deleteAnswer.mockRejectedValue(new ApiError('x', 404, 'No answer saved for that question.'));
		const result = (await post('deleteAnswer', [
			['job_id', '5'],
			['question', 'Why us?']
		])) as Fail;
		expect(result.status).toBe(404);
	});

	it('starts a draft, one line for a text box', async () => {
		api.startAnswer.mockResolvedValue({ task_id: 't1' });
		const result = await post('draftAnswer', [
			['job_id', '5'],
			['question', 'Years of React?'],
			['multiline', 'false']
		]);
		expect(api.startAnswer).toHaveBeenCalledWith(expect.anything(), 'http://test', 5, {
			question: 'Years of React?',
			multiline: false,
			profile_id: null
		});
		expect(result).toEqual({ ok: true, task_id: 't1', kind: 'answer' });
	});

	it('refuses a blank question without calling the API', async () => {
		const result = (await post('draftAnswer', [
			['job_id', '5'],
			['question', '   ']
		])) as Fail;
		expect(result.status).toBe(400);
		expect(api.startAnswer).not.toHaveBeenCalled();
	});

	it("passes the API's refusal through", async () => {
		api.saveAnswer.mockRejectedValue(new ApiError('x', 422, 'Answers over 2000 characters can\'t be saved for later forms.'));
		const result = (await post('saveAnswer', [
			['job_id', '5'],
			['question', 'Why us?'],
			['answer', 'x']
		])) as Fail;
		expect(result.status).toBe(422);
		expect(result.data.error).toMatch(/2000 characters/);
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
