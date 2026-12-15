// The Applications window's job list (/apply): reading its `ids` query param and
// the words for each job's state.
import type { ApplicationStatus } from '$lib/api';
import type { ApplyJob } from '$lib/desktop';

/** Same cap as the window's own (desktop/apply-jobs.js MAX_JOBS). */
export const MAX_APPLY_JOBS = 30;

/** The `ids` query param ("3,1,7"): positive integer ids, once each, in order,
 * capped at {@link MAX_APPLY_JOBS}. */
export function parseApplyIds(raw: string | null): number[] {
	const ids: number[] = [];
	for (const part of (raw ?? '').split(',')) {
		const id = Number(part.trim());
		if (part.trim() && Number.isInteger(id) && id > 0 && !ids.includes(id)) ids.push(id);
		if (ids.length >= MAX_APPLY_JOBS) break;
	}
	return ids;
}

/** One short line for a job's row: what it's doing, or what's left for the person. */
export function applyStateLabel(job: ApplyJob | undefined): string {
	if (!job) return 'Waiting';
	switch (job.state) {
		case 'queued':
			return 'Waiting';
		case 'loading':
			return 'Opening…';
		case 'filling':
			return `Filling… ${job.filled} done`;
		case 'ready': {
			const left = job.needsYou.filter((q) => q.required).length;
			return left
				? `Filled ${job.filled}, ${left} for you`
				: `Filled ${job.filled}, ready to review`;
		}
		case 'unsupported':
			return 'Fill this one yourself';
		case 'failed':
			return "Couldn't fill";
		case 'submitted':
			return 'Submitted';
	}
}

/** Statuses that come before "applied", including "archived" (never pursued,
 * so applying moves it forward). From any other (applied, screening,
 * interviewing, rejected, no_response), marking applied would move the
 * application's history backwards. */
const BEFORE_APPLIED: readonly (ApplicationStatus | null)[] = [
	null,
	'new',
	'interested',
	'drafted',
	'archived'
];

/** Whether a job's "Mark applied" is offered: only while its status is still
 * before "applied" (no status counts as before). */
export function canMarkApplied(status: ApplicationStatus | null): boolean {
	return BEFORE_APPLIED.includes(status);
}
