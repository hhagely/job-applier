import type { Salary } from '$lib/api';

/** Mirrors `_SYMBOLS` in salary.py. ¥ is left out on purpose: it's both the yen
 *  and the yuan, so those show their code. */
const SYMBOLS: Record<string, string> = {
	USD: '$',
	CAD: 'CA$',
	AUD: 'A$',
	GBP: '£',
	EUR: '€',
	NZD: 'NZ$',
	SGD: 'S$',
	HKD: 'HK$',
	MXN: 'MX$',
	BRL: 'R$',
	INR: '₹',
	KRW: '₩',
	ILS: '₪',
	PHP: '₱'
};

const PERIOD_SUFFIX: Record<Salary['period'], string> = {
	year: '/yr',
	month: '/mo',
	week: '/wk',
	day: '/day',
	hour: '/hr'
};

/** `$150k`, `£42.5k`, `JPY 12M`, `$31.20`: thousands and millions are shortened,
 *  smaller amounts keep cents. Rounds before choosing the format, so 53,040 is
 *  `$53k`, not `$53.0k`. */
export function formatAmount(value: number, currency: string): string {
	const symbol = SYMBOLS[currency] ?? `${currency} `;
	if (value >= 1_000_000) {
		const m = Math.round(value / 100_000) / 10;
		return `${symbol}${m.toFixed(Number.isInteger(m) ? 0 : 1)}M`;
	}
	if (value >= 1000) {
		const k = Math.round(value / 100) / 10;
		const digits = Number.isInteger(k) || k >= 100 ? 0 : 1;
		return `${symbol}${k.toFixed(digits)}k`;
	}
	return `${symbol}${Number.isInteger(value) ? value : value.toFixed(2)}`;
}

/** A salary for display, e.g. `$150k – $180k/yr`, `$75/hr`, `From $120k/yr`.
 *  "Not listed" when the posting states none. */
export function formatSalary(salary: Salary | null | undefined): string {
	if (!salary || (salary.min == null && salary.max == null)) return 'Not listed';
	const { min, max, currency, period } = salary;
	const suffix = PERIOD_SUFFIX[period] ?? '';
	if (min != null && max != null && min !== max) {
		return `${formatAmount(min, currency)} – ${formatAmount(max, currency)}${suffix}`;
	}
	if (min != null && max != null) return `${formatAmount(max, currency)}${suffix}`;
	if (max != null) return `Up to ${formatAmount(max, currency)}${suffix}`;
	return `From ${formatAmount(min as number, currency)}${suffix}`;
}
