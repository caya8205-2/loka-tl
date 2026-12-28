import { useEffect, useRef, useState } from "react";
import type {
  PointerEvent as ReactPointerEvent,
  SyntheticEvent,
} from "react";
import type { EraseStroke, OverlayRegion } from "../types/loka";

interface ImageRegionEditorProps {
  imageUrl: string;
  draftImageUrl?: string;
  draftVersion?: number;
  alt: string;
  regions: OverlayRegion[];
  selectedId: string;
  drawMode: boolean;
  activeLayer?: "text" | "base";
  brushMode?: "erase" | "restore";
  brushSize?: number;
  canvasScale?: number;
  padX?: number;
  padY?: number;
  fullscreen?: boolean;
  onSelect: (id: string) => void;
  onChange: (next: OverlayRegion[]) => void;
  onCommit?: (next: OverlayRegion[]) => void;
  onCreateRegion: (box: [number, number, number, number]) => void;
  onCommitStroke?: (stroke: EraseStroke) => void;
}

type HandleId = "nw" | "ne" | "sw" | "se" | "n" | "s" | "w" | "e";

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
      corner: HandleId;
      startX: number;
      startY: number;
      originBox: [number, number, number, number];
    };

const MIN_BOX_SIZE = 15;
const MIN_DRAW_SIZE = 20;
const STAGE_PAD = 24;
const MIN_ZOOM = 0.5;
const MAX_ZOOM = 6;

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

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
  draftImageUrl,
  draftVersion = 0,
  alt,
  regions,
  selectedId,
  drawMode,
  activeLayer = "text",
  brushMode = "erase",
  brushSize = 28,
  canvasScale = 1,
  padX = 0,
  padY = 0,
  fullscreen = false,
  onSelect,
  onChange,
  onCommit,
  onCreateRegion,
  onCommitStroke,
}: ImageRegionEditorProps) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const strokeCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const strokePtsRef = useRef<Array<[number, number]>>([]);
  const brushingRef = useRef(false);
  const latestRegionsRef = useRef<OverlayRegion[]>(regions);
  const dragDirtyRef = useRef(false);
  const panRef = useRef<{ startX: number; startY: number; originX: number; originY: number } | null>(null);
  const nudgeTimerRef = useRef<number | null>(null);
  const onChangeRef = useRef(onChange);
  const onCommitRef = useRef(onCommit);
  onChangeRef.current = onChange;
  onCommitRef.current = onCommit;
  latestRegionsRef.current = regions;
  const [drag, setDrag] = useState<DragState | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [spaceHeld, setSpaceHeld] = useState(false);
  const [isPanning, setIsPanning] = useState(false);
  const [stageSize, setStageSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [natSize, setNatSize] = useState<{ w: number; h: number }>({ w: 0, h: 0 });
  const [brushCursor, setBrushCursor] = useState<{ x: number; y: number } | null>(null);
  const zoomRef = useRef(zoom);
  const panStateRef = useRef(pan);
  zoomRef.current = zoom;
  panStateRef.current = pan;

  useEffect(() => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  }, [imageUrl]);

  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      if (isEditableTarget(ev.target)) return;
      if (ev.code === "Space") {
        setSpaceHeld(true);
        ev.preventDefault();
        return;
      }
      if (activeLayer !== "text" || !selectedId) return;
      let dx = 0;
      let dy = 0;
      const step = ev.shiftKey ? 10 : 1;
      if (ev.key === "ArrowLeft") dx = -step;
      else if (ev.key === "ArrowRight") dx = step;
      else if (ev.key === "ArrowUp") dy = -step;
      else if (ev.key === "ArrowDown") dy = step;
      else return;

      const curList = latestRegionsRef.current;
      const target = curList.find((r) => r.id === selectedId);
      if (!target) return;
      ev.preventDefault();
      const [y0, x0, y1, x1] = target.box;
      const boxW = x1 - x0;
      const boxH = y1 - y0;
      const nx0 = Math.max(0, Math.min(1000 - boxW, x0 + dx));
      const ny0 = Math.max(0, Math.min(1000 - boxH, y0 + dy));
      if (nx0 === x0 && ny0 === y0) return;
      const next = curList.map((r) =>
        r.id === selectedId
          ? { ...r, box: [ny0, nx0, ny0 + boxH, nx0 + boxW] as [number, number, number, number] }
          : r
      );
      latestRegionsRef.current = next;
      onChangeRef.current(next);
      if (nudgeTimerRef.current !== null) {
        window.clearTimeout(nudgeTimerRef.current);
      }
      nudgeTimerRef.current = window.setTimeout(() => {
        nudgeTimerRef.current = null;
        onCommitRef.current?.(latestRegionsRef.current);
      }, 140);
    };
    const onKeyUp = (ev: KeyboardEvent) => {
      if (ev.code === "Space") {
        setSpaceHeld(false);
      }
    };
    const onBlur = () => setSpaceHeld(false);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
      if (nudgeTimerRef.current !== null) {
        window.clearTimeout(nudgeTimerRef.current);
        nudgeTimerRef.current = null;
      }
    };
  }, [activeLayer, selectedId]);

  const applyZoom = (nextRaw: number, clientX?: number, clientY?: number) => {
    const curZoom = zoomRef.current;
    const curPan = panStateRef.current;
    const nextZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(nextRaw * 100) / 100));
    if (nextZoom === curZoom) return;
    if (clientX !== undefined && clientY !== undefined && stageRef.current) {
      const rect = stageRef.current.getBoundingClientRect();
      const ox = clientX - (rect.left + rect.width / 2);
      const oy = clientY - (rect.top + rect.height / 2);
      const ratio = nextZoom / curZoom;
      setPan({
        x: Math.round(ox - (ox - curPan.x) * ratio),
        y: Math.round(oy - (oy - curPan.y) * ratio),
      });
    }
    setZoom(nextZoom);
  };

  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    const onWheel = (ev: WheelEvent) => {
      if (ev.target instanceof Element && ev.target.closest("[data-zoom-controls]")) return;
      ev.preventDefault();
      const factor = ev.deltaY < 0 ? 1.15 : 1 / 1.15;
      applyZoom(zoomRef.current * factor, ev.clientX, ev.clientY);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  const handleStagePointerDown = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (ev.button === 1 || (ev.button === 0 && spaceHeld)) {
      ev.preventDefault();
      ev.stopPropagation();
      ev.currentTarget.setPointerCapture(ev.pointerId);
      panRef.current = {
        startX: ev.clientX,
        startY: ev.clientY,
        originX: panStateRef.current.x,
        originY: panStateRef.current.y,
      };
      setIsPanning(true);
    }
  };

  const handleStagePointerMove = (ev: ReactPointerEvent<HTMLDivElement>) => {
    const p = panRef.current;
    if (!p) return;
    setPan({
      x: Math.round(p.originX + (ev.clientX - p.startX)),
      y: Math.round(p.originY + (ev.clientY - p.startY)),
    });
  };

  const handleStagePointerUp = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (!panRef.current) return;
    if (ev.currentTarget.hasPointerCapture(ev.pointerId)) {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    }
    panRef.current = null;
    setIsPanning(false);
  };

  useEffect(() => {
    const cv = strokeCanvasRef.current;
    if (!cv) return;
    const ctx = cv.getContext("2d");
    if (ctx) ctx.clearRect(0, 0, cv.width, cv.height);
  }, [draftVersion, imageUrl, activeLayer]);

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

  // Compute exact fitted outer canvas box using expanded logical dimensions so overlay stays 1:1.
  const padFactorX = 1 + (2 * Math.max(0, padX)) / 100;
  const padFactorY = 1 + (2 * Math.max(0, padY)) / 100;
  const showingDraft = Boolean(draftImageUrl) && drag === null;
  const activeSrc = showingDraft && draftImageUrl ? draftImageUrl : imageUrl;
  const effNatW = natSize.w > 0 ? natSize.w * (showingDraft ? 1 : padFactorX) * (showingDraft ? 1 : Math.max(1, canvasScale)) : 0;
  // When peeking unpadded base while dragging, expand using the saved aspect ratio.
  const logicalW = showingDraft ? natSize.w : natSize.w * padFactorX;
  const logicalH = showingDraft ? natSize.h : natSize.h * padFactorY;
  let fitStyle: { width: number; height: number } | undefined;
  if (stageSize.w > 0 && stageSize.h > 0 && logicalW > 0 && logicalH > 0) {
    const availW = Math.max(40, stageSize.w - STAGE_PAD);
    const availH = Math.max(40, stageSize.h - STAGE_PAD);
    const scale = Math.min(availW / logicalW, availH / logicalH);
    fitStyle = {
      width: Math.max(1, Math.floor(logicalW * scale)),
      height: Math.max(1, Math.floor(logicalH * scale)),
    };
  }
  const brushRefW = effNatW > 0 ? effNatW : natSize.w;

  const pointerToNorm = (clientX: number, clientY: number): [number, number] | null => {
    const el = overlayRef.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const nx = ((clientX - rect.left) / rect.width) * 1000;
    const ny = ((clientY - rect.top) / rect.height) * 1000;
    return [clamp1000(nx), clamp1000(ny)];
  };

  const drawPreviewBox = (pts: Array<[number, number]>) => {
    const cv = strokeCanvasRef.current;
    if (!cv || !fitStyle || brushRefW <= 0) return;
    const ctx = cv.getContext("2d");
    if (!ctx) return;
    const scale = fitStyle.width / brushRefW;
    const diam = Math.max(2, brushSize * scale);
    ctx.strokeStyle =
      brushMode === "erase" ? "rgba(245, 78, 0, 0.55)" : "rgba(31, 138, 101, 0.55)";
    ctx.fillStyle = ctx.strokeStyle;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.lineWidth = diam;
    if (pts.length === 1) {
      ctx.beginPath();
      ctx.arc(
        (pts[0][0] * cv.width) / 1000,
        (pts[0][1] * cv.height) / 1000,
        diam / 2,
        0,
        Math.PI * 2
      );
      ctx.fill();
      return;
    }
    const a = pts[pts.length - 2];
    const b = pts[pts.length - 1];
    ctx.beginPath();
    ctx.moveTo((a[0] * cv.width) / 1000, (a[1] * cv.height) / 1000);
    ctx.lineTo((b[0] * cv.width) / 1000, (b[1] * cv.height) / 1000);
    ctx.stroke();
  };

  const handleBackdropPointerDown = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (ev.button !== 0 || spaceHeld) return;
    if (activeLayer === "base") {
      const pt = pointerToNorm(ev.clientX, ev.clientY);
      if (!pt) return;
      ev.currentTarget.setPointerCapture(ev.pointerId);
      brushingRef.current = true;
      strokePtsRef.current = [pt];
      drawPreviewBox(strokePtsRef.current);
      return;
    }
    if (!drawMode) return;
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
    if (ev.button !== 0 || spaceHeld) return;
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
    corner: HandleId
  ) => {
    if (ev.button !== 0 || spaceHeld) return;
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
    if (panRef.current) return;
    if (activeLayer === "base") {
      const el = overlayRef.current;
      if (el) {
        const rect = el.getBoundingClientRect();
        const curZoom = zoomRef.current || 1;
        setBrushCursor({
          x: (ev.clientX - rect.left) / curZoom,
          y: (ev.clientY - rect.top) / curZoom,
        });
      }
      if (!brushingRef.current) return;
      const pt = pointerToNorm(ev.clientX, ev.clientY);
      if (!pt) return;
      const pts = strokePtsRef.current;
      const last = pts[pts.length - 1];
      if (!last || Math.hypot(pt[0] - last[0], pt[1] - last[1]) >= 3) {
        pts.push(pt);
        drawPreviewBox(pts);
      }
      return;
    }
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
      const next = regions.map((r) =>
        r.id === drag.id ? { ...r, box: [ny0, nx0, ny0 + boxH, nx0 + boxW] as [number, number, number, number] } : r
      );
      dragDirtyRef.current = true;
      latestRegionsRef.current = next;
      onChange(next);
      return;
    }

    let y0 = oy0;
    let x0 = ox0;
    let y1 = oy1;
    let x1 = ox1;
    if (drag.corner.includes("w")) {
      x0 = Math.max(0, Math.min(ox1 - MIN_BOX_SIZE, Math.round(ox0 + dx)));
    }
    if (drag.corner.includes("e")) {
      x1 = Math.min(1000, Math.max(ox0 + MIN_BOX_SIZE, Math.round(ox1 + dx)));
    }
    if (drag.corner.includes("n")) {
      y0 = Math.max(0, Math.min(oy1 - MIN_BOX_SIZE, Math.round(oy0 + dy)));
    }
    if (drag.corner.includes("s")) {
      y1 = Math.min(1000, Math.max(oy0 + MIN_BOX_SIZE, Math.round(oy1 + dy)));
    }
    const next = regions.map((r) =>
      r.id === drag.id ? { ...r, box: [y0, x0, y1, x1] as [number, number, number, number] } : r
    );
    dragDirtyRef.current = true;
    latestRegionsRef.current = next;
    onChange(next);
  };

  const handleOverlayPointerUp = (ev: ReactPointerEvent<HTMLDivElement>) => {
    if (brushingRef.current) {
      if (ev.currentTarget.hasPointerCapture(ev.pointerId)) {
        ev.currentTarget.releasePointerCapture(ev.pointerId);
      }
      brushingRef.current = false;
      const pts = strokePtsRef.current;
      strokePtsRef.current = [];
      if (pts.length > 0 && onCommitStroke) {
        onCommitStroke({ mode: brushMode, size: brushSize, points: pts });
      }
      return;
    }
    if (!drag) return;
    if (ev.currentTarget.hasPointerCapture(ev.pointerId)) {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
    }
    if (drag.kind === "draw") {
      const box = normalizeDrawRect(drag.startX, drag.startY, drag.curX, drag.curY);
      if (box[2] - box[0] >= MIN_DRAW_SIZE && box[3] - box[1] >= MIN_DRAW_SIZE) {
        onCreateRegion(box);
      }
    } else if (dragDirtyRef.current && onCommit) {
      onCommit(latestRegionsRef.current);
    }
    dragDirtyRef.current = false;
    setDrag(null);
  };

  const drawPreviewBoxRect =
    drag && drag.kind === "draw"
      ? normalizeDrawRect(drag.startX, drag.startY, drag.curX, drag.curY)
      : null;

  const handles: ReadonlyArray<{
    id: HandleId;
    posClass: string;
    cursorClass: string;
    shapeClass: string;
    baseTransform: string;
  }> = [
    { id: "nw", posClass: "-left-1.5 -top-1.5", cursorClass: "cursor-nwse-resize", shapeClass: "h-3 w-3", baseTransform: "" },
    { id: "ne", posClass: "-right-1.5 -top-1.5", cursorClass: "cursor-nesw-resize", shapeClass: "h-3 w-3", baseTransform: "" },
    { id: "sw", posClass: "-bottom-1.5 -left-1.5", cursorClass: "cursor-nesw-resize", shapeClass: "h-3 w-3", baseTransform: "" },
    { id: "se", posClass: "-bottom-1.5 -right-1.5", cursorClass: "cursor-nwse-resize", shapeClass: "h-3 w-3", baseTransform: "" },
    { id: "n", posClass: "-top-1.5 left-1/2", cursorClass: "cursor-ns-resize", shapeClass: "h-2.5 w-4", baseTransform: "translateX(-50%)" },
    { id: "s", posClass: "-bottom-1.5 left-1/2", cursorClass: "cursor-ns-resize", shapeClass: "h-2.5 w-4", baseTransform: "translateX(-50%)" },
    { id: "w", posClass: "-left-1.5 top-1/2", cursorClass: "cursor-ew-resize", shapeClass: "h-4 w-2.5", baseTransform: "translateY(-50%)" },
    { id: "e", posClass: "-right-1.5 top-1/2", cursorClass: "cursor-ew-resize", shapeClass: "h-4 w-2.5", baseTransform: "translateY(-50%)" },
  ];
  const handleScale = Math.max(0.35, Math.min(1.1, 1 / zoom));

  return (
    <div
      ref={stageRef}
      onPointerDownCapture={handleStagePointerDown}
      onPointerMove={handleStagePointerMove}
      onPointerUp={handleStagePointerUp}
      onPointerCancel={handleStagePointerUp}
      className={`loka-checker relative flex items-center justify-center overflow-hidden rounded-xl border border-[var(--hairline)] p-3 select-none ${
        isPanning ? "cursor-grabbing" : spaceHeld ? "cursor-grab" : ""
      } ${fullscreen ? "h-full min-h-[260px] w-full" : "h-[320px] w-full"}`}
    >
      <div
        style={{
          ...(fitStyle ? { width: fitStyle.width, height: fitStyle.height } : {}),
          transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
          transformOrigin: "center center",
        }}
        className={`relative flex items-center justify-center leading-none outline outline-1 outline-[var(--hairline-strong)] ${fitStyle ? "shrink-0" : "max-h-full max-w-full"}`}
      >
        <img
          ref={imgRef}
          src={activeSrc}
          alt={alt}
          draggable={false}
          onLoad={handleImageLoad}
          style={
            !showingDraft && (padX > 0 || padY > 0)
              ? {
                  width: `${100 / padFactorX}%`,
                  height: `${100 / padFactorY}%`,
                }
              : undefined
          }
          className={`block select-none ${
            !showingDraft && (padX > 0 || padY > 0)
              ? "object-contain"
              : fitStyle
                ? "h-full w-full"
                : "max-h-full max-w-full object-contain"
          }`}
        />
        <canvas
          ref={strokeCanvasRef}
          width={fitStyle?.width ?? 1}
          height={fitStyle?.height ?? 1}
          className="pointer-events-none absolute inset-0 h-full w-full"
        />
        <div
          ref={overlayRef}
          onPointerDown={handleBackdropPointerDown}
          onPointerMove={handleOverlayPointerMove}
          onPointerUp={handleOverlayPointerUp}
          onPointerCancel={handleOverlayPointerUp}
          onPointerLeave={() => setBrushCursor(null)}
          className={`absolute inset-0 touch-none ${
            activeLayer === "base"
              ? "cursor-none"
              : drawMode
                ? "cursor-crosshair"
                : "cursor-default"
          }`}
        >
          {activeLayer === "text" &&
            regions.map((reg, idx) => {
              const [y0, x0, y1, x1] = reg.box;
              const isSelected = reg.id === selectedId;
              const isErase = reg.kind === "erase";
              return (
                <div
                  key={reg.id}
                  role="button"
                  tabIndex={0}
                  aria-label={
                    isErase
                      ? `Erase box ${idx + 1}`
                      : `Text region ${idx + 1}: ${reg.translated_text || reg.source_text || "empty"}`
                  }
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
                    backgroundColor: showingDraft
                      ? "transparent"
                      : isErase
                        ? "rgba(220, 38, 38, 0.16)"
                        : isSelected
                          ? "rgba(245, 78, 0, 0.18)"
                          : "rgba(31, 138, 101, 0.16)",
                    borderColor: isErase
                      ? "var(--semantic-err)"
                      : isSelected
                        ? "var(--accent)"
                        : "var(--semantic-ok)",
                  }}
                  className={`absolute flex cursor-move items-center justify-center rounded-[4px] ${
                    showingDraft ? "border border-dashed" : "border-2"
                  }`}
                >
                  {!showingDraft && (
                    <span className="pointer-events-none max-w-full truncate rounded bg-black/75 px-1 py-0.5 text-[10px] font-medium leading-tight text-white">
                      {isErase
                        ? "ERASE"
                        : reg.translated_text || reg.source_text || `#${idx + 1}`}
                    </span>
                  )}
                  {isSelected &&
                    handles.map((h) => (
                      <button
                        key={h.id}
                        type="button"
                        tabIndex={-1}
                        aria-label={`Resize ${h.id}`}
                        style={{
                          transform: h.baseTransform
                            ? `${h.baseTransform} scale(${handleScale})`
                            : `scale(${handleScale})`,
                        }}
                        onPointerDown={(ev) => handleCornerPointerDown(ev, reg, h.id)}
                        className={`absolute rounded-[2px] border border-white bg-[var(--accent)] ${h.shapeClass} ${h.posClass} ${h.cursorClass}`}
                      />
                    ))}
                </div>
              );
            })}

          {activeLayer === "base" && !spaceHeld && !isPanning && brushCursor && fitStyle && brushRefW > 0 && (
            <div
              style={{
                left: brushCursor.x,
                top: brushCursor.y,
                width: Math.max(4, brushSize * (fitStyle.width / brushRefW)),
                height: Math.max(4, brushSize * (fitStyle.width / brushRefW)),
                borderColor: brushMode === "erase" ? "var(--accent)" : "var(--semantic-ok)",
              }}
              className="pointer-events-none absolute -translate-x-1/2 -translate-y-1/2 rounded-full border-2 bg-white/10"
            />
          )}

          {drawPreviewBoxRect && (
            <div
              style={{
                top: `${drawPreviewBoxRect[0] / 10}%`,
                left: `${drawPreviewBoxRect[1] / 10}%`,
                width: `${(drawPreviewBoxRect[3] - drawPreviewBoxRect[1]) / 10}%`,
                height: `${(drawPreviewBoxRect[2] - drawPreviewBoxRect[0]) / 10}%`,
                borderColor: "var(--accent)",
                backgroundColor: "rgba(245, 78, 0, 0.16)",
              }}
              className="pointer-events-none absolute rounded-[4px] border-2 border-dashed"
            />
          )}
        </div>
      </div>

      {/* Compact zoom/pan control pill */}
      <div
        data-zoom-controls=""
        onPointerDown={(ev) => ev.stopPropagation()}
        className="absolute bottom-2.5 right-2.5 z-20 inline-flex items-center gap-0.5 rounded-lg border border-[var(--card-border)] bg-[var(--card)]/95 p-0.5 shadow-sm backdrop-blur-xs"
      >
        <button
          type="button"
          aria-label="Zoom out"
          onClick={() => applyZoom(zoom / 1.25)}
          className="flex h-6 w-6 cursor-pointer items-center justify-center rounded-md text-[13px] font-semibold text-[var(--body)] hover:bg-[var(--canvas-soft)] hover:text-[var(--ink)]"
        >
          -
        </button>
        <button
          type="button"
          title="Reset zoom and pan (scroll to zoom, Space or middle-drag to pan, arrows to nudge)"
          onClick={() => {
            setZoom(1);
            setPan({ x: 0, y: 0 });
          }}
          className="flex h-6 min-w-[44px] cursor-pointer items-center justify-center rounded-md px-1 font-mono-ui text-[10.5px] tabular-nums text-[var(--ink)] hover:bg-[var(--canvas-soft)]"
        >
          {Math.round(zoom * 100)}%
        </button>
        <button
          type="button"
          aria-label="Zoom in"
          onClick={() => applyZoom(zoom * 1.25)}
          className="flex h-6 w-6 cursor-pointer items-center justify-center rounded-md text-[13px] font-semibold text-[var(--body)] hover:bg-[var(--canvas-soft)] hover:text-[var(--ink)]"
        >
          +
        </button>
      </div>
    </div>
  );
}
