<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { browser } from '$app/environment';
	import { enhance } from '$app/forms';
	import { afterNavigate, goto, invalidateAll } from '$app/navigation';
	import { page } from '$app/state';
	import type { ApplicationStatus, Job, StatusFacet } from '$lib/api';
	import { createTaskRunner } from '$lib/taskRunner.svelte';
	import { defaultFollowupDate } from '$lib/date';
	import { draftCart } from '$lib/draftCart.svelte';
	import { isUsedForUnemployment } from '$lib/jobFilters';
	import {
		filterAndSort,
		loadFilters,
		parseQueryParam,
		QUEUE_QUERY_MAX,
		saveFilters,
		type SortKey,
		type UnempFilter
	} from '$lib/queueFilters';
	import ConfirmDialog from '$lib/ConfirmDialog.svelte';
	import JobDetailPane from '$lib/JobDetailPane.svelte';
	import JobListRow from '$lib/JobListRow.svelte';
	import ScoreProgress from '$lib/ScoreProgress.svelte';
	import Icon from '$lib/Icon.svelte';
	import { sourceInfo, type Ease } from '$lib/sources';
	import { toast } from '$lib/toast.svelte';
	import ProfileTag from '$lib/ProfileTag.svelte';
	import type { PageData } from './$types';

	let { data }: { data: PageData } = $props();
	// Whose view this is, shown only when there's more than one profile.

	const isManual = $derived(data.filter_status === 'manual');

	// Provider gate for the detail-pane draft generation (scrape + score now live
	// on the Dashboard).
	const hasProvider = $derived(Boolean(data.aiProvider));

	const EASE_FILTERS: { key: Ease; label: string }[] = [
		{ key: 'easy', label: 'easy' },
		{ key: 'med', label: 'medium' },
		{ key: 'hard', label: 'hard' }
	];

	const STATUS_FILTERS: { key: StatusFacet; label: string }[] = [
		{ key: 'none', label: 'unset' },
		{ key: 'new', label: 'new' },
		{ key: 'interested', label: 'interested' },
		{ key: 'drafted', label: 'drafted' },
		{ key: 'applied', label: 'applied' },
		{ key: 'screening', label: 'screening' },
		{ key: 'interviewing', label: 'interviewing' },
		{ key: 'rejected', label: 'rejected' },
		{ key: 'no_response', label: 'no response' },
		{ key: 'archived', label: 'archived' }
	];

	const BULK_STATUSES: ApplicationStatus[] = [
		'interested',
		'drafted',
		'applied',
		'screening',
		'interviewing',
		'rejected',
		'no_response',
		'archived'
	];

	let sortBy = $state<SortKey>('score-desc');
	let activeEases = $state<Set<Ease>>(new Set());
	let activeSources = $state<Set<string>>(new Set());
	let unscoredOnly = $state(false);
	let minScoreInput = $state('');

	const UNEMP_FILTERS: { key: UnempFilter; label: string }[] = [
		{ key: 'used', label: 'used' },
		{ key: 'unused', label: 'not used' }
	];
	let activeUnemp = $state<Set<UnempFilter>>(new Set());

	let filtersLoaded = $state(false);

	onMount(() => {
		const s = loadFilters();
		if (s) {
			if (typeof s.sortBy === 'string') sortBy = s.sortBy;
			if (Array.isArray(s.eases)) activeEases = new Set(s.eases);
			if (Array.isArray(s.sources)) activeSources = new Set(s.sources);
			if (typeof s.unscoredOnly === 'boolean') unscoredOnly = s.unscoredOnly;
			if (Array.isArray(s.unemployment)) activeUnemp = new Set(s.unemployment);
			if (typeof s.minScoreInput === 'string') minScoreInput = s.minScoreInput;
		}
		filtersLoaded = true;
	});

	$effect(() => {
		if (!browser || !filtersLoaded) return;
		saveFilters({
			sortBy,
			eases: [...activeEases],
			sources: [...activeSources],
			unscoredOnly,
			unemployment: [...activeUnemp],
			minScoreInput
		});
	});

	let selected = $state<Set<number>>(new Set());
	let bulkStatus = $state<ApplicationStatus>('interested');
	let submitting = $state(false);

	// Fallback for a bulk action that fails without a reason. Same reasoning as
	// StatusTrackingCard: this page never renders `form.error`, so a rejected
	// bulk apply was completely silent — the button just went back to "Apply"
	// with the selection intact, which reads as "the app ignored my click"
	// rather than "the database is busy, try again".
	const BULK_FAILED = 'Could not apply that to the selected jobs.';
	let copied = $state(false);
	let copyTimer: ReturnType<typeof setTimeout> | null = null;
	let selectedId = $state<number | null>(null);

	// --- Batch draft (the Draft-list header button): kick off a background draft
	// of every job in the cart via the configured AI provider. Progress flows over
	// the shared event stream (survives navigation); the layout invalidates data on
	// settle, so this hook only needs to empty the cart on success. ---
	const draftBatch = createTaskRunner({
		kind: 'draft_batch',
		onSettled: (snap) => {
			// Drafting finished — empty the cart so the same jobs aren't re-drafted on
			// the next run. Keep it on error so the user can retry the failed batch.
			if (snap.status === 'done') draftCart.clear();
		},
		failMessage: 'could not start drafting'
	});

	async function copySelectedIds() {
		const ids = [...selected].sort((a, b) => a - b).join(' ');
		try {
			await navigator.clipboard.writeText(ids);
			copied = true;
			if (copyTimer) clearTimeout(copyTimer);
			copyTimer = setTimeout(() => (copied = false), 1500);
		} catch {
			/* insecure context */
		}
	}

	function toggleIn<T>(set: Set<T>, key: T): Set<T> {
		const next = new Set(set);
		if (next.has(key)) next.delete(key);
		else next.add(key);
		return next;
	}

	function clearFilters() {
		activeEases = new Set();
		activeSources = new Set();
		unscoredOnly = false;
		activeUnemp = new Set();
		minScoreInput = '';
		// Status and search live in the URL (they are server-side queries), so
		// clearing them is one navigation rather than a state reset.
		cancelPendingSearch();
		searchInput = '';
		if (data.statuses.length > 0 || data.q) {
			const url = new URL(page.url);
			url.searchParams.delete('status');
			url.searchParams.delete('q');
			selectedId = null;
			goto(url, { invalidateAll: true });
		}
	}

	// --- Title/company search: server-side like status, so it finds a posting
	// anywhere in the queue, not just among the rows this page loaded. Typing
	// settles for a beat before navigating; replaceState keeps it to one history
	// entry, and keepFocus leaves the cursor in the box while the list reloads. ---

	const SEARCH_DEBOUNCE_MS = 250;
	let searchInput = $state(parseQueryParam(page.url.searchParams.get('q')));
	let searchTimer: ReturnType<typeof setTimeout> | null = null;

	function cancelPendingSearch() {
		if (searchTimer) clearTimeout(searchTimer);
		searchTimer = null;
	}

	function applySearch() {
		cancelPendingSearch();
		const next = parseQueryParam(searchInput);
		if (next === data.q) return;
		const url = new URL(page.url);
		if (next) url.searchParams.set('q', next);
		else url.searchParams.delete('q');
		selectedId = null;
		searchNavHref = url.href;
		goto(url, { keepFocus: true, noScroll: true, replaceState: true });
	}

	function onSearchInput() {
		cancelPendingSearch();
		searchTimer = setTimeout(applySearch, SEARCH_DEBOUNCE_MS);
	}

	function onSearchKey(e: KeyboardEvent) {
		if (e.key === 'Enter') applySearch();
		else if (e.key === 'Escape' && searchInput !== '') {
			e.preventDefault();
			searchInput = '';
			applySearch();
		}
	}

	// Any navigation the box didn't start (back/forward, the sidebar's Queue link,
	// a status chip) decides the search, so the box follows the URL and drops a
	// half-typed search, which would otherwise fire against the new URL and undo
	// that navigation. The box's own navigations are skipped: by the time they
	// land the user may have typed on, and syncing would eat those keystrokes.
	let searchNavHref: string | null = null;

	afterNavigate(({ to }) => {
		const ownSearch = searchNavHref !== null && to?.url.href === searchNavHref;
		searchNavHref = null;
		if (ownSearch) return;
		cancelPendingSearch();
		searchInput = data.q;
	});

	onDestroy(cancelPendingSearch);

	const minScore = $derived.by(() => {
		const n = Number(minScoreInput);
		return minScoreInput !== '' && Number.isFinite(n) ? n : null;
	});

	const visible = $derived(
		filterAndSort(data.jobs, {
			sortBy,
			eases: activeEases,
			sources: activeSources,
			unscoredOnly,
			unemployment: activeUnemp,
			minScore
		})
	);

	// Selected job for the detail pane; falls back to the first visible row.
	const selectedJob = $derived(
		data.jobs.find((j) => j.id === selectedId) ?? visible[0] ?? null
	);

	function selectJob(id: number) {
		selectedId = id;
	}

	// Base URL passed to the detail pane for its per-selection description/draft fetch.
	const base = $derived(data.apiBase ?? '');

	// --- "Open N postings": every selected job's original posting, one tab each.
	// window.open() has to run synchronously inside a click (an await first and a
	// browser blocks every tab), which is fine here: the selection is always rows
	// already loaded on this page, so their URLs are in hand. Electron opens them
	// all; a browser's popup blocker lets one through per click unless the user
	// allows popups for the site. ---
	// Opening a browser tab per job is slow and hard to undo, so a big batch asks first.
	const OPEN_ALL_CONFIRM_AT = 10;
	let confirmingOpen = $state(false);

	const selectedUrls = $derived([
		...new Set(data.jobs.filter((j) => selected.has(j.id) && j.url).map((j) => j.url))
	]);

	function openPostings() {
		// desktop/links.js's window-open handler hands each URL to the OS browser and denies
		// the Electron window, so window.open's return value says nothing here.
		for (const url of selectedUrls) window.open(url, '_blank', 'noopener');
	}

	function onOpenPostingsClick() {
		if (selectedUrls.length > OPEN_ALL_CONFIRM_AT) confirmingOpen = true;
		else openPostings();
	}

	const allVisibleSelected = $derived(
		visible.length > 0 && visible.every((j) => selected.has(j.id))
	);
	const someVisibleSelected = $derived(visible.some((j) => selected.has(j.id)));

	function toggleSelect(id: number) {
		selected = toggleIn(selected, id);
	}

	function toggleSelectAllVisible() {
		const next = new Set(selected);
		if (allVisibleSelected) for (const j of visible) next.delete(j.id);
		else for (const j of visible) next.add(j.id);
		selected = next;
	}

	function clearSelection() {
		selected = new Set();
	}

	// Toggle the checked rows against the cross-route draft cart, then drop the
	// selection — the rows' "in draft" tags and the header count are the feedback.
	// When every selected row is already in the cart the action removes them;
	// otherwise it adds (already-present ids are no-ops via draftCart.add).
	const allSelectedInCart = $derived(
		selected.size > 0 && [...selected].every((id) => draftCart.has(id))
	);

	function toggleSelectedInDraftCart() {
		if (allSelectedInCart) for (const id of selected) draftCart.remove(id);
		else for (const id of selected) draftCart.add(id);
		selected = new Set();
	}

	const selectedCount = $derived(selected.size);

	// Whole-queue totals from /api/jobs/status-counts, NOT a count of the loaded
	// rows — a chip reading "applied 4" above a list of 52 was the original bug.
	function statusCount(key: StatusFacet): number {
		return data.statusCounts?.counts[key] ?? 0;
	}
	function easeCount(key: Ease): number {
		return data.jobs.filter((j) => sourceInfo(j.source).ease === key).length;
	}
	function sourceCount(key: string): number {
		return data.jobs.filter((j) => j.source === key).length;
	}
	function unempCount(key: UnempFilter): number {
		return data.jobs.filter((j) => isUsedForUnemployment(j) === (key === 'used')).length;
	}

	// Only offer source facets that actually appear in the current queue — plus any
	// still-active one, so a persisted filter for a source that has dropped out of
	// the queue stays visible (and unsettable) instead of silently emptying the list.
	const SOURCE_FILTERS = $derived(
		[...new Set([...data.jobs.map((j) => j.source), ...activeSources])].sort()
	);

	let followupDate = $state<string>(defaultFollowupDate());

	function toggleDuplicates() {
		const url = new URL(page.url);
		if (data.include_duplicates) url.searchParams.delete('duplicates');
		else url.searchParams.set('duplicates', '1');
		goto(url, { invalidateAll: true });
	}

	// --- Status selection: a server-side filter, so it lives in the URL and each
	// change is a navigation. This is what makes "applied" mean every applied job
	// rather than the applied jobs that happened to be in the fetched page. ---

	const selectedStatuses = $derived(new Set(data.statuses));

	function setStatuses(next: StatusFacet[]) {
		const url = new URL(page.url);
		url.searchParams.delete('status');
		for (const s of next) url.searchParams.append('status', s);
		// The previously-selected row is usually not in the new result set.
		selectedId = null;
		goto(url, { invalidateAll: true });
	}

	function toggleStatus(key: StatusFacet) {
		setStatuses([...toggleIn(selectedStatuses, key)]);
	}

	// The server caps one view at `data.limit` rows. Only the archived facet gets
	// there in practice, but when it does the user must be told the list is partial
	// rather than being shown 500 rows as if they were all of them.
	const capped = $derived(
		data.matched !== null && data.jobs.length >= data.limit && data.matched > data.jobs.length
	);
	// A search has no total to compare against (the chip counts ignore it), so a
	// full page is the only sign there may be more: the server returns the newest
	// matches first.
	const searchCapped = $derived(data.q !== '' && data.jobs.length >= data.limit);

	function toggleArchived() {
		const url = new URL(page.url);
		if (data.include_archived) url.searchParams.delete('archived');
		else url.searchParams.set('archived', '1');
		selectedId = null;
		goto(url, { invalidateAll: true });
	}

	function switchQueue(manual: boolean) {
		const url = new URL(page.url);
		if (manual) url.searchParams.set('filter', 'manual');
		else url.searchParams.delete('filter');
		selectedId = null;
		goto(url, { invalidateAll: true });
	}

	const hasActiveFilters = $derived(
		data.statuses.length > 0 ||
			data.q !== '' ||
			activeEases.size > 0 ||
			activeSources.size > 0 ||
			activeUnemp.size > 0 ||
			unscoredOnly ||
			minScoreInput !== ''
	);

	// J / K move the detail selection through the visible list.
	function onQueueKey(e: KeyboardEvent) {
		const target = e.target as HTMLElement | null;
		if (target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)) return;
		if (e.metaKey || e.ctrlKey || e.altKey) return;
		const key = e.key.toLowerCase();
		if (key !== 'j' && key !== 'k') return;
		if (visible.length === 0) return;
		e.preventDefault();
		const cur = selectedJob ? visible.findIndex((j) => j.id === selectedJob.id) : -1;
		const ni = key === 'j' ? Math.min(cur + 1, visible.length - 1) : Math.max(cur - 1, 0);
		const next = visible[ni];
		if (next) {
			selectedId = next.id;
			document.getElementById(`jrow-${next.id}`)?.scrollIntoView({ block: 'nearest' });
		}
	}
