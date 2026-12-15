import { describe, expect, it } from 'vitest';
import { applyStateLabel, canMarkApplied, MAX_APPLY_JOBS, parseApplyIds } from './applyList';
import type { ApplyJob } from './desktop';

const job = (over: Partial<ApplyJob>): ApplyJob => ({
	id: 1,
	state: 'queued',
	message: null,
	url: null,
	hasDraft: null,
	filled: 0,
	needsYou: [],
	...over
});

describe('parseApplyIds', () => {
	it('keeps positive integer ids once, in order', () => {
		expect(parseApplyIds('3, 1,3,x,-2,0,1.5,,7')).toEqual([3, 1, 7]);
		expect(parseApplyIds(null)).toEqual([]);
	});

	it('caps the list', () => {
		const raw = Array.from({ length: 50 }, (_, i) => i + 1).join(',');
		expect(parseApplyIds(raw)).toHaveLength(MAX_APPLY_JOBS);
	});
});

describe('applyStateLabel', () => {
	it('counts only required questions as left for the person', () => {
		const ready = job({
			state: 'ready',
			filled: 6,
			needsYou: [
				{ label: 'Why us?', required: true },
				{ label: 'Pronouns', required: false }
			]
		});
		expect(applyStateLabel(ready)).toBe('Filled 6, 1 for you');
		expect(applyStateLabel(job({ state: 'ready', filled: 4 }))).toBe('Filled 4, ready to review');
	});

	it.each([
		['queued', 'Waiting'],
		['loading', 'Opening…'],
		['unsupported', 'Fill this one yourself'],
		['failed', "Couldn't fill"],
		['submitted', 'Submitted']
	] as const)('%s reads %s', (state, label) => {
		expect(applyStateLabel(job({ state }))).toBe(label);
	});

	it('counts what has been entered while filling', () => {
		expect(applyStateLabel(job({ state: 'filling', filled: 3 }))).toBe('Filling… 3 done');
	});

	it('reads Waiting before the window reports the job', () => {
		expect(applyStateLabel(undefined)).toBe('Waiting');
	});
});

describe('canMarkApplied', () => {
	it.each([null, 'new', 'interested', 'drafted', 'archived'] as const)(
		'offers it from %s',
		(status) => {
			expect(canMarkApplied(status)).toBe(true);
		}
	);

	it.each(['applied', 'screening', 'interviewing', 'rejected', 'no_response'] as const)(
		'never moves %s back to applied',
		(status) => {
			expect(canMarkApplied(status)).toBe(false);
		}
	);
});
