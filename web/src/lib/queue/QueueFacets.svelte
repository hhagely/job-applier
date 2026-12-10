<script lang="ts">
	// The Queue's client-side facet chips (ease, source, unemployment) plus the
	// server-side status chips. Counts for ease/source/unemployment are over the
	// loaded rows; status counts are whole-queue totals the loader fetched.
	import { APPLICATION_STATUSES, statusLabel, type Job, type StatusFacet } from '$lib/api';
	import { isUsedForUnemployment } from '$lib/jobFilters';
	import { toggleIn, type UnempFilter } from '$lib/queueFilters';
	import { sourceInfo, type Ease } from '$lib/sources';

	let {
		jobs,
		statusCounts,
		selectedStatuses,
		onToggleStatus,
		activeEases = $bindable(),
		activeSources = $bindable(),
		activeUnemp = $bindable()
	}: {
		jobs: Job[];
		statusCounts: Partial<Record<StatusFacet, number>> | undefined;
		selectedStatuses: Set<StatusFacet>;
		onToggleStatus: (key: StatusFacet) => void;
		activeEases: Set<Ease>;
		activeSources: Set<string>;
		activeUnemp: Set<UnempFilter>;
	} = $props();

	const EASE_FILTERS: { key: Ease; label: string }[] = [
		{ key: 'easy', label: 'easy' },
		{ key: 'med', label: 'medium' },
		{ key: 'hard', label: 'hard' }
	];

	// Derived from the status list in api.ts so a new status shows up here too.
	// "none" (no application row) leads, labelled "unset".
	const STATUS_FILTERS: { key: StatusFacet; label: string }[] = [
		{ key: 'none', label: 'unset' },
		...APPLICATION_STATUSES.map((key) => ({ key, label: statusLabel(key) }))
	];

	const UNEMP_FILTERS: { key: UnempFilter; label: string }[] = [
		{ key: 'used', label: 'used' },
		{ key: 'unused', label: 'not used' }
	];

	// Whole-queue totals from /api/jobs/status-counts, NOT a count of the loaded
	// rows — a chip reading "applied 4" above a list of 52 was the original bug.
	function statusCount(key: StatusFacet): number {
		return statusCounts?.[key] ?? 0;
	}
	function easeCount(key: Ease): number {
		return jobs.filter((j) => sourceInfo(j.source).ease === key).length;
	}
	function sourceCount(key: string): number {
		return jobs.filter((j) => j.source === key).length;
	}
	function unempCount(key: UnempFilter): number {
		return jobs.filter((j) => isUsedForUnemployment(j) === (key === 'used')).length;
	}

	// Only offer source facets that actually appear in the current queue — plus any
	// still-active one, so a persisted filter for a source that has dropped out of
	// the queue stays visible (and unsettable) instead of silently emptying the list.
	const SOURCE_FILTERS = $derived(
		[...new Set([...jobs.map((j) => j.source), ...activeSources])].sort()
	);
</script>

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
			<button class="chip" aria-pressed={selectedStatuses.has(f.key)} onclick={() => onToggleStatus(f.key)}>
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

<style>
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
</style>
