// Tiny typed client around the FastAPI backend.
// Imported by both +page.server.ts (server-side fetches via form actions)
// and +page.svelte (browser-side helpers like resumePdfUrl()), so this module
// must stay browser-safe — no $env/dynamic/private here.
//
// The API base is a per-call parameter, not a module constant, because the same
// module is bundled for both the SvelteKit server and the browser and the base
// differs (and is dynamic in the packaged app / dev launcher):
//   - server callers pass the base from `serverApiBase()` (apiBase.server.ts,
//     reads JOB_APPLIER_API_BASE),
//   - browser callers pass `getApiBase()` (reads the injected window.__API_BASE__)
//     or the `apiBase` value threaded through page data.

/**
 * Browser-side API base, injected by the root layout as `window.__API_BASE__`.
 * Falls back to same-origin (empty string -> relative `/api/...`) when unset,
 * e.g. during SSR where `window` is absent.
 */
export function getApiBase(): string {
	if (typeof window !== 'undefined') {
		const injected = (window as unknown as { __API_BASE__?: string }).__API_BASE__;
		if (injected) return injected;
	}
	return '';
}

/** The queue's two tabs: a profile's passed and manual verdicts. List endpoints
 * only return these. */
export type FilterStatus = 'passed' | 'manual';
/** Any verdict a profile can hold on a posting (models/db.py FilterStatus). Job
 * detail and Cmd-K search can return `dropped`, the active profile's verdict on a
 * posting outside its queue. */
export type Verdict = FilterStatus | 'dropped';
export type ApplicationStatus =
	| 'new'
	| 'interested'
	| 'drafted'
	| 'applied'
	| 'screening'
	| 'interviewing'
	| 'rejected'
	| 'no_response'
	| 'archived';

/**
 * All application statuses, in pipeline order — the single client-side source for
 * validation guards and status dropdowns. Keep in sync with the ApplicationStatus
 * enum in models/db.py (no shared codegen across the Python/TS boundary).
 */
export const APPLICATION_STATUSES: ApplicationStatus[] = [
	'new',
	'interested',
	'drafted',
	'applied',
	'screening',
	'interviewing',
	'rejected',
	'no_response',
	'archived'
];

/**
 * Display text for a status. The wire values are snake_case identifiers, so
 * anything rendered to the user goes through here — otherwise a status like
 * `no_response` reaches the queue tag looking like a database column.
 */
export function statusLabel(status: ApplicationStatus | StatusFacet): string {
	return status.replace(/_/g, ' ');
}

/**
 * A queue status facet: any application status, plus `none` for a posting that
 * has no application row yet. Mirrors `StatusFacet` in api/schemas.py — it is a
 * server-side query param on /api/jobs, not just a client-side label.
 */
export type StatusFacet = ApplicationStatus | 'none';

export const STATUS_FACETS: StatusFacet[] = [...APPLICATION_STATUSES, 'none'];

/**
 * User-tunable app preferences, edited on /settings. Mirrors `PreferencesOut` in
 * api/schemas.py; the bounds on each value are enforced server-side.
 */
export interface Preferences {
	ghosted_after_days: number;
}

/** One backup zip. Mirrors `BackupOut` in api/schemas.py; `error` is set for a
 *  file in the backup folder that isn't a restorable backup. */
export interface Backup {
	path: string;
	filename: string;
	kind: 'manual' | 'auto' | 'pre-restore';
	created_at: string | null;
	app_version: string | null;
	size_bytes: number;
	counts: Record<string, number>;
	error: string | null;
}

/** Automatic backup schedules; mirrors BACKUP_FREQUENCIES in contracts.py. */
export const BACKUP_FREQUENCIES = ['off', 'daily', 'weekly'] as const;
export type BackupFrequency = (typeof BACKUP_FREQUENCIES)[number];

/** Machine-local backup settings. Mirrors `BackupSettingsOut`. */
export interface BackupSettings {
	folder: string;
	default_folder: string;
	frequency: BackupFrequency;
	keep: number;
	last_auto_at: string | null;
}

export interface BackupState {
	settings: BackupSettings;
	backups: Backup[];
}

export interface RestoreResult {
	restored: Backup;
	safety_backup: Backup | null;
}

/** Range for how many automatic backups to keep, mirroring MIN/MAX_BACKUP_KEEP in
 *  contracts.py (the server 422s outside it). */
export const BACKUP_KEEP_MIN = 1;
export const BACKUP_KEEP_MAX = 50;

/**
 * Accepted range for `ghosted_after_days`, mirroring MIN/MAX_GHOSTED_AFTER_DAYS in
 * contracts.py. These drive the number input's min/max and the friendly
 * out-of-range message — the server is the actual guard and 422s regardless, so a
 * drift here shows up as a visible rejection rather than a bad stored value.
 */
