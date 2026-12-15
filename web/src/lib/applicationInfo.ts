// Application details (the routine answers application forms ask for): the
// form <-> `ApplicationInfo` mapping used by /search's form actions and the details card.
import type { ApplicationInfo, CustomAnswer } from '$lib/api';

/** The free-text fields, in the order the card shows them. */
export const TEXT_FIELDS = [
	'first_name',
	'last_name',
	'preferred_name',
	'email',
	'phone',
	'city',
	'state',
	'country',
	'linkedin_url',
	'github_url',
	'website_url'
] as const;
export type TextField = (typeof TEXT_FIELDS)[number];

export const YES_NO_FIELDS = ['us_work_authorized', 'needs_sponsorship'] as const;
export type YesNoField = (typeof YES_NO_FIELDS)[number];

export function emptyApplicationInfo(): ApplicationInfo {
	return {
		...(Object.fromEntries(TEXT_FIELDS.map((k) => [k, null])) as Record<TextField, null>),
		us_work_authorized: null,
		needs_sponsorship: null,
		custom_answers: []
	};
}

/** A yes/no select's value: `yes`, `no`, or `` for not answered. */
export function yesNoValue(v: boolean | null): '' | 'yes' | 'no' {
	return v === null ? '' : v ? 'yes' : 'no';
}

function text(form: FormData, name: string): string | null {
	const v = form.get(name);
	return typeof v === 'string' && v.trim() ? v.trim() : null;
}

function yesNo(form: FormData, name: string): boolean | null {
	const v = form.get(name);
	return v === 'yes' ? true : v === 'no' ? false : null;
}

/** The details a submitted card form describes. Custom answers come as paired
 * repeated `question` / `answer` fields; a row with no question is dropped
 * (the card's blank "new" row), an answer may be blank. */
export function applicationInfoFromForm(form: FormData): ApplicationInfo {
	const info = emptyApplicationInfo();
	for (const k of TEXT_FIELDS) info[k] = text(form, k);
	for (const k of YES_NO_FIELDS) info[k] = yesNo(form, k);
	const questions = form.getAll('question');
	const answers = form.getAll('answer');
	info.custom_answers = questions.flatMap((q, i): CustomAnswer[] => {
		const question = typeof q === 'string' ? q.trim() : '';
		const a = answers[i];
		const answer = typeof a === 'string' ? a.trim() : '';
		return question ? [{ question, answer }] : [];
	});
	return info;
}

/** `typed` with its empty text fields filled from `found` (the resume's
 * suggestions). Never overwrites anything the person entered, and leaves the
 * yes/no questions and custom answers alone: a resume doesn't say those.
 * `filled` counts the fields it filled. */
export function mergeSuggestions(
	typed: ApplicationInfo,
	found: ApplicationInfo
): { info: ApplicationInfo; filled: number } {
	const info = { ...typed };
	let filled = 0;
	for (const k of TEXT_FIELDS) {
		if (info[k] === null && found[k]) {
			info[k] = found[k];
			filled++;
		}
	}
	return { info, filled };
}
