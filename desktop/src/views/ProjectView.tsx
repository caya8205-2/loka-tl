import { useEffect, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  AlertCircleIcon,
  CheckmarkCircle02Icon,
  Delete02Icon,
  FolderAddIcon,
  FolderOpenIcon,
  Search01Icon,
  SlidersHorizontalIcon,
} from "@hugeicons/core-free-icons";
import { api, pickFolder } from "../api/client";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBanner } from "../components/StatusBanner";
import type { AppSettings, DetectionResult, ProjectState, UnitStatus } from "../types/loka";
import { SOURCE_LANGUAGES, TARGET_LANGUAGES } from "../types/loka";

interface ProjectViewProps {
  projectState: ProjectState | null;
  recentProjects: string[];
  defaultWorkspace: string;
  jobBusy: boolean;
  onOpenProject: (dir: string) => Promise<void>;
  onStartInit: (payload: {
    game_dir: string;
    name: string;
    source_lang: string;
    target_lang: string;
    workspace_dir: string;
  }) => Promise<void>;
  onJumpToStatus: (status: UnitStatus | "") => void;
  onProjectUpdated: (next: ProjectState) => void;
  onProjectDeleted: (dir: string, nextSettings: AppSettings) => void;
}

const STAT_DEFS: ReadonlyArray<{ key: string; label: string; isStatus?: boolean }> = [
  { key: "unique_units", label: "Unique units" },
  { key: "occurrences", label: "Occurrences" },
  { key: "pending", label: "Untranslated", isStatus: true },
  { key: "mtl_done", label: "Google Translate", isStatus: true },
  { key: "ai_reviewed", label: "AI edited", isStatus: true },
  { key: "manual_edited", label: "Manual edit", isStatus: true },
  { key: "flagged", label: "Needs review", isStatus: true },
  { key: "failed", label: "Failed", isStatus: true },
  { key: "glossary_entries", label: "Glossary" },
];

