// Form-field parsing and failure mapping shared by the routes' form actions.
import { ApiError } from '$lib/api';

/** A row id: a positive integer, or null for anything else (missing, blank,
 * non-numeric, fractional, zero or negative). The one id rule every form action
 * and route param goes through. */
export function positiveId(raw: unknown): number | null {
	if (raw === null || raw === undefined || raw === '') return null;
	const id = Number(raw);
	return Number.isInteger(id) && id > 0 ? id : null;
}

/** A row id from a form field (see {@link positiveId}). */
export function formId(form: FormData, name = 'id'): number | null {
	return positiveId(form.get(name));
}

/** Every row id in a repeated form field (`ids` by default), keeping only the
 * ones {@link formId} would accept: positive integers. Order is preserved. */
export function formIds(form: FormData, name = 'ids'): number[] {
	return form
		.getAll(name)
		.map(positiveId)
		.filter((n): n is number => n !== null);
}

/** The HTTP status a form action's `fail()` should carry for a failed API call:
 * the API's own status (404 missing, 409 refused, 422 invalid, 503 busy), or 502
 * when the call never got an answer (network error, unexpected throw). */
export function failStatus(e: unknown): number {
	return e instanceof ApiError && e.status >= 400 && e.status <= 599 ? e.status : 502;
}
