// The Applications window's job list: which jobs it holds, what each one is
// doing, and which to start next. Plain data, no Electron, so it's unit-tested
// (apply-jobs.test.js); apply.js owns the window, the pages and the filling.

const path = require('node:path');

// At most this many apply pages load and fill at once. Each is a full web page,
// and the person reviews them one at a time anyway.
const CONCURRENCY = 3;
// The most jobs one window holds. Every one is a live page.
const MAX_JOBS = 30;

// queued: waiting for a turn. loading: fetching the plan / page. filling: typing
// into the page. ready: filled, over to the person. unsupported: the page is open
// but there's nothing the app can fill. failed: couldn't open or fill it (retry).
// submitted: the page shows the employer's confirmation.
const RUNNING = new Set(['loading', 'filling']);

// Job ids from untrusted input (IPC args, a query string): positive integers,
// deduplicated, in order, capped.
function parseJobIds(raw, limit = MAX_JOBS) {
	const list = Array.isArray(raw) ? raw : String(raw ?? '').split(',');
	const ids = [];
	for (const item of list) {
		const n = typeof item === 'number' ? item : Number(String(item).trim());
		if (Number.isSafeInteger(n) && n > 0 && !ids.includes(n)) ids.push(n);
		if (ids.length >= limit) break;
	}
	return ids;
}

// Only ever load http(s) pages in an apply view.
function isWebUrl(url) {
	try {
		return ['http:', 'https:'].includes(new URL(url).protocol);
	} catch {
		return false;
	}
}

// The name to upload a draft PDF under: the plan's file_name when it's a plain
// file name ending in .pdf, else the file's own name. Never a path, so a copy
// staged under it stays in its folder.
function uploadName(fileName, filePath) {
	const plain = typeof fileName === 'string' && /^[^/\\\0]+\.pdf$/i.test(fileName);
	return plain ? fileName : path.basename(String(filePath));
}

function freshJob(id) {
	return { id, state: 'queued', message: null, url: null, hasDraft: null, filled: 0, needsYou: [] };
}

class ApplyJobs {
	constructor() {
		this.jobs = new Map();
	}

	// Add jobs not already listed, up to MAX_JOBS in all. Returns the ids added.
	add(ids) {
		const added = [];
		for (const id of parseJobIds(ids)) {
			if (this.jobs.has(id) || this.jobs.size >= MAX_JOBS) continue;
			this.jobs.set(id, freshJob(id));
			added.push(id);
		}
		return added;
	}

	get(id) {
		return this.jobs.get(id) ?? null;
	}

	ids() {
		return [...this.jobs.keys()];
	}

	remove(id) {
		return this.jobs.delete(id);
	}

	// Put a job back in line from scratch (Retry).
	reset(id) {
		if (!this.jobs.has(id)) return null;
		const job = freshJob(id);
		this.jobs.set(id, job);
		return job;
	}

	// The queued jobs that may start now, oldest first, keeping CONCURRENCY running.
	startable() {
		const all = [...this.jobs.values()];
		const free = CONCURRENCY - all.filter((j) => RUNNING.has(j.state)).length;
		return free > 0 ? all.filter((j) => j.state === 'queued').slice(0, free) : [];
	}

	// What the list page shows.
	snapshot(selectedId) {
		return {
			selectedId: this.jobs.has(selectedId) ? selectedId : null,
			jobs: [...this.jobs.values()].map((j) => ({ ...j, needsYou: [...j.needsYou] }))
		};
	}
}

module.exports = { ApplyJobs, CONCURRENCY, MAX_JOBS, isWebUrl, parseJobIds, uploadName };
