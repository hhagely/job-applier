import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ActionResult } from '@sveltejs/kit';
import type { JobQuestion } from '$lib/api';

// Keep the row form's enhance callback so a test can play out an action.
type Input = { action: URL; submitter: HTMLElement | null };
type After = (opts: { result: ActionResult; update: () => Promise<void> }) => Promise<void>;
type Submit = (input: Input) => After | void;
const { submits } = vi.hoisted(() => ({ submits: [] as Submit[] }));
vi.mock('$app/forms', () => ({
	enhance: (_node: HTMLFormElement, submit?: Submit) => {
		if (submit) submits.push(submit);
		return {};
	}
}));

import JobQuestionRow from './JobQuestionRow.svelte';

const question: JobQuestion = {
	question: 'Why us?',
	required: true,
	on_form: true,
	multiline: true,
	answer: 'Because.',
	note: null,
	from_saved: false,
	saved_for_later: false,
	updated_at: '2026-12-15T00:00:00Z'
};

function renderRow(onInsert?: (q: string, text: string) => Promise<string | null>) {
	const onSaved = vi.fn();
	render(JobQuestionRow, {
		props: {
			jobId: 4,
			q: question,
			hasProvider: true,
			drafting: false,
			draftBusy: false,
			draftEnhance: vi.fn(),
			onDraftStart: vi.fn(),
			onSaved,
			onInsert
		}
	});
	return { onSaved };
}

async function insert(result: ActionResult) {
	const submitter = screen.getByRole('button', { name: 'Insert into form' });
	const after = submits.at(-1)!({ action: new URL('http://app/apply?/saveAnswer'), submitter }) as After;
	await after({ result, update: async () => {} });
	await tick();
}

afterEach(() => {
	cleanup();
	submits.length = 0;
});

describe('JobQuestionRow Insert into form', () => {
	it('inserts only after the answer saved', async () => {
		const onInsert = vi.fn().mockResolvedValue(null);
		renderRow(onInsert);
		await insert({ type: 'failure', status: 422, data: { error: 'Too long.' } });
		expect(onInsert).not.toHaveBeenCalled();
		expect(screen.getByText('Too long.')).toBeInTheDocument();
	});

	it('puts the saved text in the form and says so', async () => {
		const onInsert = vi.fn().mockResolvedValue(null);
		const { onSaved } = renderRow(onInsert);
		await insert({ type: 'success', status: 200, data: { ok: true, saved: question } });
		expect(onSaved).toHaveBeenCalledWith(question);
		expect(onInsert).toHaveBeenCalledWith('Why us?', 'Because.');
		expect(screen.getByText('Saved and put in the form.')).toBeInTheDocument();
	});

	it("shows why the form didn't take it", async () => {
		renderRow(vi.fn().mockResolvedValue("Couldn't find that question on the form."));
		await insert({ type: 'success', status: 200, data: { ok: true, saved: question } });
		expect(screen.getByText("Couldn't find that question on the form.")).toBeInTheDocument();
	});

	it('says so when the window call itself fails', async () => {
		renderRow(vi.fn().mockRejectedValue(new Error('ipc gone')));
		await insert({ type: 'success', status: 200, data: { ok: true, saved: question } });
		expect(screen.getByText(/didn't take the answer/)).toBeInTheDocument();
	});

	it('offers Insert only where there is a form to insert into', () => {
		renderRow(undefined);
		expect(screen.queryByRole('button', { name: 'Insert into form' })).not.toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Redraft with AI' })).toBeInTheDocument();
	});

	it('marks Save as the next step once the text changes', async () => {
		renderRow(undefined);
		const save = screen.getByRole('button', { name: 'Save' });
		expect(save).not.toHaveClass('primary');
		await fireEvent.input(screen.getByRole('textbox'), { target: { value: 'Edited.' } });
		expect(save).toHaveClass('primary');
	});
});
