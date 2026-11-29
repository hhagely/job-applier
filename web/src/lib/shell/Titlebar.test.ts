import { fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import Titlebar from './Titlebar.svelte';

function stubBridge(platform: string) {
	(window as unknown as { desktop?: unknown }).desktop = {
		isElectron: true,
		platform,
		windowControls: { minimize: vi.fn(), maximize: vi.fn(), close: vi.fn() }
	};
}

describe('Titlebar', () => {
	afterEach(() => {
		delete (window as unknown as { desktop?: unknown }).desktop;
	});

	it('exposes theme toggle + palette + help, and hides window controls in a browser', () => {
		render(Titlebar, { props: { onOpenPalette: vi.fn(), onOpenHelp: vi.fn() } });
		expect(screen.getByLabelText('Toggle light/dark theme')).toBeInTheDocument();
		expect(screen.getByLabelText('Open command palette')).toBeInTheDocument();
		expect(screen.getByLabelText('Keyboard shortcuts')).toBeInTheDocument();
		// No Electron bridge in jsdom -> no min/max/close chrome.
		expect(screen.queryByLabelText('Close')).not.toBeInTheDocument();
	});

	it('opens the palette when the search box is clicked', async () => {
		const onOpenPalette = vi.fn();
		render(Titlebar, { props: { onOpenPalette, onOpenHelp: vi.fn() } });
		await fireEvent.click(screen.getByLabelText('Open command palette'));
		expect(onOpenPalette).toHaveBeenCalledOnce();
	});

	it.each(['win32', 'linux'])('draws its own window controls on %s', async (platform) => {
		stubBridge(platform);
		const { container } = render(Titlebar, { props: { onOpenPalette: vi.fn(), onOpenHelp: vi.fn() } });
		await tick();
		expect(screen.getByLabelText('Minimize')).toBeInTheDocument();
		expect(screen.getByLabelText('Maximize')).toBeInTheDocument();
		expect(screen.getByLabelText('Close')).toBeInTheDocument();
		expect(container.querySelector('.titlebar')).not.toHaveClass('mac');
	});

	it('leaves window controls to the native traffic lights on macOS', async () => {
		stubBridge('darwin');
		const { container } = render(Titlebar, { props: { onOpenPalette: vi.fn(), onOpenHelp: vi.fn() } });
		await tick();
		expect(screen.queryByLabelText('Minimize')).not.toBeInTheDocument();
		expect(screen.queryByLabelText('Close')).not.toBeInTheDocument();
		expect(container.querySelector('.titlebar')).toHaveClass('mac');
	});
});
