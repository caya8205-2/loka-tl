import { useEffect, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import {
  Add01Icon,
  Cancel01Icon,
  Copy01Icon,
  Delete02Icon,
  EyeIcon,
  EyeOffIcon,
} from "@hugeicons/core-free-icons";
import type { LlmProfile, ProviderOption, ProviderPreset } from "../types/loka";

interface LlmProfilesModalProps {
  open: boolean;
  profiles: LlmProfile[];
  activeId: string;
  providerOptions: ProviderOption[];
  providerPresets: Record<string, ProviderPreset>;
  onClose: () => void;
  onSave: (profiles: LlmProfile[], activeId: string) => Promise<void>;
}

function makeId(): string {
  return `p-${Math.random().toString(36).slice(2, 10)}`;
}

export function LlmProfilesModal({
  open,
  profiles,
  activeId,
  providerOptions,
  providerPresets,
  onClose,
  onSave,
}: LlmProfilesModalProps) {
  const [drafts, setDrafts] = useState<LlmProfile[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!open) return;
    const cloned = profiles.map((p) => ({ ...p }));
    setDrafts(cloned);
    setSelectedId(cloned.some((p) => p.id === activeId) ? activeId : cloned[0]?.id ?? "");
    setShowKey(false);
    setError("");
  }, [open, profiles, activeId]);

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const selected = drafts.find((p) => p.id === selectedId) ?? drafts[0];
  const preset = selected ? providerPresets[selected.provider] : undefined;
  const labelFor = (key: string) => providerOptions.find((o) => o.key === key)?.label ?? key;

  const updateSelected = (patch: Partial<LlmProfile>) => {
    if (!selected) return;
    setDrafts((prev) => prev.map((p) => (p.id === selected.id ? { ...p, ...patch } : p)));
  };

  const handleAdd = () => {
    const id = makeId();
    const next: LlmProfile = {
      id,
      name: `Custom model ${drafts.length + 1}`,
      provider: "openai_compat",
      model: "",
      base_url: "",
      api_key: "",
    };
    setDrafts((prev) => [...prev, next]);
    setSelectedId(id);
  };

  const handleDuplicate = () => {
    if (!selected) return;
    const id = makeId();
    const copy: LlmProfile = { ...selected, id, name: `${selected.name} (copy)` };
    setDrafts((prev) => [...prev, copy]);
    setSelectedId(id);
  };

  const handleDelete = () => {
    if (!selected || drafts.length <= 1) return;
    const idx = drafts.findIndex((p) => p.id === selected.id);
    const nextList = drafts.filter((p) => p.id !== selected.id);
    setDrafts(nextList);
    setSelectedId(nextList[Math.min(idx, nextList.length - 1)]?.id ?? "");
  };

  const handleSave = async () => {
    setSaving(true);
    setError("");
    try {
      const cleaned = drafts.map((p) => ({
        ...p,
        name: p.name.trim() || labelFor(p.provider),
        model: p.model.trim(),
        base_url: p.base_url.trim(),
        api_key: p.api_key.trim(),
      }));
      await onSave(cleaned, selectedId || cleaned[0].id);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-6 backdrop-blur-sm"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="llm-modal-title"
        className="flex max-h-[88vh] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-[var(--card-border)] bg-[var(--canvas)] shadow-[var(--modal-shadow)]"
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-[var(--hairline)] bg-[var(--card)] px-6 py-4">
          <div className="min-w-0">
            <h2 id="llm-modal-title" className="text-[18px] font-semibold text-[var(--ink)]">
              AI provider and model settings
            </h2>
            <p className="mt-0.5 text-[13px] text-[var(--body)]">
              Add as many custom OpenAI-compatible endpoints or cloud models as you need, then pick one in Stage 2.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="loka-btn h-8 w-8 shrink-0 p-0"
          >
            <HugeiconsIcon icon={Cancel01Icon} size={15} strokeWidth={1.9} />
          </button>
        </div>

        {/* Body */}
        <div className="grid min-h-[360px] flex-1 grid-cols-1 gap-5 overflow-y-auto p-6 md:grid-cols-[290px_minmax(0,1fr)]">
          {/* Left: list */}
          <div className="flex min-w-0 flex-col gap-3">
            <div className="text-[12px] font-medium text-[var(--muted)]">Saved models ({drafts.length})</div>
            <div className="flex max-h-[320px] flex-1 flex-col gap-1.5 overflow-y-auto rounded-[10px] border border-[var(--hairline)] bg-[var(--card)] p-2">
              {drafts.map((p) => {
                const isSel = p.id === selected?.id;
                return (
                  <button
                    key={p.id}
                    type="button"
                    onClick={() => setSelectedId(p.id)}
                    className={`flex w-full cursor-pointer flex-col items-start rounded-lg border px-3 py-2.5 text-left transition-colors ${
                      isSel
                        ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--ink)]"
                        : "border-transparent hover:bg-[var(--canvas-soft)] text-[var(--ink)]"
                    }`}
                  >
                    <span className="w-full break-words text-[13px] font-medium leading-snug">
                      {p.name || labelFor(p.provider)}
                    </span>
                    <span className="mt-0.5 w-full truncate font-mono-ui text-[11px] text-[var(--muted)]">
                      {p.model || labelFor(p.provider)}
                    </span>
                  </button>
                );
              })}
            </div>
            <div className="grid grid-cols-3 gap-2">
              <button type="button" onClick={handleAdd} className="loka-btn h-8 px-2 text-[12.5px]">
                <HugeiconsIcon icon={Add01Icon} size={14} strokeWidth={1.9} />
                <span>Add</span>
              </button>
              <button type="button" onClick={handleDuplicate} className="loka-btn h-8 px-2 text-[12.5px]">
                <HugeiconsIcon icon={Copy01Icon} size={14} strokeWidth={1.8} />
                <span>Copy</span>
              </button>
              <button
                type="button"
                onClick={handleDelete}
                disabled={drafts.length <= 1}
                className="loka-btn loka-btn-danger h-8 px-2 text-[12.5px]"
              >
                <HugeiconsIcon icon={Delete02Icon} size={14} strokeWidth={1.8} />
                <span>Delete</span>
              </button>
            </div>
          </div>

          {/* Right: details form */}
          {selected && (
            <div className="loka-card flex min-w-0 flex-col gap-4 p-5">
              <h3 className="text-[14px] font-semibold text-[var(--ink)]">Profile details</h3>
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <label className="flex flex-col gap-1.5 sm:col-span-2">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Profile name</span>
                  <input
                    type="text"
                    value={selected.name}
                    onChange={(e) => updateSelected({ name: e.target.value })}
                    placeholder="e.g. Colab Gemma4 26B"
                    className="loka-input"
                  />
                </label>

                <label className="flex flex-col gap-1.5">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Provider type</span>
                  <select
                    value={selected.provider}
                    onChange={(e) => updateSelected({ provider: e.target.value })}
                    className="loka-input"
                  >
                    {providerOptions.map((opt) => (
                      <option key={opt.key} value={opt.key}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="flex flex-col gap-1.5">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Model ID</span>
                  <input
                    type="text"
                    value={selected.model}
                    onChange={(e) => updateSelected({ model: e.target.value })}
                    placeholder={preset ? `Default: ${preset.default_model}` : "Model identifier"}
                    className="loka-input font-mono-ui text-[12.5px]"
                  />
                </label>

                <label className="flex flex-col gap-1.5 sm:col-span-2">
                  <span className="text-[12px] font-medium text-[var(--muted)]">Base URL</span>
                  <input
                    type="text"
                    value={selected.base_url}
                    onChange={(e) => updateSelected({ base_url: e.target.value })}
                    placeholder={preset ? `Default: ${preset.default_base_url}` : "https://example.com/v1"}
                    className="loka-input font-mono-ui text-[12.5px]"
                  />
                </label>

                <div className="flex flex-col gap-1.5 sm:col-span-2">
                  <span className="text-[12px] font-medium text-[var(--muted)]">API key</span>
                  <div className="flex gap-2">
                    <input
                      type={showKey ? "text" : "password"}
                      value={selected.api_key}
                      onChange={(e) => updateSelected({ api_key: e.target.value })}
                      placeholder={
                        preset?.env_var
                          ? `Optional if ${preset.env_var} is set in environment`
                          : "Not required for local endpoint"
                      }
                      className="loka-input font-mono-ui text-[12.5px]"
                    />
                    <button
                      type="button"
                      onClick={() => setShowKey((v) => !v)}
                      className="loka-btn h-[38px] shrink-0 px-3"
                    >
                      <HugeiconsIcon icon={showKey ? EyeOffIcon : EyeIcon} size={15} strokeWidth={1.8} />
                      <span>{showKey ? "Hide" : "Show"}</span>
                    </button>
                  </div>
                </div>
              </div>
              {error && (
                <div className="rounded-lg border border-[var(--semantic-err)] bg-[var(--semantic-err-bg)] px-3 py-2 text-[12.5px] text-[var(--ink)]">
                  {error}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-2.5 border-t border-[var(--hairline)] bg-[var(--card)] px-6 py-3.5">
          <button type="button" onClick={onClose} className="loka-btn">
            Cancel
          </button>
          <button type="button" onClick={handleSave} disabled={saving} className="loka-btn loka-btn-primary">
            {saving ? "Saving..." : "Save changes"}
          </button>
        </div>
      </div>
    </div>
  );
}
