import { useCallback, useEffect, useRef, useState } from "react";
import { api, initClient } from "./api/client";
import { JobFooterBar } from "./components/JobFooterBar";
import { TopNav } from "./components/TopNav";
import { UpdateBanner } from "./components/UpdateBanner";
import { AiMcpView } from "./views/AiMcpView";
import { AssetsView } from "./views/AssetsView";
import { DeployView } from "./views/DeployView";
import { GlossaryView } from "./views/GlossaryView";
import { ProjectView } from "./views/ProjectView";
import { TranslationsView } from "./views/TranslationsView";
import type { AppSettings, JobSnapshot, ProjectState, TabId, ThemeMode, UnitStatus } from "./types/loka";

const IDLE_JOB: JobSnapshot = {
  id: "",
  kind: "",
  label: "Idle",
  status: "idle",
  done: 0,
  total: 0,
  percent: 0,
  elapsed_sec: 0,
  eta_sec: null,
  logs: [],
  summary: null,
  error: "",
  seq: 0,
};

const TAB_ORDER: TabId[] = ["project", "translations", "glossary", "ai", "assets", "deploy"];

export default function App() {
  const [ready, setReady] = useState(false);
  const [bootError, setBootError] = useState("");
  const [activeTab, setActiveTab] = useState<TabId>("project");
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [defaultWorkspace, setDefaultWorkspace] = useState("");
  const [projectState, setProjectState] = useState<ProjectState | null>(null);
  const [job, setJob] = useState<JobSnapshot>(IDLE_JOB);
  const [refreshToken, setRefreshToken] = useState(0);
  const [requestedStatusFilter, setRequestedStatusFilter] = useState<{
    status: UnitStatus | "";
    seq: number;
  } | null>(null);
  const statusSeqRef = useRef(0);
  const prevJobStatusRef = useRef<string>("idle");
  const prevJobProgressRef = useRef<{ id: string; done: number }>({ id: "", done: 0 });
  const lastLiveRefreshRef = useRef(0);
  const liveRefreshTimerRef = useRef<number | null>(null);

  const applyJobSnapshot = useCallback((next: JobSnapshot) => {
    setJob((prev) => (next.id === prev.id && next.seq < prev.seq ? prev : next));
  }, []);

  const applyThemeDom = (mode: ThemeMode) => {
    document.documentElement.setAttribute("data-theme", mode);
  };

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const boot = await initClient();
        const cfg = await api.getSettings();
        if (cancelled) return;
        setDefaultWorkspace(boot.defaultWorkspace);
        setSettings(cfg);
        applyThemeDom(cfg.theme);

        if (boot.initialProject) {
          try {
            const ps = await api.openProject(boot.initialProject);
            if (!cancelled) setProjectState(ps);
          } catch {
            // Keep app usable even if initial project path is missing.
          }
        }
        const curJob = await api.getCurrentJob();
        if (!cancelled) applyJobSnapshot(curJob);
        setReady(true);
      } catch (err) {
        if (!cancelled) setBootError(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key >= "1" && ev.key <= "6") {
        ev.preventDefault();
        setActiveTab(TAB_ORDER[Number(ev.key) - 1]);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const refreshProjectState = useCallback(async (dir?: string) => {
    const target = dir ?? projectState?.project_dir;
    if (!target) return;
    try {
      const ps = await api.getProjectState(target);
      setProjectState(ps);
      setRefreshToken((n) => n + 1);
    } catch {
      // Ignore transient refresh failure.
    }
  }, [projectState?.project_dir]);

  const isJobActive = job.status === "running" || job.status === "paused" || job.status === "cancelling";

  useEffect(() => {
    if (!isJobActive) return;
    const timer = window.setInterval(async () => {
      try {
        const snap = await api.getCurrentJob();
        applyJobSnapshot(snap);
      } catch {
        // Keep polling on transient read hiccup.
      }
    }, 450);
    return () => window.clearInterval(timer);
  }, [isJobActive, applyJobSnapshot]);

  useEffect(() => {
    const prev = prevJobProgressRef.current;
    prevJobProgressRef.current = { id: job.id, done: job.done };
    if (!isJobActive || job.kind === "init" || job.done <= 0) return;
    if (prev.id === job.id && prev.done === job.done) return;

    const now = Date.now();
    const waitMs = Math.max(0, 1000 - (now - lastLiveRefreshRef.current));
    if (waitMs === 0) {
      lastLiveRefreshRef.current = now;
      void refreshProjectState();
      return;
    }
    if (liveRefreshTimerRef.current === null) {
      liveRefreshTimerRef.current = window.setTimeout(() => {
        liveRefreshTimerRef.current = null;
        lastLiveRefreshRef.current = Date.now();
        void refreshProjectState();
      }, waitMs);
    }
  }, [isJobActive, job.id, job.kind, job.done, refreshProjectState]);

  useEffect(() => {
    if (!isJobActive && liveRefreshTimerRef.current !== null) {
      window.clearTimeout(liveRefreshTimerRef.current);
      liveRefreshTimerRef.current = null;
    }
  }, [isJobActive]);

  useEffect(() => {
    return () => {
      if (liveRefreshTimerRef.current !== null) {
        window.clearTimeout(liveRefreshTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    const prev = prevJobStatusRef.current;
    prevJobStatusRef.current = job.status;
    const wasActive = prev === "running" || prev === "paused" || prev === "cancelling";
    const isTerminal =
      job.status === "done" || job.status === "cancelled" || job.status === "stopped" || job.status === "failed";
    if (wasActive && isTerminal) {
      if (job.kind === "init" && job.status === "done" && job.summary?.project_dir) {
        const newDir = String(job.summary.project_dir);
        api
          .openProject(newDir)
          .then((ps) => {
            setProjectState(ps);
            setRefreshToken((n) => n + 1);
            return api.getSettings();
          })
          .then((cfg) => setSettings(cfg))
          .catch(() => {});
      } else {
        refreshProjectState();
      }
    }
  }, [job.status, job.kind, job.summary, refreshProjectState]);

  const handleToggleTheme = async () => {
    if (!settings) return;
    const nextTheme: ThemeMode = settings.theme === "light" ? "dark" : "light";
    applyThemeDom(nextTheme);
    setSettings({ ...settings, theme: nextTheme });
    try {
      const updated = await api.setTheme(nextTheme);
      setSettings(updated);
    } catch {
      // Keep local theme toggle responsive.
    }
  };

  const handleOpenProject = async (dir: string) => {
    const ps = await api.openProject(dir);
    setProjectState(ps);
    setRefreshToken((n) => n + 1);
    const cfg = await api.getSettings();
    setSettings(cfg);
  };

  const handleStartInit = async (payload: {
    game_dir: string;
    name: string;
    source_lang: string;
    target_lang: string;
    workspace_dir: string;
  }) => {
    const snap = await api.initProject(payload);
    applyJobSnapshot(snap);
  };

  const handlePauseToggle = async () => {
    try {
      applyJobSnapshot(await api.pauseJob());
    } catch {
      // Ignore if job already ended.
    }
  };

  const handleCancelJob = async () => {
    try {
      applyJobSnapshot(await api.cancelJob());
    } catch {
      // Ignore if job already ended.
    }
  };

  const handleJumpToStatus = useCallback((status: UnitStatus | "") => {
    statusSeqRef.current += 1;
    setRequestedStatusFilter({ status, seq: statusSeqRef.current });
    setActiveTab("translations");
  }, []);

  const failedCount = projectState?.stats.by_status.failed ?? 0;

  if (bootError) {
    return (
      <div className="flex h-full w-full items-center justify-center bg-[var(--canvas)] p-8">
        <div className="loka-card max-w-lg p-6">
          <h1 className="text-[18px] font-semibold text-[var(--ink)]">Could not connect to Python backend</h1>
          <p className="mt-2 font-mono-ui text-[12.5px] text-[var(--semantic-err)]">{bootError}</p>
        </div>
      </div>
    );
  }

  if (!ready || !settings) {
    return (
      <div className="flex h-full w-full items-center justify-center bg-[var(--canvas)] text-[13px] text-[var(--muted)]">
        Starting loka workbench...
      </div>
    );
  }

  return (
    <div className="flex h-full w-full flex-col overflow-hidden bg-[var(--canvas)]">
      <TopNav
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        project={projectState?.project ?? null}
        failedCount={failedCount}
        onClickFailed={() => handleJumpToStatus("failed")}
        theme={settings.theme}
        onToggleTheme={handleToggleTheme}
      />

      <main className="min-h-0 w-full flex-1 overflow-hidden">
        {activeTab === "project" && (
          <ProjectView
            projectState={projectState}
            recentProjects={settings.recent_projects}
            defaultWorkspace={defaultWorkspace}
            jobBusy={isJobActive}
            onOpenProject={handleOpenProject}
            onStartInit={handleStartInit}
            onJumpToStatus={handleJumpToStatus}
            onProjectUpdated={(ps) => {
              setProjectState(ps);
              setRefreshToken((n) => n + 1);
            }}
            onProjectDeleted={(dir, nextSettings) => {
              setSettings(nextSettings);
              if (projectState && projectState.project_dir.toLowerCase() === dir.toLowerCase()) {
                setProjectState(null);
                setRefreshToken((n) => n + 1);
              }
            }}
          />
        )}
        {activeTab === "translations" && (
          <TranslationsView
            projectState={projectState}
            refreshToken={refreshToken}
            requestedStatus={requestedStatusFilter}
            onDataChanged={() => refreshProjectState()}
          />
        )}
        {activeTab === "glossary" && (
          <GlossaryView
            projectState={projectState}
            settings={settings}
            refreshToken={refreshToken}
            job={job}
            onSettingsUpdated={setSettings}
            onJobStarted={applyJobSnapshot}
            onDataChanged={() => refreshProjectState()}
          />
        )}
        {activeTab === "ai" && (
          <AiMcpView
            projectState={projectState}
            settings={settings}
            job={job}
            onSettingsUpdated={setSettings}
            onProjectStateUpdated={(ps) => {
              setProjectState(ps);
              setRefreshToken((n) => n + 1);
            }}
            onJobStarted={applyJobSnapshot}
            onDataChanged={() => refreshProjectState()}
            onJumpToStatus={handleJumpToStatus}
          />
        )}
        {activeTab === "assets" && (
          <AssetsView
            projectState={projectState}
            settings={settings}
            job={job}
            refreshToken={refreshToken}
            onSettingsUpdated={setSettings}
            onJobStarted={applyJobSnapshot}
            onDataChanged={() => refreshProjectState()}
          />
        )}
        {activeTab === "deploy" && (
          <DeployView
            projectState={projectState}
            onDataChanged={() => refreshProjectState()}
            onOpenAssets={() => setActiveTab("assets")}
          />
        )}
      </main>

      {(activeTab === "ai" || activeTab === "glossary" || activeTab === "assets" || isJobActive) && (
        <JobFooterBar job={job} onPauseToggle={handlePauseToggle} onCancel={handleCancelJob} />
      )}
      <UpdateBanner />
    </div>
  );
}
