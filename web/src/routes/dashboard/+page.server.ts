import { api, errorReason } from '$lib/api';
import { serverApiBase } from '$lib/apiBase.server';
import { isUnreviewed } from '$lib/jobFilters';
import { GOOD_MIN, scoreBand, STRONG_MIN } from '$lib/score';
import { fail } from '@sveltejs/kit';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ fetch }) => {
	const base = serverApiBase();
	const [jobs, followups, statusCounts, pending] = await Promise.all([
		// exclude_archived server-side: auto-archived low scorers outnumber live
		// ones several times over, so filtering them out client-side spent almost
		// the whole limit on rows this page throws away.
		api.listJobs(fetch, base, { filter_status: 'passed', exclude_archived: true, limit: 500 }),
		api.getFollowups(fetch, base),
		api.getStatusCounts(fetch, base, { filter_status: 'passed' }).catch(() => null),
		// What "Score pending" will run, asked of the selection the run itself
		// uses (same `include_stale` as the action below). Counting the loaded
		// jobs here instead is how the button once read 27 for a 200-job run.
		// A failed count only disables the button; it must not take the page down.
		api.getPendingScoreCount(fetch, base, true).catch(() => ({ count: 0, run_size: 0 }))
	]);
	const scored = jobs.filter((j) => j.score != null);

	const strong = scored.filter((j) => scoreBand(j.score?.score) === 'strong').length;
	// Whole-queue totals — these are lifetime counts, so they must not be limited
	// to the rows this page loaded (that read 21 of 52 applied before the fix).
	const applied = statusCounts?.counts.applied ?? 0;
	const rejected = statusCounts?.counts.rejected ?? 0;
	const unreviewed = jobs.filter(isUnreviewed).length;

	const avg =
		scored.length > 0
			? Math.round(scored.reduce((s, j) => s + (j.score?.score ?? 0), 0) / scored.length)
			: null;

	// Score distribution buckets.
	const dist = [
		{ label: `${STRONG_MIN}–100`, band: 'strong', n: scored.filter((j) => scoreBand(j.score?.score) === 'strong').length },
		{ label: `${GOOD_MIN}–${STRONG_MIN - 1}`, band: 'good', n: scored.filter((j) => scoreBand(j.score?.score) === 'good').length },
		{ label: `< ${GOOD_MIN}`, band: 'weak', n: scored.filter((j) => scoreBand(j.score?.score) === 'weak').length }
	];

	// By-source counts (descending).
	const bySourceMap = new Map<string, number>();
	for (const j of jobs) bySourceMap.set(j.source, (bySourceMap.get(j.source) ?? 0) + 1);
	const bySource = [...bySourceMap.entries()]
		.map(([source, n]) => ({ source, n }))
		.sort((a, b) => b.n - a.n);

	// Top unreviewed matches by score.
	const topMatches = scored
		.filter(isUnreviewed)
		.sort((a, b) => (b.score?.score ?? 0) - (a.score?.score ?? 0))
		.slice(0, 6);

	return {
		kpis: {
			jobs: jobs.length,
			scored: scored.length,
			unreviewed,
			strong,
			applied,
			rejected,
			followupsDue: followups.length,
			avg
		},
		// One run's size, and everything waiting when that's more than one run.
		pending: pending.run_size,
		pendingTotal: pending.count,
		dist,
		bySource,
		topMatches,
		followups: followups.slice(0, 5)
	};
};

export const actions: Actions = {
	// Kick off a background scoring run. The mutation stays server-side per
	// convention; the client then polls GET /api/ai/tasks/{id} for progress.
	scorePending: async ({ fetch }) => {
		try {
			const { task_id } = await api.startScorePending(fetch, serverApiBase(), {
				include_stale: true
			});
			return { ok: true, task_id };
		} catch (e) {
			// The API returns 409 when no provider is selected / no active resume.
			return fail(409, { error: errorReason(e) });
		}
	},

	// Kick off a background scrape of every source (needs no AI provider).
	runIngest: async ({ fetch }) => {
		try {
			const { task_id } = await api.startIngest(fetch, serverApiBase());
			return { ok: true, task_id, kind: 'ingest' };
		} catch (e) {
			return fail(500, { error: errorReason(e) });
		}
	}
};
