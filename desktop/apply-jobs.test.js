const test = require('node:test');
const assert = require('node:assert/strict');
const {
	ApplyJobs,
	CONCURRENCY,
	MAX_JOBS,
	isWebUrl,
	parseJobIds,
	questionKey,
	textFields,
	uploadName
} = require('./apply-jobs');

test('parseJobIds keeps positive integers once, in order', () => {
	assert.deepEqual(parseJobIds('3, 1,3,x,-2,0,1.5,7'), [3, 1, 7]);
	assert.deepEqual(parseJobIds([5, '6', 5, null, {}]), [5, 6]);
	assert.deepEqual(parseJobIds(undefined), []);
	assert.equal(parseJobIds(Array.from({ length: 50 }, (_, i) => i + 1)).length, MAX_JOBS);
});

test('isWebUrl accepts only http(s)', () => {
	assert.ok(isWebUrl('https://job-boards.greenhouse.io/acme/jobs/1'));
	assert.ok(isWebUrl('http://example.com'));
	assert.ok(!isWebUrl('file:///etc/passwd'));
	assert.ok(!isWebUrl('javascript:alert(1)'));
	assert.ok(!isWebUrl('not a url'));
});

test('add skips jobs already listed and stops at the cap', () => {
	const jobs = new ApplyJobs();
	assert.deepEqual(jobs.add([1, 2]), [1, 2]);
	assert.deepEqual(jobs.add([2, 3]), [3]);
	jobs.add(Array.from({ length: 40 }, (_, i) => i + 10));
	assert.equal(jobs.ids().length, MAX_JOBS);
});

test('startable keeps at most CONCURRENCY jobs running', () => {
	const jobs = new ApplyJobs();
	jobs.add([1, 2, 3, 4, 5]);
	const first = jobs.startable();
	assert.equal(first.length, CONCURRENCY);
	assert.deepEqual(
		first.map((j) => j.id),
		[1, 2, 3]
	);
	for (const j of first) j.state = 'loading';
	assert.deepEqual(jobs.startable(), []);
	jobs.get(1).state = 'ready';
	assert.deepEqual(
		jobs.startable().map((j) => j.id),
		[4]
	);
});

test('reset puts a failed job back in line; snapshot copies', () => {
	const jobs = new ApplyJobs();
	jobs.add([1]);
	const job = jobs.get(1);
	job.state = 'failed';
	job.needsYou.push({ label: 'Location', required: true });
	const snap = jobs.snapshot(1);
	snap.jobs[0].needsYou.push({ label: 'x', required: false });
	assert.equal(job.needsYou.length, 1);
	assert.equal(snap.selectedId, 1);
	assert.equal(jobs.snapshot(99).selectedId, null);

	assert.equal(jobs.reset(1).state, 'queued');
	assert.deepEqual(jobs.get(1).needsYou, []);
	assert.equal(jobs.reset(2), null);
});

test('uploadName takes the plan name only when it is a plain .pdf file name', () => {
	const disk = '/data/applications/profile-1/7/resume.pdf';
	assert.equal(uploadName('Ada-Lovelace-Resume.pdf', disk), 'Ada-Lovelace-Resume.pdf');
	assert.equal(uploadName('../../evil.pdf', disk), 'resume.pdf');
	assert.equal(uploadName('a\\b.pdf', disk), 'resume.pdf');
	assert.equal(uploadName('notes.exe', disk), 'resume.pdf');
	assert.equal(uploadName(undefined, disk), 'resume.pdf');
});

test('questionKey matches the backend: lowercase words only', () => {
	assert.equal(questionKey('Why do you want to work at Acme?*'), 'why do you want to work at acme');
	assert.equal(questionKey(null), '');
});

test("textFields maps a plan's typed-answer questions to their fields", () => {
	const plan = {
		steps: [
			{ kind: 'text', field_id: 'email', label: 'Email' },
			{ kind: 'text', field_id: 'question_3', label: 'Why us?' },
			{ kind: 'combobox', field_id: 'question_4', label: 'Sponsorship?' }
		],
		needs_you: [
			{ label: 'Tell us about a system you scaled.', field_id: 'question_5' },
			{ label: 'Resume/CV', field_id: null }
		]
	};
	assert.deepEqual(textFields(plan), {
		email: 'email',
		'why us': 'question_3',
		'tell us about a system you scaled': 'question_5'
	});
	assert.deepEqual(textFields(null), {});
});

test("the snapshot keeps the field map in the main process", () => {
	const jobs = new ApplyJobs();
	jobs.add([1]);
	jobs.get(1).textFields = { 'why us': 'question_3' };
	assert.equal('textFields' in jobs.snapshot(1).jobs[0], false);
});
