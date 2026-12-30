import { useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  Archive01Icon,
  Delete02Icon,
  Image02Icon,
  Package01Icon,
  Plug01Icon,
  Refresh01Icon,
  Rocket01Icon,
} from "@hugeicons/core-free-icons";
import { api, pickSaveZip } from "../api/client";
import { ConfirmModal } from "../components/ConfirmModal";
import { StatusBanner } from "../components/StatusBanner";
import { SettingSwitchRow } from "../components/ToggleSwitch";
import type { ProjectState } from "../types/loka";

interface DeployViewProps {
  projectState: ProjectState | null;
  onDataChanged: () => void;
  onOpenAssets?: () => void;
}

export function DeployView({ projectState, onDataChanged, onOpenAssets }: DeployViewProps) {
  const [wordWrap, setWordWrap] = useState(true);
  const [forceDefaultMenu, setForceDefaultMenu] = useState(false);
  const [onlineFallback, setOnlineFallback] = useState(true);
  const [compileFallback, setCompileFallback] = useState(false);
  const [dumpAssetBundles, setDumpAssetBundles] = useState(false);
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
  const isUnityMono = engine === "unity_mono";
  const isUnityIl2Cpp = engine === "unity_il2cpp";
  const isUnity = isUnityMono || isUnityIl2Cpp;
  const backupSummary = projectState.backup_summary;
  const hasBackup = backupSummary?.has_backup ?? projectState.has_backup;
  const patchInstalled = backupSummary?.patch_installed ?? Boolean(projectState.patch_installed);
  const backedUpFiles = backupSummary?.backed_up_files ?? 0;
  const addedFiles = backupSummary?.added_files ?? 0;
  const overridesCount = projectState.overrides_count ?? 0;
  const overridesDir = projectState.overrides_dir ?? `${projectDir}\\overrides`;

  const payload = {
    project_dir: projectDir,
    enable_word_wrap: wordWrap,
    force_default_menu: forceDefaultMenu,
    online_fallback: onlineFallback,
    compile_fallback: compileFallback,
    dump_asset_bundles: isUnityIl2Cpp ? dumpAssetBundles : false,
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
        msg: `Uninstalled translation: restored ${String(res.restored ?? 0)} original files and removed ${String(res.removed ?? 0)} added files.`,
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
      const bundleNote =
        res.dumped_bundles && res.dumped_bundles > 0
          ? ` (from ${res.dumped_bundles} captured AssetBundle${res.dumped_bundles === 1 ? "" : "s"})`
          : "";
      setBanner({
        msg: `Imported new text found while playing: +${res.added_units} units, imported=${res.imported_mtl}${bundleNote}.`,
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
              <div className="mt-2 border-t border-[var(--hairline)] pt-2 text-[12px] text-[var(--body)]">
                {!hasBackup
                  ? "Not installed yet. Clicking 'Apply patch to game' automatically backs up original files so you can uninstall cleanly anytime."
                  : patchInstalled
                  ? `Translation installed (${backedUpFiles} original files backed up, ${addedFiles} added files tracked). Click 'Uninstall translation' to remove it and restore the original game.`
                  : "Uninstalled (original game files restored). Your translations stay safely saved inside this project."}
              </div>
            </div>

            {isRpgm && (
              <div className="flex flex-col gap-3.5 rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] px-4 py-3.5 shadow-[var(--input-shadow)]">
                <SettingSwitchRow
                  title="Auto-wrap long dialogue lines (recommended)"
                  description="Prevents translated text from overflowing outside RPG Maker dialogue boxes."
                  checked={wordWrap}
                  onChange={setWordWrap}
                />
                <div className="border-t border-[var(--hairline)] pt-3.5">
                  <SettingSwitchRow
                    title="Use default RPG Maker title and main menu (experimental)"
                    description="Replaces custom picture-based title/main menus with standard RPG Maker text menus. Extra custom title buttons such as CG or Replay may be hidden while enabled."
                    checked={forceDefaultMenu}
                    onChange={setForceDefaultMenu}
                  />
                </div>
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

                {isUnityIl2Cpp && (
                  <div className="border-t border-[var(--hairline)] pt-4">
                    <div className="mb-2.5 text-[12px] font-medium text-[var(--muted)]">Advanced (encrypted AssetBundles)</div>
                    <SettingSwitchRow
                      title="Capture decrypted AssetBundles on launch"
                      description="For IL2CPP games whose dialogue lives inside encrypted AssetBundles. Turn on, Apply, launch the game until the menu or first chapter loads, close it, then click 'Import new text found while playing'. Turn off again for normal play."
                      checked={dumpAssetBundles}
                      onChange={setDumpAssetBundles}
                    />
                  </div>
                )}

                {isUnityMono && (
                  <div className="border-t border-[var(--hairline)] pt-4">
                    <div className="mb-2.5 text-[12px] font-medium text-[var(--muted)]">Advanced (troubleshooting)</div>
                    <SettingSwitchRow
                      title="Rebuild plugin for this specific Unity version (requires .NET SDK)"
                      description="Leave off in most cases. Only enable if the default plugin fails to load in an older or unusual Unity game."
                      checked={compileFallback}
                      onChange={setCompileFallback}
                    />
                  </div>
                )}
              </div>
            )}

            {isRpgm && (
              <div className="rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] px-4 py-3 shadow-[var(--input-shadow)]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[12.5px] font-semibold text-[var(--ink)]">Custom UI image overrides</span>
                    <span className="loka-badge h-[22px] border border-[var(--hairline)] bg-[var(--card)] font-mono-ui text-[11px] text-[var(--body)]">
                      {overridesCount} {overridesCount === 1 ? "file" : "files"}
                    </span>
                  </div>
                  {onOpenAssets && (
                    <button type="button" onClick={onOpenAssets} className="loka-btn h-7 px-2.5 text-[12px]">
                      <HugeiconsIcon icon={Image02Icon} size={13} strokeWidth={1.8} />
                      <span>Open UI Assets</span>
                    </button>
                  )}
                </div>
                <div className="mt-1 break-all font-mono-ui text-[11.5px] text-[var(--ink)]">{overridesDir}</div>
                <p className="mt-1.5 text-[12px] leading-relaxed text-[var(--muted)]">
                  Scan, extract, replace, or edit game UI images directly from the UI Assets tab (or via MCP). Files saved here are applied, backed up, exported to ZIP, and removed cleanly on Uninstall.
                </p>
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
                disabled={busy || !hasBackup}
                onClick={() => setConfirmKind("restore")}
                title="Remove added translation files and restore original game files"
                className="loka-btn loka-btn-danger"
              >
                <HugeiconsIcon icon={Delete02Icon} size={14} strokeWidth={1.8} />
                <span>Uninstall translation</span>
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
        title="Uninstall translation from game"
        description={`Remove all added translation/plugin files and restore original game files in:\n${projectState.project.game_path}\n\nYour translations inside loka-tl will NOT be deleted.`}
        confirmLabel="Uninstall translation"
        danger
        onCancel={() => setConfirmKind(null)}
        onConfirm={runRestore}
      />
    </div>
  );
}
