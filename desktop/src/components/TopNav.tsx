import { HugeiconsIcon } from "@hugeicons/react";
import {
  AlertCircleIcon,
  BookOpen01Icon,
  FolderOpenIcon,
  Image02Icon,
  Moon02Icon,
  Rocket01Icon,
  SlidersHorizontalIcon,
  Sun03Icon,
  TranslateIcon,
} from "@hugeicons/core-free-icons";
import type { ProjectInfo, TabId, ThemeMode } from "../types/loka";

interface TopNavProps {
  activeTab: TabId;
  onSelectTab: (tab: TabId) => void;
  project: ProjectInfo | null;
  failedCount: number;
  onClickFailed: () => void;
  theme: ThemeMode;
  onToggleTheme: () => void;
}

const TABS: ReadonlyArray<{ id: TabId; label: string; icon: typeof FolderOpenIcon }> = [
  { id: "project", label: "Project", icon: FolderOpenIcon },
  { id: "translations", label: "Translations", icon: TranslateIcon },
  { id: "glossary", label: "Glossary", icon: BookOpen01Icon },
  { id: "ai", label: "AI & MCP", icon: SlidersHorizontalIcon },
  { id: "assets", label: "UI Assets", icon: Image02Icon },
  { id: "deploy", label: "Deploy", icon: Rocket01Icon },
];

export function TopNav({
  activeTab,
  onSelectTab,
  project,
  failedCount,
  onClickFailed,
  theme,
  onToggleTheme,
}: TopNavProps) {
  return (
    <header className="flex h-14 w-full shrink-0 items-center justify-between gap-4 border-b border-[var(--hairline)] bg-[var(--canvas)] px-6">
      {/* Left: active project pill (no duplicate wordmark) */}
      <div className="flex min-w-0 max-w-[380px] items-center gap-2">
        {project ? (
          <>
            <div
              className="flex min-w-0 items-center gap-2 rounded-xl border border-[var(--card-border)] bg-[var(--card)] px-3 py-1.5 text-[12.5px] shadow-[var(--btn-highlight)]"
              title={`${project.name} (${project.engine_type}, ${project.source_lang} -> ${project.target_lang})`}
            >
              <span className="truncate font-medium text-[var(--ink)]">{project.name}</span>
              <span className="loka-badge h-[22px] shrink-0 border border-[var(--hairline)] bg-[var(--input-well)] px-2 font-mono-ui text-[11px] text-[var(--body)]">
                {project.source_lang} -&gt; {project.target_lang}
              </span>
            </div>
            {failedCount > 0 && (
              <button
                type="button"
                onClick={onClickFailed}
                title="View failed units in Translations"
                className="loka-badge shrink-0 cursor-pointer gap-1 border border-transparent text-[11.5px] font-semibold transition-opacity hover:opacity-85"
                style={{
                  backgroundColor: "var(--pill-failed-bg)",
                  color: "var(--pill-failed-fg)",
                }}
              >
                <HugeiconsIcon icon={AlertCircleIcon} size={13} strokeWidth={2} />
                <span className="tabular-nums">{failedCount.toLocaleString()} failed</span>
              </button>
            )}
          </>
        ) : (
          <div className="rounded-xl border border-[var(--hairline)] bg-[var(--input-well)] px-3 py-1.5 text-[12.5px] text-[var(--muted)]">
            No project loaded
          </div>
        )}
      </div>

      {/* Center: clean segmented pill nav */}
      <nav
        aria-label="Primary"
        className="flex shrink-0 items-center gap-1 rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] p-1 shadow-[var(--input-shadow)]"
      >
        {TABS.map((tab) => {
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => onSelectTab(tab.id)}
              aria-current={active ? "page" : undefined}
              className={`inline-flex h-8 cursor-pointer items-center gap-2 rounded-[9px] px-3.5 text-[13px] whitespace-nowrap transition-colors ${
                active
                  ? "border border-[var(--card-border)] bg-[var(--card)] font-semibold text-[var(--ink)] shadow-[var(--btn-highlight)]"
                  : "border border-transparent font-medium text-[var(--body)] hover:text-[var(--ink)]"
              }`}
            >
              <HugeiconsIcon
                icon={tab.icon}
                size={15}
                strokeWidth={1.8}
                className={active ? "text-[var(--accent)]" : "text-[var(--muted)]"}
              />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </nav>

      {/* Right: light/dark theme toggle */}
      <div className="flex shrink-0 items-center justify-end">
        <button
          type="button"
          onClick={onToggleTheme}
          className="loka-btn h-8 px-3 text-[12.5px]"
          aria-label={theme === "light" ? "Switch to dark mode" : "Switch to light mode"}
        >
          <HugeiconsIcon
            icon={theme === "light" ? Moon02Icon : Sun03Icon}
            size={15}
            strokeWidth={1.8}
          />
          <span>{theme === "light" ? "Dark mode" : "Light mode"}</span>
        </button>
      </div>
    </header>
  );
}