export const GHOSTED_DAYS_MIN = 7;
export const GHOSTED_DAYS_MAX = 365;

/** Per-facet totals across the whole queue (see GET /api/jobs/status-counts). */
export interface StatusCounts {
	counts: Record<StatusFacet, number>;
	total: number;
}

export interface Company {
	id: number;
	name: string;
	domain?: string | null;
	is_blocked: boolean;
	notes?: string | null;
}

export interface BlacklistedCompany {
	id: number;
	name: string;
	normalized_name: string;
	reason?: string | null;
	created_at: string;
}

/** A company job board the user added by hand at /search (the whitelist). */
export interface WatchedCompany {
	id: number;
	source: string;
	slug: string;
	label: string;
	enabled: boolean;
	last_job_count?: number | null;
	last_error?: string | null;
	added_at: string;
}

export interface WatchedCompanyAdd {
	/** `already_searched` means the company was in the list already — a notice, not an error. */
	status: 'added' | 'already_searched';
	message: string;
	companies: WatchedCompany[];
}

export interface Score {
	score: number;
	rubric: Record<string, unknown>;
	reasoning?: string | null;
	scored_by: string;
	scored_at: string;
	resume_id?: number | null;
	resume_filename?: string | null;
	score_kind: 'baseline' | 'tailored';
	is_stale: boolean;
}

export interface Application {
	status: ApplicationStatus;
	notes?: string | null;
	applied_at?: string | null;
	updated_at: string;
	next_followup_at?: string | null;
	last_contact_at?: string | null;
	outcome?: string | null;
	used_for_unemployment: boolean;
	used_for_unemployment_at?: string | null;
}

export interface FollowupPayload {
	next_followup_at?: string | null;
	last_contact_at?: string | null;
	outcome?: string | null;
}

export interface StatusPayload {
	notes?: string;
	next_followup_at?: string | null;
	last_contact_at?: string | null;
	outcome?: string | null;
}

/** A posting's stated pay range: `min`/`max` in `currency` per `period`. */
export interface Salary {
	min: number | null;
	max: number | null;
	/** ISO 4217 code, e.g. "USD". */
	currency: string;
	period: 'year' | 'month' | 'week' | 'day' | 'hour';
}

export interface Job {
	id: number;
	source: string;
	url: string;
	title: string;
	location?: string | null;
	remote: boolean;
	employment_type?: string | null;
	posted_at?: string | null;
	ingested_at: string;
	/** The active profile's verdict; null when it never matched this posting. */
	filter_status: Verdict | null;
	filter_reason?: string | null;
	company?: Company | null;
	score?: Score | null;
	application?: Application | null;
	duplicate_of?: number | null;
	/** Null when the posting states no salary we could read. */
	salary?: Salary | null;
}

/** Another profile's status on the same posting (read-only). */
export interface OtherProfileStatus {
	profile_id: number;
	name: string;
	status: ApplicationStatus;
}

export interface JobDetail extends Job {
	description: string;
	/** Other profiles that have acted on this posting (never `new` / `archived`). */
	other_profiles: OtherProfileStatus[];
}

export interface Draft {
	job_id: number;
	has_resume_md: boolean;
	has_resume_pdf: boolean;
	has_cover_letter_md: boolean;
	has_cover_letter_pdf: boolean;
	updated_at?: string | null;
	resume_md?: string | null;
	cover_letter_md?: string | null;
}

/** One written question on a job's application, with its answer
 *  (GET /api/jobs/{id}/questions). */
export interface JobQuestion {
	question: string;
	required: boolean;
	/** On the job's form (read from the job site), not only asked about by hand. */
	on_form: boolean;
	/** A text area rather than a one-line box. */
	multiline: boolean;
	/** The answer saved for the job, else the saved Q&A list's (`from_saved`). */
	answer: string | null;
	/** What the AI said to add or check. */
	note: string | null;
	from_saved: boolean;
	/** The question is in the saved question-and-answer list. */
	saved_for_later: boolean;
	updated_at: string | null;
}

export interface JobQuestions {
	/** Whether the job's form was read; when not, `reason` says why. */
	form_read: boolean;
	reason: string | null;
	questions: JobQuestion[];
}

