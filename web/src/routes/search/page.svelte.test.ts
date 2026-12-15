import { fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ActionResult, SubmitFunction } from '@sveltejs/kit';
import type { ApplicationInfo, SearchProfile } from '$lib/api';
import { emptyApplicationInfo } from '$lib/applicationInfo';

// Keep each enhanced form's submit handler (keyed by its action) so a test can
// play a form-action result through it.
const { submits, applyAction, pageState } = vi.hoisted(() => ({
	submits: new Map<string, SubmitFunction>(),
	applyAction: vi.fn(),
	// The tab comes from ?tab= in the URL; a test sets it with `openTab`.
	pageState: { url: new URL('http://localhost/search') }
}));
vi.mock('$app/state', () => ({ page: pageState }));
vi.mock('$app/forms', () => ({
	enhance: (form: HTMLFormElement, submit?: SubmitFunction) => {
		if (submit) submits.set(form.getAttribute('action') ?? '', submit);
		return {};
	},
	applyAction
}));

import Page from './+page.svelte';
import { taskStream } from '$lib/taskStream.svelte';
import type { TaskSnapshot } from '$lib/api';

function suggestTask(overrides: Partial<TaskSnapshot> = {}): TaskSnapshot {
	return {
		id: 't-suggest',
		kind: 'suggest_roles',
		ref: '1',
		status: 'running',
		done: 0,
		total: 1,
		results: [],
		errors: [],
		...overrides
	};
}

function openTab(tab: string | null): void {
	pageState.url = new URL(`http://localhost/search${tab ? `?tab=${tab}` : ''}`);
}

afterEach(() => {
	openTab(null);
	taskStream.tasks = {};
	submits.clear();
	applyAction.mockReset();
});

async function playSuggest(result: ActionResult): Promise<void> {
	const submit = submits.get('?/suggest');
	if (!submit) throw new Error('suggest form is not enhanced');
	const after = await submit({
		action: new URL('http://x/?/suggest'),
		formData: new FormData(),
		formElement: document.createElement('form'),
		controller: new AbortController(),
		submitter: null,
		cancel: () => {}
	});
	if (typeof after === 'function') await after({ result, update: vi.fn() } as never);
}

function profile(overrides: Partial<SearchProfile> = {}): SearchProfile {
	return {
		id: 1,
		name: 'Default',
		is_active: true,
		resume_id: 1,
		role_titles: [],
		title_terms: [],
		seniority_terms: [],
		required_tech: [],
		excluded_tech: [],
		extracted_skills: [],
		home_state: null,
		recommendations_draft: null,
		updated_at: null,
		using_defaults: true,
		...overrides
	};
}

function data(overrides = {}) {
	return {
		profile: profile(),
		profiles: [profile()],
		resumes: [
			{ id: 1, original_filename: 'me.pdf', is_active: true, uploaded_at: '2026-09-01T00:00:00Z' }
		],
		hasResume: true,
		apiBase: '',
		aiProvider: 'claude' as string | null,
		counts: { jobs: 1, queue: 1, followups: 0, strong: 0 },
		blacklist: [],
		watched: [],
		countries: [{ code: 'GB', name: 'United Kingdom', aliases: ['GBR', 'UK', 'Britain'] }],
		applicationInfo: emptyApplicationInfo() as ApplicationInfo | null,
		coverage: {
			total: 1432,
			enabled: 1430,
			by_source: { greenhouse: 1003, lever: 375 },
			last_checked_at: new Date().toISOString()
		},
		...overrides
	};
}

