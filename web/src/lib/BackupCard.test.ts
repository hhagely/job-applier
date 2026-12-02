import { cleanup, fireEvent, render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Backup, BackupState } from "$lib/api";

vi.mock("$app/forms", () => ({ enhance: () => ({}) }));

import BackupCard from "./BackupCard.svelte";

const good: Backup = {
  path: "/drive/job-applier-manual-20261202-120000.zip",
  filename: "job-applier-manual-20261202-120000.zip",
  kind: "manual",
  created_at: "2026-12-02T12:00:00+00:00",
  app_version: "0.4.4",
  size_bytes: 3 * 1024 * 1024,
  counts: { jobs: 1200, profiles: 2, resumes: 2 },
  error: null,
};
const broken: Backup = {
  ...good,
  path: "/drive/job-applier-manual-broken.zip",
  filename: "job-applier-manual-broken.zip",
  counts: {},
  error: "That file isn't a job-applier backup (no manifest).",
};

function state(backups: Backup[] = [good, broken]): BackupState {
  return {
    settings: {
      folder: "/drive",
      default_folder: "/data/backups",
      frequency: "weekly",
      keep: 5,
      last_auto_at: null,
    },
    backups,
  };
}

afterEach(() => {
  cleanup();
  delete (window as unknown as { desktop?: unknown }).desktop;
});

describe("BackupCard", () => {
  it("shows the settings and lists backups, disabling unreadable ones", () => {
    render(BackupCard, { props: { backups: state(), form: null } });

    expect(screen.getByLabelText("Backup folder")).toHaveValue("/drive");
    expect(screen.getByLabelText("Backup frequency")).toHaveValue("weekly");
    expect(
      screen.getByText(/1,200 jobs · 2 profiles · 2 resumes/),
    ).toBeInTheDocument();
    expect(screen.getByText(broken.error!)).toBeInTheDocument();
    const [restoreGood, restoreBroken] = screen.getAllByRole("button", {
      name: "Restore…",
    });
    expect(restoreGood).toBeEnabled();
    expect(restoreBroken).toBeDisabled();
  });

  it("asks before restoring, naming what gets replaced", async () => {
    render(BackupCard, { props: { backups: state(), form: null } });
    expect(
      screen.queryByRole("button", { name: "Replace my data" }),
    ).not.toBeInTheDocument();

    await fireEvent.click(
      screen.getAllByRole("button", { name: "Restore…" })[0],
    );

    expect(
      screen.getByRole("button", { name: "Replace my data" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/undo this by restoring that copy/),
    ).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(
      screen.queryByRole("button", { name: "Replace my data" }),
    ).not.toBeInTheDocument();
  });

  it("opens the confirmation for a checked file", () => {
    render(BackupCard, {
      props: { backups: state([]), form: { restoreCandidate: good } },
    });
    expect(
      screen.getByRole("button", { name: "Replace my data" }),
    ).toBeInTheDocument();
  });

  it("shows results and errors from the actions", () => {
    render(BackupCard, {
      props: {
        backups: state([]),
        form: { backupError: "Can't write to /nope" },
      },
    });
    expect(screen.getByText("Can't write to /nope")).toBeInTheDocument();
    expect(
      screen.getByText("No backups in this folder yet."),
    ).toBeInTheDocument();
  });

  it("offers a typed path in the browser and native pickers in the desktop app", async () => {
    render(BackupCard, { props: { backups: state([]), form: null } });
    expect(
      screen.getByRole("button", { name: "Check file" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Choose…" }),
    ).not.toBeInTheDocument();
    cleanup();

    const pickFolder = vi
      .fn()
      .mockResolvedValue("/Users/me/Google Drive/backups");
    (window as unknown as { desktop: unknown }).desktop = {
      isElectron: true,
      backup: { pickFolder, pickFile: vi.fn() },
    };
    render(BackupCard, { props: { backups: state([]), form: null } });
    await fireEvent.click(
      await screen.findByRole("button", { name: "Choose…" }),
    );
    await vi.waitFor(() =>
      expect(screen.getByLabelText("Backup folder")).toHaveValue(
        "/Users/me/Google Drive/backups",
      ),
    );
    expect(
      screen.getByRole("button", { name: "Restore from a file…" }),
    ).toBeInTheDocument();
  });

  it("says so when the backup state could not be read", () => {
    render(BackupCard, { props: { backups: null, form: null } });
    expect(
      screen.getByText(/Couldn't read the backup settings/),
    ).toBeInTheDocument();
  });
});
