import { fireEvent, render, screen } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';

vi.mock('$app/forms', () => ({ enhance: () => ({}) }));

import ApplicationDetailsCard from './ApplicationDetailsCard.svelte';
import { applicationInfoFromForm, emptyApplicationInfo } from './applicationInfo';

const saved = {
	...emptyApplicationInfo(),
	first_name: 'Ada',
	email: 'ada@example.com',
	needs_sponsorship: false,
	custom_answers: [{ question: 'Notice period', answer: '2 weeks' }]
};

function formData(): FormData {
	return new FormData(screen.getByRole('button', { name: 'Save details' }).closest('form')!);
}

describe('ApplicationDetailsCard', () => {
	it('shows the saved details, and its form posts them back unchanged', () => {
		render(ApplicationDetailsCard, { props: { info: saved, hasResume: true } });
		expect(screen.getByLabelText('First name')).toHaveValue('Ada');
		expect(screen.getByLabelText('Need visa sponsorship, now or later?')).toHaveValue('no');
		expect(screen.getByLabelText('Question 1')).toHaveValue('Notice period');
		expect(applicationInfoFromForm(formData())).toEqual(saved);
	});

	it('adds and removes common-question rows', async () => {
		render(ApplicationDetailsCard, { props: { info: saved, hasResume: true } });
		await fireEvent.click(screen.getByRole('button', { name: 'Add question' }));
		expect(screen.getByLabelText('Question 2')).toHaveValue('');
		await fireEvent.click(screen.getByRole('button', { name: 'Remove question 1' }));
		expect(screen.queryByDisplayValue('Notice period')).toBeNull();
		expect(formData().getAll('question')).toEqual(['']);
	});

	it('only offers the resume fill when there is a resume', () => {
		render(ApplicationDetailsCard, {
			props: { info: saved, hasResume: false }
		});
		expect(screen.getByRole('button', { name: 'Fill empty fields from resume' })).toBeDisabled();
	});

	it('says how many fields the resume filled', () => {
		render(ApplicationDetailsCard, {
			props: { info: saved, hasResume: true, filled: 3 }
		});
		expect(screen.getByText(/Filled 3 empty fields from your resume/)).toBeInTheDocument();
	});
});
