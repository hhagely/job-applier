// The first-run onboarding dismissal, shared by the layout gate (which reads it
// to decide whether to redirect a resume-less user into /onboarding) and the
// wizard's "Skip / Finish" action (which sets it). One definition, so the two
// can't drift into redirecting the user back into the wizard on every navigation.
import type { Cookies } from '@sveltejs/kit';

export const ONBOARDING_DISMISSED_COOKIE = 'ja_onboarding_dismissed';

/** Whether the user has skipped/finished onboarding (or the install is established). */
export function onboardingDismissed(cookies: Cookies): boolean {
	return Boolean(cookies.get(ONBOARDING_DISMISSED_COOKIE));
}

/** Remember the dismissal for a year. */
export function markOnboardingDismissed(cookies: Cookies): void {
	cookies.set(ONBOARDING_DISMISSED_COOKIE, '1', {
		path: '/',
		maxAge: 60 * 60 * 24 * 365,
		httpOnly: false,
		sameSite: 'lax'
	});
}
