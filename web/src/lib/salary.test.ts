import { describe, expect, it } from 'vitest';
import { formatAmount, formatSalary } from './salary';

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
		expect(formatSalary({ min: null, max: 9000, currency: 'CHF', period: 'month' })).toBe(
			'Up to CHF 9k/mo'
		);
	});

	it('shortens millions and shows symbols for currencies beyond USD/GBP/EUR', () => {
		expect(formatSalary({ min: 9000000, max: 12000000, currency: 'JPY', period: 'year' })).toBe(
			'JPY 9M – JPY 12M/yr'
		);
		expect(formatSalary({ min: 3000000, max: 4500000, currency: 'INR', period: 'year' })).toBe(
			'₹3M – ₹4.5M/yr'
		);
		// Halves round up, as the backend's short_money does.
		expect(formatAmount(1250000, 'INR')).toBe('₹1.3M');
		expect(formatSalary({ min: 140000, max: 160000, currency: 'NZD', period: 'year' })).toBe(
			'NZ$140k – NZ$160k/yr'
		);
	});
});
