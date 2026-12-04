<script lang="ts">
	// The posting's stated pay range, in its own labeled spot on the job views.
	import type { Salary } from '$lib/api';
	import { formatSalary } from '$lib/salary';

	let { salary }: { salary: Salary | null | undefined } = $props();
</script>

<div class="salary-field">
	<span class="sf-k">Salary</span>
	<span class="sf-v" class:none={!salary}>{formatSalary(salary)}</span>
</div>

<style>
	.salary-field {
		display: inline-flex;
		align-items: baseline;
		gap: 8px;
		padding: 5px 10px;
		border: 1px solid var(--border);
		border-radius: 8px;
		font-size: 13px;
	}
	.sf-k {
		color: var(--faint);
		font-size: 11.5px;
		text-transform: uppercase;
		letter-spacing: 0.04em;
	}
	.sf-v {
		color: var(--fg);
		font-weight: 600;
	}
	.sf-v.none {
		color: var(--muted);
		font-weight: 500;
	}
</style>
