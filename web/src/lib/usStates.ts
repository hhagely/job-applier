// The 50 US states + DC, canonical full names — the values the backend stores on
// `SearchProfile.home_state` and matches against in the per-profile (match-time)
// filter. Shared by the /search profile form and the onboarding wizard so the two
// can't drift; tests/test_frontend_parity.py keeps it equal to the backend's
// US_STATE_CHOICES, which is what the API validates against.
export const US_STATES = [
	'Alabama', 'Alaska', 'Arizona', 'Arkansas', 'California', 'Colorado',
	'Connecticut', 'Delaware', 'Florida', 'Georgia', 'Hawaii', 'Idaho',
	'Illinois', 'Indiana', 'Iowa', 'Kansas', 'Kentucky', 'Louisiana', 'Maine',
	'Maryland', 'Massachusetts', 'Michigan', 'Minnesota', 'Mississippi',
	'Missouri', 'Montana', 'Nebraska', 'Nevada', 'New Hampshire', 'New Jersey',
	'New Mexico', 'New York', 'North Carolina', 'North Dakota', 'Ohio',
	'Oklahoma', 'Oregon', 'Pennsylvania', 'Rhode Island', 'South Carolina',
	'South Dakota', 'Tennessee', 'Texas', 'Utah', 'Vermont', 'Virginia',
	'Washington', 'West Virginia', 'Wisconsin', 'Wyoming', 'District of Columbia'
] as const;
