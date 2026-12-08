import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { STATUS_FACETS, type Application, type FilterStatus, type Job, type SearchProfile, type StatusCounts, type StatusFacet } from '$lib/api';
import { FILTERS_STORAGE_KEY, type PersistedFilters } from '$lib/queueFilters';

// SvelteKit ambient modules the board imports.
vi.mock('$app/environment', () => ({ browser: false }));
vi.mock('$app/forms', () => ({ enhance: () => ({}) }));
vi.mock('$app/navigation', () => ({
	afterNavigate: vi.fn(),
	goto: vi.fn(),
	invalidateAll: vi.fn()
}));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/') } }));
vi.mock('$app/stores', () => ({
	page: {
		subscribe: (fn: (v: { url: URL }) => void) => {
			fn({ url: new URL('http://localhost/') });
			return () => {};
		}
	}
}));

import { tick } from 'svelte';
import { afterNavigate, goto } from '$app/navigation';
import type { AfterNavigate } from '@sveltejs/kit';
import Board from './+page.svelte';

function job(overrides: Partial<Job> = {}): Job {
	return {
		id: 1,
		source: 'greenhouse',
		url: 'https://e.com/1',
		title: 'Senior Engineer',
		remote: true,
		ingested_at: new Date().toISOString(),
		filter_status: 'passed',
		score: null,
		application: null,
		duplicate_of: null,
		...overrides
	};
}

/** Whole-queue status totals, as GET /api/jobs/status-counts returns them. */
function statusCounts(counts: Partial<Record<StatusFacet, number>> = {}): StatusCounts {
	const zeroed = Object.fromEntries(STATUS_FACETS.map((f) => [f, 0])) as Record<
		StatusFacet,
		number
	>;
	const merged = { ...zeroed, ...counts };
	return { counts: merged, total: Object.values(merged).reduce((a, b) => a + b, 0) };
}

function data(overrides: Record<string, unknown> = {}) {
	const jobs = (overrides.jobs as Job[]) ?? [job()];
	// Default the chip counts to the seeded rows, so a test that doesn't care
	// about the server/client split still sees chips for the jobs it passed in.
	const derived = statusCounts(
		jobs.reduce<Partial<Record<StatusFacet, number>>>((acc, j) => {
			const key = (j.application?.status ?? 'none') as StatusFacet;
			acc[key] = (acc[key] ?? 0) + 1;
			return acc;
		}, {})
	);
	return {
		jobs,
		filter_status: 'passed' as FilterStatus,
		include_duplicates: false,
		include_archived: false,
		statusCounts: derived,
		statuses: [] as StatusFacet[],
		q: '',
		matched: jobs.length,
		limit: 500,
		apiBase: '',
		aiProvider: 'claude' as string | null,
		counts: { jobs: 1, queue: 1, followups: 0, strong: 0 },
		profile: null,
		profiles: [] as SearchProfile[],
		...overrides
	};
}

function application(overrides: Partial<Application> = {}): Application {
	return {
		status: 'applied',
		notes: null,
		applied_at: '2026-07-01T00:00:00Z',
		updated_at: '2026-07-01T00:00:00Z',
		next_followup_at: null,
		last_contact_at: null,
		outcome: null,
		used_for_unemployment: false,
		used_for_unemployment_at: null,
		...overrides
	} as Application;
}

/** Seed the persisted filter state the Queue restores on mount. */
function persist(filters: Partial<PersistedFilters>) {
	localStorage.setItem(
		FILTERS_STORAGE_KEY,
		JSON.stringify({
			sortBy: 'score-desc',
			eases: [],
			sources: [],
			unscoredOnly: false,
			unemployment: [],
			minScoreInput: '',
			...filters
		})
	);
}

/** A filter chip, matched on the label that precedes its count span. */
function chip(label: string): HTMLElement | undefined {
	return screen
		.queryAllByRole('button')
		.find((b) => b.className.includes('chip') && b.textContent?.trim().startsWith(label));
}

/** Job titles currently rendered in the master list. */
function listedTitles(): string[] {
	const scroll = document.querySelector('.list-scroll') as HTMLElement;
	return within(scroll)
		.queryAllByText(/./, { selector: '.jr-title' })
		.map((el) => el.textContent ?? '');
}

