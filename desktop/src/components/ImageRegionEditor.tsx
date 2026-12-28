import { useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent, SyntheticEvent } from "react";
import type { OverlayRegion } from "../types/loka";

interface ImageRegionEditorProps {
  imageUrl: string;
  alt: string;
  regions: OverlayRegion[];
  selectedId: string;
  drawMode: boolean;
  fullscreen?: boolean;
  onSelect: (id: string) => void;
  onChange: (next: OverlayRegion[]) => void;
  onCreateRegion: (box: [number, number, number, number]) => void;
}

type HandleCorner = "nw" | "ne" | "sw" | "se";

type DragState =
  | {
      kind: "draw";
      startX: number;
      startY: number;
      curX: number;
      curY: number;
    }
  | {
      kind: "move";
      id: string;
      startX: number;
      startY: number;
      originBox: [number, number, number, number];
    }
  | {
      kind: "resize";
      id: string;
      corner: HandleCorner;
      startX: number;
      startY: number;
      originBox: [number, number, number, number];
    };

const MIN_BOX_SIZE = 15;
const MIN_DRAW_SIZE = 20;
const STAGE_PAD = 24;

function clamp1000(val: number): number {
  return Math.max(0, Math.min(1000, Math.round(val)));
}

function normalizeDrawRect(
  x1: number,
  y1: number,
  x2: number,
  y2: number
): [number, number, number, number] {
  const xmin = clamp1000(Math.min(x1, x2));
  const xmax = clamp1000(Math.max(x1, x2));
  const ymin = clamp1000(Math.min(y1, y2));
  const ymax = clamp1000(Math.max(y1, y2));
  return [ymin, xmin, ymax, xmax];
}

