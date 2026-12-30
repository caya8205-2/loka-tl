import { useEffect, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import { Cancel01Icon, Tick02Icon } from "@hugeicons/core-free-icons";
import { api } from "../api/client";
import { SettingSwitchRow } from "./ToggleSwitch";
import type { McpHarnessInfo, McpHarnessInstallResult } from "../types/loka";

interface McpInstallModalProps {
  open: boolean;
  onClose: () => void;
  onInstalled?: (summary: string) => void;
}

export function McpInstallModal({ open, onClose, onInstalled }: McpInstallModalProps) {
  const [harnesses, setHarnesses] = useState<McpHarnessInfo[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [installMcp, setInstallMcp] = useState(true);
  const [installSkill, setInstallSkill] = useState(true);
  const [loading, setLoading] = useState(false);
  const [installing, setInstalling] = useState(false);
  const [error, setError] = useState("");
  const [results, setResults] = useState<McpHarnessInstallResult[] | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    setResults(null);
    api
      .listMcpHarnesses()
      .then((res) => {
        if (cancelled) return;
        setHarnesses(res.harnesses);
        const detected = res.harnesses.filter((h) => h.detected).map((h) => h.id);
        setSelectedIds(detected.length > 0 ? detected : []);
      })
      .catch((err) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape" && !installing) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, installing, onClose]);

  if (!open) return null;

  const toggleHarness = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const detectedIds = harnesses.filter((h) => h.detected).map((h) => h.id);
  const canInstall =
    !installing &&
    !loading &&
    selectedIds.length > 0 &&
    (installMcp || installSkill);

  const actionLabel = (() => {
    if (installing) return "Installing...";
    const count = selectedIds.length;
    const suffix = count > 0 ? ` (${count})` : "";
    if (installMcp && installSkill) return `Install skill & MCP${suffix}`;
    if (installMcp) return `Install MCP only${suffix}`;
    if (installSkill) return `Install skill only${suffix}`;
    return "Select component";
  })();

  const handleInstall = async () => {
    if (!canInstall) return;
    setInstalling(true);
    setError("");
    setResults(null);
    try {
      const res = await api.installMcpTargets({
        harnesses: selectedIds,
        install_mcp: installMcp,
        install_skill: installSkill,
      });
      setHarnesses(res.harnesses);
      setResults(res.results);
      const okCount = res.results.filter((r) => !r.error).length;
      const errCount = res.results.length - okCount;
      const parts: string[] = [];
      if (installMcp) parts.push("MCP");
      if (installSkill) parts.push("skill");
      const what = parts.join(" & ");
      if (okCount > 0 && onInstalled) {
        onInstalled(
          `Installed ${what} for ${okCount} harness${okCount > 1 ? "es" : ""}${
            errCount > 0 ? ` (${errCount} failed)` : ""
          }. Restart your AI client to pick up changes.`
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setInstalling(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-sm"
      onMouseDown={(ev) => {
        if (ev.target === ev.currentTarget && !installing) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="mcp-install-title"
        className="flex max-h-[88vh] w-full max-w-2xl flex-col rounded-2xl border border-[var(--card-border)] bg-[var(--card)] shadow-[var(--modal-shadow)]"
      >
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b border-[var(--hairline)] px-6 py-4">
          <div>
            <h3 id="mcp-install-title" className="text-[16px] font-semibold text-[var(--ink)]">
              Install skill & MCP
            </h3>
            <p className="mt-0.5 text-[12.5px] leading-snug text-[var(--muted)]">
              Install the global <code className="font-mono-ui">loka-tl</code> MCP server and{" "}
              <code className="font-mono-ui">/loka-tl</code> workflow skill into your AI coding tools. Existing configs are merged non-destructively.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={installing}
            aria-label="Close"
            className="loka-btn h-8 w-8 shrink-0 p-0"
          >
            <HugeiconsIcon icon={Cancel01Icon} size={15} strokeWidth={1.9} />
          </button>
        </div>

        {/* Body */}
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-6 py-4">
          {/* Components section */}
          <div className="flex flex-col gap-3 rounded-xl border border-[var(--card-border)] bg-[var(--card-alt)] p-4">
            <span className="text-[11.5px] font-semibold uppercase tracking-wider text-[var(--muted)]">
              Components to install
            </span>
            <SettingSwitchRow
              title="MCP server (loka-tl)"
              description="Adds the global multi-project stdio server entry to each selected harness config file."
              checked={installMcp}
              disabled={installing}
              onChange={setInstallMcp}
            />
            <div className="border-t border-[var(--hairline)] pt-3">
              <SettingSwitchRow
                title="Agent skill (/loka-tl)"
                description="Installs SKILL.md so your agent knows the loka-tl workflow, tag rules, and revision safety."
                checked={installSkill}
                disabled={installing}
                onChange={setInstallSkill}
              />
            </div>
          </div>

          {/* Harness list */}
          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11.5px] font-semibold uppercase tracking-wider text-[var(--muted)]">
                Target AI harnesses
              </span>
              <div className="flex items-center gap-3 text-[12px]">
                {detectedIds.length > 0 && (
                  <button
                    type="button"
                    disabled={installing}
                    onClick={() => setSelectedIds(detectedIds)}
                    className="cursor-pointer font-medium text-[var(--accent)] hover:underline disabled:opacity-50"
                  >
                    Select detected ({detectedIds.length})
                  </button>
                )}
                <button
                  type="button"
                  disabled={installing || harnesses.length === 0}
                  onClick={() => setSelectedIds(harnesses.map((h) => h.id))}
                  className="cursor-pointer text-[var(--muted)] hover:text-[var(--ink)] disabled:opacity-50"
                >
                  Select all
                </button>
                <button
                  type="button"
                  disabled={installing || selectedIds.length === 0}
                  onClick={() => setSelectedIds([])}
                  className="cursor-pointer text-[var(--muted)] hover:text-[var(--ink)] disabled:opacity-50"
                >
                  Clear
                </button>
              </div>
            </div>

            {loading ? (
              <div className="rounded-xl border border-[var(--card-border)] bg-[var(--card-alt)] px-4 py-6 text-center text-[12.5px] text-[var(--muted)]">
                Detecting installed AI harnesses...
              </div>
            ) : (
              <div className="flex flex-col gap-2">
                {harnesses.map((h) => {
                  const checked = selectedIds.includes(h.id);
                  return (
                    <button
                      key={h.id}
                      type="button"
                      disabled={installing}
                      onClick={() => toggleHarness(h.id)}
                      className={`flex w-full cursor-pointer items-start gap-3 rounded-xl border px-3.5 py-2.5 text-left transition-colors ${
                        checked
                          ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                          : "border-[var(--card-border)] bg-[var(--card-alt)] hover:border-[var(--hairline)]"
                      }`}
                    >
                      <span
                        aria-hidden="true"
                        className={`mt-0.5 flex h-4.5 w-4.5 shrink-0 items-center justify-center rounded-[5px] border transition-colors ${
                          checked
                            ? "border-[var(--accent)] bg-[var(--accent)] text-white"
                            : "border-[var(--card-border)] bg-[var(--input-well)]"
                        }`}
                      >
                        {checked && <HugeiconsIcon icon={Tick02Icon} size={12} strokeWidth={2.6} />}
                      </span>

                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-[13px] font-semibold text-[var(--ink)]">
                              {h.name}
                            </span>
                            {h.detected && (
                              <span className="rounded-full bg-[var(--accent-soft)] px-2 py-0.5 text-[10.5px] font-medium text-[var(--accent)]">
                                Detected
                              </span>
                            )}
                            <span className="rounded-full border border-[var(--card-border)] px-1.5 py-0.5 font-mono-ui text-[10px] uppercase text-[var(--muted)]">
                              {h.mcp_format}
                            </span>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <span
                              className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                                h.mcp_installed
                                  ? "bg-[var(--semantic-ok)]/15 text-[var(--semantic-ok)]"
                                  : "bg-[var(--input-well)] text-[var(--muted)]"
                              }`}
                            >
                              {h.mcp_installed ? "MCP installed" : "MCP not set"}
                            </span>
                            <span
                              className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                                h.skill_installed
                                  ? "bg-[var(--semantic-ok)]/15 text-[var(--semantic-ok)]"
                                  : "bg-[var(--input-well)] text-[var(--muted)]"
                              }`}
                            >
                              {h.skill_installed ? "Skill installed" : "Skill not set"}
                            </span>
                          </div>
                        </div>

                        <div className="mt-1 flex flex-col gap-0.5 font-mono-ui text-[11px] text-[var(--muted)]">
                          {installMcp && (
                            <span className="truncate" title={h.mcp_path}>
                              MCP: {h.mcp_path}
                            </span>
                          )}
                          {installSkill && (
                            <span className="truncate" title={h.skill_path}>
                              Skill: {h.skill_path}
                            </span>
                          )}
                          {h.note && (
                            <span className="font-sans text-[11px] text-[var(--body)]">
                              {h.note}
                            </span>
                          )}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* Feedback */}
          {error && (
            <div className="rounded-xl border border-[var(--semantic-err)]/40 bg-[var(--semantic-err)]/10 px-3.5 py-2.5 text-[12.5px] text-[var(--semantic-err)]">
              {error}
            </div>
          )}

          {results && results.length > 0 && (
            <div className="flex flex-col gap-1.5 rounded-xl border border-[var(--card-border)] bg-[var(--card-alt)] px-3.5 py-3 text-[12px]">
              <span className="font-semibold text-[var(--ink)]">Installation results</span>
              {results.map((r) => (
                <div key={r.id} className="flex items-start justify-between gap-2">
                  <span className="font-medium text-[var(--ink)]">{r.name}</span>
                  {r.error ? (
                    <span className="text-right text-[var(--semantic-err)]">{r.error}</span>
                  ) : (
                    <span className="text-right text-[var(--semantic-ok)]">
                      {[
                        r.mcp_installed ? "MCP" : "",
                        r.skill_installed ? "Skill" : "",
                      ]
                        .filter(Boolean)
                        .join(" + ")}{" "}
                      installed
                    </span>
                  )}
                </div>
              ))}
              <span className="mt-0.5 text-[11.5px] text-[var(--muted)]">
                Restart the target AI harness so it reloads the updated MCP config and skill.
              </span>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-2 border-t border-[var(--hairline)] px-6 py-3.5">
          <button type="button" onClick={onClose} disabled={installing} className="loka-btn">
            Close
          </button>
          <button
            type="button"
            onClick={handleInstall}
            disabled={!canInstall}
            className="loka-btn loka-btn-primary"
          >
            {actionLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
