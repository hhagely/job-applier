<script lang="ts">
	// The /search "Application details" tab's card: the routine answers application
	// forms ask for. Seeds its fields from `info` once, so the page wraps it in a
	// {#key} to re-seed it when the saved details (or a draft) change.
	import { untrack } from 'svelte';
	import { enhance } from '$app/forms';
	import type { SubmitFunction } from '@sveltejs/kit';
	import Icon from '$lib/Icon.svelte';
	import type { ApplicationInfo } from '$lib/api';
	import { yesNoValue } from '$lib/applicationInfo';

	let {
		info,
		hasResume,
		error = null,
		saved = false,
		filled = null
	}: {
		info: ApplicationInfo;
		hasResume: boolean;
		error?: string | null;
		saved?: boolean;
		/** Set after "Fill from resume": how many empty fields it filled. */
		filled?: number | null;
	} = $props();

	let nextKey = 0;
	let answers = $state(
		untrack(() => info.custom_answers.map((a) => ({ ...a, key: nextKey++ })))
	);
	let busy = $state<'save' | 'fill' | null>(null);

	function addAnswer() {
		answers.push({ question: '', answer: '', key: nextKey++ });
	}

	function removeAnswer(key: number) {
		answers = answers.filter((a) => a.key !== key);
	}

	// Keep what was typed on screen: the default reset would blank every field.
	const submit: SubmitFunction = ({ action }) => {
		busy = action.search.includes('fillFromResume') ? 'fill' : 'save';
		return async ({ update }) => {
			await update({ reset: false });
			busy = null;
		};
	};

	const text = (v: string | null) => v ?? '';
</script>

