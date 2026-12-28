import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { HugeiconsIcon } from "@hugeicons/react";
import { ArrowDown01Icon, Tick02Icon } from "@hugeicons/core-free-icons";

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

interface SelectDropdownProps {
  id?: string;
  value: string;
  options: ReadonlyArray<SelectOption>;
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  className?: string;
  ariaLabel?: string;
  size?: "sm" | "md";
}

interface MenuCoords {
  top?: number;
  bottom?: number;
  left: number;
  width: number;
  maxHeight: number;
}

export function SelectDropdown({
  id,
  value,
  options,
  onChange,
  placeholder = "Select...",
  disabled = false,
  className = "",
  ariaLabel,
  size = "md",
}: SelectDropdownProps) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const [coords, setCoords] = useState<MenuCoords | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  const selectedOpt = options.find((o) => o.value === value);
  const heightCls = size === "sm" ? "h-8 px-2.5 text-[12px] rounded-[9px]" : "h-[38px] px-3 text-[13.5px] rounded-[10px]";
  const widthCls = /(?:^|\s)(?:[a-z0-9-]+:)?w-/.test(className) ? "" : "w-full";

  const updatePosition = () => {
    const el = triggerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const spaceBelow = window.innerHeight - rect.bottom - 10;
    const spaceAbove = rect.top - 10;
    const desiredMax = Math.min(260, Math.max(120, options.length * 36 + 12));
    const openUp = spaceBelow < Math.min(desiredMax, 190) && spaceAbove > spaceBelow;
    const width = Math.min(Math.max(rect.width, 140), window.innerWidth - 16);
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
    if (openUp) {
      setCoords({
        bottom: window.innerHeight - rect.top + 6,
        left,
        width,
        maxHeight: Math.min(260, Math.max(96, spaceAbove)),
      });
    } else {
      setCoords({
        top: rect.bottom + 6,
        left,
        width,
        maxHeight: Math.min(260, Math.max(96, spaceBelow)),
      });
    }
  };

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
    const curIdx = Math.max(0, options.findIndex((o) => o.value === value));
    setActiveIndex(curIdx);
  }, [open, options.length, value]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (ev: MouseEvent) => {
      const target = ev.target as Node;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) {
        return;
      }
      setOpen(false);
    };
    const onScrollOrResize = (ev: Event) => {
      if (menuRef.current && ev.target instanceof Node && menuRef.current.contains(ev.target)) {
        return;
      }
      updatePosition();
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("resize", onScrollOrResize);
    window.addEventListener("scroll", onScrollOrResize, true);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("resize", onScrollOrResize);
      window.removeEventListener("scroll", onScrollOrResize, true);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  const handleSelect = (opt: SelectOption) => {
    if (opt.disabled) return;
    onChange(opt.value);
    setOpen(false);
    triggerRef.current?.focus();
  };

  const handleKeyDown = (ev: React.KeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (!open) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp" || ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        setOpen(true);
      }
      return;
    }
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      setActiveIndex((i) => Math.min(options.length - 1, i + 1));
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      setActiveIndex((i) => Math.max(0, i - 1));
    } else if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      const target = options[activeIndex];
      if (target) handleSelect(target);
    } else if (ev.key === "Tab") {
      setOpen(false);
    }
  };

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        disabled={disabled}
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => !disabled && setOpen((v) => !v)}
        onKeyDown={handleKeyDown}
        className={`flex ${widthCls} cursor-pointer items-center justify-between gap-2 border bg-[var(--input-well)] text-left text-[var(--ink)] shadow-[var(--input-shadow)] transition-colors hover:border-[var(--hairline-strong)] focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${heightCls} ${
          open
            ? "border-[var(--accent)] ring-2 ring-[var(--accent)]/20"
            : "border-[var(--card-border)]"
        } ${className}`}
      >
        <span className={`min-w-0 flex-1 truncate ${selectedOpt ? "" : "text-[var(--muted)]"}`}>
          {selectedOpt ? selectedOpt.label : placeholder}
        </span>
        <HugeiconsIcon
          icon={ArrowDown01Icon}
          size={size === "sm" ? 13 : 15}
          strokeWidth={1.9}
          className={`shrink-0 text-[var(--muted)] transition-transform duration-150 ${open ? "rotate-180 text-[var(--accent)]" : ""}`}
        />
      </button>

      {open &&
        coords &&
        createPortal(
          <div
            ref={menuRef}
            role="listbox"
            style={{
              position: "fixed",
              top: coords.top,
              bottom: coords.bottom,
              left: coords.left,
              width: coords.width,
              maxHeight: coords.maxHeight,
              boxShadow: "var(--modal-shadow)",
            }}
            className="z-[100] overflow-y-auto rounded-xl border border-[var(--card-border)] bg-[var(--card)] p-1"
          >
            {options.length === 0 ? (
              <div className="px-2.5 py-2 text-[12px] text-[var(--muted)]">No options</div>
            ) : (
              options.map((opt, idx) => {
                const isSelected = opt.value === value;
                const isActive = idx === activeIndex;
                return (
                  <button
                    key={`${opt.value}-${idx}`}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    disabled={opt.disabled}
                    onMouseEnter={() => setActiveIndex(idx)}
                    onClick={() => handleSelect(opt)}
                    className={`flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-[12.5px] transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                      isSelected
                        ? "bg-[var(--accent-soft)] font-medium text-[var(--ink)]"
                        : isActive
                          ? "bg-[var(--input-well)] text-[var(--ink)]"
                          : "text-[var(--body)]"
                    }`}
                  >
                    <span className="min-w-0 flex-1 truncate">{opt.label}</span>
                    {isSelected && (
                      <HugeiconsIcon
                        icon={Tick02Icon}
                        size={14}
                        strokeWidth={2.1}
                        className="shrink-0 text-[var(--accent)]"
                      />
                    )}
                  </button>
                );
              })
            )}
          </div>,
          document.body
        )}
    </>
  );
}
