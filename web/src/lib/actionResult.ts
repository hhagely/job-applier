import type { ActionResult } from '@sveltejs/kit';

/** What to tell the user about a form action that didn't succeed: a `fail()`'s
 *  `key` field when it carries a message, the thrown error's message for an
 *  `error` result, else `fallback`. Null for success and redirect, so callers can
 *  branch on "is there anything to report". */
export function actionErrorMessage(
	result: ActionResult,
	fallback: string,
	key = 'error'
): string | null {
	if (result.type === 'failure') {
		const message = result.data?.[key];
		return typeof message === 'string' && message ? message : fallback;
	}
	if (result.type === 'error') {
		return result.error instanceof Error && result.error.message ? result.error.message : fallback;
	}
	return null;
}
