interface StatusBannerProps {
  message: string;
  tone?: "info" | "ok" | "error";
  onDismiss?: () => void;
}

export function StatusBanner({ message, tone = "info", onDismiss }: StatusBannerProps) {
  if (!message) return null;

  const styles =
    tone === "ok"
      ? "bg-[var(--semantic-ok-bg)] border-[var(--semantic-ok)] text-[var(--ink)]"
      : tone === "error"
      ? "bg-[var(--semantic-err-bg)] border-[var(--semantic-err)] text-[var(--ink)]"
      : "bg-[var(--semantic-info-bg)] border-[var(--hairline-strong)] text-[var(--ink)]";

  return (
    <div
      role="status"
      className={`flex items-start justify-between gap-3 rounded-lg border px-3.5 py-2.5 text-[13px] ${styles}`}
    >
      <span className="min-w-0 break-words leading-snug">{message}</span>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          className="shrink-0 rounded px-1.5 py-0.5 text-xs text-[var(--body)] hover:bg-black/5 hover:text-[var(--ink)]"
        >
          Dismiss
        </button>
      )}
    </div>
  );
}
