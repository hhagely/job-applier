import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RequestEvent } from "@sveltejs/kit";

vi.mock("$lib/apiBase.server", () => ({ serverApiBase: () => "http://test" }));

const { api } = vi.hoisted(() => ({
  api: {
    setBackupSettings: vi.fn(),
    createBackup: vi.fn(),
    inspectBackup: vi.fn(),
    restoreBackup: vi.fn(),
  },
}));
vi.mock("$lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/api")>()),
  api,
}));

import { ApiError } from "$lib/api";
import { actions } from "./+page.server";

function event(form: Record<string, string>): RequestEvent {
  const fd = new FormData();
  for (const [k, v] of Object.entries(form)) fd.set(k, v);
  return {
    request: { formData: async () => fd },
    fetch: vi.fn(),
  } as unknown as RequestEvent;
}
const run = (name: keyof typeof actions, form: Record<string, string> = {}) =>
  (actions[name] as (e: RequestEvent) => Promise<unknown>)(event(form));

const backup = {
  path: "/drive/job-applier-manual-20261202-120000.zip",
  filename: "job-applier-manual-20261202-120000.zip",
  kind: "manual",
  created_at: "2026-12-02T12:00:00+00:00",
  app_version: "0.4.4",
  size_bytes: 2048,
  counts: { jobs: 3 },
  error: null,
};

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
});

describe("saveBackupSettings", () => {
  it.each<Record<string, string>>([
    { folder: "/x", frequency: "daily", keep: "0" },
    { folder: "/x", frequency: "daily", keep: "2.5" },
    { folder: "/x", frequency: "hourly", keep: "5" },
  ])("rejects %j without calling the API", async (form) => {
    const r = (await run("saveBackupSettings", form)) as { status: number };
    expect(r.status).toBe(400);
    expect(api.setBackupSettings).not.toHaveBeenCalled();
  });

  it("saves and reports the folder", async () => {
    api.setBackupSettings.mockResolvedValue({ folder: "/drive" });
    const r = await run("saveBackupSettings", {
      folder: "/drive",
      frequency: "weekly",
      keep: "4",
    });
    expect(api.setBackupSettings).toHaveBeenCalledWith(
      expect.anything(),
      "http://test",
      {
        folder: "/drive",
        frequency: "weekly",
        keep: 4,
      },
    );
    expect(r).toEqual({ ok: true, backupMessage: "Backups go to /drive." });
  });

  it("surfaces the API's reason", async () => {
    api.setBackupSettings.mockRejectedValue(
      new ApiError("x", 422, "Can't write to /nope"),
    );
    const r = (await run("saveBackupSettings", {
      folder: "/nope",
      frequency: "off",
      keep: "5",
    })) as {
      status: number;
      data: { backupError: string };
    };
    expect(r.status).toBe(422);
    expect(r.data.backupError).toBe("Can't write to /nope");
  });
});

describe("backupNow", () => {
  it("reports where the backup went", async () => {
    api.createBackup.mockResolvedValue(backup);
    expect(await run("backupNow")).toEqual({
      ok: true,
      backupMessage: `Backed up to ${backup.path}.`,
    });
  });
});

describe("restore flow", () => {
  it("needs a path for both steps", async () => {
    expect(
      ((await run("inspectBackup", { path: "  " })) as { status: number })
        .status,
    ).toBe(400);
    expect(
      ((await run("restoreBackup", {})) as { status: number }).status,
    ).toBe(400);
    expect(api.inspectBackup).not.toHaveBeenCalled();
    expect(api.restoreBackup).not.toHaveBeenCalled();
  });

  it("inspect returns the candidate to confirm, without restoring", async () => {
    api.inspectBackup.mockResolvedValue(backup);
    expect(await run("inspectBackup", { path: backup.path })).toEqual({
      ok: true,
      restoreCandidate: backup,
    });
    expect(api.restoreBackup).not.toHaveBeenCalled();
  });

  it("restore names the safety backup", async () => {
    api.restoreBackup.mockResolvedValue({
      restored: backup,
      safety_backup: {
        ...backup,
        path: "/drive/job-applier-pre-restore-1.zip",
      },
    });
    const r = (await run("restoreBackup", { path: backup.path })) as {
      backupMessage: string;
    };
    expect(r.backupMessage).toContain(backup.filename);
    expect(r.backupMessage).toContain("/drive/job-applier-pre-restore-1.zip");
  });

  it("a refused restore is a form error", async () => {
    api.restoreBackup.mockRejectedValue(
      new ApiError(
        "x",
        409,
        "Wait for the running ingest task to finish, then restore.",
      ),
    );
    const r = (await run("restoreBackup", { path: backup.path })) as {
      status: number;
      data: { backupError: string };
    };
    expect(r.status).toBe(422);
    expect(r.data.backupError).toMatch(/ingest/);
  });
});
