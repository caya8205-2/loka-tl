interface ToggleSwitchProps {
  checked: boolean;
  disabled?: boolean;
  onChange: (next: boolean) => void;
  ariaLabel?: string;
}

export function ToggleSwitch({ checked, disabled = false, onChange, ariaLabel }: ToggleSwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border border-transparent transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)] disabled:cursor-not-allowed disabled:opacity-50 ${
        checked ? "bg-[var(--accent)]" : "bg-[var(--switch-track)]"
      }`}
    >
      <span
        className={`pointer-events-none inline-block h-5 w-5 rounded-full bg-[var(--switch-thumb)] shadow-[0_1px_2px_rgba(0,0,0,0.28)] transition-transform duration-150 ${
          checked ? "translate-x-5" : "translate-x-0.5"
        }`}
      />
    </button>
  );
}

interface SettingSwitchRowProps {
  title: string;
  description?: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (next: boolean) => void;
}

export function SettingSwitchRow({
  title,
  description,
  checked,
  disabled = false,
  onChange,
}: SettingSwitchRowProps) {
  return (
    <div className="flex items-center justify-between gap-4">
      <button
        type="button"
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className="flex min-w-0 flex-1 cursor-pointer flex-col text-left disabled:cursor-not-allowed disabled:opacity-60"
      >
        <span className="text-[13px] font-medium text-[var(--ink)]">{title}</span>
        {description && (
          <span className="mt-0.5 text-[12px] leading-snug text-[var(--muted)]">{description}</span>
        )}
      </button>
      <ToggleSwitch checked={checked} disabled={disabled} onChange={onChange} ariaLabel={title} />
    </div>
  );
}
