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

export function JobFooterBar({ job, onPauseToggle, onCancel }: JobFooterBarProps) {
  const isRunning = job.status === "running" || job.status === "paused";
  const isBusy = isRunning || job.status === "cancelling";
  const isCancelling = job.status === "cancelling";
  const isPaused = job.status === "paused";
  const canPause = isRunning && job.kind !== "init";
  const percent = job.status === "cancelled" ? 0 : Math.max(0, Math.min(100, job.percent));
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

      <span className="w-10 shrink-0 text-right font-mono-ui text-[12px] text-[var(--body)]">
        {percent}%
      </span>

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
