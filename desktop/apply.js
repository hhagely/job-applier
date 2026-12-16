// The Applications window: fill in several employers' apply pages at once.
//
// One window. On the left, the app's own /apply page lists the jobs (it talks to
// this module over IPC through preload.js). On the right, each job's apply page
// sits in its own WebContentsView: a sandboxed, preload-free page in a separate
// session ('persist:apply'), so an employer's page can't reach the app or its
// bridge. The selected job's view is raised to the top.
//
// For each job the backend's fill plan (GET /api/jobs/{id}/fill-plan) says what
// goes where; this module finds each field and enters it as real input through
// the DevTools protocol (webContents.debugger): clicks and typed text for the
// dropdowns, which ignore scripted events, and DOM.setFileInputFiles for the
// draft PDFs. It never clicks Submit: the person reviews the page and submits it.
// When the page shows the employer's confirmation, the job is marked submitted
// and the list offers "Mark applied".

const { app, BrowserWindow, WebContentsView, ipcMain, session, shell } = require('electron');
const fs = require('node:fs/promises');
const path = require('node:path');
const page = require('./apply-page');
const {
	ApplyJobs,
	isWebUrl,
	parseJobIds,
	questionKey,
	textFields,
	uploadName
} = require('./apply-jobs');
const { registerExternalLinks } = require('./links');

const PARTITION = 'persist:apply';
// The job list's width; the apply page fills the rest of the window. Wide enough
// to edit a drafted answer in.
const LIST_WIDTH = 400;
// The longest answer Insert types: a copy of job_answers.ANSWER_MAX_CHARS, the
// backend's cap on a saved answer.
const MAX_ANSWER_CHARS = 5000;
// How long to wait for an apply page's form, and for a dropdown's options.
const FORM_TIMEOUT_MS = 20000;
const OPTION_TIMEOUT_MS = { combobox: 3000, location: 5000 };
// How long a clicked yes/no button or radio option gets to show as selected.
const CHOICE_TIMEOUT_MS = 1500;
// React-built forms need a beat after a change before the next one lands.
const SETTLE_MS = 150;
// How often an open page is checked for the employer's confirmation.
const SUBMIT_POLL_MS = 3000;

const jobs = new ApplyJobs();
const views = new Map(); // job id -> WebContentsView
let win = null;
let selectedId = null;
// The profile this window's jobs fill from (see openApplications); null when the
// caller named none, and the backend then uses the active profile.
let batchProfileId = null;
let submitTimer = null;
// Set by registerApplyIpc: where the backend and the app's pages are.
let apiBase = () => null;
let appUrl = () => null;

// Draft PDFs are uploaded as renamed copies ("Jane-Doe-Resume.pdf") staged here,
// one folder per job, removed when the job's page closes.
const uploadsDir = (id) => path.join(app.getPath('temp'), 'job-applier-uploads', String(id ?? ''));

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function listUrl() {
	const profile = batchProfileId ? `&profile=${batchProfileId}` : '';
	return `${appUrl()}/apply?ids=${jobs.ids().join(',')}${profile}`;
}

function emit() {
	if (win && !win.isDestroyed()) {
		win.webContents.send('apply:event', jobs.snapshot(selectedId));
	}
}

function viewBounds() {
	const [width, height] = win.getContentSize();
	return { x: LIST_WIDTH, y: 0, width: Math.max(0, width - LIST_WIDTH), height };
}

// Raise the selected job's view. Every view stays visible (a hidden page pauses
// its rendering, which a fill in progress can't afford); only the order changes.
function showSelected() {
	const view = views.get(selectedId);
	if (view && win && !win.isDestroyed()) win.contentView.addChildView(view);
}

function select(id) {
	if (!jobs.get(id)) return;
	selectedId = id;
	showSelected();
	emit();
}

function closeView(id) {
	const view = views.get(id);
	if (!view) return;
	views.delete(id);
	if (win && !win.isDestroyed()) win.contentView.removeChildView(view);
	if (!view.webContents.isDestroyed()) view.webContents.close();
	void fs.rm(uploadsDir(id), { recursive: true, force: true }).catch(() => {});
}

// ---------------------------------------------------------------- the window

// Done once, when the window first opens: a session can't be touched before the
// app is ready.
let sessionLocked = false;
function lockDownSession() {
	if (sessionLocked) return;
	sessionLocked = true;
	const ses = session.fromPartition(PARTITION);
	// No camera, microphone, notifications, geolocation… for employer pages.
	ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
	ses.setPermissionCheckHandler(() => false);
}

