import { invoke } from "@tauri-apps/api/core";
import { open as tauriOpen, save as tauriSave } from "@tauri-apps/plugin-dialog";
import type {
  AppSettings,
  DetectionResult,
  DryRunResult,
  GlossaryEntry,
  JobSnapshot,
  LlmProfile,
  ProjectState,
  RunPrefs,
  ThemeMode,
  TranslationUnit,
  UnitsResponse,
} from "../types/loka";

interface BackendInfo {
  url: string;
  token: string;
  initial_project: string;
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: unknown;
  }
}

let apiBase = "";
let apiToken = "";
let initialProject = "";
let initialized = false;

export function isTauri(): boolean {
  return typeof window !== "undefined" && Boolean(window.__TAURI_INTERNALS__);
}

export async function initClient(): Promise<{ initialProject: string; defaultWorkspace: string }> {
  if (!initialized) {
    if (isTauri()) {
      const info = await invoke<BackendInfo>("get_backend_info");
      apiBase = info.url.replace(/\/+$/, "");
      apiToken = info.token || "";
      initialProject = info.initial_project || "";
    } else {
      apiBase = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/+$/, "") || window.location.origin;
      apiToken = "";
    }
    initialized = true;
  }
  const health = await request<{ ok: boolean; initial_project: string; default_workspace: string }>(
    "GET",
    "/api/health"
  );
  return {
    initialProject: initialProject || health.initial_project || "",
    defaultWorkspace: health.default_workspace || "",
  };
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (apiToken) {
    headers["X-Loka-Token"] = apiToken;
  }
  const init: RequestInit = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(`${apiBase}${path}`, init);
  const text = await res.text();
  let parsed: unknown = {};
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = { error: text };
    }
  }
  if (!res.ok) {
    const errMsg =
      typeof parsed === "object" && parsed !== null && "error" in parsed
        ? String((parsed as { error: unknown }).error)
        : `HTTP ${res.status}`;
    throw new Error(errMsg);
  }
  return parsed as T;
}

export async function pickFolder(initialDir = ""): Promise<string> {
  if (isTauri()) {
    const res = await tauriOpen({ directory: true, multiple: false, defaultPath: initialDir || undefined });
    return typeof res === "string" ? res : "";
  }
  const out = await request<{ path: string }>("POST", "/api/dialogs/pick-folder", { initial_dir: initialDir });
  return out.path || "";
}

export async function pickSaveZip(defaultName: string, initialDir = ""): Promise<string> {
  if (isTauri()) {
    const defaultPath = initialDir ? `${initialDir}\\${defaultName}` : defaultName;
    const res = await tauriSave({
      defaultPath,
      filters: [{ name: "ZIP archives", extensions: ["zip"] }],
    });
    return typeof res === "string" ? res : "";
  }
  const out = await request<{ path: string }>("POST", "/api/dialogs/save-zip", {
    default_name: defaultName,
    initial_dir: initialDir,
  });
  return out.path || "";
}

