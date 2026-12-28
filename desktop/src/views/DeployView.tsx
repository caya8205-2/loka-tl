import { useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  Archive01Icon,
  Package01Icon,
  Plug01Icon,
  Refresh01Icon,
  Rocket01Icon,
  Rotate01Icon,
} from "@hugeicons/core-free-icons";
import { api, pickSaveZip } from "../api/client";
import { ConfirmModal } from "../components/ConfirmModal";
import { StatusBanner } from "../components/StatusBanner";
import { SettingSwitchRow } from "../components/ToggleSwitch";
import type { ProjectState } from "../types/loka";

interface DeployViewProps {
  projectState: ProjectState | null;
  onDataChanged: () => void;
}

export function DeployView({ projectState, onDataChanged }: DeployViewProps) {
  const [wordWrap, setWordWrap] = useState(true);
  const [onlineFallback, setOnlineFallback] = useState(true);
  const [compileFallback, setCompileFallback] = useState(false);
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState("");
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);
  const [confirmKind, setConfirmKind] = useState<"apply" | "restore" | null>(null);

  if (!projectState) {
    return (
      <div className="flex h-full w-full items-center justify-center p-6">
        <div className="loka-card max-w-md p-6 text-center">
          <h2 className="text-[16px] font-semibold text-[var(--ink)]">No project loaded</h2>
          <p className="mt-1.5 text-[13px] text-[var(--body)]">
            Open a project in the Project tab to stage, apply, restore, or export patch files.
          </p>
        </div>
      </div>
    );
  }

  const projectDir = projectState.project_dir;
  const engine = projectState.project.engine_type;
  const isRpgm = engine === "rpgm_mv" || engine === "rpgm_mz";
  const isUnity = engine === "unity_mono";

  const payload = {
    project_dir: projectDir,
    enable_word_wrap: wordWrap,
    online_fallback: onlineFallback,
    compile_fallback: compileFallback,
  };

  const runStage = async () => {
    setBusy(true);
    try {
      const res = await api.deployStage(payload);
      setLog(JSON.stringify(res, null, 2));
      const stage = (res.stage ?? {}) as Record<string, unknown>;
      setBanner({ msg: `Staged ${String(stage.files_written ?? 0)} files safely (game untouched).`, tone: "ok" });
    } catch (err) {
      setBanner({ msg: `Stage failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  const runApply = async () => {
    setConfirmKind(null);
    setBusy(true);
    try {
      const res = await api.deployApply(payload);
      setLog(JSON.stringify(res, null, 2));
      const install = (res.install ?? {}) as Record<string, unknown>;
      setBanner({
        msg: `Applied ${String(install.installed_count ?? 0)} files with automatic baseline backup.`,
        tone: "ok",
      });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: `Apply failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  const runRestore = async () => {
    setConfirmKind(null);
    setBusy(true);
    try {
      const res = await api.deployRestore(projectDir);
      setLog(JSON.stringify(res, null, 2));
      setBanner({
        msg: `Restored ${String(res.restored ?? 0)} original files and removed ${String(res.removed ?? 0)} added files.`,
        tone: "ok",
      });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: `Restore failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  const runExport = async () => {
    setBusy(true);
    try {
      const slug = projectState.project.name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "game";
      const outPath = await pickSaveZip(`${slug}-patch.zip`, `${projectDir}\\dist`);
      if (!outPath) {
        setBusy(false);
        return;
      }
      const res = await api.deployExportZip({ ...payload, out_path: outPath });
      setLog(JSON.stringify(res, null, 2));
      setBanner({ msg: `Exported release ZIP: ${res.zip_path}`, tone: "ok" });
    } catch (err) {
      setBanner({ msg: `Export failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  const runSync = async () => {
    setBusy(true);
    try {
      const res = await api.syncRuntime(projectDir);
      setLog(JSON.stringify(res, null, 2));
      setBanner({
        msg: `Imported new text found while playing: +${res.added_units} units, imported=${res.imported_mtl}.`,
        tone: "ok",
      });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: `Import failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setBusy(false);
    }
  };

  const runBridgeToggle = async () => {
    try {
      const res = await api.toggleBridge(projectDir);
      setBanner({
        msg: res.running
          ? `Live game connection started at ${res.url}. Apply patch to connect the game.`
          : "Live game connection stopped.",
        tone: res.running ? "ok" : "info",
      });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: `Live connection error: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    }
  };

  return (
    <div className="h-full w-full overflow-y-auto px-6 py-5">
      <div className="flex w-full flex-col gap-5">
        <div>
          <h1 className="text-[22px] font-normal tracking-[-0.015em] text-[var(--ink)]">Deploy and export</h1>
          <p className="mt-0.5 text-[13px] text-[var(--body)]">
            Test staged output first, install safely with an automatic original-file backup, or package a release ZIP.
          </p>
        </div>

        {banner && <StatusBanner message={banner.msg} tone={banner.tone} onDismiss={() => setBanner(null)} />}

        <div className="grid w-full grid-cols-1 gap-5 xl:grid-cols-12">
          {/* Left: options + actions */}
          <section className="loka-card flex min-w-0 flex-col gap-5 p-6 xl:col-span-7">
            <div className="rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] px-4 py-3 shadow-[var(--input-shadow)]">
              <div className="text-[11.5px] font-medium text-[var(--muted)]">Target game folder</div>
              <div className="mt-0.5 break-all font-mono-ui text-[12.5px] text-[var(--ink)]">
                {projectState.project.game_path}
              </div>
            </div>

            {isRpgm && (
              <div className="rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] px-4 py-3.5 shadow-[var(--input-shadow)]">
                <SettingSwitchRow
                  title="Auto-wrap long dialogue lines (recommended)"
                  description="Prevents translated text from overflowing outside RPG Maker dialogue boxes."
                  checked={wordWrap}
                  onChange={setWordWrap}
                />
              </div>
            )}

            {isUnity && (
              <div className="flex flex-col gap-4">
                <div className="rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] px-4 py-3.5 shadow-[var(--input-shadow)]">
                  <SettingSwitchRow
                    title="Translate unseen lines on the fly (Google Translate)"
                    description="Automatically translates new text while playing if it is not in your dictionary yet."
                    checked={onlineFallback}
                    onChange={setOnlineFallback}
                  />
                </div>

                <div className="flex flex-col gap-2.5 rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] p-4 shadow-[var(--input-shadow)]">
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" disabled={busy} onClick={runSync} className="loka-btn">
                      <HugeiconsIcon icon={Refresh01Icon} size={14} strokeWidth={1.8} />
                      <span>Import new text found while playing</span>
                    </button>
                    <button type="button" onClick={runBridgeToggle} className="loka-btn">
                      <HugeiconsIcon icon={Plug01Icon} size={14} strokeWidth={1.8} />
                      <span>
                        {projectState.bridge_running ? "Stop live game connection" : "Start live game connection"}
                      </span>
                    </button>
                  </div>
                  <div className="font-mono-ui text-[11.5px] text-[var(--body)]">
                    {projectState.bridge_running
                      ? `Live connection active at ${projectState.bridge_url}`
                      : "Live connection stopped"}
                  </div>
                  <p className="text-[12px] leading-relaxed text-[var(--muted)]">
                    Import pulls lines saved during gameplay into your project so AI can refine them. Live connection sends new text into this app immediately while the game runs.
                  </p>
                </div>

                <div className="border-t border-[var(--hairline)] pt-4">
                  <div className="mb-2.5 text-[12px] font-medium text-[var(--muted)]">Advanced (troubleshooting)</div>
                  <SettingSwitchRow
                    title="Rebuild plugin for this specific Unity version (requires .NET SDK)"
                    description="Leave off in most cases. Only enable if the default plugin fails to load in an older or unusual Unity game."
                    checked={compileFallback}
                    onChange={setCompileFallback}
                  />
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2.5 border-t border-[var(--hairline)] pt-4">
              <div className="flex flex-wrap gap-2">
                <button type="button" disabled={busy} onClick={runStage} className="loka-btn">
                  <HugeiconsIcon icon={Package01Icon} size={15} strokeWidth={1.8} />
                  <span>Stage patch only</span>
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setConfirmKind("apply")}
                  className="loka-btn loka-btn-primary"
                >
                  <HugeiconsIcon icon={Rocket01Icon} size={15} strokeWidth={1.9} />
                  <span>Apply patch to game</span>
                </button>
                <button type="button" disabled={busy} onClick={runExport} className="loka-btn">
                  <HugeiconsIcon icon={Archive01Icon} size={15} strokeWidth={1.8} />
                  <span>Export release ZIP</span>
                </button>
              </div>
              <button
                type="button"
                disabled={busy || !projectState.has_backup}
                onClick={() => setConfirmKind("restore")}
                className="loka-btn loka-btn-danger"
              >
                <HugeiconsIcon icon={Rotate01Icon} size={14} strokeWidth={1.8} />
                <span>Restore backup</span>
              </button>
            </div>
          </section>

          {/* Right: operation log */}
          <section className="loka-card flex min-w-0 flex-col gap-2.5 p-6 xl:col-span-5">
            <h2 className="text-[14px] font-semibold text-[var(--ink)]">Operation log</h2>
            <textarea
              readOnly
              value={log}
              placeholder="Stage, apply, restore, and export output appears here."
              className="loka-textarea font-mono-ui min-h-[300px] flex-1 text-[12px]"
            />
          </section>
        </div>
      </div>

      <ConfirmModal
        open={confirmKind === "apply"}
        title="Apply patch to game"
        description={`Write patched files into:\n${projectState.project.game_path}\n\nA baseline backup will be preserved automatically.`}
        confirmLabel="Apply patch"
        onCancel={() => setConfirmKind(null)}
        onConfirm={runApply}
      />

      <ConfirmModal
        open={confirmKind === "restore"}
        title="Restore original backup"
        description={`Restore original game files in:\n${projectState.project.game_path}\n\nAdded plugin files will be removed.`}
        confirmLabel="Restore backup"
        danger
        onCancel={() => setConfirmKind(null)}
        onConfirm={runRestore}
      />
    </div>
  );
}
