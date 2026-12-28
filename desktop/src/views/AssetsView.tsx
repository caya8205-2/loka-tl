import { useCallback, useEffect, useRef, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  Add01Icon,
  AiImageIcon,
  AlertCircleIcon,
  ArrowLeft01Icon,
  ArrowRight01Icon,
  Cancel01Icon,
  CheckmarkCircle02Icon,
  Delete02Icon,
  FolderOpenIcon,
  Image02Icon,
  ImageDownloadIcon,
  ImageUploadIcon,
  RefreshIcon,
  Search01Icon,
  SlidersHorizontalIcon,
  TextSquareIcon,
  Tick02Icon,
} from "@hugeicons/core-free-icons";
import { api, getAssetPreviewUrl, pickImageFile } from "../api/client";
import { ConfirmModal } from "../components/ConfirmModal";
import { ImageRegionEditor } from "../components/ImageRegionEditor";
import { LlmProfilesModal } from "../components/LlmProfilesModal";
import { NumberInput } from "../components/NumberInput";
import { SelectDropdown } from "../components/SelectDropdown";
import { StatusBanner } from "../components/StatusBanner";
import type {
  AppSettings,
  JobSnapshot,
  LlmProfile,
  OverlayBgMode,
  OverlayRegion,
  ProjectState,
  UiImageItem,
  UiImageReviewStatus,
  UiImagesResponse,
} from "../types/loka";

interface AssetsViewProps {
  projectState: ProjectState | null;
  settings: AppSettings;
  job: JobSnapshot;
  refreshToken: number;
  onSettingsUpdated: (next: AppSettings) => void;
  onJobStarted: (snap: JobSnapshot) => void;
  onDataChanged: () => void;
}

type FilterMode =
  | "all"
  | "unscanned"
  | "skipped"
  | "has_text"
  | "draft"
  | "done"
  | "applied";
type PreviewMode = "original" | "override" | "draft" | "compare" | "editor";
type ViewMode = "gallery" | "detail";

const PAGE_SIZE = 60;

function isHasText(item: UiImageItem): boolean {
  return (
    (item.scan_status === "has_text" || item.review_status === "queued") &&
    item.review_status !== "skip" &&
    item.review_status !== "done" &&
    !item.has_draft &&
    !item.has_override
  );
}