export function ProjectView({
  projectState,
  recentProjects,
  defaultWorkspace,
  jobBusy,
  onOpenProject,
  onStartInit,
  onJumpToStatus,
  onProjectUpdated,
  onProjectDeleted,
}: ProjectViewProps) {
  const [gamePath, setGamePath] = useState("");
  const [workspaceDir, setWorkspaceDir] = useState(defaultWorkspace);
  const [name, setName] = useState("");
  const [sourceLang, setSourceLang] = useState("ja");
  const [targetLang, setTargetLang] = useState("en");
  const [detection, setDetection] = useState<DetectionResult | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);

  const [editOpen, setEditOpen] = useState(false);
  const [editName, setEditName] = useState("");
  const [editGamePath, setEditGamePath] = useState("");
  const [editDetect, setEditDetect] = useState<DetectionResult | null>(null);
  const [editBusy, setEditBusy] = useState(false);

  const [deleteTarget, setDeleteTarget] = useState<{ dir: string; label: string; isActive: boolean } | null>(null);
  const [deleteMode, setDeleteMode] = useState<"recent" | "workspace">("recent");
  const [deleteBusy, setDeleteBusy] = useState(false);

  useEffect(() => {
    if (!editOpen && !deleteTarget) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        if (editOpen && !editBusy) setEditOpen(false);
        if (deleteTarget && !deleteBusy) setDeleteTarget(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [editOpen, editBusy, deleteTarget, deleteBusy]);

  const openEditModal = () => {
    if (!projectState) return;
    setEditName(projectState.project.name);
    setEditGamePath(projectState.project.game_path);
    setEditDetect(null);
    setEditOpen(true);
  };

  const handleBrowseEditGame = async () => {
    try {
      const dir = await pickFolder(editGamePath);
      if (!dir) return;
      setEditGamePath(dir);
      try {
        const res = await api.detectGame(dir);
        setEditDetect(res);
      } catch {
        setEditDetect(null);
      }
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleSaveEdit = async () => {
    if (!projectState) return;
    const trimmedName = editName.trim();
    const trimmedPath = editGamePath.trim();
    if (!trimmedName || !trimmedPath) {
      setBanner({ msg: "Project name and game folder path are required.", tone: "error" });
      return;
    }
    setEditBusy(true);
    try {
      const updated = await api.updateProjectMetadata({
        project_dir: projectState.project_dir,
        name: trimmedName,
        game_path: trimmedPath,
      });
      onProjectUpdated(updated);
      setEditOpen(false);
      setBanner({ msg: `Updated project settings for '${updated.project.name}'.`, tone: "ok" });
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    } finally {
      setEditBusy(false);
    }
  };

  const openDeleteModal = (dir: string, label: string) => {
    const isActive = Boolean(projectState && projectState.project_dir.toLowerCase() === dir.toLowerCase());
    setDeleteMode("recent");
    setDeleteTarget({ dir, label, isActive });
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleteBusy(true);
    try {
      const res = await api.deleteProject({
        project_dir: deleteTarget.dir,
        delete_files: deleteMode === "workspace",
      });
      onProjectDeleted(res.project_dir, res.settings);
      setBanner({
        msg: res.deleted_files
          ? `Deleted workspace folder '${deleteTarget.label}' permanently.`
          : `Removed '${deleteTarget.label}' from Recent projects (files kept on disk).`,
        tone: "ok",
      });
      setDeleteTarget(null);
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    } finally {
      setDeleteBusy(false);
    }
  };

  const runDetect = async (targetPath = gamePath) => {
    const clean = targetPath.trim();
    if (!clean) {
      setBanner({ msg: "Enter or browse a game folder path first.", tone: "error" });
      return;
    }
    setDetecting(true);
    try {
      const res = await api.detectGame(clean);
      setDetection(res);
      const base = res.game_dir.replace(/[\\/]+$/, "").split(/[\\/]/).pop() ?? "";
      if (!name.trim() && base) setName(base);
      if (res.supported) {
        setBanner({ msg: `Ready: ${res.display_name} is supported (${res.mode}).`, tone: "ok" });
      } else {
        const note = String(res.details.note ?? "Patching is not available for this engine yet.");
        setBanner({ msg: `${res.display_name} detected. ${note}`, tone: "info" });
      }
    } catch (err) {
      setDetection(null);
      setBanner({ msg: `Detection failed: ${err instanceof Error ? err.message : String(err)}`, tone: "error" });
    } finally {
      setDetecting(false);
    }
  };

  const handleBrowseGame = async () => {
    try {
      const dir = await pickFolder(gamePath);
      if (dir) {
        setGamePath(dir);
        await runDetect(dir);
      }
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleBrowseWorkspace = async () => {
    try {
      const dir = await pickFolder(workspaceDir || defaultWorkspace);
      if (dir) setWorkspaceDir(dir);
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleOpenExisting = async () => {
    try {
      const dir = await pickFolder();
      if (dir) {
        await onOpenProject(dir);
        setBanner({ msg: `Opened project: ${dir}`, tone: "ok" });
      }
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const handleInit = async () => {
    if (!detection?.supported) return;
    try {
      await onStartInit({
        game_dir: detection.game_dir,
        name: name.trim() || detection.game_dir.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "game",
        source_lang: sourceLang,
        target_lang: targetLang,
        workspace_dir: workspaceDir.trim() || defaultWorkspace,
      });
      setBanner({ msg: "Extracting game text into SQLite workspace...", tone: "info" });
    } catch (err) {
      setBanner({ msg: err instanceof Error ? err.message : String(err), tone: "error" });
    }
  };

  const statValue = (key: string, isStatus?: boolean): number => {
    if (!projectState) return 0;
    if (isStatus) return projectState.stats.by_status[key] ?? 0;
    return Number((projectState.stats as unknown as Record<string, unknown>)[key] ?? 0);
  };

  return (
    <div className="h-full w-full overflow-y-auto px-6 py-5">
      <div className="flex w-full flex-col gap-5">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-[22px] font-normal tracking-[-0.015em] text-[var(--ink)]">Project setup</h1>
            <p className="mt-0.5 text-[13px] text-[var(--body)]">
              Detect a game folder, create an isolated SQLite workspace per target language, or reopen a recent project.
            </p>
          </div>
          <button type="button" onClick={handleOpenExisting} className="loka-btn">
            <HugeiconsIcon icon={FolderOpenIcon} size={15} strokeWidth={1.8} />
            <span>Open project folder</span>
          </button>
        </div>

        {banner && (
          <StatusBanner
            message={banner.msg}
            tone={banner.tone}
            onDismiss={() => setBanner(null)}
          />
        )}

        <div className="grid w-full grid-cols-1 gap-5 xl:grid-cols-12">
          {/* Left: create new project */}
          <section className="loka-card flex min-w-0 flex-col gap-5 p-6 xl:col-span-7">
            <div className="flex items-center gap-2.5">
              <HugeiconsIcon icon={FolderAddIcon} size={18} strokeWidth={1.8} className="text-[var(--accent)]" />
              <h2 className="text-[15px] font-semibold text-[var(--ink)]">Create new project</h2>
            </div>

            <div className="flex flex-col gap-2 rounded-xl border border-dashed border-[var(--hairline-strong)] bg-[var(--input-well)] p-4">
              <span className="text-[12px] font-medium text-[var(--muted)]">Game folder</span>
              <div className="flex flex-wrap gap-2 sm:flex-nowrap">
                <input
                  type="text"
                  value={gamePath}
                  onChange={(e) => setGamePath(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && runDetect()}
                  placeholder="C:\Games\MyGame"
                  className="loka-input min-w-0 flex-1 font-mono-ui text-[12.5px]"
                />
                <button type="button" onClick={() => runDetect()} disabled={detecting} className="loka-btn">
                  <HugeiconsIcon icon={Search01Icon} size={15} strokeWidth={1.8} />
                  <span>{detecting ? "Checking..." : "Detect"}</span>
                </button>
                <button type="button" onClick={handleBrowseGame} className="loka-btn">
                  <HugeiconsIcon icon={FolderOpenIcon} size={15} strokeWidth={1.8} />
                  <span>Browse</span>
                </button>
              </div>
              {detection ? (
                <div className="mt-1 flex flex-col gap-1.5 rounded-lg border border-[var(--hairline)] bg-[var(--card)] px-3 py-2.5">
                  <div className="flex items-center gap-2 text-[13px] font-medium text-[var(--ink)]">
                    <HugeiconsIcon
                      icon={CheckmarkCircle02Icon}
                      size={15}
                      strokeWidth={1.9}
                      className={detection.supported ? "text-[var(--semantic-ok)]" : "text-[var(--muted)]"}
                    />
                    <span>
                      {detection.display_name} ({detection.engine_id})
                    </span>
                    <span className="loka-badge h-[21px] border border-[var(--hairline)] bg-[var(--input-well)] px-2 font-mono-ui text-[11px] text-[var(--body)]">
                      {detection.mode}
                    </span>
                  </div>
                  <div className="break-all font-mono-ui text-[11.5px] text-[var(--muted)]">
                    {JSON.stringify(detection.details)}
                  </div>
                </div>
              ) : (
                <p className="text-[12px] text-[var(--muted)]">
                  Supports Unity (Mono / IL2CPP x64), RPG Maker MV / MZ, and Ren&apos;Py. Read-only scan.
                </p>
              )}
            </div>

            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              <label className="flex flex-col gap-1.5 md:col-span-1">
                <span className="text-[12px] font-medium text-[var(--muted)]">Project name</span>
                <input
                  type="text"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Defaults to folder name"
                  className="loka-input"
                />
              </label>
              <div className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Source language</span>
                <SelectDropdown
                  value={sourceLang}
                  options={SOURCE_LANGUAGES.map((l) => ({ value: l.code, label: l.label }))}
                  onChange={(val) => setSourceLang(val)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Target language</span>
                <SelectDropdown
                  value={targetLang}
                  options={TARGET_LANGUAGES.map((l) => ({ value: l.code, label: l.label }))}
                  onChange={(val) => setTargetLang(val)}
                />
              </div>
            </div>
            <p className="-mt-2 text-[12px] text-[var(--muted)]">
              These languages apply when creating a new project. To change the active project&apos;s language, use Stage 1 in the AI &amp; MCP tab.
            </p>

            <div className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Workspace folder</span>
              <div className="flex flex-wrap gap-2 sm:flex-nowrap">
                <input
                  type="text"
                  value={workspaceDir || defaultWorkspace}
                  onChange={(e) => setWorkspaceDir(e.target.value)}
                  className="loka-input min-w-0 flex-1 font-mono-ui text-[12.5px]"
                />
                <button type="button" onClick={handleBrowseWorkspace} className="loka-btn">
                  Browse
                </button>
                <button
                  type="button"
                  onClick={handleInit}
                  disabled={!detection?.supported || jobBusy}
                  className="loka-btn loka-btn-primary"
                >
                  {jobBusy ? "Extracting..." : "Initialize and extract"}
                </button>
              </div>
            </div>
          </section>

          {/* Right: active project stats + recent projects */}
          <div className="flex min-w-0 flex-col gap-5 xl:col-span-5">
            <section className="loka-card flex min-w-0 flex-col gap-4 p-6">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="truncate text-[15px] font-semibold text-[var(--ink)]">
                    {projectState ? `Active project: ${projectState.project.name}` : "Active project"}
                  </h2>
                  <p className="mt-0.5 break-all font-mono-ui text-[11.5px] text-[var(--muted)]">
                    {projectState
                      ? `${projectState.project.engine_type} | ${projectState.project.source_lang} -> ${projectState.project.target_lang} | ${projectState.project.game_path}`
                      : "No project opened yet."}
                  </p>
                </div>
                {projectState && (
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      disabled={jobBusy}
                      onClick={openEditModal}
                      title="Rename project or relink game folder"
                      className="loka-btn h-8 px-2.5 text-[12px]"
                    >
                      <HugeiconsIcon icon={SlidersHorizontalIcon} size={14} strokeWidth={1.8} />
                      <span>Edit</span>
                    </button>
                    <button
                      type="button"
                      disabled={jobBusy}
                      onClick={() => openDeleteModal(projectState.project_dir, projectState.project.name)}
                      title="Remove from recent list or delete workspace"
                      className="loka-btn loka-btn-danger h-8 px-2.5 text-[12px]"
                    >
                      <HugeiconsIcon icon={Delete02Icon} size={14} strokeWidth={1.8} />
                      <span>Delete</span>
                    </button>
                  </div>
                )}
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                {STAT_DEFS.map((st) => {
                  const val = statValue(st.key, st.isStatus);
                  const isFailedHot = st.key === "failed" && val > 0;
                  const tileClass = isFailedHot
                    ? "rounded-xl border border-[var(--semantic-err)]/45 bg-[var(--semantic-err-bg)] px-3.5 py-3 text-left shadow-[var(--input-shadow)] transition-colors hover:border-[var(--semantic-err)]"
                    : "rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] px-3.5 py-3 text-left shadow-[var(--input-shadow)] transition-colors hover:border-[var(--hairline-strong)]";
                  const numClass = isFailedHot
                    ? "text-[20px] font-semibold tabular-nums leading-tight text-[var(--semantic-err)]"
                    : "text-[20px] font-semibold tabular-nums leading-tight text-[var(--ink)]";
                  const labelClass = isFailedHot
                    ? "mt-0.5 text-[11.5px] font-medium text-[var(--semantic-err)]"
                    : "mt-0.5 text-[11.5px] text-[var(--muted)]";
                  if (st.isStatus && projectState) {
                    return (
                      <button
                        key={st.key}
                        type="button"
                        onClick={() => onJumpToStatus(st.key as UnitStatus)}
                        title={`Filter Translations by ${st.label}`}
                        className={`${tileClass} cursor-pointer`}
                      >
                        <div className={numClass}>{val.toLocaleString()}</div>
                        <div className={labelClass}>{st.label}</div>
                      </button>
                    );
                  }
                  return (
                    <div key={st.key} className={tileClass}>
                      <div className={numClass}>{val.toLocaleString()}</div>
                      <div className={labelClass}>{st.label}</div>
                    </div>
                  );
                })}
              </div>
            </section>

            <section className="loka-card flex min-w-0 flex-1 flex-col gap-3 p-6">
              <h2 className="text-[15px] font-semibold text-[var(--ink)]">Recent projects</h2>
              {recentProjects.length === 0 ? (
                <p className="rounded-lg border border-dashed border-[var(--hairline)] bg-[var(--canvas-soft)] px-4 py-6 text-center text-[13px] text-[var(--muted)]">
                  No recent workspaces yet. Initialize a game folder on the left or open an existing project folder.
                </p>
              ) : (
                <div className="flex flex-col gap-2">
                  {recentProjects.map((dir) => {
                    const isCurrent = projectState?.project_dir === dir;
                    const folderName = dir.replace(/[\\/]+$/, "").split(/[\\/]/).pop() ?? dir;
                    return (
                      <div
                        key={dir}
                        className={`flex w-full items-center gap-2 rounded-lg border pr-2 transition-colors ${
                          isCurrent
                            ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                            : "border-[var(--hairline)] bg-[var(--canvas-soft)] hover:border-[var(--hairline-strong)]"
                        }`}
                      >
                        <button
                          type="button"
                          onClick={() => onOpenProject(dir)}
                          className="flex min-w-0 flex-1 cursor-pointer flex-col items-start px-3.5 py-2.5 text-left"
                        >
                          <span className="truncate text-[13px] font-medium text-[var(--ink)]">{folderName}</span>
                          <span className="mt-0.5 w-full truncate font-mono-ui text-[11.5px] text-[var(--muted)]">
                            {dir}
                          </span>
                        </button>
                        <button
                          type="button"
                          disabled={jobBusy}
                          onClick={() => openDeleteModal(dir, isCurrent && projectState ? projectState.project.name : folderName)}
                          aria-label={`Remove or delete ${folderName}`}
                          title="Remove from recent list or delete workspace"
                          className="inline-flex h-8 w-8 shrink-0 cursor-pointer items-center justify-center rounded-lg text-[var(--muted)] transition-colors hover:bg-[var(--semantic-err-bg)] hover:text-[var(--semantic-err)] disabled:cursor-not-allowed disabled:opacity-45"
                        >
                          <HugeiconsIcon icon={Delete02Icon} size={15} strokeWidth={1.8} />
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        </div>
      </div>

      {/* Edit project modal (rename + relink game folder) */}
      {editOpen && projectState && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
          onMouseDown={(ev) => {
            if (ev.target === ev.currentTarget && !editBusy) setEditOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="edit-project-title"
            className="loka-card flex w-full max-w-lg flex-col gap-4 p-6"
          >
            <div>
              <h2 id="edit-project-title" className="text-[16px] font-semibold text-[var(--ink)]">
                Manage project
              </h2>
              <p className="mt-1 text-[12.5px] text-[var(--body)]">
                Rename this project or relink its game folder if you moved the game directory.
              </p>
            </div>

            <label className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Project name</span>
              <input
                type="text"
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
                className="loka-input"
              />
            </label>

            <div className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Game folder path</span>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={editGamePath}
                  onChange={(e) => {
                    setEditGamePath(e.target.value);
                    setEditDetect(null);
                  }}
                  className="loka-input min-w-0 flex-1 font-mono-ui text-[12.5px]"
                />
                <button type="button" onClick={handleBrowseEditGame} className="loka-btn">
                  <HugeiconsIcon icon={FolderOpenIcon} size={14} strokeWidth={1.8} />
                  <span>Browse</span>
                </button>
              </div>
              {editDetect && editDetect.engine_id !== projectState.project.engine_type && (
                <div className="mt-1 flex items-start gap-2 rounded-lg border border-[var(--semantic-err)]/40 bg-[var(--semantic-err-bg)] px-3 py-2 text-[12px] text-[var(--semantic-err)]">
                  <HugeiconsIcon icon={AlertCircleIcon} size={15} strokeWidth={1.9} className="mt-0.5 shrink-0" />
                  <span>
                    Detected {editDetect.display_name} ({editDetect.engine_id}), but this project uses{" "}
                    {projectState.project.engine_type}. Make sure you picked the right game folder.
                  </span>
                </div>
              )}
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-[var(--hairline)] pt-3">
              <button
                type="button"
                disabled={editBusy}
                onClick={() => setEditOpen(false)}
                className="loka-btn"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={editBusy || !editName.trim() || !editGamePath.trim()}
                onClick={handleSaveEdit}
                className="loka-btn loka-btn-primary"
              >
                {editBusy ? "Saving..." : "Save changes"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete project modal (2 options: remove from recent list vs delete workspace permanently) */}
      {deleteTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
          onMouseDown={(ev) => {
            if (ev.target === ev.currentTarget && !deleteBusy) setDeleteTarget(null);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="delete-project-title"
            className="loka-card flex w-full max-w-lg flex-col gap-4 p-6"
          >
            <div>
              <h2 id="delete-project-title" className="text-[16px] font-semibold text-[var(--ink)]">
                Delete project: {deleteTarget.label}
              </h2>
              <p className="mt-1 break-all font-mono-ui text-[11.5px] text-[var(--muted)]">
                {deleteTarget.dir}
              </p>
            </div>

            <div className="flex flex-col gap-2.5">
              <button
                type="button"
                onClick={() => setDeleteMode("recent")}
                className={`flex w-full cursor-pointer flex-col gap-1 rounded-xl border p-3.5 text-left transition-colors ${
                  deleteMode === "recent"
                    ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                    : "border-[var(--hairline)] bg-[var(--canvas-soft)] hover:border-[var(--hairline-strong)]"
                }`}
              >
                <span className="text-[13px] font-semibold text-[var(--ink)]">
                  Remove from Recent projects only
                </span>
                <span className="text-[12px] text-[var(--body)]">
                  Hides this project from the list. Your SQLite database, UI overrides, and backups stay safely on disk.
                </span>
              </button>

              <button
                type="button"
                onClick={() => setDeleteMode("workspace")}
                className={`flex w-full cursor-pointer flex-col gap-1 rounded-xl border p-3.5 text-left transition-colors ${
                  deleteMode === "workspace"
                    ? "border-[var(--semantic-err)] bg-[var(--semantic-err-bg)]"
                    : "border-[var(--hairline)] bg-[var(--canvas-soft)] hover:border-[var(--hairline-strong)]"
                }`}
              >
                <span className="text-[13px] font-semibold text-[var(--semantic-err)]">
                  Delete workspace folder permanently
                </span>
                <span className="text-[12px] text-[var(--body)]">
                  Permanently deletes project.db, translations, UI overrides, and backups in this workspace folder. Your original game folder is not deleted.
                </span>
              </button>
            </div>

            {deleteMode === "workspace" && deleteTarget.isActive && projectState?.patch_installed && (
              <div className="flex items-start gap-2 rounded-lg border border-[var(--semantic-err)]/45 bg-[var(--semantic-err-bg)] px-3 py-2.5 text-[12px] text-[var(--semantic-err)]">
                <HugeiconsIcon icon={AlertCircleIcon} size={15} strokeWidth={1.9} className="mt-0.5 shrink-0" />
                <span>
                  A translation patch is currently installed in the game folder. Uninstall it in the Deploy tab first if you want to restore original files before deleting the backup.
                </span>
              </div>
            )}

            <div className="flex items-center justify-end gap-2 border-t border-[var(--hairline)] pt-3">
              <button
                type="button"
                disabled={deleteBusy}
                onClick={() => setDeleteTarget(null)}
                className="loka-btn"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deleteBusy}
                onClick={handleConfirmDelete}
                className={`loka-btn ${deleteMode === "workspace" ? "loka-btn-danger" : "loka-btn-primary"}`}
              >
                {deleteBusy
                  ? "Working..."
                  : deleteMode === "workspace"
                    ? "Delete permanently"
                    : "Remove from list"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
