import { useEffect, useState } from "react";
import { HugeiconsIcon } from "@hugeicons/react";
import { ArrowDown01Icon, ArrowUp01Icon } from "@hugeicons/core-free-icons";

interface NumberInputProps {
  id?: string;
  value: number;
  min?: number;
  max?: number;
  step?: number;
  firstPositive?: number;
  zeroLabel?: string;
  suffix?: string;
  disabled?: boolean;
  ariaLabel?: string;
  title?: string;
  size?: "sm" | "md";
  className?: string;
  onChange: (next: number) => void;
}

function clampAndRound(val: number, min?: number, max?: number, step = 1): number {
  let out = Number.isFinite(val) ? val : min ?? 0;
  if (min !== undefined) out = Math.max(min, out);
  if (max !== undefined) out = Math.min(max, out);
  const decimals = step < 1 ? (String(step).split(".")[1]?.length ?? 2) : 0;
  return Number(out.toFixed(decimals));
}

export function NumberInput({
  id,
  value,
  min,
  max,
  step = 1,
  firstPositive,
  zeroLabel,
  suffix,
  disabled = false,
  ariaLabel,
  title,
  size = "md",
  className = "",
  onChange,
}: NumberInputProps) {
  const [focused, setFocused] = useState(false);
  const [draft, setDraft] = useState(String(value));

  useEffect(() => {
    if (!focused) {
      setDraft(String(value));
    }
  }, [value, focused]);

  const heightCls = size === "sm" ? "h-8 rounded-[9px]" : "h-[38px] rounded-[10px]";
  const widthCls = /(?:^|\s)(?:[a-z0-9-]+:)?w-/.test(className) ? "" : "w-full";
  const textCls = size === "sm" ? "text-[12px]" : "text-[13.5px]";
  const canDec = !disabled && (min === undefined || value > min);
  const canInc = !disabled && (max === undefined || value < max);

  const nudge = (dir: 1 | -1) => {
    if (disabled) return;
    if (dir === 1 && value === 0 && firstPositive !== undefined) {
      onChange(clampAndRound(firstPositive, min, max, step));
      return;
    }
    if (dir === -1 && firstPositive !== undefined && value <= firstPositive && (min === undefined || min <= 0)) {
      onChange(0);
      return;
    }
    onChange(clampAndRound(value + dir * step, min, max, step));
  };

  const commitDraft = (raw: string) => {
    const trimmed = raw.trim();
    if (!trimmed) {
      if (min !== undefined) onChange(min);
      setDraft(String(min ?? 0));
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) {
      setDraft(String(value));
      return;
    }
    const next = clampAndRound(parsed, min, max, step);
    onChange(next);
    setDraft(String(next));
  };

  const displayValue = focused ? draft : value === 0 && zeroLabel ? zeroLabel : String(value);

  return (
    <div
      title={title}
      className={`flex ${widthCls} items-center overflow-hidden border border-[var(--card-border)] bg-[var(--input-well)] shadow-[var(--input-shadow)] transition-colors focus-within:border-[var(--accent)] focus-within:ring-2 focus-within:ring-[var(--accent)]/20 hover:border-[var(--hairline-strong)] ${heightCls} ${
        disabled ? "opacity-60" : ""
      } ${className}`}
    >
      <input
        id={id}
        type="text"
        inputMode={step < 1 ? "decimal" : "numeric"}
        disabled={disabled}
        aria-label={ariaLabel}
        value={displayValue}
        onFocus={() => {
          setFocused(true);
          setDraft(String(value));
        }}
        onBlur={() => {
          setFocused(false);
          commitDraft(draft);
        }}
        onChange={(e) => {
          const val = e.target.value;
          setDraft(val);
          const parsed = Number(val);
          if (val.trim() !== "" && Number.isFinite(parsed)) {
            onChange(clampAndRound(parsed, min, max, step));
          }
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowUp") {
            e.preventDefault();
            nudge(1);
          } else if (e.key === "ArrowDown") {
            e.preventDefault();
            nudge(-1);
          } else if (e.key === "Enter") {
            commitDraft(draft);
            (e.target as HTMLInputElement).blur();
          }
        }}
        className={`h-full min-w-0 flex-1 bg-transparent px-2.5 font-mono-ui outline-none ${textCls} ${
          !focused && value === 0 && zeroLabel ? "text-[var(--muted)]" : "text-[var(--ink)]"
        }`}
      />
      {suffix && !(value === 0 && zeroLabel && !focused) && (
        <span className="pointer-events-none select-none pr-1.5 text-[11px] text-[var(--muted)]">
          {suffix}
        </span>
      )}
      <div className="flex h-full w-6 shrink-0 flex-col border-l border-[var(--hairline)] bg-[var(--card)]/55">
        <button
          type="button"
          tabIndex={-1}
          disabled={!canInc}
          aria-label="Increase value"
          onClick={() => nudge(1)}
          className="flex flex-1 cursor-pointer items-center justify-center border-b border-[var(--hairline)] text-[var(--muted)] transition-colors hover:bg-[var(--input-well)] hover:text-[var(--ink)] disabled:cursor-not-allowed disabled:opacity-35"
        >
          <HugeiconsIcon icon={ArrowUp01Icon} size={11} strokeWidth={2.2} />
        </button>
        <button
          type="button"
          tabIndex={-1}
          disabled={!canDec}
          aria-label="Decrease value"
          onClick={() => nudge(-1)}
          className="flex flex-1 cursor-pointer items-center justify-center text-[var(--muted)] transition-colors hover:bg-[var(--input-well)] hover:text-[var(--ink)] disabled:cursor-not-allowed disabled:opacity-35"
        >
          <HugeiconsIcon icon={ArrowDown01Icon} size={11} strokeWidth={2.2} />
        </button>
      </div>
    </div>
  );
}
