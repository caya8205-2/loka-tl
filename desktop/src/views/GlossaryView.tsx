import { useCallback, useEffect, useRef, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  Delete02Icon,
  FloppyDiskIcon,
  Search01Icon,
  SlidersHorizontalIcon,
  SparklesIcon,
} from "@hugeicons/core-free-icons";
import { api } from "../api/client";
import { ConfirmModal } from "../components/ConfirmModal";
import { LlmProfilesModal } from "../components/LlmProfilesModal";
import { NumberInput } from "../components/NumberInput";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBanner } from "../components/StatusBanner";
import type { AppSettings, GlossaryEntry, JobSnapshot, LlmProfile, ProjectState } from "../types/loka";

interface GlossaryViewProps {
  projectState: ProjectState | null;
  settings: AppSettings;
  refreshToken: number;
  job: JobSnapshot;
  onSettingsUpdated: (next: AppSettings) => void;
  onJobStarted: (snapshot: JobSnapshot) => void;
  onDataChanged: () => void;
}

type GlossaryCategory = "character" | "place" | "term" | "rule";

interface CategoryMeta {
  label: string;
  filterLabel: string;
  hasPronoun: boolean;
  hint: string;
  sourceLabel: string;
  sourcePlaceholder: string;
  targetLabel: string;
  targetPlaceholder: string;
  notesLabel: string;
  notesPlaceholder: string;
}

const CATEGORY_ORDER: readonly GlossaryCategory[] = ["character", "place", "term", "rule"];

const CATEGORY_META: Record<GlossaryCategory, CategoryMeta> = {
  character: {
    label: "Character",
    filterLabel: "Characters",
    hasPronoun: true,
    hint: "Locks a character's name and pronouns so Stage 2 AI stops mixing up he/him and she/her.",
    sourceLabel: "Original name",
    sourcePlaceholder: "e.g. エレノア",
    targetLabel: "Translated name",
    targetPlaceholder: "e.g. Eleanor",
    notesLabel: "Character / speech notes (optional)",
    notesPlaceholder: "e.g. Polite noblewoman, speaks formally",
  },
  place: {
    label: "Place",
    filterLabel: "Places",
    hasPronoun: false,
    hint: "Keeps town, region, and location names spelled consistently.",
    sourceLabel: "Original place name",
    sourcePlaceholder: "e.g. 白水の都",
    targetLabel: "Translated place name",
    targetPlaceholder: "e.g. City of Hakusui",
    notesLabel: "Notes (optional)",
    notesPlaceholder: "e.g. Northern capital city",
  },
  term: {
    label: "Term",
    filterLabel: "Terms",
    hasPronoun: false,
    hint: "Fixes recurring items, skills, organizations, or lore vocabulary.",
    sourceLabel: "Original term",
    sourcePlaceholder: "e.g. 魔女狩り",
    targetLabel: "Translated term",
    targetPlaceholder: "e.g. Witch Hunt",
    notesLabel: "Usage notes (optional)",
    notesPlaceholder: "e.g. Keep capitalized as an event",
  },
  rule: {
    label: "Style rule",
    filterLabel: "Style rules",
    hasPronoun: false,
    hint: "Global rule always sent to Stage 2 AI in every batch (not tied to one word).",
    sourceLabel: "Rule name",
    sourcePlaceholder: "e.g. Honorifics",
    targetLabel: "Instruction for AI",
    targetPlaceholder: "e.g. Keep -san/-sama, use natural casual Indonesian",
    notesLabel: "Extra detail (optional)",
    notesPlaceholder: "e.g. Applies to character dialogue",
  },
};

const PRONOUN_PRESETS = ["she/her", "he/him", "they/them", "ia/dia"] as const;

function normalizeCategory(raw: string): GlossaryCategory {
  return CATEGORY_ORDER.includes(raw as GlossaryCategory) ? (raw as GlossaryCategory) : "term";
}