describe('search page Suggest-roles button', () => {
	it('prompts to set up AI when no provider is selected', () => {
		render(Page, { props: { data: data({ aiProvider: null }), form: null } });
		expect(screen.getByRole('link', { name: /Suggest roles — set up AI/ })).toHaveAttribute(
			'href',
			'/settings'
		);
	});

	it('enables the suggest button when a provider and resume exist', () => {
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('button', { name: /Suggest roles from resume/ })).toBeEnabled();
	});

	it('disables the suggest button without a resume', () => {
		render(Page, { props: { data: data({ hasResume: false }), form: null } });
		expect(screen.getByRole('button', { name: /Suggest roles from resume/ })).toBeDisabled();
	});

	it('shows the suggestion as busy while its task runs, from any page visit', () => {
		taskStream.tasks = { 't-suggest': suggestTask() };
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('button', { name: /Analyzing resume/ })).toBeDisabled();
	});

	it("ignores another profile's suggestion run", () => {
		taskStream.tasks = { 't-suggest': suggestTask({ ref: '2' }) };
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('button', { name: /Suggest roles from resume/ })).toBeEnabled();
	});

	it('shows why a suggestion run failed', () => {
		taskStream.tasks = {
			't-suggest': suggestTask({ status: 'error', errors: ['CLI exited 1'] })
		};
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByText('Suggestion failed: CLI exited 1')).toBeInTheDocument();
	});

	it('drops a stale action result once a suggestion run starts', async () => {
		// An earlier Dismiss left form.profile (draft-less) behind, and `profile`
		// prefers it over the loader's; the started run's result has to replace it
		// or the draft the run writes never shows.
		render(Page, {
			props: { data: data(), form: { ok: true, profile: profile(), message: 'Recommendations dismissed.' } }
		});
		const started: ActionResult = { type: 'success', status: 200, data: { task_id: 't-1' } };
		await playSuggest(started);
		expect(applyAction).toHaveBeenCalledWith(started);
	});

	it('keeps the page as it is when the suggestion cannot start', async () => {
		render(Page, { props: { data: data(), form: null } });
		await playSuggest({ type: 'failure', status: 409, data: { error: 'no active resume' } });
		expect(applyAction).not.toHaveBeenCalled();
	});

	it('renders a returned recommendation draft for accept/reject', () => {
		const rec = {
			role_titles: ['Staff Backend Engineer'],
			seniority_terms: ['staff'],
			required_tech: ['node'],
			excluded_tech: ['angular'],
			extracted_skills: ['Node.js'],
			rationale: 'Strong backend background.'
		};
		render(Page, {
			props: { data: data({ profile: profile({ recommendations_draft: rec }) }), form: null }
		});
		expect(screen.getByText('Recommendations')).toBeInTheDocument();
		expect(screen.getByText(/Staff Backend Engineer/)).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /Replace with these/ })).toBeInTheDocument();
	});
});

describe('search page state-of-residence field', () => {
	it('renders the state dropdown with the privacy disclaimer', () => {
		render(Page, { props: { data: data(), form: null } });

		const select = screen.getByRole('combobox', { name: /State of residence/i });
		expect(select).toBeInTheDocument();
		// Must submit under name="home_state" so the +page.server.ts save action's
		// readProfile() picks it up; a rename here would silently break persistence.
		expect(select).toHaveAttribute('name', 'home_state');
		expect(screen.getByRole('option', { name: 'Missouri' })).toBeInTheDocument();
		expect(screen.getByText(/only.*to filter jobs during ingest/i)).toBeInTheDocument();
	});

	it('preselects the saved home state', () => {
		render(Page, { props: { data: data({ profile: profile({ home_state: 'California' }) }), form: null } });

		const select = screen.getByRole('combobox', { name: /State of residence/i }) as HTMLSelectElement;
		expect(select.value).toBe('California');
	});
});

describe('search page company blacklist', () => {
	it('shows the blacklist card with an empty state', () => {
		render(Page, { props: { data: data(), form: null } });

		expect(screen.getByText('Company blacklist')).toBeInTheDocument();
		expect(screen.getByPlaceholderText('Company name')).toBeInTheDocument();
		expect(screen.getByText(/No companies blacklisted yet/i)).toBeInTheDocument();
	});

	it('lists blacklisted companies with their reason and a remove control', () => {
		openTab('companies');
		const props = data({
			blacklist: [
				{ id: 1, name: 'Evil Corp', normalized_name: 'evil', reason: 'no remote', created_at: '' },
				{ id: 2, name: 'Globex', normalized_name: 'globex', reason: null, created_at: '' }
			]
		});
		render(Page, { props: { data: props, form: null } });

		expect(screen.getByText('Evil Corp')).toBeInTheDocument();
		expect(screen.getByText('no remote')).toBeInTheDocument();
		expect(screen.getByText('Globex')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /Remove Evil Corp/ })).toBeInTheDocument();
		expect(screen.queryByText(/No companies blacklisted yet/i)).not.toBeInTheDocument();
	});
});