// Both the persisted filters and the draft cart live in localStorage; clear it so
// a seeded filter in one test cannot leak into the next.
beforeEach(() => localStorage.clear());

describe('queue header actions', () => {
	// Scrape + score moved to the Dashboard; the queue header now carries
	// filter/draft-list controls only.
	it('has no Run scrape or Score pending controls', () => {
		render(Board, { props: { data: data() } });
		expect(screen.queryByRole('button', { name: /Run scrape/ })).toBeNull();
		expect(screen.queryByRole('button', { name: /Score pending/ })).toBeNull();
	});

	it('shows a Clear filters button, disabled when no filters are active', () => {
		render(Board, { props: { data: data() } });
		expect(screen.getByRole('button', { name: /Clear filters/ })).toBeDisabled();
	});

	it('shows a disabled "Draft list empty" button when the draft list is empty', () => {
		render(Board, { props: { data: data() } });
		expect(screen.getByRole('button', { name: /Draft list empty/ })).toBeDisabled();
	});

	it('prompts to set up AI for drafting when no provider is selected', () => {
		render(Board, { props: { data: data({ aiProvider: null }) } });
		const link = screen.getByRole('link', { name: /Draft list — set up AI/ });
		expect(link).toHaveAttribute('href', '/settings');
	});
});

// Regression: filter selections persist across sessions, so a facet can empty out
// between visits (every `new` job becomes `applied`, a source stops returning
// results). Hiding a chip that is still selected turned it into a ghost filter —
// it kept emptying the queue with nothing on screen to explain why, and no way to
// switch it off.
describe('queue filter chips', () => {
	const applied = job({ id: 1, application: application({ status: 'applied' }) });

	it('keeps a selected status chip visible after its facet empties out', () => {
		render(Board, { props: { data: data({ jobs: [applied], statuses: ['new'] }) } });

		const ghost = chip('new');
		expect(ghost).toBeDefined();
		expect(ghost).toHaveAttribute('aria-pressed', 'true');
		expect(ghost?.textContent).toContain('0');
	});

	it('still hides a zero-count status chip that is not selected', () => {
		render(Board, { props: { data: data({ jobs: [applied] }) } });

		expect(chip('screening')).toBeUndefined();
		expect(chip('applied')).toBeDefined();
	});

	it('keeps a selected source chip visible after that source leaves the queue', () => {
		persist({ sources: ['lever'] });
		render(Board, { props: { data: data({ jobs: [job({ id: 1, source: 'greenhouse' })] }) } });

		expect(chip('Lever')).toHaveAttribute('aria-pressed', 'true');
	});

	it('keeps a selected ease chip visible after its facet empties out', () => {
		// greenhouse is `easy`, so the `hard` facet has no jobs behind it.
		persist({ eases: ['hard'] });
		render(Board, { props: { data: data({ jobs: [job({ id: 1, source: 'greenhouse' })] }) } });

		expect(chip('hard')).toHaveAttribute('aria-pressed', 'true');
	});

	it('enables Clear filters so a restored ghost filter can be dropped', () => {
		render(Board, { props: { data: data({ jobs: [applied], statuses: ['new'] }) } });

		expect(screen.getByRole('button', { name: /Clear filters/ })).toBeEnabled();
	});
});

describe('queue unemployment filter', () => {
	const jobs = [
		job({ id: 1, title: 'Unused A', application: application({ used_for_unemployment: false }) }),
		job({ id: 2, title: 'Unused B', application: application({ used_for_unemployment: false }) }),
		job({ id: 3, title: 'Reported', application: application({ used_for_unemployment: true }) })
	];

	it('counts used / not-used jobs on the chips', () => {
		render(Board, { props: { data: data({ jobs }) } });

		expect(chip('not used')?.textContent).toContain('2');
		expect(chip('used')?.textContent).toContain('1');
	});

	it('narrows the list to jobs not yet reported', async () => {
		render(Board, { props: { data: data({ jobs }) } });
		expect(listedTitles()).toHaveLength(3);

		await fireEvent.click(chip('not used')!);

		expect(listedTitles()).toEqual(['Unused A', 'Unused B']);
	});

	it('narrows the list to jobs already reported', async () => {
		render(Board, { props: { data: data({ jobs }) } });

		await fireEvent.click(chip('used')!);

		expect(listedTitles()).toEqual(['Reported']);
	});
});

