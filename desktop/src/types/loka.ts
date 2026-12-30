export type ThemeMode = "light" | "dark";
export type TabId = "project" | "translations" | "glossary" | "assets" | "ai" | "deploy";
export type UnitStatus =
  | "pending"
  | "mtl_done"
  | "ai_reviewed"
  | "manual_edited"
  | "flagged"
  | "failed";

export interface LlmProfile {
  id: string;
  name: string;
  provider: string;
  model: string;
  base_url: string;
  api_key: string;
}

export interface RunPrefs {
  batch_size: number;
  include_flagged: boolean;
  ai_workers: number;
  ai_delay_sec: number;
  mtl_workers: number;
  mtl_limit: number;
}

export interface ProviderOption {
  label: string;
  key: string;
}

export interface ProviderPreset {
  label: string;
  wire_format: string;
  default_base_url: string;
  env_var: string;
  default_model: string;
}

export interface AppSettings {
  theme: ThemeMode;
  recent_projects: string[];
  llm_profiles: LlmProfile[];
  active_profile_id: string;
  run_prefs: RunPrefs;
  provider_options: ProviderOption[];
  provider_presets: Record<string, ProviderPreset>;
}

export interface DetectionResult {
  engine_id: string;
  display_name: string;
  game_dir: string;
  supported: boolean;
  mode: string;
  details: Record<string, unknown>;
}

export interface ProjectInfo {
  id: number;
  name: string;
  game_path: string;
  engine_type: string;
  source_lang: string;
  target_lang: string;
  mode: string;
  created_at: string;
  updated_at: string;
}

export interface ProjectStats {
  unique_units: number;
  occurrences: number;
  glossary_entries: number;
  revisions: number;
  by_status: Record<string, number>;
}

export interface ContextFileItem {
  context_file: string;
  occurrence_count: number;
}

export interface RevisionItem {
  id: number;
  project_id: number;
  label: string;
  unit_count: number;
  created_at: string;
}

export interface BackupSummary {
  has_backup: boolean;
  patch_installed: boolean;
  backed_up_files: number;
  added_files: number;
}

export interface ProjectState {
  project_dir: string;
  project: ProjectInfo;
  stats: ProjectStats;
  context_files: ContextFileItem[];
  revisions: RevisionItem[];
  has_backup: boolean;
  patch_installed?: boolean;
  backup_summary?: BackupSummary;
  overrides_count?: number;
  overrides_dir?: string;
  bridge_running: boolean;
  bridge_url: string;
}

export interface TranslationUnit {
  id: number;
  project_id: number;
  source_text: string;
  mtl_text: string;
  ai_text: string;
  final_text: string;
  status: UnitStatus;
  error_note: string;
  tags: string[];
  updated_at: string;
}

export interface UnitsResponse {
  units: TranslationUnit[];
  total_matching: number;
  total_project: number;
  limit: number;
  offset: number;
}

export interface GlossaryEntry {
  id: number;
  source_term: string;
  target_term: string;
  category: string;
  pronoun: string;
  notes: string;
}

export type JobStatus =
  | "idle"
  | "running"
  | "paused"
  | "cancelling"
  | "done"
  | "cancelled"
  | "stopped"
  | "failed";

export interface JobSnapshot {
  id: string;
  kind: string;
  label: string;
  status: JobStatus;
  done: number;
  total: number;
  percent: number;
  elapsed_sec?: number;
  eta_sec?: number | null;
  logs: string[];
  summary: Record<string, unknown> | null;
  error: string;
  seq: number;
}

export interface DryRunResult {
  dry_run: boolean;
  eligible_units: number;
  chunks: number;
  first_chunk_glossary: number;
  prompt_preview: { system: string; user: string } | null;
}

export type UiImageScanStatus = "has_text" | "no_text" | "unscanned";
export type UiImageReviewStatus = "" | "queued" | "done" | "skip";
export type OverlayBgMode = "auto" | "blend" | "solid" | "transparent" | "none";

export interface EraseStroke {
  mode: "erase" | "restore";
  size: number;
  points: Array<[number, number]>;
}

export interface OverlayLayerState {
  hide_base: boolean;
  erase_strokes: EraseStroke[];
  canvas_scale?: number;
  pad_x?: number;
  pad_y?: number;
}

export interface UiImageItem {
  relative_path: string;
  folder: string;
  filename: string;
  size_bytes: number;
  encrypted: boolean;
  has_override: boolean;
  override_path: string;
  has_draft: boolean;
  has_regions: boolean;
  review_status: UiImageReviewStatus;
  scan_status: UiImageScanStatus;
  scan_category: string;
  detected_text: string[];
}

export interface UiImagesResponse {
  total: number;
  offset: number;
  limit: number;
  overrides_dir: string;
  inspect_dir: string;
  folders: string[];
  counts: {
    all: number;
    has_text: number;
    no_text: number;
    queued: number;
    draft: number;
    done: number;
    skipped: number;
    overridden: number;
    unscanned: number;
  };
  items: UiImageItem[];
}

export interface OverlayRegion {
  id: string;
  kind?: "text" | "erase";
  source_text: string;
  translated_text: string;
  box: [number, number, number, number];
  align: "left" | "center" | "right";
  text_color: string;
  bg_color: string;
  outline_color: string;
  bg_mode?: OverlayBgMode;
  font_size?: number;
  outline_width?: number;
}

export interface AiImageEditResult {
  relative_path: string;
  mode: "native" | "overlay";
  draft_path: string;
  width: number;
  height: number;
  regions: OverlayRegion[];
  model_used: string;
}

export interface McpHarnessInfo {
  id: string;
  name: string;
  detected: boolean;
  mcp_path: string;
  mcp_installed: boolean;
  mcp_format: "json" | "toml" | "yaml";
  skill_path: string;
  skill_installed: boolean;
  note: string;
}

export interface McpHarnessInstallResult {
  id: string;
  name: string;
  mcp_installed: boolean;
  skill_installed: boolean;
  mcp_path: string;
  skill_path: string;
  error: string;
}

export const SOURCE_LANGUAGES: ReadonlyArray<{ label: string; code: string }> = [
  { label: "Japanese (ja)", code: "ja" },
  { label: "Chinese Simplified (zh-CN)", code: "zh-CN" },
  { label: "Chinese Traditional (zh-TW)", code: "zh-TW" },
  { label: "Korean (ko)", code: "ko" },
  { label: "English (en)", code: "en" },
  { label: "Indonesian (id)", code: "id" },
  { label: "Auto-detect (auto)", code: "auto" },
];

export const TARGET_LANGUAGES: ReadonlyArray<{ label: string; code: string }> = [
  { label: "English (en)", code: "en" },
  { label: "Indonesian (id)", code: "id" },
  { label: "Japanese (ja)", code: "ja" },
  { label: "Chinese Simplified (zh-CN)", code: "zh-CN" },
  { label: "Korean (ko)", code: "ko" },
];

export const STATUS_LABELS: Record<UnitStatus, string> = {
  pending: "Untranslated",
  mtl_done: "Google Translate",
  ai_reviewed: "AI edited",
  manual_edited: "Manual edit",
  flagged: "Needs review",
  failed: "Failed",
};

export function formatStatus(status: string): string {
  return STATUS_LABELS[status as UnitStatus] ?? status;
}
