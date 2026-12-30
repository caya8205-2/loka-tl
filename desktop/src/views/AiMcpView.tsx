import { useEffect, useRef, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  Copy01Icon,
  PlayIcon,
  Rotate01Icon,
  SlidersHorizontalIcon,
  SparklesIcon,
  TranslateIcon,
} from "@hugeicons/core-free-icons";
import { api } from "../api/client";
import { ConfirmModal } from "../components/ConfirmModal";
import { LlmProfilesModal } from "../components/LlmProfilesModal";
import { McpInstallModal } from "../components/McpInstallModal";
import { NumberInput } from "../components/NumberInput";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBanner } from "../components/StatusBanner";
import { SettingSwitchRow } from "../components/ToggleSwitch";
import type { AppSettings, JobSnapshot, LlmProfile, ProjectState, UnitStatus } from "../types/loka";
import { SOURCE_LANGUAGES, TARGET_LANGUAGES } from "../types/loka";

interface AiMcpViewProps {
  projectState: ProjectState | null;
  settings: AppSettings;
  job: JobSnapshot;
  onSettingsUpdated: (next: AppSettings) => void;
  onProjectStateUpdated: (next: ProjectState) => void;
  onJobStarted: (snap: JobSnapshot) => void;
  onDataChanged: () => void;
  onJumpToStatus: (status: UnitStatus | "") => void;
}

