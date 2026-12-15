import { describe, expect, it } from 'vitest';
import {
	applicationInfoFromForm,
	emptyApplicationInfo,
	mergeSuggestions,
	yesNoValue
} from './applicationInfo';

function formOf(entries: [string, string][]): FormData {
	const fd = new FormData();
	for (const [k, v] of entries) fd.append(k, v);
	return fd;
}

describe('applicationInfoFromForm', () => {
	it('trims text, blanks to null, and reads the yes/no selects', () => {
		const info = applicationInfoFromForm(
			formOf([
				['first_name', '  Ada '],
				['email', ''],
				['us_work_authorized', 'yes'],
				['needs_sponsorship', 'no']
			])
		);
		expect(info.first_name).toBe('Ada');
		expect(info.email).toBeNull();
		expect(info.phone).toBeNull();
		expect(info.us_work_authorized).toBe(true);
		expect(info.needs_sponsorship).toBe(false);
	});

	it('reads "Not set" (and anything unexpected) as null', () => {
		const info = applicationInfoFromForm(
			formOf([
				['us_work_authorized', ''],
				['needs_sponsorship', 'maybe']
			])
		);
		expect(info.us_work_authorized).toBeNull();
		expect(info.needs_sponsorship).toBeNull();
	});

	it('pairs question/answer rows and drops rows with no question', () => {
		const info = applicationInfoFromForm(
			formOf([
				['question', 'Notice period'],
				['answer', ' 2 weeks '],
				['question', '  '],
				['answer', 'orphan answer'],
				['question', 'Pronouns'],
				['answer', '']
			])
		);
		expect(info.custom_answers).toEqual([
			{ question: 'Notice period', answer: '2 weeks' },
			{ question: 'Pronouns', answer: '' }
		]);
	});
});

describe('mergeSuggestions', () => {
	it('fills only empty text fields and counts them', () => {
		const typed = {
			...emptyApplicationInfo(),
			email: 'mine@example.com',
			needs_sponsorship: false
		};
		const found = {
			...emptyApplicationInfo(),
			email: 'resume@example.com',
			first_name: 'Ada',
			city: 'St Louis'
		};
		const { info, filled } = mergeSuggestions(typed, found);
		expect(info.email).toBe('mine@example.com');
		expect(info.first_name).toBe('Ada');
		expect(info.city).toBe('St Louis');
		expect(info.needs_sponsorship).toBe(false);
		expect(filled).toBe(2);
	});
});

it('yesNoValue maps null/true/false to the select values', () => {
	expect([yesNoValue(null), yesNoValue(true), yesNoValue(false)]).toEqual(['', 'yes', 'no']);
});