async function openWindow() {
	lockDownSession();
	win = new BrowserWindow({
		width: 1440,
		height: 900,
		minWidth: 1000,
		minHeight: 600,
		title: 'Applications',
		backgroundColor: '#16181d',
		webPreferences: { preload: path.join(__dirname, 'preload.js') }
	});
	registerExternalLinks(win.webContents);
	win.on('resize', () => {
		for (const view of views.values()) view.setBounds(viewBounds());
	});
	win.on('closed', () => {
		for (const id of [...views.keys()]) closeView(id);
		for (const id of jobs.ids()) jobs.remove(id);
		clearInterval(submitTimer);
		submitTimer = null;
		win = null;
		selectedId = null;
		batchProfileId = null;
	});
	submitTimer = setInterval(checkAllSubmitted, SUBMIT_POLL_MS);
	await win.loadURL(listUrl());
}

// Add jobs to the window, opening it if needed. Every job in one window fills
// from the same profile's details (`profileId`, the one active when the batch
// started), so a switch mid-batch can't put another person's details on a form.
// Returns { added }, or { refused: 'other-profile' } while the window still
// holds jobs for a different profile.
async function openApplications(ids, profileId) {
	if (jobs.ids().length && batchProfileId !== profileId) return { refused: 'other-profile' };
	batchProfileId = profileId;
	const added = jobs.add(ids);
	if (selectedId === null && added.length) selectedId = added[0];
	try {
		if (!win || win.isDestroyed()) {
			await openWindow();
		} else {
			if (added.length) await win.loadURL(listUrl());
			if (win.isMinimized()) win.restore();
			win.focus();
		}
	} finally {
		// Start the jobs even when the list page's load is cut short (a second
		// Fill reloading it mid-load); the page catches up from getState.
		pump();
	}
	return { added: added.length };
}

// ---------------------------------------------------------------- one job

function pump() {
	for (const job of jobs.startable()) {
		job.state = 'loading';
		runJob(job).finally(() => {
			emit();
			pump();
		});
	}
	emit();
}

async function fetchPlan(id) {
	const profile = batchProfileId ? `?profile_id=${batchProfileId}` : '';
	const res = await fetch(`${apiBase()}/api/jobs/${id}/fill-plan${profile}`);
	const body = await res.json().catch(() => ({}));
	if (!res.ok) {
		const detail = typeof body.detail === 'string' ? body.detail : `HTTP ${res.status}`;
		throw new Error(detail);
	}
	return body;
}

function makeView(job) {
	const view = new WebContentsView({
		webPreferences: {
			partition: PARTITION,
			sandbox: true,
			contextIsolation: true,
			nodeIntegration: false,
			// Pages under the selected one keep running, so their fills finish.
			backgroundThrottling: false
		}
	});
	const contents = view.webContents;
	// Links that open a new window (a privacy policy, "apply with LinkedIn") go to
	// the person's browser; the view itself only ever shows web pages.
	contents.setWindowOpenHandler(({ url }) => {
		if (isWebUrl(url)) shell.openExternal(url);
		return { action: 'deny' };
	});
	contents.on('will-navigate', (event, url) => {
		if (!isWebUrl(url)) event.preventDefault();
	});
	const recheck = () => checkSubmitted(job.id);
	contents.on('did-navigate', recheck);
	contents.on('did-navigate-in-page', recheck);
	view.setBounds(viewBounds());
	views.set(job.id, view);
	win.contentView.addChildView(view);
	// A new view lands on top; keep the selected one there.
	if (job.id !== selectedId) showSelected();
	return view;
}

async function runJob(job) {
	try {
		const plan = await fetchPlan(job.id);
		if (jobs.get(job.id) !== job) return; // removed or retried meanwhile
		if (!isWebUrl(plan.apply_url)) throw new Error('The posting has no web address to open.');
		job.url = plan.apply_url;
		job.hasDraft = Boolean(plan.has_draft);
		job.needsYou = (plan.needs_you ?? []).map((q) => ({ label: q.label, required: q.required }));
		job.textFields = textFields(plan);
		emit();

		const view = makeView(job);
		await view.webContents.loadURL(plan.apply_url);
		if (!plan.supported) {
			job.state = 'unsupported';
			job.message = plan.reason || "This page can't be filled in automatically.";
			return;
		}
		job.state = 'filling';
		emit();
		await fill(job, view.webContents, plan.steps ?? []);
		if (jobs.get(job.id) === job && job.state === 'filling') job.state = 'ready';
	} catch (err) {
		if (jobs.get(job.id) !== job) return;
		job.state = 'failed';
		job.message = err?.message || String(err);
	}
}