export function AiMcpView({
  projectState,
  settings,
  job,
  onSettingsUpdated,
  onProjectStateUpdated,
  onJobStarted,
  onDataChanged,
  onJumpToStatus,
}: AiMcpViewProps) {
  const [workers, setWorkers] = useState(settings.run_prefs.mtl_workers);
  const [limit, setLimit] = useState(settings.run_prefs.mtl_limit);
  const [retranslate, setRetranslate] = useState(false);

  const [sceneFile, setSceneFile] = useState("");
  const [batchSize, setBatchSize] = useState(settings.run_prefs.batch_size);
  const [aiWorkers, setAiWorkers] = useState(Math.max(1, Math.min(8, settings.run_prefs.ai_workers ?? 1)));
  const [aiDelaySec, setAiDelaySec] = useState(Math.max(0, Math.min(60, settings.run_prefs.ai_delay_sec ?? 0)));
  const [includeFlagged, setIncludeFlagged] = useState(settings.run_prefs.include_flagged);
  const [retranslateAi, setRetranslateAi] = useState(false);
  const [selectedRevId, setSelectedRevId] = useState<string>("");

  const [mcpJson, setMcpJson] = useState("");
  const [dryRunOutput, setDryRunOutput] = useState("");
  const [modalOpen, setModalOpen] = useState(false);
  const [mcpInstallOpen, setMcpInstallOpen] = useState(false);
  const [restoreConfirmOpen, setRestoreConfirmOpen] = useState(false);
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);
  const logEndRef = useRef<HTMLDivElement | null>(null);

  const projectDir = projectState?.project_dir ?? "";
  const isBusy = job.status === "running" || job.status === "paused" || job.status === "cancelling";

  useEffect(() => {
    api
      .getMcpConfig()
      .then((cfg) => setMcpJson(JSON.stringify(cfg, null, 2)))
      .catch(() => setMcpJson(""));
  }, []);

  useEffect(() => {
    const revs = projectState?.revisions ?? [];
    if (revs.length > 0 && !revs.some((r) => String(r.id) === selectedRevId)) {
      setSelectedRevId(String(revs[0].id));
    } else if (revs.length === 0) {
      setSelectedRevId("");
    }
  }, [projectState?.revisions]);

  useEffect(() => {
    logEndRef.current?.scrollIntoView({ behavior: "auto" });
  }, [job.logs.length]);

  const activeProfile =
    settings.llm_profiles.find((p) => p.id === settings.active_profile_id) ?? settings.llm_profiles[0];
  const activePreset = activeProfile ? settings.provider_presets[activeProfile.provider] : undefined;
  const activeProviderLabel =
    settings.provider_options.find((o) => o.key === activeProfile?.provider)?.label ?? activeProfile?.provider ?? "";

  const handleLanguageChange = async (field: "source_lang" | "target_lang", code: string) => {
    if (!projectDir || !projectState) return;
    try {
      const updated = await api.updateLanguages({
        project_dir: projectDir,
        [field]: code,
      });
      onProjectStateUpdated(updated);
      const pending = updated.stats.by_status.pending ?? 0;
      if (field === "target_lang" && pending === 0) {
        setBanner({
          msg: `Target language updated to ${code}. Check 'Re-translate existing lines' and click 'Run Google Translate'.`,
          tone: "info",
        });
      } else {
        setBanner({
          msg: `Project languages updated to ${updated.project.source_lang} -> ${updated.project.target_lang}.`,
          tone: "ok",
        });
      }
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleRunMtl = async () => {
    if (!projectDir) return;
    setDryRunOutput("");
    try {
      const snap = await api.runMtl({
        project_dir: projectDir,
        workers,
        limit,
        retranslate,
      });
      onJobStarted(snap);
      setBanner({ msg: "Running Stage 1 Google Translate...", tone: "info" });
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleProfileChange = async (profileId: string) => {
    try {
      const next = await api.setActiveProfile(profileId);
      onSettingsUpdated(next);
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleSaveProfiles = async (profiles: LlmProfile[], activeId: string) => {
    const next = await api.saveLlmProfiles(profiles, activeId);
    onSettingsUpdated(next);
    setBanner({ msg: "Saved AI provider and model profiles.", tone: "ok" });
  };

  const handleDryRun = async () => {
    if (!projectDir) return;
    try {
      const res = await api.aiDryRun({
        project_dir: projectDir,
        profile_id: activeProfile?.id,
        context_file: sceneFile || undefined,
        batch_size: batchSize,
        include_flagged: includeFlagged,
        retranslate: retranslateAi,
      });
      const lines = [
        `Dry run: eligible_units=${res.eligible_units}, chunks=${res.chunks}, first_chunk_glossary=${res.first_chunk_glossary}`,
      ];
      if (res.prompt_preview) {
        lines.push("--- Prompt preview (user) ---", res.prompt_preview.user);
      }
      setDryRunOutput(lines.join("\n"));
      setBanner({ msg: "Prompt preview generated without calling the LLM.", tone: "ok" });
    } catch (err) {
      setBanner({ msg: `Dry run failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    }
  };

  const handleRunAi = async () => {
    if (!projectDir) return;
    setDryRunOutput("");
    try {
      const snap = await api.runAiEdit({
        project_dir: projectDir,
        profile_id: activeProfile?.id,
        context_file: sceneFile || undefined,
        batch_size: batchSize,
        include_flagged: includeFlagged,
        retranslate: retranslateAi,
        workers: aiWorkers,
        request_delay: aiDelaySec,
      });
      onJobStarted(snap);
      setBanner({ msg: `Running Stage 2 AI post-editor (${activeProfile?.name ?? ""})...`, tone: "info" });
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleRestoreRevision = async () => {
    if (!projectDir || !selectedRevId) return;
    setRestoreConfirmOpen(false);
    try {
      const res = await api.restoreRevision(projectDir, Number(selectedRevId));
      setBanner({ msg: `Restored ${res.restored_units} units from snapshot #${res.revision_id}.`, tone: "ok" });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleCopyMcp = async () => {
    if (!mcpJson) return;
    await navigator.clipboard.writeText(mcpJson);
    setBanner({ msg: "Copied MCP client configuration to clipboard.", tone: "ok" });
  };

  if (!projectState) {
    return (
      <div className="flex h-full w-full items-center justify-center p-6">
        <div className="loka-card max-w-md p-6 text-center">
          <h2 className="text-[16px] font-semibold text-[var(--ink)]">No project loaded</h2>
          <p className="mt-1.5 text-[13px] text-[var(--body)]">
            Open a project in the Project tab to run Google Translate, LLM post-editing, or copy MCP config.
          </p>
        </div>
      </div>
    );
  }

  const totalUnits = projectState.stats.unique_units;
  const pendingUnits = projectState.stats.by_status.pending ?? 0;
  const failedUnits = projectState.stats.by_status.failed ?? 0;
  const srcLang = projectState.project.source_lang;
  const tgtLang = projectState.project.target_lang;
  const logText = dryRunOutput || job.logs.join("\n");

  return (
    <div className="h-full w-full overflow-y-auto px-6 py-5">
      <div className="flex w-full flex-col gap-5">
          <div>
            <h1 className="text-[22px] font-normal tracking-[-0.015em] text-[var(--ink)]">AI and MCP hub</h1>
            <p className="mt-0.5 text-[13px] text-[var(--body)]">
              Run Stage 1 Google Translate batches, refine grammar and pronouns with Stage 2 AI, or connect an external MCP agent.
            </p>
          </div>

          {banner && <StatusBanner message={banner.msg} tone={banner.tone} onDismiss={() => setBanner(null)} />}

          {/* Balanced full-width Stage 1 + Stage 2 row */}
          <div className="grid w-full grid-cols-1 gap-5 xl:grid-cols-2">
            {/* Stage 1 card */}
            <section className="loka-card flex min-w-0 flex-col justify-between gap-4 p-6">
              <div className="flex flex-col gap-4">
                <div className="flex items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <HugeiconsIcon icon={TranslateIcon} size={18} strokeWidth={1.8} className="text-[var(--accent)]" />
                    <h2 className="text-[15px] font-semibold text-[var(--ink)]">Stage 1: Google Translate batch</h2>
                  </div>
                  <span className="loka-badge shrink-0 border border-[var(--card-border)] bg-[var(--input-well)] font-mono-ui text-[11.5px] text-[var(--body)] shadow-[var(--input-shadow)]">
                    {pendingUnits} / {totalUnits} waiting
                  </span>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Source language</span>
                    <SelectDropdown
                      value={srcLang}
                      disabled={isBusy}
                      options={SOURCE_LANGUAGES.map((l) => ({ value: l.code, label: l.label }))}
                      onChange={(val) => handleLanguageChange("source_lang", val)}
                    />
                  </div>
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Target language</span>
                    <SelectDropdown
                      value={tgtLang}
                      disabled={isBusy}
                      options={TARGET_LANGUAGES.map((l) => ({ value: l.code, label: l.label }))}
                      onChange={(val) => handleLanguageChange("target_lang", val)}
                    />
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Parallel requests</span>
                    <NumberInput
                      min={1}
                      max={8}
                      step={1}
                      value={workers}
                      disabled={isBusy}
                      ariaLabel="Stage 1 parallel requests"
                      onChange={(val) => setWorkers(Math.max(1, Math.min(8, val || 1)))}
                    />
                  </div>
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Max lines per run</span>
                    <NumberInput
                      min={0}
                      max={100000}
                      step={1}
                      zeroLabel="All"
                      value={limit}
                      disabled={isBusy}
                      ariaLabel="Max lines per run"
                      title="0 = translate all lines"
                      onChange={(val) => setLimit(Math.max(0, val || 0))}
                    />
                  </div>
                </div>

                <p className="text-[12px] leading-relaxed text-[var(--muted)]">
                  Parallel requests controls how many batches run at once (2-4 is safe against rate limits). Max lines lets you test a small slice first before translating everything.
                </p>

                <div className="border-t border-[var(--hairline)] pt-4">
                  <SettingSwitchRow
                    title="Re-translate existing lines (overwrite Google MT)"
                    description="Check this after changing target language. Creates a rollback snapshot and preserves manual edits."
                    checked={retranslate}
                    disabled={isBusy}
                    onChange={setRetranslate}
                  />
                </div>
              </div>

              <div className="flex justify-end pt-2">
                <button type="button" onClick={handleRunMtl} disabled={isBusy} className="loka-btn loka-btn-primary">
                  <HugeiconsIcon icon={PlayIcon} size={14} strokeWidth={2} />
                  <span>Run Google Translate</span>
                </button>
              </div>
            </section>

            {/* Stage 2 card */}
            <section className="loka-card flex min-w-0 flex-col justify-between gap-4 p-6">
              <div className="flex flex-col gap-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <HugeiconsIcon icon={SparklesIcon} size={18} strokeWidth={1.8} className="text-[var(--accent)]" />
                    <h2 className="text-[15px] font-semibold text-[var(--ink)]">Stage 2: AI post-editor</h2>
                  </div>
                  <div className="flex items-center gap-2">
                    {failedUnits > 0 && (
                      <button
                        type="button"
                        onClick={() => onJumpToStatus("failed")}
                        title="View failed units in Translations"
                        className="loka-badge shrink-0 cursor-pointer border border-transparent text-[11.5px] font-semibold transition-opacity hover:opacity-85"
                        style={{
                          backgroundColor: "var(--pill-failed-bg)",
                          color: "var(--pill-failed-fg)",
                        }}
                      >
                        <span className="tabular-nums">{failedUnits.toLocaleString()} failed</span>
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => setModalOpen(true)}
                      className="loka-btn h-8 px-3 text-[12.5px]"
                    >
                      <HugeiconsIcon icon={SlidersHorizontalIcon} size={14} strokeWidth={1.8} />
                      <span>Provider settings</span>
                    </button>
                  </div>
                </div>

                <div className="flex flex-col gap-1.5">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Model</span>
                  <SelectDropdown
                    value={activeProfile?.id ?? ""}
                    disabled={isBusy}
                    options={settings.llm_profiles.map((p) => ({
                      value: p.id,
                      label: p.model && !p.name.includes(p.model) ? `${p.name} (${p.model})` : p.name,
                    }))}
                    onChange={(val) => handleProfileChange(val)}
                  />
                  <div className="truncate font-mono-ui text-[11.5px] text-[var(--muted)]">
                    {activeProviderLabel} | {activeProfile?.base_url || activePreset?.default_base_url || ""}
                  </div>
                </div>

                <div className="flex flex-col gap-1.5">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Scene file</span>
                  <SelectDropdown
                    value={sceneFile}
                    disabled={isBusy}
                    options={[
                      { value: "", label: "All files" },
                      ...projectState.context_files.map((cf) => ({
                        value: cf.context_file,
                        label: cf.context_file,
                      })),
                    ]}
                    onChange={(val) => setSceneFile(val)}
                  />
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Lines per request</span>
                    <NumberInput
                      min={1}
                      max={100}
                      step={1}
                      value={batchSize}
                      disabled={isBusy}
                      ariaLabel="Lines per request"
                      onChange={(val) => setBatchSize(Math.max(1, Math.min(100, val || 1)))}
                    />
                  </div>
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Parallel requests</span>
                    <NumberInput
                      min={1}
                      max={8}
                      step={1}
                      value={aiWorkers}
                      disabled={isBusy}
                      ariaLabel="Stage 2 parallel requests"
                      onChange={(val) => setAiWorkers(Math.max(1, Math.min(8, val || 1)))}
                    />
                  </div>
                  <div className="flex flex-col gap-1.5">
                    <span className="text-[12px] font-medium text-[var(--muted)]">Request delay</span>
                    <NumberInput
                      min={0}
                      max={60}
                      step={0.5}
                      suffix="s"
                      value={aiDelaySec}
                      disabled={isBusy}
                      ariaLabel="Request delay in seconds"
                      onChange={(val) => setAiDelaySec(Math.max(0, Math.min(60, val)))}
                    />
                  </div>
                </div>

                <p className="text-[12px] leading-relaxed text-[var(--muted)]">
                  Lines per request packs multiple lines into one API call (25-40 uses fewer requests per minute). Parallel requests sends multiple calls at once; Request delay adds a gap between calls for strict rate limits.
                </p>

                <div className="flex flex-col gap-3.5 border-t border-[var(--hairline)] pt-4">
                  <SettingSwitchRow
                    title="Include flagged units (Needs review)"
                    description="Send units with tag warnings back through AI post-editing."
                    checked={includeFlagged}
                    disabled={isBusy}
                    onChange={setIncludeFlagged}
                  />
                  <SettingSwitchRow
                    title="Re-translate existing lines (overwrite AI edits)"
                    description="Re-run AI post-editing on already AI-edited lines (e.g. after updating glossary or importing new runtime text). Creates a rollback snapshot and preserves manual edits."
                    checked={retranslateAi}
                    disabled={isBusy}
                    onChange={setRetranslateAi}
                  />
                </div>

                <div className="flex flex-col gap-1.5">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Rollback snapshot</span>
                  <div className="flex gap-2">
                    <SelectDropdown
                      value={selectedRevId}
                      disabled={isBusy || projectState.revisions.length === 0}
                      placeholder="No snapshots saved yet"
                      options={projectState.revisions.map((r) => ({
                        value: String(r.id),
                        label: `#${r.id} ${r.label} (${r.unit_count} units)`,
                      }))}
                      onChange={(val) => setSelectedRevId(val)}
                      className="min-w-0 flex-1"
                    />
                    <button
                      type="button"
                      disabled={isBusy || !selectedRevId}
                      onClick={() => setRestoreConfirmOpen(true)}
                      className="loka-btn shrink-0"
                    >
                      <HugeiconsIcon icon={Rotate01Icon} size={14} strokeWidth={1.8} />
                      <span>Restore</span>
                    </button>
                  </div>
                </div>
              </div>

              <div className="flex flex-col gap-2.5 pt-2">
                {failedUnits > 0 && (
                  <p className="text-[12px] text-[var(--semantic-err)]">
                    {failedUnits.toLocaleString()} failed unit(s) will be retried automatically on the next AI post-edit run.
                  </p>
                )}
                <div className="flex flex-wrap justify-end gap-2">
                  <button type="button" onClick={handleDryRun} disabled={isBusy} className="loka-btn">
                    Preview prompt (dry run)
                  </button>
                  <button type="button" onClick={handleRunAi} disabled={isBusy} className="loka-btn loka-btn-primary">
                    <HugeiconsIcon icon={SparklesIcon} size={14} strokeWidth={1.9} />
                    <span>Run AI post-edit</span>
                  </button>
                </div>
              </div>
            </section>
          </div>

          {/* Bottom row: Run output + MCP config */}
          <div className="grid w-full grid-cols-1 gap-5 xl:grid-cols-12">
            <section className="loka-card flex min-w-0 flex-col gap-2.5 p-5 xl:col-span-7">
              <div className="flex items-center justify-between">
                <h2 className="text-[14px] font-semibold text-[var(--ink)]">Run output</h2>
                {job.error && (
                  <span className="text-[12px] font-medium text-[var(--semantic-err)]">
                    Error: {job.error}
                  </span>
                )}
              </div>
              <div className="h-56 overflow-y-auto rounded-[10px] border border-[var(--card-border)] bg-[var(--input-well)] p-3 font-mono-ui text-[12px] leading-relaxed whitespace-pre-wrap break-words text-[var(--ink)] shadow-[var(--input-shadow)]">
                {logText || (
                  <span className="text-[var(--muted)]">
                    Stage 1 / Stage 2 progress logs and prompt previews appear here.
                  </span>
                )}
                <div ref={logEndRef} />
              </div>
            </section>

            <section className="loka-card flex min-w-0 flex-col gap-2.5 p-5 xl:col-span-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-[14px] font-semibold text-[var(--ink)]">External AI agent (MCP stdio)</h2>
                <div className="flex items-center gap-2">
                  <button type="button" onClick={() => setMcpInstallOpen(true)} className="loka-btn loka-btn-primary h-8 px-3 text-[12.5px]">
                    <span>Install skill & MCP</span>
                  </button>
                  <button type="button" onClick={handleCopyMcp} className="loka-btn h-8 px-3 text-[12.5px]">
                    <HugeiconsIcon icon={Copy01Icon} size={14} strokeWidth={1.8} />
                    <span>Copy config</span>
                  </button>
                </div>
              </div>
              <p className="text-[11.5px] leading-snug text-[var(--muted)]">
                Global config for all projects. Auto-follows your active project, or switch via <code className="font-mono-ui">list_projects</code> / <code className="font-mono-ui">select_project</code>. Install MCP and <code className="font-mono-ui">/loka-tl</code> skill separately for Antigravity, Claude Code, OpenCode, Codex, Hermes, Pi, or Cursor.
              </p>
              <textarea
                readOnly
                value={mcpJson}
                className="loka-textarea font-mono-ui h-48 text-[11.5px]"
              />
            </section>
          </div>
      </div>

      <LlmProfilesModal
        open={modalOpen}
        profiles={settings.llm_profiles}
        activeId={settings.active_profile_id}
        providerOptions={settings.provider_options}
        providerPresets={settings.provider_presets}
        onClose={() => setModalOpen(false)}
        onSave={handleSaveProfiles}
      />

      <McpInstallModal
        open={mcpInstallOpen}
        onClose={() => setMcpInstallOpen(false)}
        onInstalled={(msg) => setBanner({ msg, tone: "ok" })}
      />

      <ConfirmModal
        open={restoreConfirmOpen}
        title="Restore revision"
        description={`Restore translation units to snapshot #${selectedRevId}? Current AI or manual text not in that snapshot will be replaced.`}
        confirmLabel="Restore snapshot"
        onCancel={() => setRestoreConfirmOpen(false)}
        onConfirm={handleRestoreRevision}
      />
    </div>
  );
}
