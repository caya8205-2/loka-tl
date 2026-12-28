import { useCallback, useEffect, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  AlertCircleIcon,
  ArrowLeft01Icon,
  ArrowRight01Icon,
  CheckmarkCircle02Icon,
  Copy01Icon,
  FloppyDiskIcon,
  Refresh01Icon,
  Search01Icon,
} from "@hugeicons/core-free-icons";
import { api } from "../api/client";
import { DiffView } from "../components/DiffView";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBanner } from "../components/StatusBanner";
import type { ProjectState, TranslationUnit, UnitStatus } from "../types/loka";
import { formatStatus, STATUS_LABELS } from "../types/loka";

interface TranslationsViewProps {
  projectState: ProjectState | null;
  refreshToken: number;
  requestedStatus?: { status: UnitStatus | ""; seq: number } | null;
  onDataChanged: () => void;
}

const PAGE_SIZE = 100;

function statusPillStyle(status: UnitStatus): { backgroundColor: string; color: string } {
  switch (status) {
    case "mtl_done":
      return { backgroundColor: "var(--pill-mtl-bg)", color: "var(--pill-mtl-fg)" };
    case "ai_reviewed":
      return { backgroundColor: "var(--pill-ai-bg)", color: "var(--pill-ai-fg)" };
    case "manual_edited":
      return { backgroundColor: "var(--pill-manual-bg)", color: "var(--pill-manual-fg)" };
    case "flagged":
      return { backgroundColor: "var(--pill-flagged-bg)", color: "var(--pill-flagged-fg)" };
    case "failed":
      return { backgroundColor: "var(--pill-failed-bg)", color: "var(--pill-failed-fg)" };
    default:
      return { backgroundColor: "var(--pill-pending-bg)", color: "var(--pill-pending-fg)" };
  }
}

