import { describe, expect, it } from 'vitest';
import { formatSalary } from './salary';

describe('formatSalary', () => {
	it('says "Not listed" when there is no salary', () => {
		expect(formatSalary(null)).toBe('Not listed');
		expect(formatSalary(undefined)).toBe('Not listed');
		expect(formatSalary({ min: null, max: null, currency: 'USD', period: 'year' })).toBe('Not listed');
	});

	it('formats a yearly range in thousands', () => {
		expect(formatSalary({ min: 150000, max: 180000, currency: 'USD', period: 'year' })).toBe(
			'$150k – $180k/yr'
		);
		expect(formatSalary({ min: 42500, max: 55000, currency: 'GBP', period: 'year' })).toBe(
			'£42.5k – £55k/yr'
		);
	});

	it('keeps cents on hourly pay and shows a single figure once', () => {
		expect(formatSalary({ min: 23.41, max: 31.2, currency: 'USD', period: 'hour' })).toBe(
			'$23.41 – $31.20/hr'
		);
		expect(formatSalary({ min: 75, max: 75, currency: 'USD', period: 'hour' })).toBe('$75/hr');
	});

	it('rounds before choosing between whole and one-decimal thousands', () => {
		expect(formatSalary({ min: 53040, max: 53040, currency: 'USD', period: 'year' })).toBe('$53k/yr');
	});

	it('handles one-sided ranges and unknown currencies', () => {
		expect(formatSalary({ min: 120000, max: null, currency: 'USD', period: 'year' })).toBe(
			'From $120k/yr'
		);
		expect(formatSalary({ min: null, max: 9000, currency: 'HKD', period: 'month' })).toBe(
			'Up to HKD 9k/mo'
		);
	});
});
