import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestEvent } from '@sveltejs/kit';

vi.mock('$lib/apiBase.server', () => ({ serverApiBase: () => 'http://test' }));

const { api } = vi.hoisted(() => ({
	api: {
		selectProvider: vi.fn(),
		uploadResume: vi.fn(),
		getSearchProfile: vi.fn(),
		saveSearchProfile: vi.fn(),
		startIngest: vi.fn()
	}
}));
vi.mock('$lib/api', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api')>()),
	api
}));

import { ApiError } from '$lib/api';
import { actions } from './+page.server';

type Failure = { status: number; data: Record<string, string> };

function event(form: Record<string, string | File> = {}): RequestEvent {
	const fd = new FormData();
	for (const [k, v] of Object.entries(form)) fd.set(k, v);
	return { request: { formData: async () => fd }, fetch: vi.fn() } as unknown as RequestEvent;
}

const run = (name: keyof typeof actions, form: Record<string, string | File> = {}) =>
	(actions[name] as (e: RequestEvent) => Promise<unknown>)(event(form));

beforeEach(() => {
	for (const fn of Object.values(api)) fn.mockReset();
});

describe('selectProvider', () => {
	it('refuses an empty choice without calling the API', async () => {
		const r = (await run('selectProvider', { provider: '' })) as Failure;
		expect(r.status).toBe(400);
		expect(api.selectProvider).not.toHaveBeenCalled();
	});

	it('sends a model only for Ollama', async () => {
		await run('selectProvider', { provider: 'claude', model: 'llama3.1' });
		expect(api.selectProvider).toHaveBeenLastCalledWith(expect.anything(), 'http://test', 'claude', undefined);
		await run('selectProvider', { provider: 'ollama', model: ' llama3.1 ' });
		expect(api.selectProvider).toHaveBeenLastCalledWith(
			expect.anything(),
			'http://test',
			'ollama',
			'llama3.1'
		);
	});

	it('passes a refused provider through as providerError', async () => {
		api.selectProvider.mockRejectedValue(new ApiError('422', 422, 'not installed'));
		const r = (await run('selectProvider', { provider: 'gemini' })) as Failure;
		expect(r.status).toBe(422);
		expect(r.data.providerError).toMatch(/not installed/);
	});
});

describe('uploadResume', () => {
	it('refuses a missing file', async () => {
		const r = (await run('uploadResume')) as Failure;
		expect(r.status).toBe(400);
		expect(api.uploadResume).not.toHaveBeenCalled();
	});

	it('returns the uploaded resume', async () => {
		const resume = { id: 7, original_filename: 'me.pdf' };
		api.uploadResume.mockResolvedValue(resume);
		const file = new File(['%PDF-1.4'], 'me.pdf', { type: 'application/pdf' });
		expect(await run('uploadResume', { file })).toEqual({ resume });
	});
});

describe('saveHomeState', () => {
	it('saves the state merged into the existing criteria', async () => {
		const cur = {
			role_titles: ['Senior Engineer'],
			title_terms: ['engineer'],
			seniority_terms: ['senior'],
			required_tech: ['typescript'],
			excluded_tech: ['angular'],
			extracted_skills: ['react'],
			home_state: null
		};
		api.getSearchProfile.mockResolvedValue(cur);
		expect(await run('saveHomeState', { home_state: 'Texas' })).toEqual({ stateSaved: true });
		expect(api.saveSearchProfile).toHaveBeenCalledWith(expect.anything(), 'http://test', {
			...cur,
			home_state: 'Texas'
		});
	});

	it('clears the state when "not set" is picked', async () => {
		api.getSearchProfile.mockResolvedValue({
			role_titles: [],
			title_terms: [],
			seniority_terms: [],
			required_tech: [],
			excluded_tech: [],
			extracted_skills: [],
			home_state: 'Texas'
		});
		await run('saveHomeState', { home_state: '' });
		expect(api.saveSearchProfile.mock.calls[0][2].home_state).toBeNull();
	});
});

describe('startIngest', () => {
	it('returns the task id for the wizard to watch', async () => {
		api.startIngest.mockResolvedValue({ task_id: 't-9' });
		expect(await run('startIngest')).toEqual({ task_id: 't-9' });
	});

	it('reports a refused start as ingestError', async () => {
		api.startIngest.mockRejectedValue(new ApiError('409', 409, 'a restore is running'));
		const r = (await run('startIngest')) as Failure;
		expect(r.status).toBe(409);
		expect(r.data.ingestError).toMatch(/restore/);
	});
});