describe('show-archived toggle', () => {
	it('reflects include_archived in the chip pressed state', () => {
		render(Board, { props: { data: data({ include_archived: false }) } });
		expect(chip('Show archived')).toHaveAttribute('aria-pressed', 'false');
	});

	it('is pressed when archived jobs are being shown', () => {
		render(Board, { props: { data: data({ include_archived: true }) } });
		expect(chip('Show archived')).toHaveAttribute('aria-pressed', 'true');
	});
});

describe('Open N postings', () => {
	const openButton = () => screen.getByRole('button', { name: /^\s*Open \d+ posting/ });
	const selectAllVisible = () => fireEvent.click(screen.getByLabelText(/Select all visible/));

	beforeEach(() => {
		vi.spyOn(window, 'open').mockImplementation(() => null);
	});
	afterEach(() => vi.restoreAllMocks());

	it('opens each selected posting once and skips rows with no URL', async () => {
		const jobs = [
			job({ id: 1, url: 'https://e.com/a' }),
			job({ id: 2, url: 'https://e.com/a', title: 'Same posting, other source' }),
			job({ id: 3, url: '', title: 'No link' })
		];
		render(Board, { props: { data: data({ jobs }) } });
		await selectAllVisible();
		expect(openButton().textContent).toContain('Open 1 posting');
		await fireEvent.click(openButton());
		expect(window.open).toHaveBeenCalledTimes(1);
		expect(window.open).toHaveBeenCalledWith('https://e.com/a', '_blank', 'noopener');
	});

	it('is disabled when no selected row has a URL', async () => {
		render(Board, { props: { data: data({ jobs: [job({ id: 3, url: '' })] }) } });
		await fireEvent.click(screen.getByLabelText('select job'));
		expect(openButton()).toHaveProperty('disabled', true);
	});

	const batch = (length: number) =>
		Array.from({ length }, (_, i) =>
			job({ id: i + 1, url: `https://e.com/${i + 1}`, title: `Job ${i + 1}` })
		);

	it('asks before opening a big batch, and opens nothing when declined', async () => {
		render(Board, { props: { data: data({ jobs: batch(11) }) } });
		await selectAllVisible();
		await fireEvent.click(openButton());
		const dialog = screen.getByRole('dialog', { name: 'Open 11 postings?' });
		expect(window.open).not.toHaveBeenCalled();

		await fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
		expect(screen.queryByRole('dialog')).toBeNull();
		expect(window.open).not.toHaveBeenCalled();
	});

	it('opens every selected posting once the big batch is confirmed', async () => {
		render(Board, { props: { data: data({ jobs: batch(11) }) } });
		await selectAllVisible();
		await fireEvent.click(openButton());
		await fireEvent.click(screen.getByRole('button', { name: 'Open postings' }));
		expect(screen.queryByRole('dialog')).toBeNull();
		expect(window.open).toHaveBeenCalledTimes(11);
		expect(window.open).toHaveBeenCalledWith('https://e.com/11', '_blank', 'noopener');
	});

	it('skips the prompt at the threshold', async () => {
		render(Board, { props: { data: data({ jobs: batch(10) }) } });
		await selectAllVisible();
		await fireEvent.click(openButton());
		expect(screen.queryByRole('dialog')).toBeNull();
		expect(window.open).toHaveBeenCalledTimes(10);
	});
});