export interface SearchProfile {
	id: number | null;
	name: string;
	/** Exactly one profile is active: the one the UI shows (its queue, statuses,
	 * scores), and whose resume is in use. */
	is_active: boolean;
	/** The one of its own resumes this profile scores and tailors with; null until it has one. */
	resume_id: number | null;
	/** That resume's filename (profile list only). */
	resume_filename?: string | null;
	role_titles: string[];
	/** Job-function keywords the posting title must contain one of; empty skips the gate. */
	title_terms: string[];
	seniority_terms: string[];
	required_tech: string[];
	excluded_tech: string[];
	extracted_skills: string[];
	/** Canonical full name of the user's state of residence, or null. Ingest-filter only. */
	home_state: string | null;
	/** Countries searched besides the US; empty means the US only. */
	markets?: Market[];
	/** Lowest acceptable yearly salary in USD; null leaves the rule off. */
	min_salary?: number | null;
	recommendations_draft: SearchProfileRecommendation | null;
	updated_at: string | null;
	using_defaults: boolean;
}

/** How many company job boards ingest watches, and when that list was last
 *  checked for new ones. Surfaced as the "Companies searched" card on /search. */
export interface CompanyCoverage {
	total: number;
	enabled: number;
	by_source: Record<string, number>;
	/** ISO timestamp of the last discovery run, or null if it has never run. */
	last_checked_at: string | null;
}

/** A country a profile searches besides the US (always searched, remote only). */
export interface Market {
	/** ISO alpha-2 code, e.g. "GB". */
	country: string;
	/** The user would need a work visa there: postings that won't sponsor are dropped. */
	needs_sponsorship: boolean;
	/** Where a hybrid or on-site role is fine instead of remote-only. */
	hybrid_cities: string[];
}

/** A country the /search picker offers (`GET /api/countries`). */
export interface Country {
	code: string;
	name: string;
	/** Other codes and names it goes by ("UK", "Britain"). */
	aliases: string[];
}

export interface SearchProfileRecommendation {
	role_titles: string[];
	/** Job-function keywords the posting title must contain one of; empty skips the gate. */
	title_terms?: string[];
	seniority_terms: string[];
	required_tech: string[];
	excluded_tech: string[];
	extracted_skills: string[];
	rationale?: string | null;
}

export interface SearchProfileBody {
	role_titles: string[];
	/** Job-function keywords the posting title must contain one of; empty skips the gate. */
	title_terms: string[];
	seniority_terms: string[];
	required_tech: string[];
	excluded_tech: string[];
	extracted_skills: string[];
	/** Full state name (e.g. "Missouri") or null/"" to leave the rule off. */
	home_state?: string | null;
	/** Countries searched besides the US. Omitted leaves them as they are; [] clears them. */
	markets?: Market[];
	/** Yearly USD minimum. Omitted leaves it as it is; null (or 0) clears it. */
	min_salary?: number | null;
}

export interface Resume {
	id: number;
	original_filename: string;
	page_count?: number | null;
	is_active: boolean;
	uploaded_at: string;
	extracted_text: string;
}

/** A resume without its extracted text: one row of the active profile's resume list. */
export type ResumeSummary = Pick<Resume, 'id' | 'original_filename' | 'is_active' | 'uploaded_at'>;

/** One of the person's own recurring form questions and its answer. */
export interface CustomAnswer {
	question: string;
	answer: string;
}

/**
 * The routine answers application forms ask for, one set per profile, edited on
 * /search?tab=details. Mirrors `ApplicationInfo` in api/schemas.py. Null means not filled in;
 * for the two yes/no questions it means "leave it to me".
 */
export interface ApplicationInfo {
	first_name: string | null;
	last_name: string | null;
	preferred_name: string | null;
	email: string | null;
	phone: string | null;
	city: string | null;
	state: string | null;
	country: string | null;
	linkedin_url: string | null;
	github_url: string | null;
	website_url: string | null;
	us_work_authorized: boolean | null;
	needs_sponsorship: boolean | null;
	custom_answers: CustomAnswer[];
}

export type ProviderTier = 'recommended' | 'best-effort';

export interface Provider {
	name: string;
	display_name: string;
	tier: ProviderTier;
	available: boolean;
	version?: string | null;
	/** Baseline-scoring model choices for this provider (empty = offer free text). */
	scoring_models: ModelOption[];
	/** This provider's built-in scoring-model default, shown as the "Default" label. */
	scoring_model_default?: string | null;
}

export interface ModelOption {
	value: string;
	label: string;
}

export interface ProvidersResponse {
	providers: Provider[];
	selected?: string | null;
	model?: string | null;
	/** Persisted baseline-scoring model override (blank = use the provider default). */
	scoring_model?: string | null;
	/** The selected provider's built-in scoring-model default, shown as a placeholder. */
	scoring_model_default?: string | null;
}

export interface AiTestResult {
	ok: boolean;
	output?: string | null;
	error?: string | null;
}