</script>

<svelte:window onkeydown={onQueueKey} />

<div class="view-head">
	<div class="vh-titles">
		<h1>{isManual ? 'Manual review' : 'Queue'}</h1>
		<div class="vh-sub">
			<ProfileTag profiles={data.profiles} />{visible.length}{visible.length === data.jobs.length
				? ''
				: ` of ${data.jobs.length}`} jobs · sorted by match score
		</div>
	</div>
	<div class="vh-actions">
		<button class="btn" onclick={clearFilters} disabled={!hasActiveFilters}>Clear filters</button>
		{#if !hasProvider}
			<a
				class="btn primary"
				href="/settings"
				title="Select an AI CLI in Settings to draft in-app"
			>
				<Icon name="doc" size={15} stroke={2} /> Draft list — set up AI
			</a>
		{:else}
			<form method="POST" action="?/draftBatch" use:enhance={draftBatch.enhance}>
				{#each draftCart.ids as id (id)}
					<input type="hidden" name="ids" value={id} />
				{/each}
				<button
					type="submit"
					class="btn primary"
					disabled={draftCart.ids.length === 0 || draftBatch.busy}
					title={draftCart.ids.length === 0
						? 'Add jobs to your draft list first'
						: `Draft ${draftCart.ids.length} job${draftCart.ids.length === 1 ? '' : 's'} via ${data.aiProvider}`}
				>
					<Icon name="doc" size={15} stroke={2} />
					{#if draftBatch.busy}
						Drafting…
					{:else if draftCart.ids.length === 0}
						Draft list empty
					{:else}
						Draft {draftCart.ids.length} item{draftCart.ids.length === 1 ? '' : 's'}
					{/if}
				</button>
			</form>
		{/if}
		{#if selected.size > 0}
			<button
				class="btn"
				onclick={onOpenPostingsClick}
				disabled={selectedUrls.length === 0}
				title={`Open ${selectedUrls.length} original posting${selectedUrls.length === 1 ? '' : 's'} in your browser`}
			>
				<Icon name="external" size={13} stroke={2} />
				Open {selectedUrls.length} posting{selectedUrls.length === 1 ? '' : 's'}
			</button>
		{/if}
		<!-- Escape hatch for a draft list holding jobs not shown in the current view
		     (archived / other tab / hidden duplicate) — otherwise the count is stuck,
		     since the only other way to empty the cart is a successful draft batch. -->
		{#if draftCart.ids.length > 0}
			<button
				class="btn"
				onclick={() => draftCart.clear()}
				disabled={draftBatch.busy}
				title={`Empty the draft list (${draftCart.ids.length} job${draftCart.ids.length === 1 ? '' : 's'})`}
			>
				Clear draft list
			</button>
		{/if}
	</div>
</div>

{#if draftBatch.error && !draftBatch.snap}
	<div class="q-panels"><p class="err-text">{draftBatch.error}</p></div>
{/if}
{#if draftBatch.snap}
	<div class="q-panels">
		<ScoreProgress
			task={draftBatch.snap}
			onDismiss={draftBatch.dismiss}
			runningVerb="Drafting"
			doneVerb="Drafted"
			resultsLabel="drafts"
		/>
	</div>
{/if}

<div class="md">
	<!-- master list -->
	<div class="md-list">
		<div class="toolbar">
			<div class="qtabs">
				<button class="qtab" aria-pressed={!isManual} onclick={() => switchQueue(false)}>
					Review queue
				</button>
				<button class="qtab" aria-pressed={isManual} onclick={() => switchQueue(true)}>
					Manual review
				</button>
			</div>

			<input
				class="mini-input search"
				type="search"
				placeholder="Search title or company"
				aria-label="Search by job title or company"
				maxlength={QUEUE_QUERY_MAX}
				bind:value={searchInput}
				oninput={onSearchInput}
				onkeydown={onSearchKey}
			/>

			<div class="toolbar-row">
				<select class="mini-input" bind:value={sortBy} style="width:auto" aria-label="Sort">
					<option value="score-desc">Score (high → low)</option>
					<option value="score-asc">Score (low → high)</option>
					<option value="posted-desc">Posted (newest)</option>
					<option value="ingested-desc">Ingested (newest)</option>
					<option value="title-asc">Title (A → Z)</option>
				</select>
				<input class="mini-input" type="number" min="0" max="100" placeholder="min score" style="width:88px" bind:value={minScoreInput} aria-label="Minimum score" />
				<button class="chip" aria-pressed={unscoredOnly} onclick={() => (unscoredOnly = !unscoredOnly)}>Unscored only</button>
				<button class="chip" aria-pressed={data.include_duplicates} onclick={toggleDuplicates}>Show duplicates</button>
				<!-- A status selection already says exactly which statuses to return, so
				     this toggle has nothing left to decide — disable it rather than leave a
				     control that looks live and does nothing. -->
				<button class="chip" aria-pressed={data.include_archived} onclick={toggleArchived} disabled={data.statuses.length > 0} title={data.statuses.length > 0 ? 'Filtering by status already decides whether archived jobs are shown' : 'Include archived jobs (e.g. auto-archived low scores) so you can see why they were dropped'}>Show archived</button>
			</div>

			{#if !isManual}
				<div class="toolbar-row">
					<span class="lbl">Ease</span>
					{#each EASE_FILTERS as f (f.key)}
						{@const n = easeCount(f.key)}
						<!-- Keep an active facet visible even at count 0. A persisted filter
						     whose chip is hidden is a ghost: it still empties the list but the
						     user has no way to see or unset it. -->
						{#if n > 0 || activeEases.has(f.key)}
							<button class="chip" aria-pressed={activeEases.has(f.key)} onclick={() => (activeEases = toggleIn(activeEases, f.key))}>
								{f.label} <span class="c-n">{n}</span>
							</button>
						{/if}
					{/each}
				</div>
				<div class="toolbar-row">
					<span class="lbl">Source</span>
					{#each SOURCE_FILTERS as key (key)}
						{@const n = sourceCount(key)}
						{#if n > 0 || activeSources.has(key)}
							<button class="chip" aria-pressed={activeSources.has(key)} onclick={() => (activeSources = toggleIn(activeSources, key))}>
								{sourceInfo(key).label} <span class="c-n">{n}</span>
							</button>
						{/if}
					{/each}
				</div>
				<div class="toolbar-row">
					<span class="lbl">Status</span>
					{#each STATUS_FILTERS as f (f.key)}
						{@const n = statusCount(f.key)}
						{#if n > 0 || selectedStatuses.has(f.key)}
							<button class="chip" aria-pressed={selectedStatuses.has(f.key)} onclick={() => toggleStatus(f.key)}>
								{f.label} <span class="c-n">{n}</span>
							</button>
						{/if}
					{/each}
				</div>
				<div class="toolbar-row">
					<span class="lbl">Unemp.</span>
					{#each UNEMP_FILTERS as f (f.key)}
						<button class="chip" aria-pressed={activeUnemp.has(f.key)} onclick={() => (activeUnemp = toggleIn(activeUnemp, f.key))}>
							{f.label} <span class="c-n">{unempCount(f.key)}</span>
						</button>
					{/each}
				</div>
			{/if}
		</div>

		{#if capped}
			<p class="list-note">
				Showing {data.jobs.length.toLocaleString()} of {data.matched?.toLocaleString()} — narrow
				with another filter to see the rest.
			</p>
		{/if}
		{#if searchCapped}
			<p class="list-note">
				Showing the {data.jobs.length.toLocaleString()} most recently added matches — narrow
				the search to see older ones.
			</p>
		{/if}

		<div class="list-scroll">
			{#if data.jobs.length === 0 && data.q}
				<p class="list-empty">
					No jobs match "{data.q}"{data.statuses.length > 0
						? ' with that status'
						: data.include_archived
							? ''
							: ' (archived jobs are hidden)'}.
				</p>
			{:else if data.jobs.length === 0 && data.statuses.length > 0}
				<p class="list-empty">No jobs with that status.</p>
			{:else if data.jobs.length === 0}
				<p class="list-empty">Nothing here. Run a scrape from the Dashboard to pull new postings.</p>
			{:else if visible.length === 0}
				<p class="list-empty">No jobs match the current filters.</p>
			{:else}
				{#each visible as job (job.id)}
					<JobListRow
						{job}
						active={selectedJob?.id === job.id}
						selected={selected.has(job.id)}
						onSelect={() => selectJob(job.id)}
						onToggleSelect={() => toggleSelect(job.id)}
					/>
				{/each}
			{/if}
		</div>

		{#if selectedCount > 0}
			<div class="bulkbar">
				<b>{selectedCount}</b> selected
				<button type="button" class="btn sm primary" style="margin-left:auto" onclick={toggleSelectedInDraftCart} title={allSelectedInCart ? 'Remove the selected jobs from the draft list' : 'Add the selected jobs to the draft list'}>
					<Icon name="doc" size={13} stroke={2} /> {allSelectedInCart ? 'Remove from draft list' : 'Add to draft list'}
				</button>
				<button type="button" class="btn sm" onclick={copySelectedIds}>
					{copied ? 'Copied!' : 'Copy IDs'}
				</button>
				<button type="button" class="btn sm" onclick={clearSelection}>Clear</button>
			</div>
		{/if}

		<div class="list-foot">
			<label>
				<input
					type="checkbox"
					checked={allVisibleSelected}
					indeterminate={!allVisibleSelected && someVisibleSelected}
					onchange={toggleSelectAllVisible}
				/>
				Select all visible ({visible.length})
			</label>
			<span class="mono" style="margin-left:auto">{visible.length} shown</span>
		</div>
	</div>

	<!-- detail pane -->
	<JobDetailPane job={selectedJob} {hasProvider} apiBase={base} />
</div>

<ConfirmDialog
	open={confirmingOpen}
	title={`Open ${selectedUrls.length} postings?`}
	confirmLabel="Open postings"
	onConfirm={() => {
		confirmingOpen = false;
		openPostings();
	}}
	onCancel={() => (confirmingOpen = false)}
>
	Each posting opens in its own tab in your browser.
</ConfirmDialog>

{#if selectedCount > 0}
	<form
		method="POST"
		action="?/bulkStatus"
		class="floater action-bar"
		use:enhance={() => {
			submitting = true;
			return async ({ result, update }) => {
				submitting = false;
				if (result.type === 'success') {
					selected = new Set();
					await invalidateAll();
				} else if (result.type === 'failure') {
					const err = result.data?.error;
					toast(typeof err === 'string' && err ? err : BULK_FAILED);
				} else if (result.type === 'error') {
					toast(result.error instanceof Error ? result.error.message : BULK_FAILED);
				}
				await update({ reset: false });
			};
		}}
	>
		<span class="action-count">{selectedCount} selected</span>
		{#each [...selected] as id (id)}<input type="hidden" name="ids" value={id} />{/each}
		<label class="action-status">
			Status
			<select class="mini-input" name="status" bind:value={bulkStatus}>
				{#each BULK_STATUSES as s (s)}<option value={s}>{s}</option>{/each}
			</select>
		</label>
		{#if bulkStatus === 'applied'}
			<label class="action-status">
				Follow up
				<input class="mini-input" type="date" name="next_followup_at" bind:value={followupDate} />
			</label>
		{/if}
		<button type="submit" class="btn sm primary" disabled={submitting}>{submitting ? 'Applying…' : 'Apply'}</button>
		<span class="action-sep" aria-hidden="true"></span>
		<button type="submit" formaction="?/bulkUnemployment" name="used" value="true" class="btn sm" disabled={submitting} title="Mark selected as used for an unemployment claim">✓ Unemployment</button>
		<button type="submit" formaction="?/bulkUnemployment" name="used" value="false" class="btn sm ghost" disabled={submitting} title="Clear the unemployment flag on selected">Unmark</button>
		<span class="action-sep" aria-hidden="true"></span>
		<button type="button" class="btn sm" onclick={toggleSelectedInDraftCart} title={allSelectedInCart ? 'Remove the selected jobs from the draft list' : 'Add the selected jobs to the draft list'}>
			<Icon name="doc" size={13} stroke={2} /> {allSelectedInCart ? 'Remove from draft list' : 'Add to draft list'}
		</button>
		<button type="button" class="btn sm" onclick={copySelectedIds}>{copied ? 'Copied!' : 'Copy IDs'}</button>
		<button type="button" class="btn sm ghost" onclick={clearSelection}>Clear</button>
	</form>
{/if}

<style>
	.md {
		flex: 1;
		min-height: 0;
		display: flex;
	}
	.md-list {
		width: min(46%, 560px);
		flex: none;
		border-right: 1px solid var(--border);
		display: flex;
		flex-direction: column;
		min-height: 0;
	}
	.q-panels {
		flex: none;
		padding: 12px 16px 0;
	}
	.toolbar {
		flex: none;
		padding: 11px 14px;
		border-bottom: 1px solid var(--border);
		display: flex;
		flex-direction: column;
		gap: 10px;
	}
	.search {
		width: 100%;
	}
	.toolbar-row {
		display: flex;
		align-items: center;
		gap: 9px;
		flex-wrap: wrap;
	}
	.toolbar-row .lbl {
		font-size: 11px;
		font-weight: 640;
		letter-spacing: 0.05em;
		text-transform: uppercase;
		color: var(--faint);
		width: 52px;
		flex: none;
	}
	.qtabs {
		display: flex;
		gap: 4px;
		padding: 3px;
		background: var(--bg);
		border: 1px solid var(--border);
		border-radius: 9px;
	}
	.qtab {
		flex: 1;
		height: 29px;
		border-radius: 7px;
		font-size: 12px;
		font-weight: 560;
		color: var(--muted);
		display: flex;
		align-items: center;
		justify-content: center;
		gap: 7px;
	}
	.qtab:hover {
		color: var(--fg);
	}
	.qtab[aria-pressed='true'] {
		background: var(--surface);
		color: var(--fg);
		box-shadow: 0 1px 3px oklch(0% 0 0 / 0.16);
	}
	.list-scroll {
		flex: 1;
		min-height: 0;
		overflow-y: auto;
	}
	.list-empty {
		padding: 48px 20px;
		text-align: center;
		color: var(--faint);
		font-size: 13px;
	}
	.list-note {
		margin: 0;
		padding: 6px 12px;
		border-bottom: 1px solid var(--line);
		color: var(--faint);
		font-size: 12px;
	}
	.list-foot {
		flex: none;
		border-top: 1px solid var(--border);
		padding: 9px 14px;
		display: flex;
		align-items: center;
		gap: 10px;
		font-size: 12px;
		color: var(--muted);
		background: var(--surface);
	}
	.list-foot label {
		display: flex;
		align-items: center;
		gap: 8px;
		cursor: pointer;
	}
	.list-foot input {
		width: 15px;
		height: 15px;
		accent-color: var(--accent);
	}
	.bulkbar {
		flex: none;
		padding: 10px 14px;
		border-top: 1px solid var(--border);
		background: var(--accent-soft);
		display: flex;
		align-items: center;
		gap: 10px;
		font-size: 12.5px;
	}

	/* floating bottom bars (above the 27px status bar) */
	.floater {
		position: fixed;
		left: 50%;
		transform: translateX(-50%);
		bottom: 2.5rem;
		display: flex;
		align-items: center;
		gap: 0.7rem;
		padding: 0.55rem 0.85rem;
		background: var(--surface);
		border: 1px solid var(--border-2);
		border-radius: 12px;
		box-shadow: var(--shadow);
		font-size: 12.5px;
		z-index: 40;
		max-width: 92vw;
	}
	.action-bar {
		border-color: var(--accent);
		flex-wrap: wrap;
	}
	.action-count {
		color: var(--accent);
		font-weight: 600;
	}
	.action-status {
		display: inline-flex;
		align-items: center;
		gap: 0.4rem;
		color: var(--muted);
	}
	.action-sep {
		width: 1px;
		align-self: stretch;
		background: var(--border);
	}
</style>
