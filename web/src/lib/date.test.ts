import { describe, it, expect } from 'vitest';
import {
	fmtDate,
	fmtDateTime,
	daysOverdue,
	defaultFollowupDate,
	relTime,
	formatOverdue,
	parseApiDate,
	calendarDay,
	fmtCalendarDate,
	localToday,
	DAY_MS
} from './date';

describe('fmtDate', () => {
	it('returns an em dash for null/undefined/empty', () => {
		expect(fmtDate(null)).toBe('—');
		expect(fmtDate(undefined)).toBe('—');
		expect(fmtDate('')).toBe('—');
	});
	it('formats a real date to something other than the dash', () => {
		expect(fmtDate('2026-04-02T00:00:00Z')).not.toBe('—');
	});
});

describe('fmtDateTime', () => {
	it('returns empty string for null/empty', () => {
		expect(fmtDateTime(null)).toBe('');
		expect(fmtDateTime('')).toBe('');
	});
});

describe('daysOverdue', () => {
	const now = 10 * DAY_MS;
	it('counts whole days between the date and now', () => {
		expect(daysOverdue(new Date(8 * DAY_MS).toISOString(), now)).toBe(2);
	});
	it('clamps future dates to 0', () => {
		expect(daysOverdue(new Date(12 * DAY_MS).toISOString(), now)).toBe(0);
	});
	it('returns 0 for null/empty', () => {
		expect(daysOverdue(null, now)).toBe(0);
		expect(daysOverdue(undefined, now)).toBe(0);
	});
});

describe('defaultFollowupDate', () => {
	const now = Date.parse('2026-04-02T12:00:00Z');
	it('returns yyyy-mm-dd N days out (default 7)', () => {
		expect(defaultFollowupDate(7, now)).toBe('2026-04-09');
	});
	it('returns today for 0 days', () => {
		expect(defaultFollowupDate(0, now)).toBe('2026-04-02');
	});
});

describe('relTime', () => {
	const now = 100 * DAY_MS;
	it('says "today" for now or the future', () => {
		expect(relTime(new Date(100 * DAY_MS).toISOString(), now)).toBe('today');
		expect(relTime(new Date(101 * DAY_MS).toISOString(), now)).toBe('today');
	});
	it('uses the singular for exactly one day', () => {
		expect(relTime(new Date(99 * DAY_MS).toISOString(), now)).toBe('1 day ago');
	});
	it('counts days under a month', () => {
		expect(relTime(new Date(95 * DAY_MS).toISOString(), now)).toBe('5 days ago');
	});
	it('rolls up to months and pluralizes', () => {
		expect(relTime(new Date(70 * DAY_MS).toISOString(), now)).toBe('1 month ago');
		expect(relTime(new Date(10 * DAY_MS).toISOString(), now)).toBe('3 months ago');
	});
});

describe('formatOverdue', () => {
	it('says "due today" at zero', () => {
		expect(formatOverdue(0)).toBe('due today');
	});
	it('renders a day count otherwise', () => {
		expect(formatOverdue(5)).toBe('5d overdue');
	});
});

describe('parseApiDate', () => {
	it('reads an offset-less API timestamp as UTC, not local time', () => {
		expect(parseApiDate('2026-12-10T00:00:00').toISOString()).toBe('2026-12-10T00:00:00.000Z');
		expect(parseApiDate('2026-12-10T08:30:00.123456').getTime()).toBe(
			Date.UTC(2026, 11, 10, 8, 30, 0, 123)
		);
	});
	it('keeps an explicit offset', () => {
		expect(parseApiDate('2026-12-10T00:00:00Z').toISOString()).toBe('2026-12-10T00:00:00.000Z');
		expect(parseApiDate('2026-12-10T02:00:00+02:00').toISOString()).toBe(
			'2026-12-10T00:00:00.000Z'
		);
	});
	it('round-trips a stored follow-up date to the same yyyy-mm-dd', () => {
		// The StatusTrackingCard prefill: whatever the local zone, re-saving must not
		// move the date.
		expect(parseApiDate('2026-12-10T00:00:00').toISOString().slice(0, 10)).toBe('2026-12-10');
		expect(parseApiDate('2026-12-10').toISOString().slice(0, 10)).toBe('2026-12-10');
	});
});

describe('calendar-date fields (follow-ups)', () => {
	it('calendarDay is the stored UTC day, in any zone', () => {
		expect(calendarDay('2026-12-17T00:00:00')).toBe('2026-12-17');
		expect(calendarDay('2026-12-17T00:00:00Z')).toBe('2026-12-17');
	});
	it('fmtCalendarDate renders the stored day, not the local one', () => {
		const expected = new Date(Date.UTC(2026, 11, 17)).toLocaleDateString(undefined, {
			timeZone: 'UTC'
		});
		expect(fmtCalendarDate('2026-12-17T00:00:00')).toBe(expected);
		expect(fmtCalendarDate(null)).toBe('—');
	});
	it('localToday uses local date parts', () => {
		expect(localToday(new Date(2026, 0, 5, 23, 59).getTime())).toBe('2026-01-05');
	});
});