export interface TaskSnapshot {
	id: string;
	kind: string;
	total: number;
	done: number;
	status: 'running' | 'done' | 'error';
	errors: string[];
	results: string[];
	/** Optional per-kind discriminator (e.g. a job id for a tailored-draft run). */
	ref?: string | null;
}

export interface UpdateInfo {
	/** The running version (backend __version__). */
	current: string;
	/** Latest GitHub Release tag, or null if the check failed / none published. */
	latest: string | null;
	update_available: boolean;
	/** Releases page to open externally. */
	url: string;
}

type FetchFn = typeof fetch;

// A backend that's momentarily unreachable — e.g. uvicorn --reload restarting
// after a Python edit in dev — makes fetch() REJECT: no HTTP response is ever
// produced. Retry those network-level rejections so page loaders and client
// polling ride through the ~1-3s reload window instead of surfacing a hard
// error page. Two guards keep replaying safe:
//   - only idempotent requests (GET/HEAD) are retried; a mutation could have
//     been received and applied just before the socket dropped, so replaying it
//     might double-apply.
//   - a received response is never retried, even a 5xx — the server produced
//     it, so the request was processed.
const RETRY_DELAYS_MS = [250, 500, 1000, 2000];

function isRetryable(init?: RequestInit): boolean {
	const method = (init?.method ?? 'GET').toUpperCase();
	return method === 'GET' || method === 'HEAD';
}

async function fetchWithRetry(fetchFn: FetchFn, url: string, init?: RequestInit): Promise<Response> {
	let lastErr: unknown;
	for (let attempt = 0; ; attempt++) {
		try {
			return await fetchFn(url, init);
		} catch (err) {
			lastErr = err;
			if (!isRetryable(init) || attempt >= RETRY_DELAYS_MS.length) break;
			await new Promise((resolve) => setTimeout(resolve, RETRY_DELAYS_MS[attempt]));
		}
	}
	throw lastErr;
}

/** Thrown by `call` on a non-2xx.
 *
 *  `message` keeps the full `API <path> -> <status>: <body>` form, so logs and
 *  existing call sites are unchanged; `detail` carries FastAPI's human-facing
 *  sentence on its own, for the UI that shows a failure reason to the user.
 */
export class ApiError extends Error {
	constructor(
		message: string,
		readonly status: number,
		readonly detail?: string
	) {
		super(message);
	}
}

/** The reason to show the user for a failed call: the API's own sentence when
 *  there is one (e.g. "The database is busy with a background job"), else the
 *  raw error text. These messages are surfaced verbatim — form results toast
 *  them — so the bare `API <path> -> <status>: {...}` envelope won't do.
 *
 *  Reads `detail` structurally rather than testing `instanceof ApiError`: the
 *  class identity isn't guaranteed to be shared across the server/client module
 *  boundary (or a test's module mock), and a duck-typed read degrades to the raw
 *  message instead of throwing. */
export function errorReason(e: unknown): string {
	const detail = (e as { detail?: unknown } | null)?.detail;
	if (typeof detail === 'string' && detail) return detail;
	const message = (e as { message?: unknown } | null)?.message;
	return typeof message === 'string' && message ? message : 'request failed';
}

/** FastAPI puts the human-facing reason in `detail`; pull it out when present.
 *  A request-validation 422 carries a list instead, one entry per bad field
 *  (`{loc: ['body', 'email'], msg: 'Value error, not an email address'}`), which
 *  becomes one readable line: `email: not an email address`. */
function parseDetail(body: string): string | undefined {
	try {
		const parsed = JSON.parse(body);
		if (typeof parsed?.detail === 'string') return parsed.detail;
		if (Array.isArray(parsed?.detail)) return validationDetail(parsed.detail);
		return undefined;
	} catch {
		return undefined; // not JSON — callers fall back to the raw message
	}
}

function validationDetail(items: unknown[]): string | undefined {
	const lines = items.flatMap((item) => {
		const { loc, msg } = (item ?? {}) as { loc?: unknown; msg?: unknown };
		if (typeof msg !== 'string') return [];
		const reason = msg.replace(/^Value error, /, '');
		// Drop the leading 'body' / 'query'; keep a list index as "custom_answers 2".
		const where = Array.isArray(loc)
			? loc
					.slice(1)
					.map((p) => (typeof p === 'number' ? String(p + 1) : String(p)))
					.join(' ')
			: '';
		return [where ? `${where}: ${reason}` : reason];
	});
	return lines.length ? lines.join('; ') : undefined;
}

/** Throw the `ApiError` for a failed response, carrying its status and the
 *  server's reason, so callers map a 503 to a 503 rather than a generic 500. */
async function throwApiError(path: string, res: Response): Promise<never> {
	const body = await res.text();
	throw new ApiError(`API ${path} -> ${res.status}: ${body}`, res.status, parseDetail(body));
}

