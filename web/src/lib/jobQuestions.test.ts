import { describe, expect, it } from 'vitest';
import type { JobQuestion, JobQuestions } from '$lib/api';
import { isListed, questionKey, withAsked, withSaved } from './jobQuestions';

function q(question: string, extra: Partial<JobQuestion> = {}): JobQuestion {
	return {
		question,
		required: false,
		on_form: true,
		multiline: true,
		answer: null,
		note: null,
		from_saved: false,
		saved_for_later: false,
		updated_at: null,
		...extra
	};
}

const list = (...questions: JobQuestion[]): JobQuestions => ({
	form_read: true,
	reason: null,
	questions
});

describe('questionKey', () => {
	it('keeps lowercase words only, like the backend', () => {
		expect(questionKey('Why do you want to work at Acme?*')).toBe('why do you want to work at acme');
	});
});

describe('withSaved', () => {
	it("keeps a deleted form question, emptied, and drops a deleted hand-asked one", () => {
		const before = list(
			q('Why us?', { answer: 'Because.', note: 'Check it.', from_saved: true, updated_at: 'x' }),
			q('Notice period?', { on_form: false, answer: '2 weeks' })
		);
		const afterForm = withSaved(before, 'Why us?', null);
		expect(afterForm.questions[0]).toMatchObject({
			question: 'Why us?',
			answer: null,
			note: null,
			from_saved: false,
			updated_at: null
		});
		expect(withSaved(before, 'Notice period?', null).questions.map((r) => r.question)).toEqual([
			'Why us?'
		]);
	});

	it("takes the server's row but keeps the form's facts", () => {
		const before = list(q('Why us?', { required: true, multiline: false }));
		const saved = q('Why us?', {
			answer: 'Because.',
			on_form: false, // the save response doesn't know
			multiline: true,
			required: false,
			saved_for_later: true
		});
		expect(withSaved(before, 'Why us?', saved).questions[0]).toMatchObject({
			answer: 'Because.',
			saved_for_later: true,
			on_form: true,
			multiline: false,
			required: true
		});
	});

	it('leaves the list alone for a question it lacks', () => {
		const before = list(q('Why us?'));
		expect(withSaved(before, 'Other?', null)).toBe(before);
	});
});

describe('withAsked', () => {
	it('adds a hand-asked question at the end', () => {
		const after = withAsked(list(q('Why us?')), 'Favorite project?');
		expect(after.questions.map((r) => [r.question, r.on_form])).toEqual([
			['Why us?', true],
			['Favorite project?', false]
		]);
	});

	it("doesn't add a question the list already has, however it's worded", () => {
		const before = list(q('Why us?'));
		expect(withAsked(before, 'why US')).toBe(before);
	});

	it("starts a list when the form couldn't be read, from the server's row", () => {
		const after = withAsked(null, 'Favorite project?', q('Favorite project?', { answer: '' }));
		expect(after.form_read).toBe(false);
		expect(after.questions).toEqual([q('Favorite project?', { answer: '', on_form: false })]);
	});
});

describe('isListed', () => {
	it('matches a listed question however it is worded', () => {
		const l = list(q('Why do you want to work here?'));
		expect(isListed(l, 'WHY DO YOU WANT TO WORK HERE')).toBe(true);
		expect(isListed(l, 'Why here?')).toBe(false);
		expect(isListed(null, 'Why here?')).toBe(false);
	});
});
