import { describe, expect, it } from 'vitest';
import { actionErrorMessage } from './actionResult';

describe('actionErrorMessage', () => {
	it('is null when there is nothing to report', () => {
		expect(actionErrorMessage({ type: 'success', status: 200 }, 'x')).toBeNull();
		expect(actionErrorMessage({ type: 'redirect', status: 303, location: '/' }, 'x')).toBeNull();
	});

	it("reads a failure's message from the given key", () => {
		const r = { type: 'failure', status: 422, data: { error: 'a', stateError: 'b' } } as const;
		expect(actionErrorMessage(r, 'x')).toBe('a');
		expect(actionErrorMessage(r, 'x', 'stateError')).toBe('b');
	});

	it('falls back when a failure carries no usable message', () => {
		expect(actionErrorMessage({ type: 'failure', status: 500, data: { error: '' } }, 'x')).toBe('x');
		expect(actionErrorMessage({ type: 'failure', status: 500, data: { error: 3 } }, 'x')).toBe('x');
		expect(actionErrorMessage({ type: 'failure', status: 500 }, 'x')).toBe('x');
	});

	it("uses a thrown error's message, else the fallback", () => {
		expect(actionErrorMessage({ type: 'error', error: new Error('boom') }, 'x')).toBe('boom');
		expect(actionErrorMessage({ type: 'error', error: 'not an Error' }, 'x')).toBe('x');
	});
});