function isHasTextAiLocked(item: UiImageItem): boolean {
  return isHasText(item) && item.review_status !== "queued";
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function makeManualRegion(box: [number, number, number, number], index: number): OverlayRegion {
  return {
    id: `m-${Date.now().toString(36)}-${index}-${Math.random().toString(36).slice(2, 6)}`,
    source_text: "",
    translated_text: "",
    box,
    align: "center",
    text_color: "#ffffff",
    bg_color: "",
    outline_color: "",
    bg_mode: "auto",
    font_size: 0,
    outline_width: -1,
  };
}

export function AssetsView({
  projectState,
  settings,
  job,
  refreshToken,
  onSettingsUpdated,
  onJobStarted,
  onDataChanged,
}: AssetsViewProps) {
  const [data, setData] = useState<UiImagesResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [subdir, setSubdir] = useState("");
  const [filterMode, setFilterMode] = useState<FilterMode>("all");
  const [offset, setOffset] = useState(0);

  const [viewMode, setViewMode] = useState<ViewMode>("gallery");
  const [selectedPath, setSelectedPath] = useState("");
  const [previewMode, setPreviewMode] = useState<PreviewMode>("original");
  const [cacheBust, setCacheBust] = useState(1);

  const [checkedPaths, setCheckedPaths] = useState<Set<string>>(() => new Set());
  const [aiMode, setAiMode] = useState<"native" | "overlay">("overlay");
  const [profileId, setProfileId] = useState(settings.active_profile_id);
  const [modelOverride, setModelOverride] = useState("");
  const [instruction, setInstruction] = useState("");
  const [rescanAll, setRescanAll] = useState(false);
  const [scanWorkers, setScanWorkers] = useState(2);
  const [scanDelaySec, setScanDelaySec] = useState(0);
  const [scanModalPaths, setScanModalPaths] = useState<string[] | null>(null);

  const [regionsByPath, setRegionsByPath] = useState<Record<string, OverlayRegion[]>>({});
  const [selectedRegionId, setSelectedRegionId] = useState("");
  const [drawMode, setDrawMode] = useState(false);
  const [editorBase, setEditorBase] = useState<"original" | "override">("original");
  const loadedRegionsRef = useRef<Set<string>>(new Set());
  const lastSelectedPathRef = useRef("");

  const [busyAction, setBusyAction] = useState("");
  const [banner, setBanner] = useState<{ msg: string; tone: "info" | "ok" | "error" } | null>(null);
  const [confirmRemoveOpen, setConfirmRemoveOpen] = useState(false);
  const [profilesModalOpen, setProfilesModalOpen] = useState(false);
  const [batchModalPaths, setBatchModalPaths] = useState<string[] | null>(null);
  const requestSeqRef = useRef(0);

  const selectedProfile =
    settings.llm_profiles.find((p) => p.id === profileId) ?? settings.llm_profiles[0];
  const selectedPreset = selectedProfile ? settings.provider_presets[selectedProfile.provider] : undefined;
  const selectedProviderLabel =
    settings.provider_options.find((o) => o.key === selectedProfile?.provider)?.label ??
    selectedProfile?.provider ??
    "";
  const effectiveModelLabel = modelOverride.trim() || selectedProfile?.model || selectedProfile?.name || "no model";

  const projectDir = projectState?.project_dir ?? "";
  const isJobActive =
    job.status === "running" || job.status === "paused" || job.status === "cancelling";
  const isScanningAssets = job.kind === "assets_scan" && isJobActive;
  const isBatchEditing = job.kind === "assets_edit" && isJobActive;

  useEffect(() => {
    setProfileId(settings.active_profile_id);
  }, [settings.active_profile_id]);

  useEffect(() => {
    setCheckedPaths(new Set());
    setRegionsByPath({});
    loadedRegionsRef.current = new Set();
    setSelectedRegionId("");
    setViewMode("gallery");
  }, [projectDir]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(search);
      setOffset(0);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [search]);

  const loadImages = useCallback(async () => {
    if (!projectDir) {
      setData(null);
      return;
    }
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setLoadError("");
    try {
      const res = await api.listUiImages({
        project_dir: projectDir,
        subdir: subdir || undefined,
        search: debouncedSearch || undefined,
        filter: filterMode,
        limit: PAGE_SIZE,
        offset,
      });
      if (seq !== requestSeqRef.current) return;
      setData(res);
      setSelectedPath((prev) => {
        if (prev && res.items.some((x) => x.relative_path === prev)) {
          return prev;
        }
        return res.items[0]?.relative_path ?? "";
      });
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      setLoadError(err instanceof Error ? err.message : String(err));
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, [projectDir, subdir, debouncedSearch, filterMode, offset]);

  useEffect(() => {
    loadImages();
  }, [loadImages, refreshToken]);

  const items = data?.items ?? [];
  const selectedIndex = items.findIndex((x) => x.relative_path === selectedPath);
  const selectedItem: UiImageItem | null = selectedIndex >= 0 ? items[selectedIndex] : null;

  // Auto-pick initial preview mode only when switching to a different image.
  useEffect(() => {
    if (!selectedItem) {
      lastSelectedPathRef.current = "";
      return;
    }
    if (lastSelectedPathRef.current === selectedItem.relative_path) {
      return;
    }
    lastSelectedPathRef.current = selectedItem.relative_path;
    setEditorBase("original");
    setDrawMode(false);
    if (selectedItem.has_draft) {
      setPreviewMode("draft");
    } else if (selectedItem.has_override) {
      setPreviewMode("override");
    } else {
      setPreviewMode("original");
    }
  }, [selectedItem]);

  // Escape closes modals first, or returns from detail view to the full-width gallery.
  useEffect(() => {
    if ((batchModalPaths || scanModalPaths !== null) && !profilesModalOpen) {
      const onKey = (ev: KeyboardEvent) => {
        if (ev.key === "Escape") {
          setBatchModalPaths(null);
          setScanModalPaths(null);
        }
      };
      window.addEventListener("keydown", onKey);
      return () => window.removeEventListener("keydown", onKey);
    }
    if (viewMode !== "detail" || confirmRemoveOpen || profilesModalOpen) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        setViewMode("gallery");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [viewMode, confirmRemoveOpen, profilesModalOpen, batchModalPaths, scanModalPaths]);

  // Load persisted overlay regions lazily once per selected image.
  useEffect(() => {
    if (!projectDir || !selectedItem) return;
    const rel = selectedItem.relative_path;
    if ((!selectedItem.has_regions && !selectedItem.has_draft) || loadedRegionsRef.current.has(rel)) {
      return;
    }
    loadedRegionsRef.current.add(rel);
    api
      .getUiRegions(projectDir, rel)
      .then((res) => {
        setRegionsByPath((prev) => (prev[rel] !== undefined ? prev : { ...prev, [rel]: res.regions }));
        if (res.regions.length > 0) {
          setSelectedRegionId((cur) => cur || res.regions[0].id);
        }
      })
      .catch(() => {
        loadedRegionsRef.current.delete(rel);
      });
  }, [projectDir, selectedItem?.relative_path, selectedItem?.has_regions, selectedItem?.has_draft]);

  const handleSaveProfiles = async (profiles: LlmProfile[], activeId: string) => {
    const updated = await api.saveLlmProfiles(profiles, activeId);
    onSettingsUpdated(updated);
    setProfileId(updated.active_profile_id);
  };

  const openDetail = (rel: string) => {
    setSelectedPath(rel);
    setViewMode("detail");
  };

  const stepImage = (delta: -1 | 1) => {
    if (items.length === 0) return;
    const nextIdx = selectedIndex + delta;
    if (nextIdx >= 0 && nextIdx < items.length) {
      setSelectedPath(items[nextIdx].relative_path);
    }
  };

  const toggleChecked = (rel: string) => {
    setCheckedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(rel)) next.delete(rel);
      else next.add(rel);
      return next;
    });
  };

  const handleSelectPage = () => {
    setCheckedPaths((prev) => {
      const next = new Set(prev);
      for (const item of items) next.add(item.relative_path);
      return next;
    });
  };

  const handleClearSelection = () => setCheckedPaths(new Set());

  const applyReviewStatus = async (paths: string[], status: UiImageReviewStatus, label: string) => {
    if (!projectDir || paths.length === 0) return;
    setBusyAction("review");
    setBanner(null);
    try {
      await api.setUiImagesReview(projectDir, paths, status);
      setCheckedPaths((prev) => {
        if (prev.size === 0) return prev;
        let changed = false;
        const next = new Set(prev);
        for (const p of paths) {
          if (next.delete(p)) changed = true;
        }
        return changed ? next : prev;
      });
      await loadImages();
      setBanner({
        msg:
          status === ""
            ? `Cleared mark on ${paths.length} image(s).`
            : `Marked ${paths.length} image(s) as ${label}.`,
        tone: "ok",
      });
    } catch (err) {
      setBanner({
        msg: `Update failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const openScanModal = (onlyPaths?: string[]) => {
    setScanModalPaths(onlyPaths && onlyPaths.length > 0 ? onlyPaths : []);
  };

  const handleScanText = async (onlyPaths?: string[]) => {
    if (!projectDir) return;
    const hasSelection = Boolean(onlyPaths && onlyPaths.length > 0);
    setScanModalPaths(null);
    setBanner(null);
    try {
      const snap = await api.scanUiImages({
        project_dir: projectDir,
        profile_id: selectedProfile?.id || profileId || undefined,
        model_override: modelOverride.trim() || undefined,
        subdir: hasSelection ? undefined : subdir || undefined,
        relative_paths: hasSelection ? onlyPaths : undefined,
        rescan: rescanAll || hasSelection,
        workers: scanWorkers,
        request_delay: scanDelaySec,
      });
      onJobStarted(snap);
      setBanner({
        msg: hasSelection
          ? `Scanning ${onlyPaths!.length} selected image(s) (parallel=${scanWorkers}, delay=${scanDelaySec}s).`
          : `Started scanning UI images for text (parallel=${scanWorkers}, delay=${scanDelaySec}s).`,
        tone: "info",
      });
    } catch (err) {
      setBanner({
        msg: `Scan failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    }
  };

  const openBatchModal = (paths: string[]) => {
    if (paths.length === 0) return;
    setBatchModalPaths(paths);
  };

  const handleBatchAiEdit = async (paths: string[]) => {
    if (!projectDir || paths.length === 0) return;
    setBatchModalPaths(null);
    setBanner(null);
    try {
      const snap = await api.aiEditUiImagesBatch({
        project_dir: projectDir,
        relative_paths: paths,
        mode: aiMode,
        profile_id: selectedProfile?.id || profileId || undefined,
        model_override: modelOverride.trim() || undefined,
        instruction: instruction.trim() || undefined,
        workers: 1,
      });
      onJobStarted(snap);
      setBanner({
        msg: `Started batch ${aiMode === "native" ? "Native Image Edit" : "Vision Overlay"} using ${effectiveModelLabel} for ${paths.length} image(s).`,
        tone: "info",
      });
    } catch (err) {
      setBanner({
        msg: `Batch edit failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    }
  };

  const handleBatchEditHasText = async () => {
    if (!projectDir) return;
    setBusyAction("load_queue");
    setBanner(null);
    try {
      const res = await api.listUiImages({
        project_dir: projectDir,
        filter: "has_text",
        limit: 500,
        offset: 0,
      });
      const paths = res.items.map((x) => x.relative_path);
      if (paths.length === 0) {
        setBanner({ msg: "No images are marked as Has text yet.", tone: "info" });
        return;
      }
      openBatchModal(paths);
    } catch (err) {
      setBanner({
        msg: `Could not load queue: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleExtractBatch = async () => {
    if (!projectDir || items.length === 0) return;
    setBusyAction("extract_batch");
    setBanner(null);
    try {
      const targets = checkedPaths.size > 0 ? Array.from(checkedPaths) : items.map((x) => x.relative_path);
      const res = await api.extractUiImages({ project_dir: projectDir, relative_paths: targets });
      setBanner({ msg: `Extracted ${res.extracted_count} PNG file(s) to ${res.inspect_dir}`, tone: "ok" });
    } catch (err) {
      setBanner({
        msg: `Extract failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleExtractOne = async (item: UiImageItem) => {
    setBusyAction("extract_one");
    setBanner(null);
    try {
      const res = await api.extractUiImages({
        project_dir: projectDir,
        relative_paths: [item.relative_path],
      });
      const outPath = res.files[0]?.inspect_path ?? res.inspect_dir;
      setBanner({ msg: `Extracted decrypted PNG to ${outPath}`, tone: "ok" });
    } catch (err) {
      setBanner({
        msg: `Extract failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleOpenFolder = async (kind: "inspect" | "overrides") => {
    try {
      await api.openAssetsFolder(projectDir, kind);
    } catch (err) {
      setBanner({
        msg: `Could not open folder: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    }
  };

  const handleReplaceOne = async (item: UiImageItem) => {
    setBanner(null);
    try {
      const chosen = await pickImageFile(data?.inspect_dir || "");
      if (!chosen) return;
      setBusyAction("replace");
      const res = await api.replaceUiImage(projectDir, item.relative_path, chosen);
      await loadImages();
      setPreviewMode("override");
      setCacheBust((n) => n + 1);
      setBanner({
        msg: res.encrypted
          ? `Saved as applied (re-encrypted): ${res.relative_path}`
          : `Saved as applied: ${res.relative_path}`,
        tone: "ok",
      });
      onDataChanged();
    } catch (err) {
      setBanner({
        msg: `Replace failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleRemoveOverride = async () => {
    if (!selectedItem) return;
    setConfirmRemoveOpen(false);
    setBusyAction("remove");
    setBanner(null);
    try {
      await api.removeUiOverride(projectDir, selectedItem.relative_path);
      await loadImages();
      setPreviewMode(selectedItem.has_draft ? "draft" : "original");
      setCacheBust((n) => n + 1);
      setBanner({ msg: `Removed applied image for ${selectedItem.filename}.`, tone: "ok" });
      onDataChanged();
    } catch (err) {
      setBanner({
        msg: `Remove failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleAiEdit = async () => {
    if (!selectedItem) return;
    setBusyAction("ai_edit");
    setBanner(null);
    try {
      const res = await api.aiEditUiImage({
        project_dir: projectDir,
        relative_path: selectedItem.relative_path,
        mode: aiMode,
        profile_id: profileId || undefined,
        model_override: modelOverride.trim() || undefined,
        instruction: instruction.trim() || undefined,
        use_override: false,
      });
      loadedRegionsRef.current.add(selectedItem.relative_path);
      setRegionsByPath((prev) => ({
        ...prev,
        [selectedItem.relative_path]: res.regions ?? [],
      }));
      if (res.regions && res.regions.length > 0) {
        setSelectedRegionId(res.regions[0].id);
      }
      await loadImages();
      setPreviewMode("draft");
      setCacheBust((n) => n + 1);
      setBanner({
        msg:
          res.mode === "overlay"
            ? `Draft created with ${res.regions.length} text region(s) using ${res.model_used}.`
            : `Draft created using ${res.model_used} (${res.width}x${res.height}).`,
        tone: "ok",
      });
    } catch (err) {
      setBanner({
        msg: `AI edit failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleRenderOverlay = async () => {
    if (!selectedItem) return;
    const regions = regionsByPath[selectedItem.relative_path] ?? [];
    setBusyAction("rerender");
    setBanner(null);
    try {
      const res = await api.renderUiOverlay({
        project_dir: projectDir,
        relative_path: selectedItem.relative_path,
        regions,
        use_override: editorBase === "override" && selectedItem.has_override,
      });
      loadedRegionsRef.current.add(selectedItem.relative_path);
      setRegionsByPath((prev) => ({
        ...prev,
        [selectedItem.relative_path]: res.regions,
      }));
      await loadImages();
      setPreviewMode("draft");
      setCacheBust((n) => n + 1);
      setBanner({
        msg: "Draft rendered locally (0 API calls). Switch to Manual editor to adjust, or save as applied.",
        tone: "ok",
      });
    } catch (err) {
      setBanner({
        msg: `Render failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleAcceptDraft = async () => {
    if (!selectedItem) return;
    setBusyAction("accept_draft");
    setBanner(null);
    try {
      const res = await api.acceptUiDraft(projectDir, selectedItem.relative_path);
      await loadImages();
      setPreviewMode("override");
      setCacheBust((n) => n + 1);
      setBanner({
        msg: res.encrypted
          ? `Saved draft as applied (encrypted): ${selectedItem.filename}`
          : `Saved draft as applied: ${selectedItem.filename}`,
        tone: "ok",
      });
      onDataChanged();
    } catch (err) {
      setBanner({
        msg: `Save draft failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const handleDiscardDraft = async () => {
    if (!selectedItem) return;
    setBusyAction("discard_draft");
    setBanner(null);
    try {
      await api.discardUiDraft(projectDir, selectedItem.relative_path, true);
      loadedRegionsRef.current.delete(selectedItem.relative_path);
      setRegionsByPath((prev) => {
        const next = { ...prev };
        delete next[selectedItem.relative_path];
        return next;
      });
      setSelectedRegionId("");
      await loadImages();
      setPreviewMode(selectedItem.has_override ? "override" : "original");
      setCacheBust((n) => n + 1);
      setBanner({ msg: `Discarded draft for ${selectedItem.filename}.`, tone: "info" });
    } catch (err) {
      setBanner({
        msg: `Discard failed: ${err instanceof Error ? err.message : String(err)}`,
        tone: "error",
      });
    } finally {
      setBusyAction("");
    }
  };

  const setRegionsForSelected = (next: OverlayRegion[]) => {
    if (!selectedItem) return;
    loadedRegionsRef.current.add(selectedItem.relative_path);
    setRegionsByPath((prev) => ({
      ...prev,
      [selectedItem.relative_path]: next,
    }));
  };

  const addRegion = (box: [number, number, number, number]) => {
    if (!selectedItem) return;
    const current = regionsByPath[selectedItem.relative_path] ?? [];
    const created = makeManualRegion(box, current.length + 1);
    setRegionsForSelected([...current, created]);
    setSelectedRegionId(created.id);
    setDrawMode(false);
  };

  const updateRegion = (idx: number, patch: Partial<OverlayRegion>) => {
    if (!selectedItem) return;
    const list = [...(regionsByPath[selectedItem.relative_path] ?? [])];
    if (!list[idx]) return;
    list[idx] = { ...list[idx], ...patch };
    setRegionsForSelected(list);
  };

  const deleteRegion = (idx: number) => {
    if (!selectedItem) return;
    const list = regionsByPath[selectedItem.relative_path] ?? [];
    const removed = list[idx];
    const next = list.filter((_, i) => i !== idx);
    setRegionsForSelected(next);
    if (removed && selectedRegionId === removed.id) {
      setSelectedRegionId(next[0]?.id ?? "");
    }
  };

  if (!projectState) {
    return (
      <div className="flex h-full w-full items-center justify-center p-6">
        <div className="loka-card max-w-md p-6 text-center">
          <h2 className="text-[16px] font-semibold text-[var(--ink)]">No project loaded</h2>
          <p className="mt-1.5 text-[13px] text-[var(--body)]">
            Open a project in the Project tab to scan, triage, extract, or edit UI images manually or with AI.
          </p>
        </div>
      </div>
    );
  }

  const counts = data?.counts ?? {
    all: 0,
    has_text: 0,
    no_text: 0,
    queued: 0,
    draft: 0,
    done: 0,
    skipped: 0,
    overridden: 0,
    unscanned: 0,
  };
  const total = data?.total ?? 0;
  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(total, offset + items.length);
  const selectedRegions = selectedItem ? regionsByPath[selectedItem.relative_path] ?? [] : [];
  const checkedList = Array.from(checkedPaths);

  const filterChips: ReadonlyArray<{ id: FilterMode; label: string; count: number }> = [
    { id: "all", label: "All", count: counts.all },
    { id: "unscanned", label: "Unscanned", count: counts.unscanned },
    { id: "skipped", label: "Skipped", count: counts.skipped },
    { id: "has_text", label: "Has text", count: counts.has_text },
    { id: "draft", label: "Draft", count: counts.draft },
    { id: "done", label: "Done", count: counts.done },
    { id: "applied", label: "Applied", count: counts.overridden },
  ];

  const compareRightSource: "draft" | "override" | null = selectedItem?.has_draft
    ? "draft"
    : selectedItem?.has_override
      ? "override"
      : null;

  const effectivePreviewMode: PreviewMode = (() => {
    if (!selectedItem) return "original";
    if (previewMode === "draft" && !selectedItem.has_draft) {
      return selectedItem.has_override ? "override" : "original";
    }
    if (previewMode === "override" && !selectedItem.has_override) {
      return selectedItem.has_draft ? "draft" : "original";
    }
    if (previewMode === "compare" && !compareRightSource) {
      return "original";
    }
    return previewMode;
  })();

  // FULL-WIDTH DETAIL / EDITOR VIEW (replaces cramped split pane on 768p screens)
  if (viewMode === "detail" && selectedItem) {
    return (
      <div className="flex h-full min-h-0 w-full flex-col gap-2.5 overflow-hidden p-3 sm:p-4">
        {/* Compact single-row detail header */}
        <div className="loka-card flex shrink-0 flex-wrap items-center justify-between gap-2 px-3 py-2">
          <div className="flex min-w-0 items-center gap-2">
            <button
              type="button"
              onClick={() => setViewMode("gallery")}
              className="loka-btn h-8 shrink-0 px-2.5 text-[12px]"
            >
              <HugeiconsIcon icon={ArrowLeft01Icon} size={14} strokeWidth={1.9} />
              <span>Gallery</span>
            </button>
            <div className="flex items-center gap-1">
              <button
                type="button"
                disabled={selectedIndex <= 0}
                onClick={() => stepImage(-1)}
                aria-label="Previous image"
                className="loka-btn h-8 w-8 px-0"
              >
                <HugeiconsIcon icon={ArrowLeft01Icon} size={14} strokeWidth={1.9} />
              </button>
              <span className="px-1 font-mono-ui text-[11px] tabular-nums text-[var(--muted)]">
                {selectedIndex + 1}/{items.length}
              </span>
              <button
                type="button"
                disabled={selectedIndex < 0 || selectedIndex >= items.length - 1}
                onClick={() => stepImage(1)}
                aria-label="Next image"
                className="loka-btn h-8 w-8 px-0"
              >
                <HugeiconsIcon icon={ArrowRight01Icon} size={14} strokeWidth={1.9} />
              </button>
            </div>
            <div className="min-w-0 pl-1">
              <div
                className="max-w-[320px] truncate font-mono-ui text-[12px] font-semibold text-[var(--ink)]"
                title={selectedItem.relative_path}
              >
                {selectedItem.relative_path}
              </div>
              <div className="flex items-center gap-1.5 text-[10.5px] text-[var(--muted)]">
                <span>{formatBytes(selectedItem.size_bytes)}</span>
                {selectedItem.encrypted && <span>| Encrypted</span>}
                {selectedItem.scan_category && <span>| {selectedItem.scan_category}</span>}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={
                Boolean(busyAction) ||
                selectedItem.has_draft ||
                selectedItem.has_override ||
                selectedItem.review_status === "done" ||
                isHasTextAiLocked(selectedItem)
              }
              aria-pressed={isHasText(selectedItem)}
              title={
                selectedItem.has_draft || selectedItem.has_override || selectedItem.review_status === "done"
                  ? "Already edited or marked Done"
                  : isHasTextAiLocked(selectedItem)
                    ? "Detected by AI scan (use X to Skip)"
                    : selectedItem.review_status === "queued"
                      ? "Remove Has text mark"
                      : "Mark Has text"
              }
              onClick={() =>
                applyReviewStatus(
                  [selectedItem.relative_path],
                  selectedItem.review_status === "queued" ? "" : "queued",
                  "Has text"
                )
              }
              className={`loka-btn h-8 px-2.5 text-[12px] ${
                isHasText(selectedItem)
                  ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--ink)]"
                  : ""
              }`}
            >
              <HugeiconsIcon icon={AlertCircleIcon} size={13} strokeWidth={2} />
              <span>Has text</span>
            </button>
            <button
              type="button"
              disabled={Boolean(busyAction)}
              aria-pressed={selectedItem.review_status === "done"}
              onClick={() =>
                applyReviewStatus(
                  [selectedItem.relative_path],
                  selectedItem.review_status === "done" ? "" : "done",
                  "Done"
                )
              }
              className={`loka-btn h-8 px-2.5 text-[12px] ${
                selectedItem.review_status === "done"
                  ? "border-[var(--pill-ai-fg)] bg-[var(--pill-ai-bg)] text-[var(--pill-ai-fg)]"
                  : ""
              }`}
            >
              <HugeiconsIcon icon={Tick02Icon} size={13} strokeWidth={2.2} />
              <span>Done</span>
            </button>
            <button
              type="button"
              disabled={Boolean(busyAction)}
              aria-pressed={selectedItem.review_status === "skip"}
              onClick={() =>
                applyReviewStatus(
                  [selectedItem.relative_path],
                  selectedItem.review_status === "skip" ? "" : "skip",
                  "Skipped"
                )
              }
              className={`loka-btn h-8 px-2.5 text-[12px] ${
                selectedItem.review_status === "skip"
                  ? "border-[var(--hairline-strong)] bg-[var(--surface-strong)] text-[var(--ink)]"
                  : ""
              }`}
            >
              <HugeiconsIcon icon={Cancel01Icon} size={13} strokeWidth={2} />
              <span>Skip</span>
            </button>
            <button
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => handleExtractOne(selectedItem)}
              className="loka-btn h-8 px-2.5 text-[12px]"
            >
              <HugeiconsIcon icon={ImageDownloadIcon} size={14} strokeWidth={1.8} />
              <span>Extract PNG</span>
            </button>
            <button
              type="button"
              disabled={Boolean(busyAction)}
              onClick={() => handleReplaceOne(selectedItem)}
              className="loka-btn h-8 px-2.5 text-[12px]"
            >
              <HugeiconsIcon icon={ImageUploadIcon} size={14} strokeWidth={1.8} />
              <span>Replace</span>
            </button>
            {selectedItem.has_override && (
              <button
                type="button"
                disabled={Boolean(busyAction)}
                onClick={() => setConfirmRemoveOpen(true)}
                className="loka-btn loka-btn-danger h-8 px-2.5 text-[12px]"
              >
                <HugeiconsIcon icon={Delete02Icon} size={14} strokeWidth={1.8} />
                <span>Remove</span>
              </button>
            )}
          </div>
        </div>

        {banner && (
          <div className="shrink-0">
            <StatusBanner message={banner.msg} tone={banner.tone} onDismiss={() => setBanner(null)} />
          </div>
        )}

        {/* Spacious full-height editor + right inspector */}
        <div className="flex min-h-0 flex-1 flex-col gap-3 lg:flex-row">
          {/* Left: large canvas */}
          <section className="loka-card flex min-h-0 min-w-0 flex-1 flex-col gap-2.5 p-3">
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
              <div
                role="group"
                aria-label="Preview source"
                className="inline-flex flex-wrap items-center gap-1 rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] p-0.5"
              >
                {(
                  [
                    { id: "original", label: "Original", disabled: false },
                    { id: "override", label: "Applied", disabled: !selectedItem.has_override },
                    { id: "draft", label: "Draft", disabled: !selectedItem.has_draft },
                    { id: "compare", label: "Compare", disabled: !compareRightSource },
                    { id: "editor", label: "Manual editor", disabled: false },
                  ] as const
                ).map((tab) => {
                  const active = effectivePreviewMode === tab.id;
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      disabled={tab.disabled}
                      onClick={() => setPreviewMode(tab.id)}
                      className={`h-7 cursor-pointer rounded-[8px] px-2.5 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                        active
                          ? "bg-[var(--card)] text-[var(--ink)] shadow-[var(--btn-highlight)]"
                          : "text-[var(--body)] hover:text-[var(--ink)]"
                      }`}
                    >
                      {tab.label}
                    </button>
                  );
                })}
              </div>

              {effectivePreviewMode === "editor" ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    aria-pressed={drawMode}
                    onClick={() => setDrawMode((v) => !v)}
                    className={`loka-btn h-8 px-2.5 text-[12px] ${
                      drawMode ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--ink)]" : ""
                    }`}
                  >
                    <HugeiconsIcon icon={TextSquareIcon} size={14} strokeWidth={1.8} />
                    <span>{drawMode ? "Drawing..." : "Draw box"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => addRegion([380, 200, 620, 800])}
                    className="loka-btn h-8 px-2.5 text-[12px]"
                  >
                    <HugeiconsIcon icon={Add01Icon} size={14} strokeWidth={1.9} />
                    <span>Add text box</span>
                  </button>
                  {selectedItem.has_override && (
                    <SelectDropdown
                      ariaLabel="Base image for overlay"
                      size="sm"
                      value={editorBase}
                      options={[
                        { value: "original", label: "Base: Original" },
                        { value: "override", label: "Base: Applied" },
                      ]}
                      onChange={(val) => setEditorBase(val as "original" | "override")}
                      className="w-[138px]"
                    />
                  )}
                  <button
                    type="button"
                    disabled={Boolean(busyAction) || selectedRegions.length === 0}
                    onClick={handleRenderOverlay}
                    className="loka-btn loka-btn-primary h-8 px-3.5 text-[12px]"
                  >
                    <HugeiconsIcon icon={RefreshIcon} size={13} strokeWidth={1.9} />
                    <span>{busyAction === "rerender" ? "Rendering..." : "Render preview"}</span>
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => handleOpenFolder("overrides")}
                  className="loka-btn h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={FolderOpenIcon} size={13} strokeWidth={1.8} />
                  <span>Open overrides folder</span>
                </button>
              )}
            </div>

            <div className="min-h-0 flex-1">
              {effectivePreviewMode === "editor" ? (
                <ImageRegionEditor
                  fullscreen
                  imageUrl={getAssetPreviewUrl(
                    projectDir,
                    selectedItem.relative_path,
                    editorBase === "override" && selectedItem.has_override ? "override" : "original",
                    false,
                    cacheBust
                  )}
                  alt={selectedItem.filename}
                  regions={selectedRegions}
                  selectedId={selectedRegionId}
                  drawMode={drawMode}
                  onSelect={setSelectedRegionId}
                  onChange={setRegionsForSelected}
                  onCreateRegion={addRegion}
                />
              ) : effectivePreviewMode === "compare" && compareRightSource ? (
                <div className="grid h-full min-h-[260px] grid-cols-1 gap-3 md:grid-cols-2">
                  <div className="flex min-h-0 flex-col gap-1">
                    <span className="text-[11px] font-medium text-[var(--muted)]">Original</span>
                    <div className="loka-checker flex min-h-0 flex-1 items-center justify-center overflow-hidden rounded-xl border border-[var(--hairline)] p-3">
                      <img
                        src={getAssetPreviewUrl(projectDir, selectedItem.relative_path, "original", false, cacheBust)}
                        alt="Original preview"
                        className="max-h-full max-w-full object-contain"
                      />
                    </div>
                  </div>
                  <div className="flex min-h-0 flex-col gap-1">
                    <span className="text-[11px] font-medium text-[var(--muted)]">
                      {compareRightSource === "draft" ? "Draft" : "Applied"}
                    </span>
                    <div className="loka-checker flex min-h-0 flex-1 items-center justify-center overflow-hidden rounded-xl border border-[var(--hairline)] p-3">
                      <img
                        src={getAssetPreviewUrl(projectDir, selectedItem.relative_path, compareRightSource, false, cacheBust)}
                        alt="Edited preview"
                        className="max-h-full max-w-full object-contain"
                      />
                    </div>
                  </div>
                </div>
              ) : (
                <div className="loka-checker flex h-full min-h-[260px] items-center justify-center overflow-hidden rounded-xl border border-[var(--hairline)] p-3">
                  <img
                    src={getAssetPreviewUrl(
                      projectDir,
                      selectedItem.relative_path,
                      effectivePreviewMode === "compare" ? "original" : effectivePreviewMode,
                      false,
                      cacheBust
                    )}
                    alt={selectedItem.filename}
                    className="max-h-full max-w-full object-contain"
                  />
                </div>
              )}
            </div>

            {selectedItem.detected_text.length > 0 && (
              <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-medium text-[var(--muted)]">Detected text:</span>
                {selectedItem.detected_text.map((txt, idx) => (
                  <span
                    key={`${txt}-${idx}`}
                    className="rounded-md border border-[var(--hairline)] bg-[var(--input-well)] px-2 py-0.5 font-mono-ui text-[11px] text-[var(--ink)]"
                  >
                    {txt}
                  </span>
                ))}
              </div>
            )}
          </section>

          {/* Right: scrollable controls panel (draft bar + regions + AI edit) */}
          <aside className="flex min-h-0 w-full shrink-0 flex-col gap-3 overflow-y-auto pr-0.5 lg:w-[360px]">
            {selectedItem.has_draft && (
              <div className="flex shrink-0 flex-col gap-2 rounded-xl border border-[var(--accent)] bg-[var(--accent-soft)] p-3">
                <span className="text-[12px] font-medium text-[var(--ink)]">
                  Unapplied draft ready. Save as applied to include on deploy.
                </span>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={Boolean(busyAction)}
                    onClick={handleAcceptDraft}
                    className="loka-btn loka-btn-primary h-8 flex-1 text-[12px]"
                  >
                    <HugeiconsIcon icon={CheckmarkCircle02Icon} size={14} strokeWidth={1.9} />
                    <span>Save as applied</span>
                  </button>
                  <button
                    type="button"
                    disabled={Boolean(busyAction)}
                    onClick={handleDiscardDraft}
                    className="loka-btn h-8 px-2.5 text-[12px]"
                  >
                    <HugeiconsIcon icon={Delete02Icon} size={13} strokeWidth={1.8} />
                    <span>Discard</span>
                  </button>
                </div>
              </div>
            )}

            {/* Text regions panel */}
            {(effectivePreviewMode === "editor" || selectedRegions.length > 0) && (
              <div className="loka-card flex shrink-0 flex-col gap-2.5 p-3.5">
                <div className="flex items-center justify-between border-b border-[var(--hairline)] pb-2">
                  <span className="text-[12.5px] font-semibold text-[var(--ink)]">
                    Text regions ({selectedRegions.length})
                  </span>
                  <span className="text-[10.5px] text-[var(--muted)]">0 API calls</span>
                </div>

                {selectedRegions.length === 0 ? (
                  <p className="py-2 text-[12px] leading-relaxed text-[var(--muted)]">
                    Click &quot;Add text box&quot; or toggle &quot;Draw box&quot; and drag on the image to place a label.
                  </p>
                ) : (
                  <div className="flex flex-col gap-2.5">
                    {selectedRegions.map((reg, idx) => {
                      const isSelected = reg.id === selectedRegionId;
                      const bgMode: OverlayBgMode = reg.bg_mode ?? "auto";
                      return (
                        <div
                          key={reg.id}
                          onClick={() => setSelectedRegionId(reg.id)}
                          className={`flex flex-col gap-2 rounded-xl border p-2.5 transition-colors ${
                            isSelected
                              ? "border-[var(--accent)] bg-[var(--accent-soft)]/50"
                              : "border-[var(--hairline)] bg-[var(--input-well)]"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="truncate font-mono-ui text-[11px] font-medium text-[var(--muted)]">
                              {reg.source_text || `Region ${idx + 1}`}
                            </span>
                            <button
                              type="button"
                              aria-label={`Delete region ${idx + 1}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                deleteRegion(idx);
                              }}
                              className="loka-btn loka-btn-danger h-7 px-2"
                            >
                              <HugeiconsIcon icon={Delete02Icon} size={13} strokeWidth={1.8} />
                            </button>
                          </div>

                          <input
                            type="text"
                            aria-label={`Translated text for region ${idx + 1}`}
                            placeholder="Type label text..."
                            value={reg.translated_text}
                            onChange={(e) => updateRegion(idx, { translated_text: e.target.value })}
                            className="loka-input h-8 bg-[var(--card)] text-[12.5px]"
                          />

                          <div className="grid grid-cols-2 gap-2 text-[11.5px]">
                            <div className="flex flex-col gap-1">
                              <span className="text-[11px] text-[var(--muted)]">Align</span>
                              <SelectDropdown
                                size="sm"
                                ariaLabel={`Alignment for region ${idx + 1}`}
                                value={reg.align}
                                options={[
                                  { value: "left", label: "Left" },
                                  { value: "center", label: "Center" },
                                  { value: "right", label: "Right" },
                                ]}
                                onChange={(val) =>
                                  updateRegion(idx, { align: val as "left" | "center" | "right" })
                                }
                                className="bg-[var(--card)]"
                              />
                            </div>

                            <div className="flex flex-col gap-1">
                              <span className="text-[11px] text-[var(--muted)]">Text size</span>
                              <NumberInput
                                size="sm"
                                min={0}
                                max={120}
                                step={1}
                                firstPositive={16}
                                zeroLabel="Auto"
                                suffix="px"
                                ariaLabel={`Text size in pixels for region ${idx + 1}`}
                                title="Auto-fits inside the box, or pick a manual pixel size"
                                value={reg.font_size ?? 0}
                                onChange={(val) => updateRegion(idx, { font_size: val })}
                                className="bg-[var(--card)]"
                              />
                            </div>

                            <div className="flex flex-col gap-1">
                              <span className="text-[11px] text-[var(--muted)]">Background</span>
                              <SelectDropdown
                                size="sm"
                                ariaLabel={`Background mode for region ${idx + 1}`}
                                value={bgMode}
                                options={[
                                  { value: "auto", label: "Auto" },
                                  { value: "solid", label: "Solid" },
                                  { value: "transparent", label: "Clear" },
                                  { value: "none", label: "None" },
                                ]}
                                onChange={(val) => updateRegion(idx, { bg_mode: val as OverlayBgMode })}
                                className="bg-[var(--card)]"
                              />
                            </div>

                            <div className="flex flex-col gap-1">
                              <span className="text-[11px] text-[var(--muted)]">Outline</span>
                              <SelectDropdown
                                size="sm"
                                ariaLabel={`Outline for region ${idx + 1}`}
                                value={String(reg.outline_width ?? -1)}
                                options={[
                                  { value: "-1", label: "Auto" },
                                  { value: "0", label: "None" },
                                  { value: "1", label: "Thin" },
                                  { value: "2", label: "Bold" },
                                ]}
                                onChange={(val) => updateRegion(idx, { outline_width: Number(val) })}
                                className="bg-[var(--card)]"
                              />
                            </div>
                          </div>

                          <div className="flex items-center gap-3 pt-0.5 text-[11.5px]">
                            <label className="inline-flex items-center gap-1.5">
                              <span className="text-[var(--muted)]">Text color</span>
                              <input
                                type="color"
                                aria-label={`Text color for region ${idx + 1}`}
                                value={/^#[0-9a-fA-F]{6}$/.test(reg.text_color) ? reg.text_color : "#ffffff"}
                                onChange={(e) => updateRegion(idx, { text_color: e.target.value })}
                                className="h-7 w-7 cursor-pointer rounded-md border border-[var(--card-border)] bg-transparent p-0"
                              />
                            </label>
                            {bgMode === "solid" && (
                              <label className="inline-flex items-center gap-1.5">
                                <span className="text-[var(--muted)]">BG color</span>
                                <input
                                  type="color"
                                  aria-label={`Background color for region ${idx + 1}`}
                                  value={/^#[0-9a-fA-F]{6}$/.test(reg.bg_color) ? reg.bg_color : "#222222"}
                                  onChange={(e) => updateRegion(idx, { bg_color: e.target.value })}
                                  className="h-7 w-7 cursor-pointer rounded-md border border-[var(--card-border)] bg-transparent p-0"
                                />
                              </label>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {/* Edit with AI panel */}
            <div className="loka-card flex shrink-0 flex-col gap-3 p-3.5">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-[13px] font-semibold text-[var(--ink)]">Edit with AI</h2>
                <button
                  type="button"
                  onClick={() => setProfilesModalOpen(true)}
                  className="loka-btn h-7 px-2 text-[11.5px]"
                >
                  <HugeiconsIcon icon={SlidersHorizontalIcon} size={13} strokeWidth={1.8} />
                  <span>Providers</span>
                </button>
              </div>

              <div
                role="group"
                aria-label="AI edit mode"
                className="grid grid-cols-2 gap-1 rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] p-0.5"
              >
                <button
                  type="button"
                  aria-pressed={aiMode === "overlay"}
                  onClick={() => setAiMode("overlay")}
                  className={`h-7 cursor-pointer rounded-[8px] px-2 text-[11.5px] font-medium transition-colors ${
                    aiMode === "overlay"
                      ? "bg-[var(--card)] text-[var(--ink)] shadow-[var(--btn-highlight)]"
                      : "text-[var(--body)] hover:text-[var(--ink)]"
                  }`}
                >
                  Vision Overlay
                </button>
                <button
                  type="button"
                  aria-pressed={aiMode === "native"}
                  onClick={() => setAiMode("native")}
                  className={`h-7 cursor-pointer rounded-[8px] px-2 text-[11.5px] font-medium transition-colors ${
                    aiMode === "native"
                      ? "bg-[var(--card)] text-[var(--ink)] shadow-[var(--btn-highlight)]"
                      : "text-[var(--body)] hover:text-[var(--ink)]"
                  }`}
                >
                  Native Image Edit
                </button>
              </div>

              <div className="flex flex-col gap-1">
                <span className="text-[11.5px] text-[var(--muted)]">Provider profile</span>
                <SelectDropdown
                  id="assets-profile"
                  size="sm"
                  value={selectedProfile?.id ?? ""}
                  options={settings.llm_profiles.map((p) => {
                    const label = p.model && !p.name.includes(p.model) ? `${p.name} (${p.model})` : p.name;
                    return { value: p.id, label };
                  })}
                  onChange={(val) => setProfileId(val)}
                />
                <div className="truncate font-mono-ui text-[10.5px] text-[var(--muted)]">
                  {selectedProviderLabel} | {effectiveModelLabel}
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[11.5px] text-[var(--muted)]" htmlFor="assets-model-override">
                  Model override (optional)
                </label>
                <input
                  id="assets-model-override"
                  type="text"
                  value={modelOverride}
                  onChange={(e) => setModelOverride(e.target.value)}
                  placeholder={
                    aiMode === "native" ? "e.g. gemini-2.5-flash-image" : "Use profile model"
                  }
                  className="loka-input h-8 font-mono-ui text-[12px]"
                />
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[11.5px] text-[var(--muted)]" htmlFor="assets-instruction">
                  Extra instructions (optional)
                </label>
                <input
                  id="assets-instruction"
                  type="text"
                  value={instruction}
                  onChange={(e) => setInstruction(e.target.value)}
                  placeholder="Keep button style, concise labels"
                  className="loka-input h-8 text-[12px]"
                />
              </div>

              <button
                type="button"
                disabled={Boolean(busyAction) || isJobActive}
                onClick={handleAiEdit}
                className="loka-btn loka-btn-primary h-9 w-full text-[12.5px]"
              >
                <HugeiconsIcon icon={AiImageIcon} size={15} strokeWidth={1.9} />
                <span>{busyAction === "ai_edit" ? "Generating AI edit..." : "Edit with AI"}</span>
              </button>
            </div>
          </aside>
        </div>

        <ConfirmModal
          open={confirmRemoveOpen}
          title="Remove applied image?"
          description={`Delete the applied image for ${selectedItem.relative_path}? The original game image will be used on the next deploy.`}
          confirmLabel="Remove applied"
          danger
          onConfirm={handleRemoveOverride}
          onCancel={() => setConfirmRemoveOpen(false)}
        />
        <LlmProfilesModal
          open={profilesModalOpen}
          profiles={settings.llm_profiles}
          activeId={profileId}
          providerOptions={settings.provider_options}
          providerPresets={settings.provider_presets}
          onClose={() => setProfilesModalOpen(false)}
          onSave={handleSaveProfiles}
        />
      </div>
    );
  }

  // FULL-WIDTH GALLERY VIEW (default: browse and triage 20-30 images per screen without scrolling a narrow column)
  return (
    <div className="flex h-full min-h-0 w-full flex-col gap-2.5 overflow-hidden p-4">
      {/* Row 1: compact header + primary actions */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-baseline gap-2.5">
          <h1 className="text-[19px] font-semibold tracking-tight text-[var(--ink)]">UI assets</h1>
          <span className="hidden text-[12.5px] text-[var(--muted)] sm:inline">
            Click any image to open the full editor, or use the quick icons to triage.
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={isJobActive || Boolean(busyAction)}
            onClick={() => openScanModal()}
            title={`Uses ${selectedProfile?.name ?? "active profile"} (${effectiveModelLabel})`}
            className="loka-btn loka-btn-primary h-8 px-3.5 text-[12.5px]"
          >
            <HugeiconsIcon icon={Search01Icon} size={14} strokeWidth={1.9} />
            <span>{isScanningAssets ? "Scanning..." : "Scan text images"}</span>
          </button>
          <button
            type="button"
            disabled={(!items.length && checkedPaths.size === 0) || Boolean(busyAction)}
            onClick={handleExtractBatch}
            className="loka-btn h-8 px-3 text-[12px]"
          >
            <HugeiconsIcon icon={ImageDownloadIcon} size={14} strokeWidth={1.8} />
            <span>
              {busyAction === "extract_batch"
                ? "Extracting..."
                : checkedPaths.size > 0
                  ? `Extract (${checkedPaths.size})`
                  : "Extract PNGs"}
            </span>
          </button>
          <button
            type="button"
            onClick={() => handleOpenFolder("inspect")}
            className="loka-btn h-8 px-3 text-[12px]"
          >
            <HugeiconsIcon icon={FolderOpenIcon} size={14} strokeWidth={1.8} />
            <span>Extracted folder</span>
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => {
              setCacheBust((n) => n + 1);
              loadImages();
            }}
            aria-label="Refresh UI images"
            className="loka-btn h-8 w-8 px-0"
          >
            <HugeiconsIcon icon={RefreshIcon} size={14} strokeWidth={1.8} />
          </button>
        </div>
      </div>

      {/* Row 2: single compact filter + search line (fixed-width dropdown prevents wrapping!) */}
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        <div className="relative w-[200px] shrink-0">
          <HugeiconsIcon
            icon={Search01Icon}
            size={13}
            strokeWidth={1.8}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--muted)]"
          />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search filename..."
            className="loka-input h-8 pl-8 text-[12.5px]"
          />
        </div>

        <SelectDropdown
          ariaLabel="Filter by folder"
          size="sm"
          value={subdir}
          options={[
            { value: "", label: "All folders" },
            ...(data?.folders ?? []).map((folder) => ({ value: folder, label: folder })),
          ]}
          onChange={(val) => {
            setSubdir(val);
            setOffset(0);
          }}
          className="w-[180px] shrink-0"
        />

        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Status filter">
          {filterChips.map((chip) => {
            const active = filterMode === chip.id;
            return (
              <button
                key={chip.id}
                type="button"
                aria-pressed={active}
                onClick={() => {
                  setFilterMode(chip.id);
                  setOffset(0);
                }}
                className={`inline-flex h-8 cursor-pointer items-center justify-center rounded-full border px-2.5 text-[11.5px] font-medium whitespace-nowrap transition-colors ${
                  active
                    ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--ink)]"
                    : "border-[var(--card-border)] bg-[var(--card)] text-[var(--body)] hover:border-[var(--hairline-strong)] hover:text-[var(--ink)]"
                }`}
              >
                <span className="inline-flex items-baseline gap-1.5 leading-none">
                  <span>{chip.label}</span>
                  <span className="font-mono-ui text-[10.5px] tabular-nums text-[var(--muted)]">
                    {chip.count.toLocaleString()}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {banner && (
        <div className="shrink-0">
          <StatusBanner message={banner.msg} tone={banner.tone} onDismiss={() => setBanner(null)} />
        </div>
      )}

      {/* Full-width gallery card */}
      <section className="loka-card flex min-h-0 flex-1 flex-col overflow-hidden">
        {/* Compact selection / batch action bar */}
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--hairline)] bg-[var(--canvas-soft)] px-3.5 py-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={!items.length}
              onClick={handleSelectPage}
              className="loka-btn h-7 px-2.5 text-[11.5px]"
            >
              Select page
            </button>
            <button
              type="button"
              disabled={checkedPaths.size === 0}
              onClick={handleClearSelection}
              className="loka-btn h-7 px-2.5 text-[11.5px]"
            >
              Clear{checkedPaths.size > 0 ? ` (${checkedPaths.size})` : ""}
            </button>
            {checkedPaths.size > 0 ? (
              <>
                <button
                  type="button"
                  disabled={Boolean(busyAction)}
                  onClick={() => applyReviewStatus(checkedList, "queued", "Has text")}
                  className="loka-btn h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={AlertCircleIcon} size={12} strokeWidth={2} />
                  <span>Has text</span>
                </button>
                <button
                  type="button"
                  disabled={Boolean(busyAction)}
                  onClick={() => applyReviewStatus(checkedList, "done", "Done")}
                  className="loka-btn h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={Tick02Icon} size={12} strokeWidth={2.2} />
                  <span>Done</span>
                </button>
                <button
                  type="button"
                  disabled={Boolean(busyAction)}
                  onClick={() => applyReviewStatus(checkedList, "skip", "Skipped")}
                  className="loka-btn h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={Cancel01Icon} size={12} strokeWidth={2} />
                  <span>Skip</span>
                </button>
                <button
                  type="button"
                  disabled={isJobActive || Boolean(busyAction)}
                  onClick={() => openScanModal(checkedList)}
                  className="loka-btn h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={Search01Icon} size={12} strokeWidth={1.9} />
                  <span>Scan ({checkedPaths.size})</span>
                </button>
                <button
                  type="button"
                  disabled={isJobActive || Boolean(busyAction)}
                  onClick={() => openBatchModal(checkedList)}
                  className="loka-btn loka-btn-primary h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={AiImageIcon} size={12} strokeWidth={1.9} />
                  <span>{isBatchEditing ? "Editing..." : `Edit AI (${checkedPaths.size})`}</span>
                </button>
                <span className="px-1 text-[11px] text-[var(--muted)]">
                  Selection mode: click cards to toggle
                </span>
              </>
            ) : (
              counts.has_text > 0 && (
                <button
                  type="button"
                  disabled={isJobActive || Boolean(busyAction)}
                  onClick={handleBatchEditHasText}
                  className="loka-btn loka-btn-primary h-7 px-2.5 text-[11.5px]"
                >
                  <HugeiconsIcon icon={AiImageIcon} size={12} strokeWidth={1.9} />
                  <span>
                    {isBatchEditing ? "Editing queue..." : `Edit Has text queue (${counts.has_text})`}
                  </span>
                </button>
              )
            )}
          </div>

          <span className="font-mono-ui text-[11.5px] tabular-nums text-[var(--muted)]">
            {total === 0 ? "0 files" : `${pageStart}-${pageEnd} of ${total}`}
          </span>
        </div>

        {/* Full-width multi-column thumbnail grid (5-7 columns on desktop!) */}
        <div className="min-h-0 flex-1 overflow-y-auto p-3">
          {loading && !data ? (
            <div className="flex h-48 items-center justify-center text-[13px] text-[var(--muted)]">
              Loading UI images...
            </div>
          ) : loadError ? (
            <div className="rounded-xl border border-[var(--semantic-err)] bg-[var(--semantic-err-bg)] p-4 text-[12.5px] text-[var(--semantic-err)]">
              Could not load images: {loadError}
            </div>
          ) : !data || items.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-2.5 px-4 py-16 text-center">
              <HugeiconsIcon icon={Image02Icon} size={28} strokeWidth={1.6} className="text-[var(--muted)]" />
              <div className="text-[14px] font-semibold text-[var(--ink)]">No matching images</div>
              <p className="max-w-sm text-[12.5px] text-[var(--muted)]">
                {filterMode === "draft"
                  ? "No images have unapplied drafts yet. Run Edit with AI or render a preview in Manual editor."
                  : filterMode === "done"
                    ? "No images are marked Done yet. Saving an applied image or clicking the checkmark sets it as Done."
                    : filterMode === "applied"
                      ? "No applied images yet. Save a draft or replace an image to install it on deploy."
                      : filterMode === "has_text"
                        ? "No images are marked Has text yet. Run Scan text images or click ! on images that contain text."
                        : "Adjust your search or folder filter, or check that the game folder still contains image assets."}
              </p>
              {(filterMode !== "all" || subdir || search) && (
                <button
                  type="button"
                  onClick={() => {
                    setFilterMode("all");
                    setSubdir("");
                    setSearch("");
                    setOffset(0);
                  }}
                  className="loka-btn mt-1 h-8 text-[12px]"
                >
                  Clear filters
                </button>
              )}
            </div>
          ) : (
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 2xl:grid-cols-7">
              {items.map((item) => {
                const checked = checkedPaths.has(item.relative_path);
                const thumbSource = item.has_draft
                  ? "draft"
                  : item.has_override
                    ? "override"
                    : "original";
                return (
                  <div
                    key={item.relative_path}
                    className={`group relative flex min-w-0 flex-col overflow-hidden rounded-xl border text-left transition-colors ${
                      checked
                        ? "border-[var(--accent)] bg-[var(--accent-soft)]/50"
                        : "border-[var(--card-border)] bg-[var(--canvas-soft)] hover:border-[var(--hairline-strong)]"
                    } ${item.review_status === "skip" ? "opacity-60" : ""}`}
                  >
                    {/* Top-left selection checkbox */}
                    <label
                      className="absolute left-1.5 top-1.5 z-10 flex h-6 w-6 cursor-pointer items-center justify-center rounded-md border border-[var(--card-border)] bg-[var(--card)]/90 shadow-sm"
                      title="Select for batch action"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <input
                        type="checkbox"
                        aria-label={`Select ${item.filename}`}
                        checked={checked}
                        onChange={() => toggleChecked(item.relative_path)}
                        className="loka-checkbox m-0"
                      />
                    </label>

                    {/* Top-right 1-click triage buttons */}
                    <div
                      className="absolute right-1.5 top-1.5 z-10 flex items-center gap-1"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        disabled={
                          Boolean(busyAction) ||
                          item.has_draft ||
                          item.has_override ||
                          item.review_status === "done" ||
                          isHasTextAiLocked(item)
                        }
                        title={
                          item.has_draft || item.has_override || item.review_status === "done"
                            ? "Already edited or marked Done"
                            : isHasTextAiLocked(item)
                              ? "Detected by AI scan (use X to Skip)"
                              : item.review_status === "queued"
                                ? "Remove Has text mark"
                                : "Mark Has text"
                        }
                        aria-label={`Mark ${item.filename} as Has text`}
                        onClick={() =>
                          applyReviewStatus(
                            [item.relative_path],
                            item.review_status === "queued" ? "" : "queued",
                            "Has text"
                          )
                        }
                        className={`inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded-md border shadow-sm transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                          isHasText(item)
                            ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--on-primary)]"
                            : "border-[var(--card-border)] bg-[var(--card)]/90 text-[var(--body)] opacity-85 hover:opacity-100 hover:text-[var(--ink)]"
                        }`}
                      >
                        <HugeiconsIcon icon={AlertCircleIcon} size={12} strokeWidth={2.2} />
                      </button>
                      <button
                        type="button"
                        disabled={Boolean(busyAction)}
                        title={item.review_status === "done" ? "Unmark Done" : "Mark Done"}
                        aria-label={`Mark ${item.filename} as Done`}
                        onClick={() =>
                          applyReviewStatus(
                            [item.relative_path],
                            item.review_status === "done" ? "" : "done",
                            "Done"
                          )
                        }
                        className={`inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded-md border shadow-sm transition-colors ${
                          item.review_status === "done"
                            ? "border-[var(--pill-ai-fg)] bg-[var(--pill-ai-fg)] text-white"
                            : "border-[var(--card-border)] bg-[var(--card)]/90 text-[var(--body)] opacity-85 hover:opacity-100 hover:text-[var(--ink)]"
                        }`}
                      >
                        <HugeiconsIcon icon={Tick02Icon} size={12} strokeWidth={2.4} />
                      </button>
                      <button
                        type="button"
                        disabled={Boolean(busyAction)}
                        title={item.review_status === "skip" ? "Unskip" : "Skip (no text / ignore)"}
                        aria-label={`Skip ${item.filename}`}
                        onClick={() =>
                          applyReviewStatus(
                            [item.relative_path],
                            item.review_status === "skip" ? "" : "skip",
                            "Skipped"
                          )
                        }
                        className={`inline-flex h-6 w-6 cursor-pointer items-center justify-center rounded-md border shadow-sm transition-colors ${
                          item.review_status === "skip"
                            ? "border-[var(--hairline-strong)] bg-[var(--surface-strong)] text-[var(--ink)]"
                            : "border-[var(--card-border)] bg-[var(--card)]/90 text-[var(--body)] opacity-85 hover:opacity-100 hover:text-[var(--ink)]"
                        }`}
                      >
                        <HugeiconsIcon icon={Cancel01Icon} size={12} strokeWidth={2.2} />
                      </button>
                    </div>

                    <button
                      type="button"
                      onClick={() => {
                        if (checkedPaths.size > 0) {
                          toggleChecked(item.relative_path);
                        } else {
                          openDetail(item.relative_path);
                        }
                      }}
                      className="flex min-w-0 cursor-pointer flex-col text-left"
                    >
                      <div className="loka-checker relative aspect-[4/3] w-full overflow-hidden border-b border-[var(--hairline)]">
                        <img
                          src={getAssetPreviewUrl(
                            projectDir,
                            item.relative_path,
                            thumbSource,
                            true,
                            cacheBust
                          )}
                          alt={item.filename}
                          loading="lazy"
                          className="h-full w-full object-contain p-1.5"
                        />
                      </div>
                      <div className="flex min-w-0 flex-col gap-1 p-2">
                        <span
                          title={item.relative_path}
                          className="truncate font-mono-ui text-[11px] font-medium text-[var(--ink)]"
                        >
                          {item.filename}
                        </span>
                        <div className="flex flex-wrap items-center gap-1">
                          {isHasText(item) && (
                            <span
                              className="loka-badge h-[17px] px-1.5 text-[9.5px] font-semibold"
                              style={{ backgroundColor: "var(--accent-soft)", color: "var(--accent)" }}
                            >
                              Has text
                            </span>
                          )}
                          {item.review_status === "done" && (
                            <span
                              className="loka-badge h-[17px] px-1.5 text-[9.5px] font-semibold"
                              style={{ backgroundColor: "var(--pill-ai-bg)", color: "var(--pill-ai-fg)" }}
                            >
                              Done
                            </span>
                          )}
                          {item.review_status === "skip" && (
                            <span
                              className="loka-badge h-[17px] px-1.5 text-[9.5px] font-semibold"
                              style={{ backgroundColor: "var(--pill-pending-bg)", color: "var(--pill-pending-fg)" }}
                            >
                              Skipped
                            </span>
                          )}
                          {item.has_override && (
                            <span className="loka-badge h-[17px] border border-[var(--hairline-strong)] bg-[var(--card)] px-1.5 text-[9.5px] font-semibold text-[var(--ink)]">
                              Applied
                            </span>
                          )}
                          {item.has_draft && (
                            <span
                              className="loka-badge h-[17px] px-1.5 text-[9.5px] font-semibold"
                              style={{ backgroundColor: "var(--pill-manual-bg)", color: "var(--pill-manual-fg)" }}
                            >
                              Draft
                            </span>
                          )}
                          {item.encrypted && (
                            <span className="loka-badge h-[17px] border border-[var(--hairline)] bg-[var(--card)] px-1.5 font-mono-ui text-[9px] text-[var(--muted)]">
                              ENC
                            </span>
                          )}
                        </div>
                      </div>
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {total > PAGE_SIZE && (
          <div className="flex shrink-0 items-center justify-between border-t border-[var(--hairline)] px-4 py-2">
            <button
              type="button"
              disabled={offset === 0 || loading}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
              className="loka-btn h-8 px-3 text-[12px]"
            >
              Previous
            </button>
            <span className="font-mono-ui text-[11px] text-[var(--muted)]">
              Page {Math.floor(offset / PAGE_SIZE) + 1} / {Math.ceil(total / PAGE_SIZE)}
            </span>
            <button
              type="button"
              disabled={offset + PAGE_SIZE >= total || loading}
              onClick={() => setOffset(offset + PAGE_SIZE)}
              className="loka-btn h-8 px-3 text-[12px]"
            >
              Next
            </button>
          </div>
        )}
      </section>

      <LlmProfilesModal
        open={profilesModalOpen}
        profiles={settings.llm_profiles}
        activeId={profileId}
        providerOptions={settings.provider_options}
        providerPresets={settings.provider_presets}
        onClose={() => setProfilesModalOpen(false)}
        onSave={handleSaveProfiles}
      />

      {scanModalPaths !== null && (
        <div
          className="fixed inset-0 z-40 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
          onMouseDown={(ev) => {
            if (ev.target === ev.currentTarget) setScanModalPaths(null);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="assets-scan-title"
            className="flex w-full max-w-lg flex-col gap-4 rounded-2xl border border-[var(--card-border)] bg-[var(--card)] p-5 shadow-[var(--modal-shadow)]"
          >
            <div>
              <h2 id="assets-scan-title" className="text-[16px] font-semibold text-[var(--ink)]">
                {scanModalPaths.length > 0
                  ? `Scan ${scanModalPaths.length} selected ${scanModalPaths.length === 1 ? "image" : "images"}`
                  : "Scan UI images for text"}
              </h2>
              <p className="mt-1 text-[12.5px] text-[var(--body)]">
                Confirm the Vision model and request pacing before scanning. Each image is sent as one request.
              </p>
            </div>

            <div className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Provider profile</span>
              <div className="flex items-center gap-2">
                <SelectDropdown
                  size="sm"
                  ariaLabel="Image scan provider profile"
                  value={selectedProfile?.id ?? ""}
                  options={settings.llm_profiles.map((p) => {
                    const label = p.model && !p.name.includes(p.model) ? `${p.name} (${p.model})` : p.name;
                    return { value: p.id, label };
                  })}
                  onChange={(val) => setProfileId(val)}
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
                {selectedProviderLabel} | model: {effectiveModelLabel} |{" "}
                {selectedProfile?.base_url || selectedPreset?.default_base_url || "default endpoint"}
              </div>
            </div>

            <div className="flex flex-col gap-1">
              <label className="text-[12px] font-medium text-[var(--muted)]" htmlFor="scan-model-override">
                Model override (optional)
              </label>
              <input
                id="scan-model-override"
                type="text"
                value={modelOverride}
                onChange={(e) => setModelOverride(e.target.value)}
                placeholder="Use profile model"
                className="loka-input h-9 font-mono-ui text-[12px]"
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <span className="text-[12px] font-medium text-[var(--muted)]">Parallel requests</span>
                <NumberInput
                  min={1}
                  max={8}
                  step={1}
                  value={scanWorkers}
                  ariaLabel="Image scan parallel requests"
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
                  ariaLabel="Image scan request delay in seconds"
                  onChange={(val) => setScanDelaySec(Math.max(0, Math.min(60, val)))}
                />
              </div>
            </div>

            {scanModalPaths.length === 0 && (
              <label className="inline-flex cursor-pointer items-center gap-2 text-[12.5px] text-[var(--body)]">
                <input
                  type="checkbox"
                  checked={rescanAll}
                  onChange={(e) => setRescanAll(e.target.checked)}
                  className="loka-checkbox m-0"
                />
                <span>Rescan already-scanned images (ignore cache)</span>
              </label>
            )}

            <div className="flex items-center justify-end gap-2 border-t border-[var(--hairline)] pt-3">
              <button
                type="button"
                onClick={() => setScanModalPaths(null)}
                className="loka-btn h-9 px-3.5 text-[12.5px]"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={isJobActive}
                onClick={() => handleScanText(scanModalPaths.length > 0 ? scanModalPaths : undefined)}
                className="loka-btn loka-btn-primary h-9 px-4 text-[12.5px]"
              >
                <HugeiconsIcon icon={Search01Icon} size={14} strokeWidth={1.9} />
                <span>
                  {scanModalPaths.length > 0 ? `Start scan (${scanModalPaths.length})` : "Start scan"}
                </span>
              </button>
            </div>
          </div>
        </div>
      )}

      {batchModalPaths && (
        <div
          className="fixed inset-0 z-40 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
          onMouseDown={(ev) => {
            if (ev.target === ev.currentTarget) setBatchModalPaths(null);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="batch-ai-title"
            className="flex w-full max-w-lg flex-col gap-4 rounded-2xl border border-[var(--card-border)] bg-[var(--card)] p-5 shadow-[var(--modal-shadow)]"
          >
            <div>
              <h2 id="batch-ai-title" className="text-[16px] font-semibold text-[var(--ink)]">
                Edit {batchModalPaths.length} selected {batchModalPaths.length === 1 ? "image" : "images"} with AI
              </h2>
              <p className="mt-1 text-[12.5px] text-[var(--body)]">
                Confirm the mode and exact model before starting. Results are saved to Draft for review first.
              </p>
            </div>

            <div className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Edit mode</span>
              <div
                role="group"
                aria-label="Batch AI edit mode"
                className="grid grid-cols-2 gap-1 rounded-xl border border-[var(--card-border)] bg-[var(--input-well)] p-0.5"
              >
                <button
                  type="button"
                  aria-pressed={aiMode === "overlay"}
                  onClick={() => setAiMode("overlay")}
                  className={`h-8 cursor-pointer rounded-[8px] px-2.5 text-[12px] font-medium transition-colors ${
                    aiMode === "overlay"
                      ? "bg-[var(--card)] text-[var(--ink)] shadow-[var(--btn-highlight)]"
                      : "text-[var(--body)] hover:text-[var(--ink)]"
                  }`}
                >
                  Vision Overlay
                </button>
                <button
                  type="button"
                  aria-pressed={aiMode === "native"}
                  onClick={() => setAiMode("native")}
                  className={`h-8 cursor-pointer rounded-[8px] px-2.5 text-[12px] font-medium transition-colors ${
                    aiMode === "native"
                      ? "bg-[var(--card)] text-[var(--ink)] shadow-[var(--btn-highlight)]"
                      : "text-[var(--body)] hover:text-[var(--ink)]"
                  }`}
                >
                  Native Image Edit
                </button>
              </div>
              <span className="text-[11.5px] text-[var(--muted)]">
                {aiMode === "native"
                  ? "Sends each image to an image-editing model (such as gemini-2.5-flash-image, gpt-image-1, or grok-imagine-2.0)."
                  : "Detects text boxes with a Vision model and renders labels locally so you can tweak them in Manual editor."}
              </span>
            </div>

            <div className="flex flex-col gap-1.5">
              <span className="text-[12px] font-medium text-[var(--muted)]">Provider profile</span>
              <div className="flex items-center gap-2">
                <SelectDropdown
                  size="sm"
                  ariaLabel="Batch provider profile"
                  value={selectedProfile?.id ?? ""}
                  options={settings.llm_profiles.map((p) => {
                    const label = p.model && !p.name.includes(p.model) ? `${p.name} (${p.model})` : p.name;
                    return { value: p.id, label };
                  })}
                  onChange={(val) => setProfileId(val)}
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
                {selectedProviderLabel} | model: {effectiveModelLabel} |{" "}
                {selectedProfile?.base_url || selectedPreset?.default_base_url || "default endpoint"}
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]" htmlFor="batch-model-override">
                  Model override (optional)
                </label>
                <input
                  id="batch-model-override"
                  type="text"
                  value={modelOverride}
                  onChange={(e) => setModelOverride(e.target.value)}
                  placeholder="Use profile model"
                  className="loka-input h-9 font-mono-ui text-[12px]"
                />
              </div>
              <div className="flex flex-col gap-1">
                <label className="text-[12px] font-medium text-[var(--muted)]" htmlFor="batch-instruction">
                  Extra instructions (optional)
                </label>
                <input
                  id="batch-instruction"
                  type="text"
                  value={instruction}
                  onChange={(e) => setInstruction(e.target.value)}
                  placeholder="Keep button style, concise labels"
                  className="loka-input h-9 text-[12.5px]"
                />
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-[var(--hairline)] pt-3">
              <button type="button" onClick={() => setBatchModalPaths(null)} className="loka-btn h-9 px-3.5 text-[12.5px]">
                Cancel
              </button>
              <button
                type="button"
                disabled={isJobActive}
                onClick={() => handleBatchAiEdit(batchModalPaths)}
                className="loka-btn loka-btn-primary h-9 px-4 text-[12.5px]"
              >
                <HugeiconsIcon icon={AiImageIcon} size={15} strokeWidth={1.9} />
                <span>Start AI edit ({batchModalPaths.length})</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
