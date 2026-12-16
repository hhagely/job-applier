// Code that runs inside an employer's apply page, one small read or write at a
// time, for the fill runner in apply.js.
//
// Each function here is serialized and evaluated in the page (an isolated world),
// so it must be self-contained: no closures over this module, no Node. Its only
// input is plain JSON from the backend's fill plan. These functions only locate
// things and set plain text; the main process does every click, keystroke and
// file attach as real input (DevTools protocol), because the dropdowns on these
// forms (react-select) ignore scripted events: checked 2026-12-15 on Greenhouse,
// where only a trusted click opens one. Ashby's yes/no buttons and radio options
// are clicked the same way.
//
// A field is named by its element id. Ashby gives some controls no id (its
// location search, yes/no buttons, radio options); those are found inside the
// question's wrapper, which carries the id as `data-field-path`.

/* eslint-disable no-undef -- these run in the page, not in Node */

// Set a text input's value the way React-built forms notice: the native setter
// plus input/change events. Returns { ok } | { missing }. A phone field may
// reformat what it's given ("(314) 555-0100"), so it counts as set when the
// number's digits survive.
function setText(id, value) {
	const el = document.getElementById(id);
	if (!el) return { missing: true };
	const proto =
		el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
	el.scrollIntoView({ block: 'center', behavior: 'instant' });
	el.focus();
	Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
	el.dispatchEvent(new Event('input', { bubbles: true }));
	el.dispatchEvent(new Event('change', { bubbles: true }));
	el.dispatchEvent(new FocusEvent('focusout', { bubbles: true }));
	const digits = (s) => String(s).replace(/\D+/g, '');
	// The picker may also drop or add the country code ("+1").
	const got = digits(el.value);
	const want = digits(value);
	const sameNumber = got.length >= 7 && (want.endsWith(got) || got.endsWith(want));
	const same = el.value === value || (el.type === 'tel' && sameNumber);
	return { ok: same };
}

// Where to click to focus an element (or the dropdown control around it): the
// center of its box, in viewport coordinates, after scrolling it into view.
// Null when it isn't there.
function centerOf(id) {
	const el =
		document.getElementById(id) ||
		document.querySelector(`[data-field-path="${CSS.escape(id)}"] [role="combobox"]`);
	if (!el) return null;
	// A react-select's own <input> can be a few pixels wide; its control is the
	// box a person clicks.
	const target = el.closest('[class*="__control"]') || el;
	target.scrollIntoView({ block: 'center', behavior: 'instant' });
	const r = target.getBoundingClientRect();
	if (!r.width || !r.height) return null;
	return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
}

// The open dropdown's option that contains every `match` term (ignoring case and
// punctuation), scrolled into view, as a click point. Options are looked up by the
// listbox the combobox controls, then by react-select's id scheme. Null while none
// matches (the options may still be loading).
function optionPoint(id, match) {
	const norm = (s) =>
		String(s || '')
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, ' ')
			.trim();
	const want = match.map(norm).filter(Boolean);
	const el =
		document.getElementById(id) ||
		document.querySelector(`[data-field-path="${CSS.escape(id)}"] [role="combobox"]`);
	if (!el) return null;
	const listId = el.getAttribute('aria-controls');
	const list = listId ? document.getElementById(listId) : null;
	const options = list
		? [...list.querySelectorAll('[role="option"]')]
		: [...document.querySelectorAll(`[id^="react-select-${CSS.escape(id)}-option"]`)];
	const hit = options.find((o) => {
		const text = norm(o.textContent);
		return want.every((w) => text.includes(w));
	});
	if (!hit) return null;
	hit.scrollIntoView({ block: 'nearest', behavior: 'instant' });
	const r = hit.getBoundingClientRect();
	return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
}

// One of a question's visible options, by its exact text (ignoring case and
// punctuation): a yes/no button or a radio button's label, inside the question's
// `data-field-path` wrapper. Returns { x, y, chosen } (its click point, scrolled
// into view, and whether it's already selected), or null when it isn't there.
function choice(id, value) {
	const norm = (s) =>
		String(s || '')
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, ' ')
			.trim();
	const box = document.querySelector(`[data-field-path="${CSS.escape(id)}"]`);
	if (!box) return null;
	const want = norm(value);
	const hit = [...box.querySelectorAll('button, label, [role="radio"]')].find(
		// The question's own title is a <label for=id>, never an option.
		(o) => o.htmlFor !== id && norm(o.textContent) === want
	);
	if (!hit) return null;
	hit.scrollIntoView({ block: 'center', behavior: 'instant' });
	const r = hit.getBoundingClientRect();
	if (!r.width || !r.height) return null;
	const chosen =
		hit.getAttribute('aria-pressed') === 'true' ||
		hit.getAttribute('aria-checked') === 'true' ||
		Boolean(hit.control && hit.control.checked);
	return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), chosen };
}

// Whether the page now shows the employer's confirmation: a /confirmation route,
// or the thank-you text Greenhouse and Ashby show in place of the form.
function looksSubmitted() {
	const text = (document.body && document.body.innerText) || '';
	return (
		/\/confirmation(\b|$|[?#/])/.test(location.pathname) ||
		/thank you for applying|application (has been |was )?(successfully )?(submitted|received)|we('ve| have) received your application/i.test(
			text
		)
	);
}

// `call(fn, ...args)`: the source to evaluate `fn(...args)` in the page. Arguments
// go in as JSON, never spliced into code.
function call(fn, ...args) {
	return `(${fn.toString()})(...${JSON.stringify(args)})`;
}

module.exports = { setText, centerOf, optionPoint, choice, looksSubmitted, call };