<div class="card">
	<div class="card-h">
		<h3>Application details</h3>
		<span class="hint" style="margin-left:auto;margin-top:0">for filling in application forms</span>
	</div>
	<div class="card-b">
		<p class="hint" style="margin-top:0;margin-bottom:14px">
			The basics most application forms ask for. Leave anything blank you'd rather fill in
			yourself on each form.
		</p>
		<form method="POST" action="?/saveDetails" use:enhance={submit}>
			<div class="field-label" style="margin-top:0">Name</div>
			<div class="ad-grid three">
				<div class="field">
					<label for="ad-first">First name</label>
					<input id="ad-first" class="input" name="first_name" autocomplete="given-name" value={text(info.first_name)} />
				</div>
				<div class="field">
					<label for="ad-last">Last name</label>
					<input id="ad-last" class="input" name="last_name" autocomplete="family-name" value={text(info.last_name)} />
				</div>
				<div class="field">
					<label for="ad-pref">Preferred name</label>
					<input id="ad-pref" class="input" name="preferred_name" autocomplete="nickname" value={text(info.preferred_name)} />
				</div>
			</div>

			<div class="field-label">Contact</div>
			<div class="ad-grid">
				<div class="field">
					<label for="ad-email">Email</label>
					<input id="ad-email" class="input" type="email" name="email" autocomplete="email" value={text(info.email)} />
				</div>
				<div class="field">
					<label for="ad-phone">Phone</label>
					<input id="ad-phone" class="input" type="tel" name="phone" autocomplete="tel" value={text(info.phone)} />
				</div>
			</div>

			<div class="field-label">Location</div>
			<div class="ad-grid three">
				<div class="field">
					<label for="ad-city">City</label>
					<input id="ad-city" class="input" name="city" autocomplete="address-level2" value={text(info.city)} />
				</div>
				<div class="field">
					<label for="ad-state">State / province</label>
					<input id="ad-state" class="input" name="state" autocomplete="address-level1" value={text(info.state)} />
				</div>
				<div class="field">
					<label for="ad-country">Country</label>
					<input id="ad-country" class="input" name="country" autocomplete="country-name" value={text(info.country)} />
				</div>
			</div>

			<div class="field-label">Links</div>
			<div class="ad-grid three">
				<div class="field">
					<label for="ad-linkedin">LinkedIn</label>
					<input id="ad-linkedin" class="input" name="linkedin_url" inputmode="url" placeholder="linkedin.com/in/…" value={text(info.linkedin_url)} />
				</div>
				<div class="field">
					<label for="ad-github">GitHub</label>
					<input id="ad-github" class="input" name="github_url" inputmode="url" placeholder="github.com/…" value={text(info.github_url)} />
				</div>
				<div class="field">
					<label for="ad-site">Website / portfolio</label>
					<input id="ad-site" class="input" name="website_url" inputmode="url" value={text(info.website_url)} />
				</div>
			</div>

			<div class="field-label">Work authorization</div>
			<div class="ad-grid">
				<div class="field">
					<label for="ad-auth">Legally authorized to work in the US?</label>
					<select id="ad-auth" class="input" name="us_work_authorized" value={yesNoValue(info.us_work_authorized)}>
						<option value="">Not set</option>
						<option value="yes">Yes</option>
						<option value="no">No</option>
					</select>
				</div>
				<div class="field">
					<label for="ad-sponsor">Need visa sponsorship, now or later?</label>
					<select id="ad-sponsor" class="input" name="needs_sponsorship" value={yesNoValue(info.needs_sponsorship)}>
						<option value="">Not set</option>
						<option value="yes">Yes</option>
						<option value="no">No</option>
					</select>
				</div>
			</div>

			<div class="field-label">Common questions</div>
			<p class="hint" style="margin:0 0 10px">
				Questions you see on form after form, with the answer you always give (notice period,
				how you heard about the job). A question with no wording is dropped when you save.
			</p>
			{#if answers.length}
				<ul class="ad-answers">
					{#each answers as a, i (a.key)}
						<li>
							<input
								class="input"
								name="question"
								aria-label={`Question ${i + 1}`}
								placeholder="Question"
								bind:value={a.question}
							/>
							<input
								class="input"
								name="answer"
								aria-label={`Answer ${i + 1}`}
								placeholder="Answer"
								bind:value={a.answer}
							/>
							<button
								type="button"
								class="btn sm ghost"
								aria-label={`Remove question ${i + 1}`}
								onclick={() => removeAnswer(a.key)}
							>
								<Icon name="x" size={14} />
							</button>
						</li>
					{/each}
				</ul>
			{/if}
			<button type="button" class="btn sm" onclick={addAnswer}>
				<Icon name="plus" size={14} /> Add question
			</button>

			{#if error}<p class="err-text" style="margin-top:14px">{error}</p>{/if}
			{#if filled !== null}
				<p class="banner info" style="margin-top:14px">
					{#if filled > 0}
						Filled {filled} empty {filled === 1 ? 'field' : 'fields'} from your resume. Check them,
						then save.
					{:else}
						Your resume had nothing to add to the empty fields.
					{/if}
				</p>
			{:else if saved}
				<p class="banner ok" style="margin-top:14px">Saved.</p>
			{/if}

			<div class="ad-actions">
				<button type="submit" class="btn primary" disabled={busy !== null}>
					{busy === 'save' ? 'Saving…' : 'Save details'}
				</button>
				<button
					type="submit"
					class="btn"
					formaction="?/fillFromResume"
					formnovalidate
					disabled={busy !== null || !hasResume}
					title={hasResume ? undefined : 'Upload a resume first'}
				>
					{busy === 'fill' ? 'Reading…' : 'Fill empty fields from resume'}
				</button>
			</div>
		</form>
	</div>
</div>

<style>
	.ad-grid {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 12px;
	}
	.ad-grid.three {
		grid-template-columns: 1fr 1fr 1fr;
	}
	@media (max-width: 820px) {
		.ad-grid,
		.ad-grid.three {
			grid-template-columns: 1fr;
		}
	}
	.ad-answers {
		list-style: none;
		margin: 0 0 10px;
		padding: 0;
		display: flex;
		flex-direction: column;
		gap: 8px;
	}
	.ad-answers li {
		display: grid;
		grid-template-columns: 1fr 1fr auto;
		gap: 8px;
		align-items: center;
	}
	.ad-actions {
		display: flex;
		gap: 8px;
		flex-wrap: wrap;
		margin-top: 18px;
	}
</style>
