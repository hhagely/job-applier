import { fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ActionResult, SubmitFunction } from '@sveltejs/kit';
import type { ProvidersResponse, TaskSnapshot } from '$lib/api';

// use:enhance is stubbed, but each form's submit handler is kept (keyed by its
// action) so a test can play a form-action result through it.
const { submits } = vi.hoisted(() => ({ submits: new Map<string, SubmitFunction>() }));
vi.mock('$app/forms', () => ({
	enhance: (form: HTMLFormElement, submit?: SubmitFunction) => {
		if (submit) submits.set(form.getAttribute('action') ?? '', submit);
		return {};
	}
}));

import Page from './+page.svelte';
import { taskStream } from '$lib/taskStream.svelte';

/** Submit `action`'s form and hand its enhance callback `result`. */
async function playAction(action: string, result: ActionResult): Promise<void> {
	const submit = submits.get(action);
	if (!submit) throw new Error(`no enhanced form for ${action}`);
	const after = await submit({
		action: new URL(`http://x/${action}`),
		formData: new FormData(),
		formElement: document.createElement('form'),
		controller: new AbortController(),
		submitter: null,
		cancel: () => {}
	});
	if (typeof after === 'function') await after({ result, update: vi.fn() } as never);
	await tick();
}

afterEach(() => {
	submits.clear();
	taskStream.tasks = {};
});

function makeData(overrides = {}) {
	return {
		// Layout data is merged into page data by SvelteKit; include its fields.
		profile: null,
		aiProvider: null,
		counts: { jobs: null, queue: null, followups: null, strong: null },
		profiles: [],
		apiBase: '',
		providers: {
			providers: [
				{ name: 'claude', display_name: 'Claude Code', tier: 'recommended', available: true, version: '2.1' },
				{ name: 'ollama', display_name: 'Ollama (local)', tier: 'best-effort', available: false, version: null }
			],
			selected: null,
			model: null
		} as ProvidersResponse,
		resume: null,
		searchProfile: null,
		...overrides
	};
}

describe('onboarding wizard', () => {
	it('starts on the AI provider step and lists detected providers', () => {
		render(Page, { props: { data: makeData() } });
		expect(screen.getByRole('heading', { name: /Welcome to job-applier/i })).toBeInTheDocument();
		expect(screen.getByText('Claude Code')).toBeInTheDocument();
		// An available provider is selectable; an unavailable one is disabled.
		expect(screen.getByRole('radio', { name: /Claude Code/ })).toBeEnabled();
		expect(screen.getByRole('radio', { name: /Ollama/ })).toBeDisabled();
	});

	it('shows install guidance when no AI CLI is available and still lets you continue', () => {
		const data = makeData({
			providers: {
				providers: [
					{ name: 'claude', display_name: 'Claude Code', tier: 'recommended', available: false, version: null }
				],
				selected: null,
				model: null
			} as ProvidersResponse
		});
		render(Page, { props: { data } });
		expect(screen.getByText(/No AI CLI detected/i)).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /Continue without AI/i })).toBeInTheDocument();
	});

	it('always offers a skip-setup escape hatch (not a hard gate)', () => {
		render(Page, { props: { data: makeData() } });
		expect(screen.getByRole('button', { name: /Skip setup for now/i })).toBeInTheDocument();
	});

	it('offers the optional state-of-residence selector on the fetch-jobs step', async () => {
		render(Page, { props: { data: makeData() } });
		// Advance to step 3 (AI provider -> Resume -> Fetch jobs).
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));

		expect(screen.getByRole('combobox', { name: /State of residence/i })).toBeInTheDocument();
		expect(screen.getByRole('option', { name: 'Missouri' })).toBeInTheDocument();
		expect(screen.getByText(/stored locally, never sent anywhere/i)).toBeInTheDocument();
	});

	it('preselects a home state already saved on the profile', async () => {
		render(Page, { props: { data: makeData({ searchProfile: { home_state: 'California' } }) } });
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));

		const select = screen.getByRole('combobox', { name: /State of residence/i }) as HTMLSelectElement;
		expect(select.value).toBe('California');
	});

	it('submits the picked state to the saveHomeState action', async () => {
		render(Page, { props: { data: makeData() } });
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));

		const select = screen.getByRole('combobox', { name: /State of residence/i }) as HTMLSelectElement;
		const form = select.form!;
		const submitted = vi.fn((e: Event) => e.preventDefault());
		form.addEventListener('submit', submitted);
		await fireEvent.change(select, { target: { value: 'Texas' } });

		expect(form.getAttribute('action')).toBe('?/saveHomeState');
		expect(select.name).toBe('home_state');
		expect(submitted).toHaveBeenCalledTimes(1);
	});

	it('posts the chosen provider through the selectProvider action', () => {
		render(Page, { props: { data: makeData() } });
		const save = screen.getByRole('button', { name: /Save & continue/i }) as HTMLButtonElement;
		expect(save.type).toBe('submit');
		expect(save.form?.getAttribute('action')).toBe('?/selectProvider');
		const hidden = save.form?.querySelector('input[name="provider"]') as HTMLInputElement;
		expect(hidden.value).toBe('claude');
	});

	it('moves to the resume step only when the provider save succeeds', async () => {
		render(Page, { props: { data: makeData() } });
		await playAction('?/selectProvider', {
			type: 'failure',
			status: 422,
			data: { providerError: 'claude is not logged in' }
		});
		expect(screen.getByText('claude is not logged in')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /Save & continue/i })).toBeInTheDocument();

		await playAction('?/selectProvider', { type: 'success', status: 200, data: { providerSaved: true } });
		expect(screen.getByText(/Upload your resume PDF/)).toBeInTheDocument();
	});

	it('shows the uploaded resume, or why the upload was refused', async () => {
		render(Page, { props: { data: makeData() } });
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await playAction('?/uploadResume', {
			type: 'failure',
			status: 422,
			data: { resumeError: 'not a PDF' }
		});
		expect(screen.getByText('not a PDF')).toBeInTheDocument();

		await playAction('?/uploadResume', {
			type: 'success',
			status: 200,
			data: { resume: { id: 3, original_filename: 'cv.pdf', page_count: 2 } }
		});
		expect(screen.getByText('cv.pdf')).toBeInTheDocument();
		expect(screen.queryByText('not a PDF')).not.toBeInTheDocument();
	});

	it('reports a home-state save as saved, or its error', async () => {
		render(Page, { props: { data: makeData() } });
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await playAction('?/saveHomeState', { type: 'success', status: 200, data: { stateSaved: true } });
		expect(screen.getByText(/Saved/)).toBeInTheDocument();
		await playAction('?/saveHomeState', { type: 'failure', status: 422, data: { stateError: 'unknown state' } });
		expect(screen.getByText('unknown state')).toBeInTheDocument();
	});

	it("follows the first scrape's progress and failure from the task stream", async () => {
		render(Page, { props: { data: makeData() } });
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		await fireEvent.click(screen.getByRole('button', { name: /Skip this step/i }));
		const snap: TaskSnapshot = {
			id: 't-ingest',
			kind: 'ingest',
			status: 'running',
			done: 3,
			total: 10,
			results: [],
			errors: []
		};
		taskStream.tasks = { [snap.id]: snap };
		await tick();
		expect(screen.getByText(/Fetching… 3\/10 sources/)).toBeInTheDocument();

		taskStream.tasks = { [snap.id]: { ...snap, status: 'error', errors: ['network down'] } };
		await tick();
		expect(screen.getByText('Ingest failed: network down')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
	});
});