describe('search page company check', () => {
	it('shows the check-a-company card with no list until something is added', () => {
		render(Page, { props: { data: data(), form: null } });

		expect(screen.getByText('Check a company')).toBeInTheDocument();
		expect(screen.getByPlaceholderText('Company name or job-board URL')).toBeInTheDocument();
		expect(screen.queryByText(/Added this way/i)).not.toBeInTheDocument();
	});

	it('lists added companies with their board and a remove control', () => {
		openTab('companies');
		const props = data({
			watched: [
				{
					id: 3,
					source: 'greenhouse',
					slug: 'acme',
					label: 'Acme',
					enabled: true,
					last_job_count: 12,
					last_error: null,
					added_at: ''
				}
			]
		});
		render(Page, { props: { data: props, form: null } });

		expect(screen.getByText('Acme')).toBeInTheDocument();
		expect(screen.getByText(/greenhouse \/ acme/)).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /Remove Acme/ })).toBeInTheDocument();
		expect(screen.getByText(/Added this way/i)).toBeInTheDocument();
	});

	it('shows the already-searched notice as a warning, not an error', () => {
		render(Page, {
			props: {
				data: data(),
				form: {
					companyOk: true,
					companyAlready: true,
					companyMessage: 'Acme is already in your search list (greenhouse / acme) — not added again.'
				}
			}
		});

		expect(screen.getByText(/Acme is already in your search list/)).toBeInTheDocument();
	});
});