export const api = {
  getSettings: () => request<AppSettings>("GET", "/api/settings"),
  setTheme: (theme: ThemeMode) => request<AppSettings>("PUT", "/api/settings/theme", { theme }),
  saveLlmProfiles: (profiles: LlmProfile[], active_profile_id: string) =>
    request<AppSettings>("PUT", "/api/settings/llm-profiles", { profiles, active_profile_id }),
  setActiveProfile: (profile_id: string) =>
    request<AppSettings>("PUT", "/api/settings/active-profile", { profile_id }),
  saveRunPrefs: (prefs: Partial<RunPrefs>) => request<AppSettings>("PUT", "/api/settings/run-prefs", prefs),

  detectGame: (game_dir: string) => request<DetectionResult>("POST", "/api/detect", { game_dir }),
  initProject: (payload: {
    game_dir: string;
    name: string;
    source_lang: string;
    target_lang: string;
    workspace_dir: string;
  }) => request<JobSnapshot>("POST", "/api/projects/init", payload),
  openProject: (project_dir: string) => request<ProjectState>("POST", "/api/projects/open", { project_dir }),
  getProjectState: (project_dir: string) =>
    request<ProjectState>("GET", `/api/projects/state?project_dir=${encodeURIComponent(project_dir)}`),
  updateLanguages: (payload: { project_dir: string; source_lang?: string; target_lang?: string }) =>
    request<ProjectState>("PATCH", "/api/projects/languages", payload),

  listUnits: (params: {
    project_dir: string;
    status?: string;
    context_file?: string;
    search?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams({ project_dir: params.project_dir });
    if (params.status) qs.set("status", params.status);
    if (params.context_file) qs.set("context_file", params.context_file);
    if (params.search) qs.set("search", params.search);
    if (params.limit) qs.set("limit", String(params.limit));
    if (params.offset !== undefined) qs.set("offset", String(params.offset));
    return request<UnitsResponse>("GET", `/api/units?${qs.toString()}`);
  },
  saveManualEdit: (project_dir: string, unit_id: number, final_text: string) =>
    request<{ unit: TranslationUnit; tag_errors: string[] }>("POST", "/api/units/manual", {
      project_dir,
      unit_id,
      final_text,
    }),
  validateTags: (project_dir: string, text: string, tags: string[]) =>
    request<{ errors: string[] }>("POST", "/api/units/validate-tags", { project_dir, text, tags }),

  listGlossary: (project_dir: string) =>
    request<{ entries: GlossaryEntry[] }>("GET", `/api/glossary?project_dir=${encodeURIComponent(project_dir)}`),
  upsertGlossary: (payload: {
    project_dir: string;
    source_term: string;
    target_term: string;
    category: string;
    pronoun: string;
    notes: string;
  }) => request<{ id: number; entries: GlossaryEntry[] }>("POST", "/api/glossary", payload),
  deleteGlossary: (project_dir: string, source_term: string) =>
    request<{ deleted: boolean; entries: GlossaryEntry[] }>("DELETE", "/api/glossary", {
      project_dir,
      source_term,
    }),
  scanGlossaryOffline: (project_dir: string) =>
    request<{ candidates: number; added: number; skipped_existing: number; entries: GlossaryEntry[] }>(
      "POST",
      "/api/glossary/scan-offline",
      { project_dir }
    ),
  scanGlossaryAi: (project_dir: string, profile_id?: string) =>
    request<JobSnapshot>("POST", "/api/glossary/scan-ai", { project_dir, profile_id }),

  runMtl: (payload: { project_dir: string; workers: number; limit: number; retranslate: boolean }) =>
    request<JobSnapshot>("POST", "/api/mtl/run", payload),
  aiDryRun: (payload: {
    project_dir: string;
    profile_id?: string;
    context_file?: string;
    batch_size: number;
    include_flagged: boolean;
  }) => request<DryRunResult>("POST", "/api/ai/dry-run", payload),
  runAiEdit: (payload: {
    project_dir: string;
    profile_id?: string;
    context_file?: string;
    batch_size: number;
    include_flagged: boolean;
    workers?: number;
    request_delay?: number;
  }) => request<JobSnapshot>("POST", "/api/ai/run", payload),
  restoreRevision: (project_dir: string, revision_id: number) =>
    request<{ revision_id: number; restored_units: number }>("POST", "/api/revisions/restore", {
      project_dir,
      revision_id,
    }),
  getMcpConfig: (project_dir: string) =>
    request<Record<string, unknown>>("GET", `/api/mcp-config?project_dir=${encodeURIComponent(project_dir)}`),

  deployStage: (payload: {
    project_dir: string;
    enable_word_wrap: boolean;
    online_fallback: boolean;
    compile_fallback: boolean;
  }) => request<Record<string, unknown>>("POST", "/api/deploy/stage", payload),
  deployApply: (payload: {
    project_dir: string;
    enable_word_wrap: boolean;
    online_fallback: boolean;
    compile_fallback: boolean;
  }) => request<Record<string, unknown>>("POST", "/api/deploy/apply", payload),
  deployRestore: (project_dir: string) =>
    request<Record<string, unknown>>("POST", "/api/deploy/restore", { project_dir }),
  deployExportZip: (payload: {
    project_dir: string;
    out_path?: string;
    enable_word_wrap: boolean;
    online_fallback: boolean;
    compile_fallback: boolean;
  }) => request<{ zip_path: string; size_bytes: number; stage: Record<string, unknown> }>(
    "POST",
    "/api/deploy/export-zip",
    payload
  ),
  syncRuntime: (project_dir: string) =>
    request<{ added_units: number; added_occurrences: number; imported_mtl: number; flagged: number }>(
      "POST",
      "/api/deploy/sync-runtime",
      { project_dir }
    ),
  toggleBridge: (project_dir: string) =>
    request<{ running: boolean; url: string }>("POST", "/api/deploy/bridge/toggle", { project_dir }),

  getCurrentJob: () => request<JobSnapshot>("GET", "/api/jobs/current"),
  pauseJob: () => request<JobSnapshot>("POST", "/api/jobs/pause"),
  cancelJob: () => request<JobSnapshot>("POST", "/api/jobs/cancel"),
};
