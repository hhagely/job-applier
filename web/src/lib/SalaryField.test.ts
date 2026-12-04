import { render, screen } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import SalaryField from './SalaryField.svelte';

describe('SalaryField', () => {
	it('labels the stated range', () => {
		render(SalaryField, {
			salary: { min: 150000, max: 180000, currency: 'USD', period: 'year' }
		});
		expect(screen.getByText('Salary')).toBeTruthy();
		expect(screen.getByText('$150k – $180k/yr')).toBeTruthy();
	});

	it('says "Not listed" when the posting has no salary', () => {
		render(SalaryField, { salary: null });
		expect(screen.getByText('Not listed')).toBeTruthy();
	});
});