async function call<T>(
	fetchFn: FetchFn,
	base: string,
	path: string,
	init?: RequestInit
): Promise<T> {
	const res = await fetchWithRetry(fetchFn, `${base}${path}`, {
		...init,
		headers: { 'content-type': 'application/json', ...(init?.headers ?? {}) }
	});
	if (!res.ok) await throwApiError(path, res);
	return res.json() as Promise<T>;
}

/** An idempotent DELETE: already gone (404) counts as success; any other
 * failure throws an `ApiError` carrying the server's reason. */
async function callDelete(fetchFn: FetchFn, base: string, path: string): Promise<void> {
	const res = await fetchWithRetry(fetchFn, `${base}${path}`, { method: 'DELETE' });
	if (!res.ok && res.status !== 404) await throwApiError(path, res);
}

/** A GET where 404 means "none" (returns null); any other failure throws an
 *  `ApiError` like `call`. */
async function callOptional<T>(
	fetchFn: FetchFn,
	base: string,
	path: string,
	init?: RequestInit
): Promise<T | null> {
	const res = await fetchWithRetry(fetchFn, `${base}${path}`, init);
	if (res.status === 404) return null;
	if (!res.ok) await throwApiError(path, res);
	return res.json() as Promise<T>;
}

export const api = {
	listJobs: (
		fetchFn: FetchFn,
		base: string,
		params: {
			filter_status?: FilterStatus;
			/** Status facets to match, OR-ed. Repeats as ?status=a&status=b. */
			status?: StatusFacet[];
			min_score?: number;
			unscored_only?: boolean;
			include_duplicates?: boolean;
			exclude_archived?: boolean;
			/** Title or company substring, case-insensitive. Narrows the other filters. */
			q?: string;
			limit?: number;
		} = {}
	) => {
		const q = new URLSearchParams();
		for (const [k, v] of Object.entries(params)) {
			if (v === undefined || v === null) continue;
			// FastAPI reads a list param as repeated keys; a comma-joined string
			// would 422 against the StatusFacet enum.
			if (Array.isArray(v)) for (const item of v) q.append(k, String(item));
			else q.set(k, String(v));
		}
		return call<Job[]>(fetchFn, base, `/api/jobs?${q.toString()}`);
	},

	/**
	 * Whole-queue per-status totals for the filter chips. Separate from listJobs
	 * because the chips must count every match, not the rows one page returned.
	 */
	getStatusCounts: (
		fetchFn: FetchFn,
		base: string,
		params: { filter_status?: FilterStatus; include_duplicates?: boolean } = {}
	) => {
		const q = new URLSearchParams();
		for (const [k, v] of Object.entries(params)) {
			if (v !== undefined && v !== null) q.set(k, String(v));
		}
		return call<StatusCounts>(fetchFn, base, `/api/jobs/status-counts?${q.toString()}`);
	},

	getJob: (fetchFn: FetchFn, base: string, id: number) =>
		call<JobDetail>(fetchFn, base, `/api/jobs/${id}`),

	/**
	 * Free-text lookup over ingested postings by title or company name. Wider than
	 * `listJobs` on purpose (archived + manual-review postings included) — it backs
	 * the Ctrl/Cmd-K palette, where the user is looking for a job they know exists.
	 */
	searchJobs: (fetchFn: FetchFn, base: string, q: string, limit = 20) =>
		call<Job[]>(fetchFn, base, `/api/search?q=${encodeURIComponent(q)}&limit=${limit}`),

	getScoreHistory: (fetchFn: FetchFn, base: string, jobId: number) =>
		call<Score[]>(fetchFn, base, `/api/jobs/${jobId}/score-history`),

	setStatus: (
		fetchFn: FetchFn,
		base: string,
		id: number,
		status: ApplicationStatus,
		extra: StatusPayload = {}
	) =>
		call<Application>(fetchFn, base, `/api/jobs/${id}/status`, {
			method: 'PATCH',
			body: JSON.stringify({ status, ...extra })
		}),

	bulkSetStatus: (
		fetchFn: FetchFn,
		base: string,
		job_ids: number[],
		status: ApplicationStatus,
		extra: Omit<StatusPayload, 'notes'> = {}
	) =>
		call<Application[]>(fetchFn, base, `/api/jobs/bulk-status`, {
			method: 'POST',
			body: JSON.stringify({ job_ids, status, ...extra })
		}),

	getFollowups: (fetchFn: FetchFn, base: string) => call<Job[]>(fetchFn, base, `/api/followups`),

	getPreferences: (fetchFn: FetchFn, base: string) =>
		call<Preferences>(fetchFn, base, `/api/preferences`),

	setPreferences: (fetchFn: FetchFn, base: string, payload: Partial<Preferences>) =>
		call<Preferences>(fetchFn, base, `/api/preferences`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		}),

	getBackups: (fetchFn: FetchFn, base: string) => call<BackupState>(fetchFn, base, `/api/backup`),

	setBackupSettings: (
		fetchFn: FetchFn,
		base: string,
		payload: Partial<Pick<BackupSettings, 'folder' | 'frequency' | 'keep'>>
	) =>
		call<BackupSettings>(fetchFn, base, `/api/backup/settings`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		}),

	createBackup: (fetchFn: FetchFn, base: string) =>
		call<Backup>(fetchFn, base, `/api/backup`, { method: 'POST' }),

	inspectBackup: (fetchFn: FetchFn, base: string, path: string) =>
		call<Backup>(fetchFn, base, `/api/backup/inspect`, {
			method: 'POST',
			body: JSON.stringify({ path })
		}),

	restoreBackup: (fetchFn: FetchFn, base: string, path: string) =>
		call<RestoreResult>(fetchFn, base, `/api/backup/restore`, {
			method: 'POST',
			body: JSON.stringify({ path })
		}),

	setFollowup: (fetchFn: FetchFn, base: string, id: number, payload: FollowupPayload) =>
		call<Application>(fetchFn, base, `/api/jobs/${id}/followup`, {
			method: 'POST',
			body: JSON.stringify(payload)
		}),

	setNotes: (fetchFn: FetchFn, base: string, id: number, notes: string) =>
		call<Application>(fetchFn, base, `/api/jobs/${id}/notes`, {
			method: 'POST',
			body: JSON.stringify({ notes })
		}),

	setUnemployment: (fetchFn: FetchFn, base: string, id: number, used: boolean) =>
		call<Application>(fetchFn, base, `/api/jobs/${id}/unemployment`, {
			method: 'POST',
			body: JSON.stringify({ used })
		}),

	bulkSetUnemployment: (fetchFn: FetchFn, base: string, job_ids: number[], used: boolean) =>
		call<Application[]>(fetchFn, base, `/api/jobs/bulk-unemployment`, {
			method: 'POST',
			body: JSON.stringify({ job_ids, used })
		}),

	getCurrentResume: (fetchFn: FetchFn, base: string) =>
		callOptional<Resume>(fetchFn, base, '/api/resume/current'),

	/** The active profile's application details. */
	getApplicationInfo: (fetchFn: FetchFn, base: string) =>
		call<ApplicationInfo>(fetchFn, base, '/api/application-info'),

	/** Replace the active profile's application details (422 on a bad email, phone or URL). */
	setApplicationInfo: (fetchFn: FetchFn, base: string, info: ApplicationInfo) =>
		call<ApplicationInfo>(fetchFn, base, '/api/application-info', {
			method: 'PUT',
			body: JSON.stringify(info)
		}),

	/** Details read from the active resume's text, as suggestions (nothing is saved). */
	getApplicationInfoFromResume: (fetchFn: FetchFn, base: string) =>
		call<ApplicationInfo>(fetchFn, base, '/api/application-info/from-resume'),

	/** The active profile's resumes, newest first. */
	listResumes: (fetchFn: FetchFn, base: string) =>
		call<ResumeSummary[]>(fetchFn, base, '/api/resumes'),

	/** Make another of the active profile's resumes the one it uses. */
	useResume: (fetchFn: FetchFn, base: string, id: number) =>
		call<Resume>(fetchFn, base, `/api/resumes/${id}/use`, { method: 'POST' }),

	getStaleScoreCount: (fetchFn: FetchFn, base: string) =>
		call<{ count: number }>(fetchFn, base, '/api/scores/stale-count'),

	/**
	 * What a scoring run would cover, from the selection the run itself uses:
	 * `count` jobs need a score, and one run takes `run_size` of them.
	 */
	getPendingScoreCount: (fetchFn: FetchFn, base: string, includeStale = false) =>
		call<{ count: number; run_size: number }>(
			fetchFn,
			base,
			`/api/pending-match/count?include_stale=${includeStale}`
		),

	/** Keep scores from the previous resume by re-stamping them onto the active one. */
	adoptScores: (fetchFn: FetchFn, base: string) =>
		call<{ count: number }>(fetchFn, base, '/api/scores/adopt', { method: 'POST' }),

	uploadResume: async (fetchFn: FetchFn, base: string, file: File): Promise<Resume> => {
		const fd = new FormData();
		fd.append('file', file, file.name);
		const res = await fetchFn(`${base}/api/resume`, { method: 'POST', body: fd });
		// Same error shape as `call` (status + FastAPI's `detail`), so a refused
		// upload reaches the form as the API's reason and status, not a 500 of raw JSON.
		if (!res.ok) await throwApiError('/api/resume', res);
		return res.json() as Promise<Resume>;
	},

	resumePdfUrl: (base: string) => `${base}/api/resume/current/pdf`,

	getDraft: (fetchFn: FetchFn, base: string, jobId: number, includeMarkdown = false) =>
		callOptional<Draft>(
			fetchFn,
			base,
			`/api/jobs/${jobId}/draft${includeMarkdown ? '?include_markdown=true' : ''}`
		),

	renderDraft: (fetchFn: FetchFn, base: string, jobId: number) =>
		call<Draft>(fetchFn, base, `/api/jobs/${jobId}/draft/render`, { method: 'POST' }),

	draftResumePdfUrl: (base: string, jobId: number) => `${base}/api/jobs/${jobId}/draft/resume.pdf`,

	draftCoverLetterPdfUrl: (base: string, jobId: number) =>
		`${base}/api/jobs/${jobId}/draft/cover-letter.pdf`,

	getSearchProfile: (fetchFn: FetchFn, base: string) =>
		call<SearchProfile>(fetchFn, base, '/api/search-profile'),

	saveSearchProfile: (fetchFn: FetchFn, base: string, body: SearchProfileBody) =>
		call<SearchProfile>(fetchFn, base, '/api/search-profile', {
			method: 'PUT',
			body: JSON.stringify(body)
		}),

	listCountries: (fetchFn: FetchFn, base: string) =>
		call<Country[]>(fetchFn, base, '/api/countries'),

	clearRecommendations: (fetchFn: FetchFn, base: string) =>
		call<SearchProfile>(fetchFn, base, '/api/search-profile/recommendations', {
			method: 'DELETE'
		}),

	listSearchProfiles: (fetchFn: FetchFn, base: string) =>
		call<SearchProfile[]>(fetchFn, base, '/api/search-profiles'),

	/** New inactive profile with no resume; `clone_from` copies another's criteria + resume. */
	createSearchProfile: (fetchFn: FetchFn, base: string, name: string, clone_from?: number) =>
		call<SearchProfile>(fetchFn, base, '/api/search-profiles', {
			method: 'POST',
			body: JSON.stringify({ name, clone_from })
		}),

	/** Rename a profile. (The API also takes `resume_id`; the Resume page uses `useResume`.) */
	updateSearchProfileMeta: (fetchFn: FetchFn, base: string, id: number, body: { name: string }) =>
		call<SearchProfile>(fetchFn, base, `/api/search-profiles/${id}`, {
			method: 'PATCH',
			body: JSON.stringify(body)
		}),

	activateSearchProfile: (fetchFn: FetchFn, base: string, id: number) =>
		call<SearchProfile>(fetchFn, base, `/api/search-profiles/${id}/activate`, { method: 'POST' }),

	/** 409 for the active profile — the detail says to switch first. */
	deleteSearchProfile: (fetchFn: FetchFn, base: string, id: number) =>
		callDelete(fetchFn, base, `/api/search-profiles/${id}`),

	getProviders: (fetchFn: FetchFn, base: string) =>
		call<ProvidersResponse>(fetchFn, base, '/api/ai/providers'),

	getSelectedProvider: (fetchFn: FetchFn, base: string) =>
		call<{ selected: string | null }>(fetchFn, base, '/api/ai/selected'),

	selectProvider: (
		fetchFn: FetchFn,
		base: string,
		name: string,
		model?: string,
		scoringModel?: string
	) =>
		call<ProvidersResponse>(fetchFn, base, '/api/ai/provider', {
			method: 'PUT',
			body: JSON.stringify({ name, model, scoring_model: scoringModel })
		}),

	testProvider: (fetchFn: FetchFn, base: string, prompt?: string) =>
		call<AiTestResult>(fetchFn, base, '/api/ai/test', {
			method: 'POST',
			body: JSON.stringify({ prompt })
		}),

	startScorePending: (
		fetchFn: FetchFn,
		base: string,
		body: { job_ids?: number[]; include_stale?: boolean } = {}
	) =>
		call<{ task_id: string }>(fetchFn, base, '/api/ai/score-pending', {
			method: 'POST',
			body: JSON.stringify(body)
		}),

	getTask: (fetchFn: FetchFn, base: string, taskId: string) =>
		call<TaskSnapshot>(fetchFn, base, `/api/ai/tasks/${taskId}`),

	startIngest: (fetchFn: FetchFn, base: string) =>
		call<{ task_id: string }>(fetchFn, base, '/api/ingest', { method: 'POST' }),

	getCompanyCoverage: (fetchFn: FetchFn, base: string) =>
		call<CompanyCoverage>(fetchFn, base, '/api/company-coverage'),

	/** Find company job boards we aren't watching yet. `reverify` also re-checks
	 *  the ones we already have and disables any that have closed. */
	startCompanyRefresh: (fetchFn: FetchFn, base: string, reverify = false) =>
		call<{ task_id: string }>(
			fetchFn,
			base,
			`/api/company-coverage/refresh?reverify=${reverify}`,
			{ method: 'POST' }
		),

	startDraft: (fetchFn: FetchFn, base: string, jobId: number) =>
		call<{ task_id: string }>(fetchFn, base, `/api/jobs/${jobId}/ai/draft`, {
			method: 'POST'
		}),

	/** The job's written questions and their answers. `profileId` reads another
	 *  profile's (the Applications window's batch profile). */
	getJobQuestions: (fetchFn: FetchFn, base: string, jobId: number, profileId?: number | null) =>
		call<JobQuestions>(
			fetchFn,
			base,
			`/api/jobs/${jobId}/questions${profileId ? `?profile_id=${profileId}` : ''}`
		),

	/** Start drafting an answer to one question; it's saved for the job when done. */
	startAnswer: (
		fetchFn: FetchFn,
		base: string,
		jobId: number,
		body: { question: string; multiline: boolean; profile_id?: number | null }
	) =>
		call<{ task_id: string }>(fetchFn, base, `/api/jobs/${jobId}/ai/answer`, {
			method: 'POST',
			body: JSON.stringify(body)
		}),

	/** Save the person's answer, and add it to / take it out of the saved Q&A list. */
	saveAnswer: (
		fetchFn: FetchFn,
		base: string,
		jobId: number,
		body: {
			question: string;
			answer: string;
			/** Undefined leaves the saved Q&A list alone. */
			save_for_later?: boolean;
			profile_id?: number | null;
		}
	) =>
		call<JobQuestion>(fetchFn, base, `/api/jobs/${jobId}/answers`, {
			method: 'PUT',
			body: JSON.stringify(body)
		}),

	/** Drop the job's saved answer to one question (the saved Q&A list is left alone). */
	deleteAnswer: (
		fetchFn: FetchFn,
		base: string,
		jobId: number,
		question: string,
		profileId?: number | null
	) =>
		callDelete(
			fetchFn,
			base,
			`/api/jobs/${jobId}/answers?question=${encodeURIComponent(question)}${profileId ? `&profile_id=${profileId}` : ''}`
		),

	startDraftBatch: (fetchFn: FetchFn, base: string, job_ids: number[]) =>
		call<{ task_id: string }>(fetchFn, base, '/api/ai/draft-batch', {
			method: 'POST',
			body: JSON.stringify({ job_ids })
		}),

	/** Start a suggest-roles run for the active profile (or get the running one's
	 *  id). The result lands in the profile's `recommendations_draft`. */
	startSuggestRoles: (fetchFn: FetchFn, base: string) =>
		call<{ task_id: string }>(fetchFn, base, '/api/ai/suggest-roles', { method: 'POST' }),

	getUpdate: (fetchFn: FetchFn, base: string) => call<UpdateInfo>(fetchFn, base, '/api/update'),

	getVersion: (fetchFn: FetchFn, base: string) =>
		call<{ version: string }>(fetchFn, base, '/api/version'),

	listBlacklist: (fetchFn: FetchFn, base: string) =>
		call<BlacklistedCompany[]>(fetchFn, base, '/api/blacklist'),

	addBlacklist: (fetchFn: FetchFn, base: string, name: string, reason?: string) =>
		call<BlacklistedCompany>(fetchFn, base, '/api/blacklist', {
			method: 'POST',
			body: JSON.stringify({ name, reason })
		}),

	removeBlacklist: (fetchFn: FetchFn, base: string, id: number) =>
		callDelete(fetchFn, base, `/api/blacklist/${id}`),

	listWatchedCompanies: (fetchFn: FetchFn, base: string) =>
		call<WatchedCompany[]>(fetchFn, base, '/api/watched-companies'),

	/** Resolves a company name or board URL over the network — expect seconds, not ms. */
	addWatchedCompany: (fetchFn: FetchFn, base: string, query: string) =>
		call<WatchedCompanyAdd>(fetchFn, base, '/api/watched-companies', {
			method: 'POST',
			body: JSON.stringify({ query })
		}),

	removeWatchedCompany: (fetchFn: FetchFn, base: string, id: number) =>
		callDelete(fetchFn, base, `/api/watched-companies/${id}`)
};
