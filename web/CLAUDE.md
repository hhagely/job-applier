# Frontend (SvelteKit)

Loaded when working under [web/](.). Moved out of the root `CLAUDE.md` so it isn't resident in every session.

The user is learning SvelteKit on this project — prefer idiomatic SvelteKit patterns (form actions, `+page.server.ts` loaders) over client-side fetch. **Status changes go through form actions**, not client `fetch`; keep new mutations server-side in `+page.server.ts`.

## Design system

[src/app.css](src/app.css) is the desktop-redesign design system (Phase 8): system-aware OKLch tokens for **both** light + dark (driven by `prefers-color-scheme` + a persisted `ja-theme` override; pre-paint guard in [src/app.html](src/app.html)), plus shared primitives (`.card`, `.btn`, `.pill`, `.tag`, `.score`, `.input`). Old token names (`--panel`, `--ok`, `--warn`, `--bad`) are back-compat aliases onto the new palette. Prefer tokens over hardcoded hex so both themes stay styled.

## Shell + layout

The desktop shell (titlebar + sidebar + status bar + Cmd/Ctrl-K command palette + `?` shortcuts + keyboard nav) lives in [src/lib/shell/](src/lib/shell/) and is composed by [src/routes/+layout.svelte](src/routes/+layout.svelte); the sidebar count badges come from [src/routes/+layout.server.ts](src/routes/+layout.server.ts). `/apply` is the exception: it's the job list of the desktop Applications window ([../desktop/apply.js](../desktop/apply.js)), so the layout renders it bare, with no shell. Its loader only names the jobs; their live fill state comes from `desktop().apply` (read after mount), and Mark applied is the shared `setStatus` action.

The palette mixes two result kinds in one keyboard list: the static commands (filtered locally) and ingested postings matched by title or company, fetched from `GET /api/search` — one of the few browser-side `fetch`es in the app, because a typeahead can't go through a form action. It's debounced and guarded by a sequence number rather than `AbortController`, since `api.ts` retries failed GETs and would treat an abort as one. That endpoint is deliberately wider than the queue (archived + manual-review postings are findable), so a result row shows its score band and an `ARCHIVED` chip for context.

The Queue's reading pane ([src/lib/JobDetailPane.svelte](src/lib/JobDetailPane.svelte)) is the other deliberate browser-side read: selection is local state driven by clicks and j/k, so loading the description + draft through a loader would make every keypress a server navigation that also re-fetches the whole list. Its mutations still go through form actions.

Match-score band thresholds (green ≥80 / amber 65–79 / rose <65) are centralized in [src/lib/score.ts](src/lib/score.ts) + `ScoreBadge`.

`/` is the Queue (master–detail: list + read-only match-breakdown pane; full mutations still on `/jobs/[id]`); `/dashboard` is the landing view.

Electron draws a frameless window and the SvelteKit titlebar provides the window controls (IPC in [../desktop/ipc.js](../desktop/ipc.js) / [../desktop/preload.js](../desktop/preload.js)); the controls only render when the `window.desktop` bridge is present. macOS is the exception: the window keeps its native traffic lights (`titleBarStyle: 'hidden'`), so on `platform === 'darwin'` the titlebar hides its own buttons and pads its left edge (`.titlebar.mac`) to clear them.

## Notes

- [src/lib/api.ts](src/lib/api.ts) must stay browser-safe — no `$env/dynamic/private` imports.
- Confirmations use [src/lib/ConfirmDialog.svelte](src/lib/ConfirmDialog.svelte), never the native `confirm()`, which Electron shows as a generic OS dialog.
- [src/lib/draftCart.svelte.ts](src/lib/draftCart.svelte.ts) is the rune-based store for the cross-route draft cart, used from `/`, `/jobs/[id]`, and `/followups`.