export function TranslationsView({
  projectState,
  refreshToken,
  requestedStatus,
  onDataChanged,
}: TranslationsViewProps) {
  const [contextFile, setContextFile] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [units, setUnits] = useState<TranslationUnit[]>([]);
  const [totalMatching, setTotalMatching] = useState(0);
  const [loading, setLoading] = useState(false);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [draftFinal, setDraftFinal] = useState("");
  const [tagErrors, setTagErrors] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);

  const projectDir = projectState?.project_dir ?? "";

  useEffect(() => {
    if (!requestedStatus) return;
    setStatusFilter(requestedStatus.status);
    setOffset(0);
  }, [requestedStatus?.seq]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearchQuery(searchInput.trim());
      setOffset(0);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadUnits = useCallback(async () => {
    if (!projectDir) return;
    setLoading(true);
    try {
      const res = await api.listUnits({
        project_dir: projectDir,
        status: statusFilter || undefined,
        context_file: contextFile || undefined,
        search: searchQuery || undefined,
        limit: PAGE_SIZE,
        offset,
      });
      setUnits(res.units);
      setTotalMatching(res.total_matching);
      setSelectedId((prev) => {
        if (res.units.length === 0) return null;
        if (prev !== null && res.units.some((u) => u.id === prev)) return prev;
        return res.units[0].id;
      });
    } catch (err) {
      setBanner({ msg: `Failed to load translations: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setLoading(false);
    }
  }, [projectDir, statusFilter, contextFile, searchQuery, offset]);

  useEffect(() => {
    loadUnits();
  }, [loadUnits, refreshToken]);

  const selectedUnit = units.find((u) => u.id === selectedId) ?? null;

  useEffect(() => {
    setTagErrors([]);
    if (!selectedUnit) {
      setDraftFinal("");
      return;
    }
    setDraftFinal(selectedUnit.final_text || selectedUnit.ai_text || selectedUnit.mtl_text);
  }, [selectedUnit?.id]);

  useEffect(() => {
    if (!selectedUnit || !projectDir) {
      setTagErrors([]);
      return;
    }
    if (!draftFinal) {
      setTagErrors([]);
      return;
    }
    const timer = window.setTimeout(async () => {
      try {
        const res = await api.validateTags(projectDir, draftFinal, selectedUnit.tags);
        setTagErrors(res.errors);
      } catch {
        setTagErrors([]);
      }
    }, 150);
    return () => window.clearTimeout(timer);
  }, [projectDir, draftFinal, selectedUnit?.id]);

  const handleSave = useCallback(async () => {
    if (!selectedUnit || !projectDir || saving) return;
    setSaving(true);
    try {
      const res = await api.saveManualEdit(projectDir, selectedUnit.id, draftFinal);
      setUnits((prev) => prev.map((u) => (u.id === res.unit.id ? res.unit : u)));
      setTagErrors(res.tag_errors);
      if (res.tag_errors.length > 0) {
        setBanner({
          msg: `Saved unit #${res.unit.id} with tag warning: ${res.tag_errors.join("; ")}`,
          tone: "error",
        });
      } else {
        setBanner({ msg: `Saved manual edit for unit #${res.unit.id}.`, tone: "ok" });
      }
      onDataChanged();
    } catch (err) {
      setBanner({ msg: `Save failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setSaving(false);
    }
  }, [selectedUnit, projectDir, draftFinal, saving, onDataChanged]);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        handleSave();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [handleSave]);

  if (!projectState) {
    return (
      <div className="flex h-full w-full items-center justify-center p-6">
        <div className="loka-card max-w-md p-6 text-center">
          <h2 className="text-[16px] font-semibold text-[var(--ink)]">No project loaded</h2>
          <p className="mt-1.5 text-[13px] text-[var(--body)]">
            Initialize a game folder or open a workspace in the Project tab to inspect and edit translations.
          </p>
        </div>
      </div>
    );
  }

  const pageStart = totalMatching === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(totalMatching, offset + units.length);
  const canPrev = offset > 0;
  const canNext = offset + PAGE_SIZE < totalMatching;

  return (
    <div className="flex h-full w-full flex-col gap-3 overflow-hidden px-6 py-5">
      {/* Header + Filter bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-[22px] font-normal tracking-[-0.015em] text-[var(--ink)]">Translations</h1>
        <div className="flex items-center gap-2 text-[12.5px] text-[var(--muted)]">
          <span>
            Showing {pageStart}-{pageEnd} of {totalMatching.toLocaleString()}
          </span>
          <button
            type="button"
            disabled={!canPrev}
            onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
            className="loka-btn h-8 w-8 p-0"
            aria-label="Previous page"
          >
            <HugeiconsIcon icon={ArrowLeft01Icon} size={15} strokeWidth={1.9} />
          </button>
          <button
            type="button"
            disabled={!canNext}
            onClick={() => setOffset((o) => o + PAGE_SIZE)}
            className="loka-btn h-8 w-8 p-0"
            aria-label="Next page"
          >
            <HugeiconsIcon icon={ArrowRight01Icon} size={15} strokeWidth={1.9} />
          </button>
        </div>
      </div>

      {banner && <StatusBanner message={banner.msg} tone={banner.tone} onDismiss={() => setBanner(null)} />}

      <div className="flex flex-wrap items-center gap-2 sm:flex-nowrap">
        <SelectDropdown
          value={contextFile}
          ariaLabel="Filter by scene file"
          options={[
            { value: "", label: "All scene files" },
            ...projectState.context_files.map((cf) => ({
              value: cf.context_file,
              label: `${cf.context_file} (${cf.occurrence_count})`,
            })),
          ]}
          onChange={(val) => {
            setContextFile(val);
            setOffset(0);
          }}
          className="w-full shrink-0 sm:w-56"
        />

        <SelectDropdown
          value={statusFilter}
          ariaLabel="Filter by translation status"
          options={[
            { value: "", label: "All statuses" },
            ...(Object.keys(STATUS_LABELS) as UnitStatus[]).map((st) => ({
              value: st,
              label: `${STATUS_LABELS[st]} (${(projectState.stats.by_status[st] ?? 0).toLocaleString()})`,
            })),
          ]}
          onChange={(val) => {
            setStatusFilter(val);
            setOffset(0);
          }}
          className="w-full shrink-0 sm:w-52"
        />

        <div className="relative min-w-0 flex-1">
          <HugeiconsIcon
            icon={Search01Icon}
            size={15}
            strokeWidth={1.8}
            className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-[var(--muted)]"
          />
          <input
            type="text"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="Search source, Google Translate, AI edited, or final text"
            className="loka-input pl-9"
          />
        </div>

        <button
          type="button"
          onClick={() => {
            setContextFile("");
            setStatusFilter("");
            setSearchInput("");
            setSearchQuery("");
            setOffset(0);
          }}
          className="loka-btn"
        >
          Clear
        </button>

        <button type="button" onClick={loadUnits} className="loka-btn">
          <HugeiconsIcon icon={Refresh01Icon} size={15} strokeWidth={1.8} />
          <span>Reload</span>
        </button>
      </div>

      {/* Main table */}
      <div className="loka-card min-h-0 flex-1 overflow-y-scroll overflow-x-auto">
        {loading && units.length === 0 ? (
          <div className="flex h-full items-center justify-center p-8 text-[13px] text-[var(--muted)]">
            Loading translation units...
          </div>
        ) : units.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-1 p-8 text-center">
            <div className="text-[14px] font-semibold text-[var(--ink)]">No units match this filter</div>
            <p className="text-[13px] text-[var(--muted)]">
              Clear the search query or switch the scene file and status filters.
            </p>
          </div>
        ) : (
          <table className="w-full table-fixed border-collapse text-left text-[13px]">
            <thead className="sticky top-0 z-10 border-b border-[var(--hairline-strong)] bg-[var(--canvas-soft)] text-[12px] font-medium text-[var(--muted)]">
              <tr>
                <th className="w-16 px-3 py-2.5 text-right">ID</th>
                <th className="w-[24%] px-3 py-2.5">Source</th>
                <th className="w-[24%] px-3 py-2.5">Google Translate</th>
                <th className="w-[22%] px-3 py-2.5">AI edited</th>
                <th className="w-[16%] px-3 py-2.5">Final</th>
                <th className="w-36 px-3 py-2.5">Status</th>
              </tr>
            </thead>
            <tbody>
              {units.map((u) => {
                const selected = u.id === selectedId;
                return (
                  <tr
                    key={u.id}
                    onClick={() => setSelectedId(u.id)}
                    className={`cursor-pointer border-b border-[var(--hairline-soft)] transition-colors ${
                      selected ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--canvas-soft)]"
                    }`}
                  >
                    <td className="px-3 py-2 text-right font-mono-ui text-[12px] text-[var(--muted)]">{u.id}</td>
                    <td className="truncate px-3 py-2 text-[var(--ink)]" title={u.source_text}>
                      {u.source_text}
                    </td>
                    <td className="truncate px-3 py-2 text-[var(--body)]" title={u.mtl_text}>
                      {u.mtl_text}
                    </td>
                    <td className="truncate px-3 py-2 text-[var(--body)]" title={u.ai_text}>
                      {u.ai_text}
                    </td>
                    <td className="truncate px-3 py-2 text-[var(--ink)]" title={u.final_text}>
                      {u.final_text}
                    </td>
                    <td className="px-3 py-2">
                      <span
                        className="inline-flex h-[22px] items-center justify-center rounded-full px-2.5 text-[11px] font-medium leading-none whitespace-nowrap"
                        style={statusPillStyle(u.status)}
                      >
                        {formatStatus(u.status)}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      {/* Bottom 3-column inspector */}
      <section className="loka-card flex shrink-0 flex-col gap-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="font-mono-ui text-[12px] text-[var(--body)]">
            {selectedUnit
              ? `unit #${selectedUnit.id} | status: ${formatStatus(selectedUnit.status)} | tags: ${
                  selectedUnit.tags.length > 0 ? selectedUnit.tags.join(", ") : "none"
                }`
              : "Select a row above to inspect source, diff, and manual override."}
          </div>
          {selectedUnit && draftFinal && (
            <div
              className={`inline-flex items-center gap-1.5 text-[12px] font-medium ${
                tagErrors.length > 0 ? "text-[var(--semantic-err)]" : "text-[var(--semantic-ok)]"
              }`}
            >
              <HugeiconsIcon
                icon={tagErrors.length > 0 ? AlertCircleIcon : CheckmarkCircle02Icon}
                size={14}
                strokeWidth={1.9}
              />
              <span>{tagErrors.length > 0 ? `Tag issue: ${tagErrors.join("; ")}` : "Tags OK"}</span>
            </div>
          )}
        </div>

        {selectedUnit?.error_note && (
          <div className="rounded-lg border border-[var(--semantic-err)] bg-[var(--semantic-err-bg)] px-3 py-1.5 text-[12px] text-[var(--ink)]">
            Error note: {selectedUnit.error_note}
          </div>
        )}

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          <div className="flex min-w-0 flex-col gap-1">
            <span className="text-[12px] font-medium text-[var(--muted)]">Source</span>
            <textarea
              readOnly
              value={selectedUnit?.source_text ?? ""}
              className="loka-textarea h-24 bg-[var(--canvas-soft)]"
            />
          </div>

          <div className="flex min-w-0 flex-col gap-1">
            <span className="text-[12px] font-medium text-[var(--muted)]">MT vs AI diff</span>
            <div className="h-24 overflow-y-auto rounded-lg border border-[var(--hairline-strong)] bg-[var(--canvas-soft)] px-3 py-2 text-[13px] leading-relaxed">
              {selectedUnit ? (
                <DiffView mtlText={selectedUnit.mtl_text} aiText={selectedUnit.ai_text} />
              ) : (
                <span className="text-[var(--muted)]">No row selected.</span>
              )}
            </div>
          </div>

          <div className="flex min-w-0 flex-col gap-1">
            <span className="text-[12px] font-medium text-[var(--muted)]">Final (manual override)</span>
            <textarea
              value={draftFinal}
              disabled={!selectedUnit}
              onChange={(e) => setDraftFinal(e.target.value)}
              placeholder="Edit final translation here (Ctrl+S to save)"
              className="loka-textarea h-24"
            />
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            disabled={!selectedUnit?.mtl_text}
            onClick={() => selectedUnit && setDraftFinal(selectedUnit.mtl_text)}
            className="loka-btn h-8 px-3"
          >
            <HugeiconsIcon icon={Copy01Icon} size={14} strokeWidth={1.8} />
            <span>Copy MT</span>
          </button>
          <button
            type="button"
            disabled={!selectedUnit?.ai_text}
            onClick={() => selectedUnit && setDraftFinal(selectedUnit.ai_text)}
            className="loka-btn h-8 px-3"
          >
            <HugeiconsIcon icon={Copy01Icon} size={14} strokeWidth={1.8} />
            <span>Copy AI</span>
          </button>
          <button
            type="button"
            disabled={!selectedUnit || saving}
            onClick={handleSave}
            className="loka-btn loka-btn-primary h-8 px-3.5"
          >
            <HugeiconsIcon icon={FloppyDiskIcon} size={14} strokeWidth={1.9} />
            <span>{saving ? "Saving..." : "Save manual edit"}</span>
          </button>
        </div>
      </section>
    </div>
  );
}