export function ImageRegionEditor({
  imageUrl,
  alt,
  regions,
  selectedId,
  drawMode,
  fullscreen = false,
  onSelect,
  onChange,
  onCreateRegion,
}: ImageRegionEditorProps) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const [drag, setDrag] = useState<DragState | null>(null);
  const [stageSize, setStageSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [natSize, setNatSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });

  useEffect(() => {
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0) {
      setNatSize({ w: img.naturalWidth, h: img.naturalHeight });
    }
  }, [imageUrl]);

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const measure = () => {
      setStageSize({ w: el.clientWidth, h: el.clientHeight });
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const handleImageLoad = (ev: SyntheticEvent<HTMLImageElement>) => {
    const img = ev.currentTarget;
    if (img.naturalWidth > 0 && img.naturalHeight > 0) {
      setNatSize({ w: img.naturalWidth, h: img.naturalHeight });
    }
  };

  // Compute exact fitted image box so the overlay div matches the <img> 1:1 with zero vertical drift.
  let fitStyle: { width: number; height: number } | undefined;
  if (stageSize.w > 0 && stageSize.h > 0 && natSize.w > 0 && natSize.h > 0) {
    const availW = Math.max(40, stageSize.w - STAGE_PAD);
    const availH = Math.max(40, stageSize.h - STAGE_PAD);
    const scale = Math.min(availW / natSize.w, availH / natSize.h);
    fitStyle = {
      width: Math.max(1, Math.floor(natSize.w * scale)),
      height: Math.max(1, Math.floor(natSize.h * scale)),
    };
  }

  const pointerToNorm = (clientX: number, clientY: number): [number, number] | null => {
    const el = overlayRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const nx = ((clientX - rect.left) / rect.width) * 1000;
    const ny = ((clientY - rect.top) / rect.height) * 1000;
    return [clamp1000(nx), clamp1000(ny)];
  };

  const handleBackdropPointerDown = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (!drawMode || ev.button !== 0) return;
    if (ev.target !== ev.currentTarget) return;
    const pt = pointerToNorm(ev.clientX, ev.clientY);
    if (!pt) return;
    ev.currentTarget.setPointerCapture(ev.pointerId);
    setDrag({
      kind: "draw",
      startX: pt[0],
      startY: pt[1],
      curX: pt[0],
      curY: pt[1],
    });
  };

  const handleBoxPointerDown = (ev: ReactPointerEvent<HTMLDivElement>, reg: OverlayRegion) => {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    onSelect(reg.id);
    const pt = pointerToNorm(ev.clientX, ev.clientY);
    if (!pt || !overlayRef.current) return;
    overlayRef.current.setPointerCapture(ev.pointerId);
    setDrag({
      kind: "move",
      id: reg.id,
      startX: pt[0],
      startY: pt[1],
      originBox: [...reg.box] as [number, number, number, number],
    });
  };

  const handleCornerPointerDown = (
    ev: ReactPointerEvent<HTMLButtonElement>,
    reg: OverlayRegion,
    corner: HandleCorner
  ) => {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    onSelect(reg.id);
    const pt = pointerToNorm(ev.clientX, ev.clientY);
    if (!pt || !overlayRef.current) return;
    overlayRef.current.setPointerCapture(ev.pointerId);
    setDrag({
      kind: "resize",
      id: reg.id,
      corner,
      startX: pt[0],
      startY: pt[1],
      originBox: [...reg.box] as [number, number, number, number],
    });
  };

  const handleOverlayPointerMove = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag) return;
    const pt = pointerToNorm(ev.clientX, ev.clientY);
    if (!pt) return;
    const [nx, ny] = pt;

    if (drag.kind === "draw") {
      setDrag({ ...drag, curX: nx, curY: ny });
      return;
    }

    const dx = nx - drag.startX;
    const dy = ny - drag.startY;
    const [oy0, ox0, oy1, ox1] = drag.originBox;

    if (drag.kind === "move") {
      const boxW = ox1 - ox0;
      const boxH = oy1 - oy0;
      const nx0 = Math.max(0, Math.min(1000 - boxW, Math.round(ox0 + dx)));
      const ny0 = Math.max(0, Math.min(1000 - boxH, Math.round(oy0 + dy)));
      onChange(
        regions.map((r) =>
          r.id === drag.id ? { ...r, box: [ny0, nx0, ny0 + boxH, nx0 + boxW] } : r
        )
      );
      return;
    }

    let y0 = oy0;
    let x0 = ox0;
    let y1 = oy1;
    let x1 = ox1;
    if (drag.corner === "nw" || drag.corner === "sw") {
      x0 = Math.max(0, Math.min(ox1 - MIN_BOX_SIZE, Math.round(ox0 + dx)));
    }
    if (drag.corner === "ne" || drag.corner === "se") {
      x1 = Math.min(1000, Math.max(ox0 + MIN_BOX_SIZE, Math.round(ox1 + dx)));
    }
    if (drag.corner === "nw" || drag.corner === "ne") {
      y0 = Math.max(0, Math.min(oy1 - MIN_BOX_SIZE, Math.round(oy0 + dy)));
    }
    if (drag.corner === "sw" || drag.corner === "se") {
      y1 = Math.min(1000, Math.max(oy0 + MIN_BOX_SIZE, Math.round(oy1 + dy)));
    }
    onChange(regions.map((r) => (r.id === drag.id ? { ...r, box: [y0, x0, y1, x1] } : r)));
  };

  const handleOverlayPointerUp = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (!drag) return;
    if (ev.currentTarget.hasPointerCapture(ev.pointerId)) {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    }
    if (drag.kind === "draw") {
      const box = normalizeDrawRect(drag.startX, drag.startY, drag.curX, drag.curY);
      if (box[2] - box[0] >= MIN_DRAW_SIZE && box[3] - box[1] >= MIN_DRAW_SIZE) {
        onCreateRegion(box);
      }
    }
    setDrag(null);
  };

  const drawPreviewBox =
    drag && drag.kind === "draw"
      ? normalizeDrawRect(drag.startX, drag.startY, drag.curX, drag.curY)
      : null;

  const corners: ReadonlyArray<{ id: HandleCorner; posClass: string; cursorClass: string }> = [
    { id: "nw", posClass: "-left-1.5 -top-1.5", cursorClass: "cursor-nwse-resize" },
    { id: "ne", posClass: "-right-1.5 -top-1.5", cursorClass: "cursor-nesw-resize" },
    { id: "sw", posClass: "-bottom-1.5 -left-1.5", cursorClass: "cursor-nesw-resize" },
    { id: "se", posClass: "-bottom-1.5 -right-1.5", cursorClass: "cursor-nwse-resize" },
  ];

  return (
    <div
      ref={stageRef}
      className={`loka-checker flex items-center justify-center overflow-hidden rounded-xl border border-[var(--hairline)] p-3 select-none ${
        fullscreen ? "h-full min-h-[260px] w-full" : "h-[320px] w-full"
      }`}
    >
      <div
        style={fitStyle ? { width: fitStyle.width, height: fitStyle.height } : undefined}
        className={`relative leading-none ${fitStyle ? "shrink-0" : "max-h-full max-w-full"}`}
      >
        <img
          ref={imgRef}
          src={imageUrl}
          alt={alt}
          draggable={false}
          onLoad={handleImageLoad}
          className={`block select-none ${fitStyle ? "h-full w-full" : "max-h-full max-w-full object-contain"}`}
        />
        <div
          ref={overlayRef}
          onPointerDown={handleBackdropPointerDown}
          onPointerMove={handleOverlayPointerMove}
          onPointerUp={handleOverlayPointerUp}
          onPointerCancel={handleOverlayPointerUp}
          className={`absolute inset-0 touch-none ${drawMode ? "cursor-crosshair" : "cursor-default"}`}
        >
          {regions.map((reg, idx) => {
            const [y0, x0, y1, x1] = reg.box;
            const isSelected = reg.id === selectedId;
            return (
              <div
                key={reg.id}
                role="button"
                tabIndex={0}
                aria-label={`Text region ${idx + 1}: ${reg.translated_text || reg.source_text || "empty"}`}
                onClick={(ev) => {
                  ev.stopPropagation();
                  onSelect(reg.id);
                }}
                onKeyDown={(ev) => {
                  if (ev.key === "Enter" || ev.key === " ") {
                    ev.preventDefault();
                    onSelect(reg.id);
                  }
                }}
                onPointerDown={(ev) => handleBoxPointerDown(ev, reg)}
                style={{
                  top: `${y0 / 10}%`,
                  left: `${x0 / 10}%`,
                  width: `${Math.max(1.5, (x1 - x0) / 10)}%`,
                  height: `${Math.max(1.5, (y1 - y0) / 10)}%`,
                  backgroundColor: isSelected
                    ? "rgba(245, 78, 0, 0.18)"
                    : "rgba(31, 138, 101, 0.16)",
                  borderColor: isSelected ? "var(--accent)" : "var(--semantic-ok)",
                }}
                className="absolute flex cursor-move items-center justify-center rounded-[4px] border-2"
              >
                <span className="pointer-events-none max-w-full truncate rounded bg-black/75 px-1 py-0.5 text-[10px] font-medium leading-tight text-white">
                  {reg.translated_text || reg.source_text || `#${idx + 1}`}
                </span>
                {isSelected &&
                  corners.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      tabIndex={-1}
                      aria-label={`Resize corner ${c.id}`}
                      onPointerDown={(ev) => handleCornerPointerDown(ev, reg, c.id)}
                      className={`absolute h-3 w-3 rounded-[2px] border border-white bg-[var(--accent)] ${c.posClass} ${c.cursorClass}`}
                    />
                  ))}
              </div>
            );
          })}

          {drawPreviewBox && (
            <div
              style={{
                top: `${drawPreviewBox[0] / 10}%`,
                left: `${drawPreviewBox[1] / 10}%`,
                width: `${(drawPreviewBox[3] - drawPreviewBox[1]) / 10}%`,
                height: `${(drawPreviewBox[2] - drawPreviewBox[0]) / 10}%`,
                borderColor: "var(--accent)",
                backgroundColor: "rgba(245, 78, 0, 0.16)",
              }}
              className="pointer-events-none absolute rounded-[4px] border-2 border-dashed"
            />
          )}
        </div>
      </div>
    </div>
  );
}
