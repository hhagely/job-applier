// Access to the Electron preload bridge (window.desktop), if present. In a
// plain browser (dev `make web`) this is all absent, so the titlebar hides its
// window controls and the app still works as a normal web page.

import { browser } from '$app/environment';

// Auto-update events streamed from the main process (electron-updater). Mirrors the
// payloads sent in desktop/updater.js. `idle` is the pre-check resting state.
export type UpdaterEventType =
	| 'idle'
	| 'checking'
	| 'available'
	| 'not-available'
	| 'progress'
	| 'downloaded'
	| 'error';

/** Trimmed UpdateInfo the popover + Settings card render. */
export interface UpdateDetails {
	version?: string;
	releaseDate?: string;
	sizeBytes?: number;
	notes?: string[];
}

export interface UpdaterEvent {
	type: UpdaterEventType;
	/** Present on available / not-available / downloaded. */
	info?: UpdateDetails;
	/** 0–100 on progress. */
	percent?: number;
	/** Present on error. */
	message?: string;
}

export interface DesktopUpdater {
	/** Subscribe to update events; returns an unsubscribe fn. */
	onEvent: (cb: (e: UpdaterEvent) => void) => () => void;
	/** Last cached event (for a late mount). */
	getState: () => Promise<UpdaterEvent>;
	/** Re-run the update check. */
	check: () => Promise<UpdaterEvent>;
	/** Start downloading the available update (two-phase flow). */
	download: () => Promise<unknown>;
	/** Quit and install a downloaded update. */
	install: () => void;
}

/** What one job in the Applications window is doing (desktop/apply-jobs.js). */
export type ApplyJobState =
	| 'queued'
	| 'loading'
	| 'filling'
	| 'ready'
	| 'unsupported'
	| 'failed'
	| 'submitted';

export interface ApplyJob {
	id: number;
	state: ApplyJobState;
	/** Why it failed, or why the page can't be filled. */
	message: string | null;
	/** The page that was opened. */
	url: string | null;
	/** Whether the job's tailored PDFs exist to attach; null until the plan loads. */
	hasDraft: boolean | null;
	/** Fields the app entered. */
	filled: number;
	/** Questions left for the person. */
	needsYou: { label: string; required: boolean }[];
}

export interface ApplySnapshot {
	selectedId: number | null;
	jobs: ApplyJob[];
}

/** The Applications window (desktop/apply.js). */
export interface DesktopApply {
	/** Add jobs to the window, opening it if needed. Every job in the window fills
	 * from `profileId`'s details; while it holds another profile's jobs it refuses. */
	open: (
		jobIds: number[],
		profileId: number | null
	) => Promise<{ added: number } | { refused: 'other-profile' }>;
	/** The job list's state; null outside the Applications window. */
	getState: () => Promise<ApplySnapshot | null>;
	/** Subscribe to state changes; returns an unsubscribe fn. */
	onEvent: (cb: (s: ApplySnapshot) => void) => () => void;
	select: (jobId: number) => void;
	retry: (jobId: number) => void;
	/** Close a job's page and drop it from the list. */
	remove: (jobId: number) => void;
	/** Type `text` into the open form's field for `question` (a typed-answer
	 * question from the job's fill plan). */
	insert: (
		jobId: number,
		question: string,
		text: string
	) => Promise<{ ok: true } | { ok: false; message: string }>;
}

export interface DesktopBridge {
	isElectron?: boolean;
	version?: string;
	platform?: string;
	windowControls?: {
		minimize: () => void;
		maximize: () => void;
		close: () => void;
	};
	updater?: DesktopUpdater;
	apply?: DesktopApply;
	/** Native pickers for Settings -> Backups; resolve to a path, or null if cancelled. */
	backup?: {
		pickFolder: (defaultPath?: string) => Promise<string | null>;
		pickFile: (defaultPath?: string) => Promise<string | null>;
	};
}

export function desktop(): DesktopBridge | null {
	if (!browser) return null;
	return (window as unknown as { desktop?: DesktopBridge }).desktop ?? null;
}

export function isElectron(): boolean {
	return Boolean(desktop()?.isElectron);
}