describe('queue search', () => {
	afterEach(() => {
		vi.mocked(goto).mockClear();
		vi.mocked(afterNavigate).mockClear();
		vi.useRealTimers();
	});

	/** The page's afterNavigate callback, run as SvelteKit would after landing on `href`. */
	async function landOn(href: string) {
		const cb = vi.mocked(afterNavigate).mock.lastCall![0];
		cb({ to: { url: new URL(href) } } as AfterNavigate);
		await tick();
	}

	function gotoUrl(call = 0): URL {
		return vi.mocked(goto).mock.calls[call][0] as URL;
	}

	function searchBox(): HTMLInputElement {
		return screen.getByRole('searchbox', { name: /Search by job title or company/ });
	}

	it('navigates with ?q= on Enter, keeping focus in the box', async () => {
		render(Board, { props: { data: data({ jobs: [job()] }) } });

		const box = searchBox();
		await fireEvent.input(box, { target: { value: '  Acme ' } });
		await fireEvent.keyDown(box, { key: 'Enter' });

		expect(goto).toHaveBeenCalledTimes(1);
		const [url, opts] = vi.mocked(goto).mock.calls[0];
		expect((url as URL).searchParams.get('q')).toBe('Acme');
		expect(opts).toMatchObject({ keepFocus: true, replaceState: true });
	});

	it('says the search matched nothing rather than the generic empty state', () => {
		render(Board, { props: { data: data({ jobs: [], q: 'globex' }) } });

		expect(screen.getByText(/No jobs match "globex"/)).toBeInTheDocument();
	});

	it('lets Clear filters drop an active search', async () => {
		render(Board, { props: { data: data({ jobs: [job()], q: 'acme' }) } });

		const clear = screen.getByRole('button', { name: /Clear filters/ });
		expect(clear).toBeEnabled();
		await fireEvent.click(clear);

		expect(goto).toHaveBeenCalledTimes(1);
		expect((vi.mocked(goto).mock.calls[0][0] as URL).searchParams.has('q')).toBe(false);
	});

	it('waits for typing to settle, then searches once for the last value', async () => {
		vi.useFakeTimers();
		render(Board, { props: { data: data({ jobs: [job()] }) } });

		const box = searchBox();
		for (const value of ['a', 'ac', 'acme']) await fireEvent.input(box, { target: { value } });
		vi.advanceTimersByTime(249);
		expect(goto).not.toHaveBeenCalled();

		vi.advanceTimersByTime(1);
		expect(goto).toHaveBeenCalledTimes(1);
		expect(gotoUrl().searchParams.get('q')).toBe('acme');
	});

	it('does not navigate when the box already matches the applied search', async () => {
		render(Board, { props: { data: data({ jobs: [job()], q: 'acme' }) } });

		const box = searchBox();
		await fireEvent.input(box, { target: { value: ' acme ' } });
		await fireEvent.keyDown(box, { key: 'Enter' });

		expect(goto).not.toHaveBeenCalled();
	});

	it('clears the search on Escape, and ignores Escape in an empty box', async () => {
		render(Board, { props: { data: data({ jobs: [job()], q: 'acme' }) } });

		const box = searchBox();
		await fireEvent.input(box, { target: { value: 'acme' } });
		await fireEvent.keyDown(box, { key: 'Escape' });
		expect(box.value).toBe('');
		expect(goto).toHaveBeenCalledTimes(1);
		expect(gotoUrl().searchParams.has('q')).toBe(false);

		await fireEvent.keyDown(box, { key: 'Escape' });
		expect(goto).toHaveBeenCalledTimes(1);
	});

	it('follows the URL after a navigation it did not start, dropping a pending search', async () => {
		vi.useFakeTimers();
		const { rerender } = render(Board, { props: { data: data({ jobs: [job()], q: 'acme' }) } });

		const box = searchBox();
		await fireEvent.input(box, { target: { value: 'acme co' } });
		// e.g. the sidebar's Queue link: same route, no search in the URL.
		await rerender({ data: data({ jobs: [job()], q: '' }) });
		await landOn('http://localhost/');

		expect(box.value).toBe('');
		vi.advanceTimersByTime(1000);
		expect(goto).not.toHaveBeenCalled();
	});

	it("keeps what was typed after the search's own navigation lands", async () => {
		const { rerender } = render(Board, { props: { data: data({ jobs: [job()] }) } });

		const box = searchBox();
		await fireEvent.input(box, { target: { value: 'acme' } });
		await fireEvent.keyDown(box, { key: 'Enter' });
		await fireEvent.input(box, { target: { value: 'acme co' } });
		await rerender({ data: data({ jobs: [job()], q: 'acme' }) });
		await landOn(gotoUrl().href);

		expect(box.value).toBe('acme co');
	});

	it('warns when a search fills the page, since there is no total to show', () => {
		const jobs = [job({ id: 1 }), job({ id: 2 })];
		render(Board, { props: { data: data({ jobs, q: 'engineer', matched: null, limit: 2 }) } });

		expect(screen.getByText(/Showing the 2 most recently added matches/)).toBeInTheDocument();
	});

	it('shows no cap note for a search below the page limit', () => {
		render(Board, { props: { data: data({ jobs: [job()], q: 'engineer', matched: null }) } });

		expect(screen.queryByText(/most recently added matches/)).toBeNull();
	});
});