// ---------------------------------------------------------------- filling

function evalIn(contents, source) {
	// An isolated world: the page's own scripts can't see or tamper with ours.
	return contents.executeJavaScriptInIsolatedWorld(999, [{ code: source }]);
}

async function waitFor(check, timeoutMs, everyMs = 250) {
	const until = Date.now() + timeoutMs;
	for (;;) {
		const found = await check();
		if (found) return found;
		if (Date.now() >= until) return null;
		await sleep(everyMs);
	}
}

function cdp(contents) {
	const send = (method, params) => contents.debugger.sendCommand(method, params);
	return {
		send,
		async click({ x, y }) {
			await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });
			await send('Input.dispatchMouseEvent', {
				type: 'mousePressed',
				x,
				y,
				button: 'left',
				clickCount: 1
			});
			await send('Input.dispatchMouseEvent', {
				type: 'mouseReleased',
				x,
				y,
				button: 'left',
				clickCount: 1
			});
		},
		type: (text) => send('Input.insertText', { text }),
		async escape() {
			const key = { key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 };
			await send('Input.dispatchKeyEvent', { type: 'keyDown', ...key });
			await send('Input.dispatchKeyEvent', { type: 'keyUp', ...key });
		}
	};
}

// Attach a PDF to a file input, as a copy named the way a person names their
// own file (the plan's file_name), not the draft's name on disk. CSS ids can
// hold anything, so match the id attribute as a quoted string rather than
// building a #selector.
async function attachFile(input, step, jobId) {
	const { root } = await input.send('DOM.getDocument', { depth: 0 });
	const { nodeId } = await input.send('DOM.querySelector', {
		nodeId: root.nodeId,
		selector: `input[type="file"][id=${JSON.stringify(step.field_id)}]`
	});
	if (!nodeId) return 'missing';
	const dir = uploadsDir(jobId);
	const copy = path.join(dir, uploadName(step.file_name, step.value));
	await fs.mkdir(dir, { recursive: true });
	await fs.copyFile(step.value, copy);
	await input.send('DOM.setFileInputFiles', { nodeId, files: [copy] });
	return 'done';
}

// Open a dropdown, type, and click the option that matches. When none shows up,
// Escape closes it and clears what was typed, leaving the field to the person.
async function pickOption(contents, input, step) {
	const point = await evalIn(contents, page.call(page.centerOf, step.field_id));
	if (!point) return 'missing';
	await input.click(point);
	await input.type(step.value);
	const match = step.match.length ? step.match : [step.value];
	const option = await waitFor(
		() => evalIn(contents, page.call(page.optionPoint, step.field_id, match)),
		OPTION_TIMEOUT_MS[step.kind] ?? OPTION_TIMEOUT_MS.combobox
	);
	if (!option) {
		await input.escape();
		return 'failed';
	}
	await input.click(option);
	return 'done';
}

// Click one of a question's options (a yes/no button, a radio label) and check
// that it took.
async function pickChoice(contents, input, step) {
	const where = () => evalIn(contents, page.call(page.choice, step.field_id, step.value));
	const target = await where();
	if (!target) return 'missing';
	if (target.chosen) return 'done';
	await input.click(target);
	const chosen = await waitFor(async () => (await where())?.chosen, CHOICE_TIMEOUT_MS);
	return chosen ? 'done' : 'failed';
}

async function runStep(contents, input, step, jobId) {
	switch (step.kind) {
		case 'text': {
			const result = await evalIn(contents, page.call(page.setText, step.field_id, step.value));
			if (result?.missing) return 'missing';
			return result?.ok ? 'done' : 'failed';
		}
		case 'file':
			return attachFile(input, step, jobId);
		case 'combobox':
		case 'location':
			return pickOption(contents, input, step);
		case 'choice':
			return pickChoice(contents, input, step);
		default:
			return 'failed';
	}
}