export function GlossaryView({
  projectState,
  settings,
  refreshToken,
  job,
  onSettingsUpdated,
  onJobStarted,
  onDataChanged,
}: GlossaryViewProps) {
  const [entries, setEntries] = useState<GlossaryEntry[]>([]);
  const [search, setSearch] = useState("");
  const [categoryFilter, setCategoryFilter] = useState<"all" | GlossaryCategory>("all");
  const [sourceTerm, setSourceTerm] = useState("");
  const [targetTerm, setTargetTerm] = useState("");
  const [category, setCategory] = useState<GlossaryCategory>("character");
  const [pronoun, setPronoun] = useState("");
  const [notes, setNotes] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const [scanModalOpen, setScanModalOpen] = useState(false);
  const [profilesModalOpen, setProfilesModalOpen] = useState(false);
  const [scanProfileId, setScanProfileId] = useState(settings.active_profile_id);
  const [scanBatchSize, setScanBatchSize] = useState(40);
  const [scanWorkers, setScanWorkers] = useState(1);
  const [scanDelaySec, setScanDelaySec] = useState(0);
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);
  const targetInputRef = useRef<HTMLInputElement | null>(null);

  const selectedProfile =
    settings.llm_profiles.find((p) => p.id === scanProfileId) ?? settings.llm_profiles[0];
  const selectedPreset = selectedProfile ? settings.provider_presets[selectedProfile.provider] : undefined;
  const selectedProviderLabel =
    settings.provider_options.find((o) => o.key === selectedProfile?.provider)?.label ??
    selectedProfile?.provider ??
    "";

  useEffect(() => {
    setScanProfileId(settings.active_profile_id);
  }, [settings.active_profile_id]);

  useEffect(() => {
    if (!scanModalOpen || profilesModalOpen) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setScanModalOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [scanModalOpen, profilesModalOpen]);

  const projectDir = projectState?.project_dir ?? "";
  const isScanningAi =
    job.kind === "glossary_ai" && (job.status === "running" || job.status === "paused" || job.status === "cancelling");
  const anyJobBusy = job.status === "running" || job.status === "paused" || job.status === "cancelling";

  const loadEntries = useCallback(async () => {
    if (!projectDir) return;
    try {
      const res = await api.listGlossary(projectDir);
      setEntries(res.entries);
    } catch (err) {
      setBanner({ msg: `Failed to load glossary: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    }
  }, [projectDir]);

  useEffect(() => {
    loadEntries();
  }, [loadEntries, refreshToken]);

  const fillForm = (e: GlossaryEntry) => {
    const normCat = normalizeCategory(e.category);
    setSourceTerm(e.source_term);
    setTargetTerm(e.target_term);
    setCategory(normCat);
    setPronoun(normCat === "character" ? e.pronoun : "");
    setNotes(e.notes);
    if (!e.target_term.trim()) {
      window.setTimeout(() => targetInputRef.current?.focus(), 0);
    }
  };

  const clearForm = () => {
    setSourceTerm("");
    setTargetTerm("");
    setCategory("character");
    setPronoun("");
    setNotes("");
  };

  const handleCategoryChange = (next: GlossaryCategory) => {
    setCategory(next);
    if (next !== "character") {
      setPronoun("");
    }
  };

  const handleSave = async () => {
    if (!projectDir) return;
    if (!sourceTerm.trim() || !targetTerm.trim()) {
      setBanner({
        msg: `Both ${CATEGORY_META[category].sourceLabel.toLowerCase()} and ${CATEGORY_META[category].targetLabel.toLowerCase()} are required.`,
        tone: "error",
      });
      return;
    }
    try {
      const res = await api.upsertGlossary({
        project_dir: projectDir,
        source_term: sourceTerm.trim(),
        target_term: targetTerm.trim(),
        category,
        pronoun: category === "character" ? pronoun.trim() : "",
        notes: notes.trim(),
      });
      setEntries(res.entries);
      setBanner({ msg: `Saved glossary entry: ${sourceTerm.trim()} -> ${targetTerm.trim()}`, tone: "ok" });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleDelete = async (term: string) => {
    if (!projectDir) return;
    setDeleteTarget(null);
    try {
      const res = await api.deleteGlossary(projectDir, term);
      setEntries(res.entries);
      if (sourceTerm.trim() === term) clearForm();
      setBanner({ msg: `Deleted glossary entry: ${term}`, tone: "ok" });
      onDataChanged();
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleScanOffline = async () => {
    if (!projectDir) return;
    try {
      const res = await api.scanGlossaryOffline(projectDir);
      setEntries(res.entries);
      if (res.added === 0 && res.candidates === 0) {
        setBanner({
          msg: "Offline scan finished: no structured names or recurring terms found. Try 'Auto-detect with AI' to analyze dialogue.",
          tone: "info",
        });
      } else {
        setBanner({
          msg: `Offline scan finished: added ${res.added} entries (candidates=${res.candidates}, skipped=${res.skipped_existing}).`,
          tone: "ok",
        });
      }
      onDataChanged();
    } catch (err) {
      setBanner({ msg: `Offline scan failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    }
  };

  const handleSaveProfiles = async (profiles: LlmProfile[], activeId: string) => {
    const updated = await api.saveLlmProfiles(profiles, activeId);
    onSettingsUpdated(updated);
    setScanProfileId(updated.active_profile_id);
  };

  const handleScanAi = async () => {
    if (!projectDir) return;
    setScanModalOpen(false);
    try {
      const snap = await api.scanGlossaryAi({
        project_dir: projectDir,
        profile_id: selectedProfile?.id || scanProfileId || undefined,
        batch_size: scanBatchSize,
        workers: scanWorkers,
        request_delay: scanDelaySec,
      });
      onJobStarted(snap);
      setBanner({
        msg: `Scanning dialogue with ${selectedProfile?.name ?? "active AI model"} (lines/req=${scanBatchSize}, parallel=${scanWorkers}, delay=${scanDelaySec}s)...`,
        tone: "info",
      });
    } catch (err) {
      setBanner({ msg: `AI glossary scan failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    }
  };

  if (!projectState) {
    return (
      <div className="flex h-full w-full items-center justify-center p-6">
        <div className="loka-card max-w-md p-6 text-center">
          <h2 className="text-[16px] font-semibold text-[var(--ink)]">No project loaded</h2>
          <p className="mt-1.5 text-[13px] text-[var(--body)]">
            Open a project in the Project tab to manage character names, pronouns, and terminology.
          </p>
        </div>
      </div>
    );
  }

  const counts: Record<"all" | GlossaryCategory, number> = {
    all: entries.length,
    character: 0,
    place: 0,
    term: 0,
    rule: 0,
  };
  for (const e of entries) {
    counts[normalizeCategory(e.category)] += 1;
  }

  const q = search.trim().toLowerCase();
  const filtered = entries.filter((e) => {
    const normCat = normalizeCategory(e.category);
    if (categoryFilter !== "all" && normCat !== categoryFilter) return false;
    if (!q) return true;
    return (
      e.source_term.toLowerCase().includes(q) ||
      e.target_term.toLowerCase().includes(q) ||
      e.pronoun.toLowerCase().includes(q) ||
      e.notes.toLowerCase().includes(q)
    );
  });

  const meta = CATEGORY_META[category];
  const isEditingExisting = Boolean(sourceTerm.trim()) && entries.some((e) => e.source_term === sourceTerm.trim());

  return (
    <div className="h-full w-full overflow-y-auto px-6 py-5">
      <div className="flex min-h-full w-full flex-col gap-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[22px] font-normal tracking-[-0.015em] text-[var(--ink)]">Glossary and pronouns</h1>
          <p className="mt-0.5 text-[13px] text-[var(--body)]">
            Keep character names, pronouns, locations, and translation rules consistent across every Stage 2 AI batch.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={handleScanOffline} disabled={anyJobBusy} className="loka-btn">
            <HugeiconsIcon icon={Search01Icon} size={15} strokeWidth={1.8} />
            <span>Scan names (offline)</span>
          </button>
          <button
            type="button"
            onClick={() => setScanModalOpen(true)}
            disabled={anyJobBusy}
            className="loka-btn loka-btn-primary"
          >
            <HugeiconsIcon icon={SparklesIcon} size={15} strokeWidth={1.8} />
            <span>
              {isScanningAi && job.status === "cancelling"
                ? "Cancelling..."
                : isScanningAi
                ? "Scanning..."
                : "Auto-detect with AI"}
            </span>
          </button>
        </div>
      </div>

      {/* Compact 3-step How it works strip */}
      <div className="loka-card grid grid-cols-1 gap-3 px-4 py-3 md:grid-cols-3">
        <div className="flex items-start gap-2.5">
          <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[11px] font-semibold text-[var(--accent)]">
            1
          </span>
          <div className="min-w-0 text-[12px] leading-snug text-[var(--body)]">
            <div className="font-semibold text-[var(--ink)]">Collect terms</div>
            <div className="text-[var(--muted)]">
              Run offline scan, AI auto-detect, or add entries on the right.
            </div>
          </div>
        </div>
        <div className="flex items-start gap-2.5">
          <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[11px] font-semibold text-[var(--accent)]">
            2
          </span>
          <div className="min-w-0 text-[12px] leading-snug text-[var(--body)]">
            <div className="font-semibold text-[var(--ink)]">Set translation &amp; pronoun</div>
            <div className="text-[var(--muted)]">
              Click any row to fill its target name. Pronouns apply to Character entries only.
            </div>
          </div>
        </div>
        <div className="flex items-start gap-2.5">
          <span className="mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[11px] font-semibold text-[var(--accent)]">
            3
          </span>
          <div className="min-w-0 text-[12px] leading-snug text-[var(--body)]">
            <div className="font-semibold text-[var(--ink)]">Automatic in Stage 2 AI</div>
            <div className="text-[var(--muted)]">
              Matching terms and all Style rule entries are injected into every AI edit batch.
            </div>
          </div>
        </div>
      </div>

      {banner && <StatusBanner message={banner.msg} tone={banner.tone} onDismiss={() => setBanner(null)} />}

      <div className="grid min-h-0 w-full flex-1 grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Left: filter chips + search + table */}
        <div className="flex min-h-0 min-w-0 flex-col gap-3 lg:col-span-8">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter glossary by category">
              {(["all", ...CATEGORY_ORDER] as const).map((cat) => {
                const active = categoryFilter === cat;
                const label = cat === "all" ? "All" : CATEGORY_META[cat].filterLabel;
                return (
                  <button
                    key={cat}
                    type="button"
                    onClick={() => setCategoryFilter(cat)}
                    className={`loka-badge h-7 cursor-pointer border text-[12px] font-medium transition-colors ${
                      active
                        ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"
                        : "border-[var(--card-border)] bg-[var(--card)] text-[var(--body)] hover:border-[var(--hairline-strong)] hover:text-[var(--ink)]"
                    }`}
                  >
                    <span>
                      {label} ({counts[cat]})
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="relative min-w-[200px] flex-1">
              <HugeiconsIcon
                icon={Search01Icon}
                size={15}
                strokeWidth={1.8}
                className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-[var(--muted)]"
              />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={`Search ${entries.length} glossary entries...`}
                className="loka-input h-9 pl-9 text-[13px]"
              />
            </div>
          </div>

          <div className="loka-card min-h-[320px] max-h-[64vh] flex-1 overflow-auto">
            {filtered.length === 0 ? (
              <div className="flex h-full flex-col items-center justify-center gap-1 p-8 text-center">
                <div className="text-[14px] font-semibold text-[var(--ink)]">
                  {entries.length === 0 ? "No glossary entries yet" : "No matching entries"}
                </div>
                <p className="max-w-sm text-[13px] text-[var(--muted)]">
                  {entries.length === 0
                    ? "Run 'Scan names (offline)' or 'Auto-detect with AI', or add an entry using the form on the right."
                    : "Try switching the category filter or clearing your search query."}
                </p>
              </div>
            ) : (
              <table className="w-full table-fixed border-collapse text-left text-[13px]">
                <thead className="sticky top-0 z-10 border-b border-[var(--hairline-strong)] bg-[var(--canvas-soft)] text-[12px] font-medium text-[var(--muted)]">
                  <tr>
                    <th className="w-[22%] px-3 py-2.5">Original / rule</th>
                    <th className="w-[24%] px-3 py-2.5">Translation / instruction</th>
                    <th className="w-28 px-3 py-2.5">Category</th>
                    <th className="w-24 px-3 py-2.5">Pronoun</th>
                    <th className="px-3 py-2.5">Notes</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((e) => {
                    const normCat = normalizeCategory(e.category);
                    const active = e.source_term === sourceTerm;
                    const needsTarget = !e.target_term.trim();
                    return (
                      <tr
                        key={e.id}
                        onClick={() => fillForm(e)}
                        className={`cursor-pointer border-b border-[var(--hairline-soft)] transition-colors ${
                          active ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--canvas-soft)]"
                        }`}
                      >
                        <td className="truncate px-3 py-2.5 font-medium text-[var(--ink)]" title={e.source_term}>
                          {e.source_term}
                        </td>
                        <td className="truncate px-3 py-2.5 text-[var(--body)]" title={e.target_term}>
                          {needsTarget ? (
                            <span className="text-[var(--muted)]">(needs translation)</span>
                          ) : (
                            e.target_term
                          )}
                        </td>
                        <td className="px-3 py-2.5">
                          <span className="loka-badge h-[22px] border border-[var(--hairline)] bg-[var(--input-well)] px-2.5 text-[11px] font-medium text-[var(--body)]">
                            {CATEGORY_META[normCat].label}
                          </span>
                        </td>
                        <td className="truncate px-3 py-2.5 font-mono-ui text-[12px] text-[var(--body)]">
                          {normCat === "character" && e.pronoun ? (
                            e.pronoun
                          ) : (
                            <span className="text-[var(--muted)]">-</span>
                          )}
                        </td>
                        <td className="truncate px-3 py-2.5 text-[var(--muted)]" title={e.notes}>
                          {e.notes}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>

        {/* Right: category-adaptive editor form */}
        <section className="loka-card flex min-w-0 flex-col gap-4 self-start p-5 lg:col-span-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-[15px] font-semibold text-[var(--ink)]">
              {isEditingExisting ? "Edit entry" : "Add new entry"}
            </h2>
            {isEditingExisting && (
              <span className="loka-badge h-[22px] border border-[var(--hairline)] bg-[var(--input-well)] px-2 text-[11px] font-medium text-[var(--muted)]">
                Editing
              </span>
            )}
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="glossary-category" className="text-[12px] font-medium text-[var(--muted)]">
              Category
            </label>
            <SelectDropdown
              id="glossary-category"
              value={category}
              options={CATEGORY_ORDER.map((c) => ({ value: c, label: CATEGORY_META[c].label }))}
              onChange={(val) => handleCategoryChange(val as GlossaryCategory)}
            />
            <p className="text-[12px] leading-snug text-[var(--muted)]">{meta.hint}</p>
          </div>

          <label className="flex flex-col gap-1.5">
            <span className="text-[12px] font-medium text-[var(--muted)]">{meta.sourceLabel}</span>
            <input
              type="text"
              value={sourceTerm}
              onChange={(e) => setSourceTerm(e.target.value)}
              placeholder={meta.sourcePlaceholder}
              className="loka-input"
            />
          </label>

          <label className="flex flex-col gap-1.5">
            <span className="text-[12px] font-medium text-[var(--muted)]">{meta.targetLabel}</span>
            <input
              ref={targetInputRef}
              type="text"
              value={targetTerm}
              onChange={(e) => setTargetTerm(e.target.value)}
              placeholder={meta.targetPlaceholder}
              className="loka-input"
            />
          </label>

          {meta.hasPronoun && (
            <div className="flex flex-col gap-2">
              <label className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Pronoun</span>
                <input
                  type="text"
                  value={pronoun}
                  onChange={(e) => setPronoun(e.target.value)}
                  placeholder="she/her, he/him, they/them..."
                  className="loka-input font-mono-ui text-[12.5px]"
                />
              </label>
              <div className="flex flex-wrap items-center gap-1.5">
                {PRONOUN_PRESETS.map((preset) => {
                  const selected = pronoun.trim().toLowerCase() === preset;
                  return (
                    <button
                      key={preset}
                      type="button"
                      onClick={() => setPronoun(selected ? "" : preset)}
                      className={`loka-badge h-6 cursor-pointer border px-2.5 font-mono-ui text-[11px] transition-colors ${
                        selected
                          ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"
                          : "border-[var(--card-border)] bg-[var(--input-well)] text-[var(--body)] hover:border-[var(--hairline-strong)] hover:text-[var(--ink)]"
                      }`}
                    >
                      {preset}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <label className="flex flex-col gap-1.5">
            <span className="text-[12px] font-medium text-[var(--muted)]">{meta.notesLabel}</span>
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={meta.notesPlaceholder}
              className="loka-textarea h-20"
            />
          </label>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <button
              type="button"
              disabled={!isEditingExisting}
              onClick={() => setDeleteTarget(sourceTerm.trim())}
              className="loka-btn loka-btn-danger"
            >
              <HugeiconsIcon icon={Delete02Icon} size={14} strokeWidth={1.8} />
              <span>Delete</span>
            </button>
            <div className="flex gap-2">
              <button type="button" onClick={clearForm} className="loka-btn">
                Clear
              </button>
              <button type="button" onClick={handleSave} className="loka-btn loka-btn-primary">
                <HugeiconsIcon icon={FloppyDiskIcon} size={14} strokeWidth={1.9} />
                <span>Save entry</span>
              </button>
            </div>
          </div>
        </section>
      </div>

      <ConfirmModal
        open={Boolean(deleteTarget)}
        title="Delete glossary entry"
        description={`Remove '${deleteTarget ?? ""}' from this project glossary?`}
        confirmLabel="Delete"
        danger
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => deleteTarget && handleDelete(deleteTarget)}
      />

      {scanModalOpen && (
        <div
          className="fixed inset-0 z-40 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
          onMouseDown={(ev) => {
            if (ev.target === ev.currentTarget) setScanModalOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="glossary-scan-title"
            className="flex w-full max-w-lg flex-col gap-4 rounded-2xl border border-[var(--card-border)] bg-[var(--card)] p-5 shadow-[var(--modal-shadow)]"
          >
            <div>
              <h2 id="glossary-scan-title" className="text-[16px] font-semibold text-[var(--ink)]">
                Auto-detect glossary with AI
              </h2>
              <p className="mt-1 text-[12.5px] text-[var(--body)]">
                Pick the model and request pacing before scanning game dialogue for names, pronouns, and terms.
              </p>
            </div>

            <div className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Provider profile</span>
              <div className="flex items-center gap-2">
                <SelectDropdown
                  size="sm"
                  ariaLabel="Glossary scan provider profile"
                  value={selectedProfile?.id ?? ""}
                  options={settings.llm_profiles.map((p) => {
                    const label = p.model && !p.name.includes(p.model) ? `${p.name} (${p.model})` : p.name;
                    return { value: p.id, label };
                  })}
                  onChange={(val) => setScanProfileId(val)}
                  className="h-9 flex-1 text-[13px]"
                />
                <button
                  type="button"
                  onClick={() => setProfilesModalOpen(true)}
                  className="loka-btn h-9 shrink-0 px-3 text-[12.5px]"
                >
                  <HugeiconsIcon icon={SlidersHorizontalIcon} size={14} strokeWidth={1.8} />
                  <span>Providers</span>
                </button>
              </div>
              <div className="truncate rounded-lg border border-[var(--hairline)] bg-[var(--input-well)] px-2.5 py-1.5 font-mono-ui text-[11px] text-[var(--body)]">
                {selectedProviderLabel} | model: {selectedProfile?.model || selectedProfile?.name || "no model"} |{" "}
                {selectedProfile?.base_url || selectedPreset?.default_base_url || "default endpoint"}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Lines per request</span>
                <NumberInput
                  min={5}
                  max={100}
                  step={5}
                  value={scanBatchSize}
                  ariaLabel="Glossary lines per request"
                  onChange={(val) => setScanBatchSize(Math.max(5, Math.min(100, val || 5)))}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Parallel requests</span>
                <NumberInput
                  min={1}
                  max={8}
                  step={1}
                  value={scanWorkers}
                  ariaLabel="Glossary parallel requests"
                  onChange={(val) => setScanWorkers(Math.max(1, Math.min(8, val || 1)))}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Request delay</span>
                <NumberInput
                  min={0}
                  max={60}
                  step={0.5}
                  suffix="s"
                  value={scanDelaySec}
                  ariaLabel="Glossary request delay in seconds"
                  onChange={(val) => setScanDelaySec(Math.max(0, Math.min(60, val)))}
                />
              </div>
            </div>

            <p className="text-[12px] leading-relaxed text-[var(--muted)]">
              Lines per request packs multiple sampled lines into one call (25-40 uses fewer requests). Parallel requests sends multiple calls at once; Request delay adds a gap between calls for strict rate limits.
            </p>

            <div className="flex items-center justify-end gap-2 border-t border-[var(--hairline)] pt-3">
              <button
                type="button"
                onClick={() => setScanModalOpen(false)}
                className="loka-btn h-9 px-3.5 text-[12.5px]"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={anyJobBusy}
                onClick={handleScanAi}
                className="loka-btn loka-btn-primary h-9 px-4 text-[12.5px]"
              >
                <HugeiconsIcon icon={SparklesIcon} size={15} strokeWidth={1.9} />
                <span>Start AI scan</span>
              </button>
            </div>
          </div>
        </div>
      )}

      <LlmProfilesModal
        open={profilesModalOpen}
        profiles={settings.llm_profiles}
        activeId={scanProfileId}
        providerOptions={settings.provider_options}
        providerPresets={settings.provider_presets}
        onClose={() => setProfilesModalOpen(false)}
        onSave={handleSaveProfiles}
      />
      </div>
    </div>
  );
}
