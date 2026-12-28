import { useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  CheckmarkCircle02Icon,
  FolderAddIcon,
  FolderOpenIcon,
  Search01Icon,
} from "@hugeicons/core-free-icons";
import { api, pickFolder } from "../api/client";
import { StatusBanner } from "../components/StatusBanner";
import type { DetectionResult, ProjectState, UnitStatus } from "../types/loka";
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
}: ProjectViewProps) {
  const [gamePath, setGamePath] = useState("");
  const [workspaceDir, setWorkspaceDir] = useState(defaultWorkspace);
  const [name, setName] = useState("");
  const [sourceLang, setSourceLang] = useState("ja");
  const [targetLang, setTargetLang] = useState("en");
  const [detection, setDetection] = useState<DetectionResult | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);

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
                  Supports Unity (Mono), RPG Maker MV / MZ, and Ren&apos;Py. Read-only scan.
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
              <label className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Source language</span>
                <select value={sourceLang} onChange={(e) => setSourceLang(e.target.value)} className="loka-input">
                  {SOURCE_LANGUAGES.map((l) => (
                    <option key={l.code} value={l.code}>
                      {l.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Target language</span>
                <select value={targetLang} onChange={(e) => setTargetLang(e.target.value)} className="loka-input">
                  {TARGET_LANGUAGES.map((l) => (
                    <option key={l.code} value={l.code}>
                      {l.label}
                    </option>
                  ))}
                </select>
              </label>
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
              <div>
                <h2 className="text-[15px] font-semibold text-[var(--ink)]">
                  {projectState ? `Active project: ${projectState.project.name}` : "Active project"}
                </h2>
                <p className="mt-0.5 break-all font-mono-ui text-[11.5px] text-[var(--muted)]">
                  {projectState
                    ? `${projectState.project.engine_type} | ${projectState.project.source_lang} -> ${projectState.project.target_lang} | ${projectState.project.game_path}`
                    : "No project opened yet."}
                </p>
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
                      <button
                        key={dir}
                        type="button"
                        onClick={() => onOpenProject(dir)}
                        className={`flex w-full cursor-pointer flex-col items-start rounded-lg border px-3.5 py-2.5 text-left transition-colors ${
                          isCurrent
                            ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                            : "border-[var(--hairline)] bg-[var(--canvas-soft)] hover:border-[var(--hairline-strong)]"
                        }`}
                      >
                        <span className="text-[13px] font-medium text-[var(--ink)]">{folderName}</span>
                        <span className="mt-0.5 w-full truncate font-mono-ui text-[11.5px] text-[var(--muted)]">
                          {dir}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}
