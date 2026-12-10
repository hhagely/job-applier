// @vitest-environment node
import { render } from 'svelte/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('$app/forms', () => ({ enhance: () => ({}) }));

import StatusTrackingCard from './StatusTrackingCard.svelte';

describe('StatusTrackingCard server render', () => {
	// Effects don't run on the server, so a field seeded only in an effect is
	// painted with its placeholder until hydration (the job read "new" for a beat).
	it("paints the job's real status and follow-up date before hydration", () => {
		const { body } = render(StatusTrackingCard, {
			props: {
				jobId: 7,
				application: {
					status: 'applied',
					next_followup_at: '2026-12-18T00:00:00',
					used_for_unemployment: false
				} as never,
				otherProfiles: []
			}
		});
		expect(body).toMatch(/<option value="applied"[^>]*selected/);
		expect(body).not.toMatch(/<option value="new"[^>]*selected/);
		expect(body).toContain('value="2026-12-18"');
	});
});
