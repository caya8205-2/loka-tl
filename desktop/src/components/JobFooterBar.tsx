import { HugeiconsIcon } from "@hugeicons/react";
import { Cancel01Icon, PauseIcon, PlayIcon } from "@hugeicons/core-free-icons";
import type { JobSnapshot } from "../types/loka";

interface JobFooterBarProps {
  job: JobSnapshot;
  onPauseToggle: () => void;
  onCancel: () => void;
}

function formatJobLabel(job: JobSnapshot): string {
  if (job.status === "idle") return "Idle";
  const base = job.label || "Working";
  if (job.status === "paused") return `${base} (paused)`;
  if (job.status === "cancelling") return `${base} (cancelling...)`;
  if (job.status === "done") return `${base} (done)`;
  if (job.status === "cancelled") return `${base} (cancelled)`;
  if (job.status === "stopped") return `${base} (stopped)`;
  if (job.status === "failed") return `${base} (failed)`;
  return base;
}

function formatEta(etaSec: number | null | undefined, status: JobSnapshot["status"]): string {
  if (status !== "running" && status !== "paused") return "";
  if (etaSec == null || !Number.isFinite(etaSec) || etaSec < 0) return "ETA --";
  if (etaSec < 60) return `~${Math.round(etaSec)}s`;
  if (etaSec < 3600) {
    const m = Math.floor(etaSec / 60);
    const s = Math.round(etaSec % 60);
    if (s === 60) return `~${m + 1}m 0s`;
    return `~${m}m ${s}s`;
  }
  const h = Math.floor(etaSec / 3600);
  const m = Math.floor((etaSec % 3600) / 60);
  return `~${h}h ${m}m`;
}

export function JobFooterBar({ job, onPauseToggle, onCancel }: JobFooterBarProps) {
  const isRunning = job.status === "running" || job.status === "paused";
  const isBusy = isRunning || job.status === "cancelling";
  const isCancelling = job.status === "cancelling";
  const isPaused = job.status === "paused";
  const canPause = isRunning && job.kind !== "init";
  const percent = job.status === "cancelled" ? 0 : Math.max(0, Math.min(100, job.percent));
  const etaText = formatEta(job.eta_sec, job.status);
  const barColor =
    job.status === "failed" || job.status === "stopped"
      ? "bg-[var(--semantic-err)]"
      : job.status === "cancelled"
      ? "bg-[var(--muted)]"
      : job.status === "done"
      ? "bg-[var(--semantic-ok)]"
      : "bg-[var(--accent)]";

  return (
    <div className="flex w-full shrink-0 items-center gap-4 border-t border-[var(--hairline)] bg-[var(--card)] px-6 py-3">
      <div className="min-w-[200px] shrink-0 truncate text-[12.5px] font-medium text-[var(--body)]">
        {formatJobLabel(job)}
      </div>

      <div className="h-2 min-w-0 flex-1 overflow-hidden rounded-full bg-[var(--surface-strong)]">
        <div
          className={`h-full rounded-full transition-[width] duration-200 ${barColor}`}
          style={{ width: `${percent}%` }}
        />
      </div>

      <div className="flex shrink-0 items-center gap-2 font-mono-ui text-[12px] tabular-nums text-[var(--body)]">
        <span className="w-9 text-right">{percent}%</span>
        {etaText && (
          <span className="text-[var(--muted)]" title="Estimated time remaining">
            {etaText}
          </span>
        )}
      </div>

      <button type="button" onClick={onPauseToggle} disabled={!canPause} className="loka-btn h-8 px-3">
        <HugeiconsIcon icon={isPaused ? PlayIcon : PauseIcon} size={14} strokeWidth={1.9} />
        <span>{isPaused ? "Resume" : "Pause"}</span>
      </button>

      <button
        type="button"
        onClick={onCancel}
        disabled={!isBusy || isCancelling}
        className="loka-btn loka-btn-danger h-8 px-3"
      >
        <HugeiconsIcon icon={Cancel01Icon} size={14} strokeWidth={1.9} />
        <span>{isCancelling ? "Cancelling..." : "Cancel"}</span>
      </button>
    </div>
  );
}
