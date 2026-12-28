import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import type { Update } from "@tauri-apps/plugin-updater";
import { isTauri } from "../api/client";

export function UpdateBanner() {
  const [update, setUpdate] = useState<Update | null>(null);
  const [installing, setInstalling] = useState(false);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    if (!isTauri()) return;
    let active = true;
    let found: Update | null = null;

    (async () => {
      try {
        const { check } = await import("@tauri-apps/plugin-updater");
        const res = await check();
        if (!active) {
          if (res) await res.close().catch(() => {});
          return;
        }
        if (res) {
          found = res;
          setUpdate(res);
        }
      } catch {
        // Ignore when offline, no release exists yet, or pubkey is not configured in dev.
      }
    })();

    return () => {
      active = false;
      if (found) void found.close().catch(() => {});
    };
  }, []);

  if (!update || dismissed) return null;

  const handleInstall = async () => {
    setInstalling(true);
    setError("");
    setProgress(0);
    let total = 0;
    let downloaded = 0;
    try {
      await invoke("kill_backend").catch(() => {});
      await update.downloadAndInstall(
        (ev) => {
          if (ev.event === "Started") {
            total = ev.data.contentLength ?? 0;
          } else if (ev.event === "Progress") {
            downloaded += ev.data.chunkLength;
            if (total > 0) {
              setProgress(Math.min(100, Math.round((downloaded / total) * 100)));
            }
          } else if (ev.event === "Finished") {
            setProgress(100);
          }
        },
        { restartAfterInstall: true }
      );
    } catch (err) {
      setInstalling(false);
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleDismiss = () => {
    setDismissed(true);
    void update.close().catch(() => {});
  };

  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-4 right-4 z-50 flex w-[340px] flex-col gap-2 rounded-2xl border border-[var(--card-border)] bg-[var(--card)] p-4 shadow-[var(--modal-shadow)]"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="text-[13px] font-semibold text-[var(--ink)]">
            Update available: v{update.version}
          </div>
          <div className="mt-0.5 text-[12px] text-[var(--body)]">
            You are running v{update.currentVersion}.
          </div>
        </div>
      </div>

      {installing && (
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--input-well)]">
          <div
            className="h-full bg-[var(--accent)] transition-all"
            style={{ width: `${progress ?? 0}%` }}
          />
        </div>
      )}

      {error && (
        <div className="rounded-lg bg-[var(--semantic-err-bg)] px-2.5 py-1.5 text-[11.5px] text-[var(--semantic-err)]">
          Update failed: {error}
        </div>
      )}

      <div className="flex items-center justify-end gap-2 pt-0.5">
        <button
          type="button"
          disabled={installing}
          onClick={handleDismiss}
          className="loka-btn h-7 px-2.5 text-[12px]"
        >
          Later
        </button>
        <button
          type="button"
          disabled={installing}
          onClick={handleInstall}
          className="loka-btn loka-btn-primary h-7 px-3 text-[12px]"
        >
          {installing ? (progress !== null ? `Updating ${progress}%...` : "Updating...") : "Update & restart"}
        </button>
      </div>
    </div>
  );
}