async function fill(job, contents, steps) {
	if (!steps.length) return;
	// Wait for the form to be there, then a moment for its scripts to take it over
	// (a value set before that is wiped).
	const first = steps.find((s) => !s.optional) ?? steps[0];
	const present = await waitFor(
		() => evalIn(contents, page.call(page.centerOf, first.field_id)),
		FORM_TIMEOUT_MS,
		500
	);
	if (!present) throw new Error("The application form didn't load.");
	await sleep(1500);

	contents.debugger.attach('1.3');
	const input = cdp(contents);
	try {
		for (const step of steps) {
			if (contents.isDestroyed() || jobs.get(job.id) !== job) return;
			let outcome;
			try {
				outcome = await runStep(contents, input, step, job.id);
			} catch {
				outcome = 'failed';
			}
			if (outcome === 'done') job.filled += 1;
			else if (!(outcome === 'missing' && step.optional)) {
				job.needsYou.push({ label: step.label, required: !step.optional });
			}
			emit();
			await sleep(SETTLE_MS);
		}
	} finally {
		if (!contents.isDestroyed() && contents.debugger.isAttached()) contents.debugger.detach();
	}
}

// Type an answer the person approved on the list page into the open form's
// field for that question. The question is looked up in the job's plan, so the
// list page can only reach the form's own typed-answer fields.
async function insertAnswer(id, label, text) {
	const job = jobs.get(id);
	const view = views.get(id);
	if (!job || !view || view.webContents.isDestroyed()) {
		return { ok: false, message: 'That application is no longer open.' };
	}
	const key = questionKey(label);
	const fieldId = job.textFields[key];
	if (!fieldId) {
		return { ok: false, message: "Couldn't find that question on the form. Paste the answer in yourself." };
	}
	let result;
	try {
		result = await evalIn(view.webContents, page.call(page.setText, fieldId, text));
	} catch {
		result = null;
	}
	if (!result?.ok) {
		return { ok: false, message: "The form didn't take the answer. Paste it in yourself." };
	}
	job.needsYou = job.needsYou.filter((q) => questionKey(q.label) !== key);
	emit();
	return { ok: true };
}

// ---------------------------------------------------------------- submitted?

async function checkSubmitted(id) {
	const job = jobs.get(id);
	const view = views.get(id);
	if (!job || !view || view.webContents.isDestroyed()) return;
	if (!['ready', 'unsupported', 'filling'].includes(job.state)) return;
	try {
		if (await evalIn(view.webContents, page.call(page.looksSubmitted))) {
			job.state = 'submitted';
			job.message = null;
			emit();
		}
	} catch {
		/* the page is mid-navigation; the next check will see it */
	}
}

function checkAllSubmitted() {
	for (const id of jobs.ids()) void checkSubmitted(id);
}

// ---------------------------------------------------------------- IPC

// Only the Applications window's own page may drive it.
function fromListPage(e) {
	return Boolean(win && !win.isDestroyed() && e.sender === win.webContents);
}

function registerApplyIpc(options) {
	apiBase = options.apiBase;
	appUrl = options.appUrl;

	ipcMain.handle('apply:open', (_e, ids, profileId) =>
		openApplications(parseJobIds(ids), parseJobIds([profileId])[0] ?? null)
	);
	ipcMain.handle('apply:state', (e) => (fromListPage(e) ? jobs.snapshot(selectedId) : null));
	ipcMain.on('apply:select', (e, id) => {
		if (fromListPage(e)) select(Number(id));
	});
	ipcMain.on('apply:retry', (e, id) => {
		if (!fromListPage(e)) return;
		const job = jobs.get(Number(id));
		if (!job || !['failed', 'unsupported', 'ready'].includes(job.state)) return;
		closeView(job.id);
		jobs.reset(job.id);
		pump();
	});
	ipcMain.handle('apply:insert', (e, id, label, text) => {
		if (!fromListPage(e)) return { ok: false, message: 'Not allowed.' };
		if (typeof label !== 'string' || typeof text !== 'string' || text.length > MAX_ANSWER_CHARS) {
			return { ok: false, message: 'That answer is too long to insert.' };
		}
		return insertAnswer(Number(id), label, text);
	});
	// Done with a job (marked applied, or not applying): close its page.
	ipcMain.on('apply:remove', (e, id) => {
		if (!fromListPage(e)) return;
		const removed = Number(id);
		if (!jobs.get(removed)) return;
		closeView(removed);
		jobs.remove(removed);
		if (selectedId === removed) selectedId = jobs.ids()[0] ?? null;
		showSelected();
		pump();
	});
}

module.exports = { registerApplyIpc };