describe('search page Where you can work', () => {
	const marketsField = (container: HTMLElement) =>
		JSON.parse((container.querySelector('input[name="markets"]') as HTMLInputElement).value);
	const toggle = () => screen.getByRole('switch', { name: /Search outside the United States/ });

	async function addCountry(text: string) {
		await fireEvent.input(screen.getByLabelText('Add a country'), { target: { value: text } });
		await fireEvent.click(screen.getByRole('button', { name: 'Add country' }));
	}

	it('posts no other countries until the toggle is on', () => {
		const { container } = render(Page, { props: { data: data(), form: null } });
		expect(screen.queryByLabelText('Add a country')).not.toBeInTheDocument();
		expect(marketsField(container)).toEqual([]);
	});

	it('adds a country by alias and posts its settings', async () => {
		const { container } = render(Page, { props: { data: data(), form: null } });
		await fireEvent.click(toggle());
		await addCountry('uk');

		expect(screen.getByText('United Kingdom')).toBeInTheDocument();
		await fireEvent.click(screen.getByRole('checkbox', { name: /visa sponsorship/ }));
		await fireEvent.input(screen.getByPlaceholderText(/Edinburgh, Glasgow/), {
			target: { value: 'Edinburgh, Glasgow' }
		});
		expect(marketsField(container)).toEqual([
			{ country: 'GB', needs_sponsorship: true, hybrid_cities: ['Edinburgh', 'Glasgow'] }
		]);
	});

	it('rejects a country outside the list', async () => {
		render(Page, { props: { data: data(), form: null } });
		await fireEvent.click(toggle());
		await addCountry('Narnia');
		expect(screen.getByText(/isn't a country we can search/)).toBeInTheDocument();
	});

	it('seeds the editor from the saved profile', () => {
		const saved = profile({
			markets: [{ country: 'GB', needs_sponsorship: false, hybrid_cities: ['Glasgow'] }]
		});
		const { container } = render(Page, { props: { data: data({ profile: saved }), form: null } });
		expect(toggle()).toHaveAttribute('aria-checked', 'true');
		expect(marketsField(container)).toEqual([
			{ country: 'GB', needs_sponsorship: false, hybrid_cities: ['Glasgow'] }
		]);
	});
});

describe('search page tabs', () => {
	const panelOf = (el: HTMLElement) => el.closest('.sp-panel') as HTMLElement;

	it('opens on Criteria, with its Save button in the header', () => {
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('link', { name: 'Criteria' })).toHaveAttribute('aria-current', 'page');
		expect(screen.getByRole('button', { name: 'Save criteria' })).toBeInTheDocument();
		expect(panelOf(screen.getByText('Companies searched'))).not.toBeVisible();
	});

	it('falls back to Criteria for an unknown tab', () => {
		openTab('nope');
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('link', { name: 'Criteria' })).toHaveAttribute('aria-current', 'page');
	});

	it('shows the companies cards on the Companies tab, without the criteria Save', () => {
		openTab('companies');
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('link', { name: 'Companies' })).toHaveAttribute('aria-current', 'page');
		expect(panelOf(screen.getByText('Companies searched'))).toBeVisible();
		expect(screen.queryByRole('button', { name: 'Save criteria' })).toBeNull();
	});

	it('links each tab by its ?tab= value', () => {
		render(Page, { props: { data: data(), form: null } });
		expect(screen.getByRole('link', { name: 'Application details' })).toHaveAttribute(
			'href',
			'?tab=details'
		);
	});

	it('shows the saved application details on their tab', () => {
		openTab('details');
		const info = { ...emptyApplicationInfo(), email: 'ada@example.com' };
		render(Page, { props: { data: data({ applicationInfo: info }), form: null } });
		expect(screen.getByRole('textbox', { name: 'Email' })).toHaveValue('ada@example.com');
	});

	it('keeps what was typed, with the reason, after a refused save', () => {
		openTab('details');
		const typed = { ...emptyApplicationInfo(), phone: 'call me' };
		render(Page, {
			props: {
				data: data(),
				form: { detailsError: 'phone: not a phone number', detailsDraft: typed }
			}
		});
		expect(screen.getByRole('textbox', { name: 'Phone' })).toHaveValue('call me');
		expect(screen.getByText('phone: not a phone number')).toBeInTheDocument();
	});

	it("keeps unsaved typing and an unsaved fill through another action's reload", async () => {
		openTab('details');
		const stored = { ...emptyApplicationInfo(), email: 'ada@example.com' };
		const filled = { ...stored, city: 'St Louis' };
		const { rerender } = render(Page, {
			props: { data: data({ applicationInfo: stored }), form: { detailsDraft: filled, detailsFilled: 1 } }
		});
		const phone = screen.getByRole('textbox', { name: 'Phone' });
		await fireEvent.input(phone, { target: { value: '314 555 0123' } });

		// A blacklist add elsewhere on the page: new form result, reloaded data
		// (a fresh object with the same stored content).
		await rerender({
			data: data({ applicationInfo: { ...stored } }),
			form: { blacklistOk: true, blacklistMessage: 'Added.' }
		});
		expect(screen.getByRole('textbox', { name: 'Phone' })).toHaveValue('314 555 0123');
		expect(screen.getByRole('textbox', { name: 'City' })).toHaveValue('St Louis');
	});

	it('re-seeds from the stored details after a successful save', async () => {
		openTab('details');
		const filled = { ...emptyApplicationInfo(), city: 'St Louis' };
		const { rerender } = render(Page, {
			props: { data: data(), form: { detailsDraft: filled, detailsFilled: 1 } }
		});
		const saved = { ...emptyApplicationInfo(), city: 'Kirkwood' };
		await rerender({ data: data({ applicationInfo: saved }), form: { detailsSaved: true } });
		expect(screen.getByRole('textbox', { name: 'City' })).toHaveValue('Kirkwood');
	});

	it("says so rather than offering an empty form when the details didn't load", () => {
		openTab('details');
		render(Page, { props: { data: data({ applicationInfo: null }), form: null } });
		expect(screen.getByText(/Couldn't load your application details/)).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Save details' })).toBeNull();
	});
});
