// Shared date formatting/arithmetic helpers. The `now` parameters make the
// arithmetic ones pure and testable; call sites pass nothing and get Date.now().

export const DAY_MS = 86_400_000;

// An ISO timestamp that already says which zone it's in: `Z` or `±hh:mm`.
const HAS_OFFSET = /(?:Z|[+-]\d{2}:?\d{2})$/i;

/**
 * Parse a timestamp from the API. SQLite stores datetimes naive, so the API often
 * returns them with no offset (`2026-12-10T00:00:00`), and `new Date()` would read
 * that as *local* time, skewing every comparison by the user's UTC offset (and
 * moving a follow-up date back a day on each re-save east of UTC). The backend
 * writes UTC, so an offset-less value is read as UTC; a date-only value
 * (`2026-12-10`) is already UTC to `Date`.
 */
export function parseApiDate(iso: string): Date {
	const bare = iso.includes('T') && !HAS_OFFSET.test(iso);
	return new Date(bare ? `${iso}Z` : iso);
}

/** Locale date (no time), or an em dash for null/empty — the row format used by
 *  the queue, dashboard, and followups lists. */
export function fmtDate(iso: string | null | undefined): string {
	return iso ? parseApiDate(iso).toLocaleDateString() : '—';
}

/**
 * `yyyy-mm-dd` of a *calendar-date* field (a follow-up date). The date picker
 * sends `2026-12-17`, which is stored as UTC midnight, so the day it means is the
 * UTC day — reading it in local time would show 12/16 anywhere west of UTC.
 */
export function calendarDay(iso: string): string {
	return parseApiDate(iso).toISOString().slice(0, 10);
}

/** Locale rendering of a calendar-date field (see {@link calendarDay}), or an em
 *  dash for null/empty. */
export function fmtCalendarDate(iso: string | null | undefined): string {
	return iso ? parseApiDate(iso).toLocaleDateString(undefined, { timeZone: 'UTC' }) : '—';
}

/** Today's local `yyyy-mm-dd`, the day a calendar date is compared against. */
export function localToday(now: number = Date.now()): string {
	const d = new Date(now);
	const pad = (n: number) => String(n).padStart(2, '0');
	return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Locale date + time, or empty string — the detail-view timestamp format. */
export function fmtDateTime(iso: string | null | undefined): string {
	return iso ? parseApiDate(iso).toLocaleString() : '';
}

/** Whole days between `iso` and now, clamped at 0 (0 for null/empty). */
export function daysOverdue(iso: string | null | undefined, now: number = Date.now()): number {
	if (!iso) return 0;
	return Math.max(0, Math.floor((now - parseApiDate(iso).getTime()) / DAY_MS));
}

/** `yyyy-mm-dd` for `days` from now — the default value of a follow-up date input. */
export function defaultFollowupDate(days = 7, now: number = Date.now()): string {
	return new Date(now + days * DAY_MS).toISOString().slice(0, 10);
}

/** Coarse "how long ago" label for a past timestamp — the queue detail-pane
 *  ingested/posted format ("today", "3 days ago", "2 months ago"). */
export function relTime(iso: string, now: number = Date.now()): string {
	const days = Math.floor((now - parseApiDate(iso).getTime()) / DAY_MS);
	if (days <= 0) return 'today';
	if (days === 1) return '1 day ago';
	if (days < 30) return `${days} days ago`;
	const months = Math.floor(days / 30);
	return `${months} month${months === 1 ? '' : 's'} ago`;
}

/** Follow-up overdue label from a whole-day count — "due today" / "5d overdue".
 *  Pair with {@link daysOverdue}. */
export function formatOverdue(days: number): string {
	return days === 0 ? 'due today' : `${days}d overdue`;
}
