import { useEffect, useMemo, useRef, useState, type ComponentProps, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { Maximize2, MousePointer2, Move as MoveIcon, Rotate3D, RotateCcw, Scaling } from "lucide-react";
import type { PrevisLayout, PrevisProp, PrevisSubject } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";

const coverage: Record<string, number> = {
  extreme_wide: 8, wide: 4, full: 1.15, medium_full: 1,
  medium: 0.7, medium_close: 0.5, close: 0.34, extreme_close: 0.2,
};
const focusBySize: Record<string, number> = { medium: .75, medium_close: .82, close: .89, extreme_close: .91 };
const radians = Math.PI / 180;
const characterColors = [[.09, .28, .65], [.66, .13, .10], [.21, .46, .29], [.62, .39, .12], [.43, .27, .53]];
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
const round = (value: number) => Math.round(value * 100) / 100;
type Point = [number, number, number];
type Screen = [number, number];
type Mode = "orbit" | "front" | "right" | "top" | "camera";
type Axis = 0 | 1 | 2;
type Tool = "g" | "r" | "s";
type View = { mode: Mode; yaw: number; pitch: number; zoom: number; offset: Screen; focus?: Point };
export type PrevisSelection = { kind: "subject" | "prop"; index: number };
type Placeable = PrevisSubject | PrevisProp;
type Move = { tool: Tool; selection: PrevisSelection; source: Placeable; origin: Screen; cursor: Screen; axis?: Axis; numeric: string; pointer?: number };
type Navigation = { pointer: number; origin: Screen; view: View; pan: boolean };
type Project = (point: Point) => Screen | undefined;
const initialView: View = { mode: "orbit", yaw: 0.6, pitch: 0.55, zoom: 1, offset: [0, 0] };
const views: { id: Mode; label: string; key: string }[] = [
  { id: "orbit", label: "自由视图", key: "" }, { id: "front", label: "前视", key: "1" },
  { id: "right", label: "右视", key: "3" }, { id: "top", label: "顶视", key: "7" },
  { id: "camera", label: "相机视图", key: "0" },
];
const tools = [{ id: "g", label: "移动", icon: MoveIcon }, { id: "r", label: "旋转", icon: Rotate3D },
  { id: "s", label: "缩放", icon: Scaling }] as const;

export function PrevisToolButton({ label, children, ...props }: Pick<ComponentProps<typeof Button>,
  "onClick" | "disabled" | "aria-pressed" | "aria-keyshortcuts" | "children"> & { label: string }) {
  return <Button type="button" variant="ghost" className="previs-tool-button" aria-label={label} {...props}>
    {children}
    <span className="previs-tool-label" aria-hidden="true">{label}</span>
  </Button>;
}

const turn = (angle: number) => Math.atan2(Math.sin(angle), Math.cos(angle));
const degrees = (angle: number) => round(turn(angle * radians) / radians);
const dot = (a: Point, b: Point) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const subtract = (a: Point, b: Point): Point => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const unit = (point: Point): Point => {
  const len = Math.hypot(...point) || 1;
  return [point[0] / len, point[1] / len, point[2] / len];
};
function contains(points: Screen[], [x, y]: Screen) {
  let inside = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i++) {
    const [xi, yi] = points[i], [xj, yj] = points[j];
    if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function previsPlacement(layout: PrevisLayout) {
  if (layout.placement) return layout.placement;
  const tallest = layout.subjects.length ? Math.max(...layout.subjects.map(actor => actor.height_cm)) / 100 : 1.68;
  return { azimuth_deg: layout.shot.azimuth_deg, distance: (coverage[layout.shot.shot_size] ?? .7) * tallest * layout.shot.lens_mm / 24 };
}

function scene(layout: PrevisLayout) {
  const yaw = layout.shot.azimuth_deg * radians;
  const pitch = layout.shot.angle_deg * radians;
  const tallest = layout.subjects.length ? Math.max(...layout.subjects.map(actor => actor.height_cm)) / 100 : 1.68;
  const lens = layout.shot.lens_mm;
  const distance = (coverage[layout.shot.shot_size] ?? 0.7) * tallest * lens / 24;
  const focus: Point = [0, 0, layout.motion?.aimHeight ?? tallest * (focusBySize[layout.shot.shot_size] ?? .55)];
  const camera: Point = [Math.sin(yaw) * distance, -Math.cos(yaw) * distance, focus[2] + Math.sin(pitch) * distance];
  const placement = previsPlacement(layout);
  const basis = placement.azimuth_deg * radians;
  const world = (x: number, depth: number, elevation = 0, angle = basis, center = placement.distance): Point => [
    x * Math.cos(angle) - (depth - center) * Math.sin(angle),
    x * Math.sin(angle) + (depth - center) * Math.cos(angle), elevation,
  ];
  return { camera, focus, distance, world, yaw, lens, basis, placement };
}

function projection(stage: ReturnType<typeof scene>, view: View, size: Screen, radius: number) {
  const [width, height] = size;
  const cx = width / 2 + view.offset[0], cy = height / 2 + view.offset[1];
  const scale = Math.min(width, height) / (2.5 * radius) * view.zoom;
  let project: Project;
  let depth: (point: Point) => number;
  let frame: Screen | undefined;
  if (view.mode === "camera") {
    const forward = unit(subtract(stage.focus, stage.camera));
    const right: Point = [Math.cos(stage.yaw), Math.sin(stage.yaw), 0];
    const up = unit([-right[1] * forward[2], right[0] * forward[2], right[1] * forward[0] - right[0] * forward[1]]);
    const frameHeight = Math.max(1, Math.min(height - 100, (width - 110) * 384 / 640)) * view.zoom;
    frame = [frameHeight * 640 / 384, frameHeight];
    const focal = frameHeight * stage.lens / 24;
    depth = point => dot(subtract(point, stage.camera), forward);
    project = point => {
      const offset = subtract(point, stage.camera);
      const distance = dot(offset, forward);
      return distance > 0.08 ? [cx + dot(offset, right) * focal / distance, cy + dot(offset, up) * focal / distance] : undefined;
    };
  } else {
    const yaw = view.mode === "right" ? Math.PI / 2 : view.mode === "orbit" ? view.yaw : 0;
    const pitch = view.mode === "top" ? Math.PI / 2 : view.mode === "orbit" ? view.pitch : 0;
    const pivot = view.focus ?? stage.focus;
    const right: Point = [Math.cos(yaw), Math.sin(yaw), 0];
    const down: Point = [Math.sin(yaw) * Math.sin(pitch), -Math.cos(yaw) * Math.sin(pitch), -Math.cos(pitch)];
    const forward: Point = [-Math.sin(yaw) * Math.cos(pitch), Math.cos(yaw) * Math.cos(pitch), -Math.sin(pitch)];
    depth = point => dot(subtract(point, pivot), forward);
    project = point => {
      const delta = subtract(point, pivot);
      const distance = radius * 3.7;
      const away = distance + dot(delta, forward);
      const factor = view.mode === "orbit" && away > .08 ? distance / away : 1;
      return view.mode === "orbit" && away <= .08 ? undefined
        : [cx + dot(delta, right) * scale * factor, cy + dot(delta, down) * scale * factor];
    };
  }
  return { project, depth, scale, frame, center: [cx, cy] as Screen };
}

function transformed(move: Move, stage: ReturnType<typeof scene>, screen: ReturnType<typeof projection>): Placeable {
  const { source, origin, cursor } = move;
  const numeric = move.numeric.trim() && Number.isFinite(Number(move.numeric)) ? Number(move.numeric) : undefined;
  const dx = cursor[0] - origin[0], dy = cursor[1] - origin[1];
  if (move.tool === "s") {
    const factor = numeric ?? Math.exp((dx - dy) / 180);
    if ("height_cm" in source) return { ...source, height_cm: round(clamp(source.height_cm * factor, 10, 400)) };
    const dimension = (value: number) => round(clamp(value * factor, .01, 60));
    return { ...source, w: dimension(source.w), d: dimension(source.d), h: dimension(source.h) };
  }
  if (move.tool === "r") {
    const angle = (source.rotation_deg ?? 0) + (numeric ?? dx * 0.7);
    return { ...source, rotation_deg: degrees(angle) };
  }
  const startDepth = source.z || stage.placement.distance;
  const axis = move.axis ?? (numeric === undefined ? undefined : 0);
  const anchor = stage.world(source.x, startDepth, source.elevation_m);
  const start = screen.project(anchor);
  const axes = ([0, 1, 2] as const).map(index => {
    const point = [...anchor] as Point;
    point[index] += 0.1;
    const end = screen.project(point);
    return start && end ? [(end[0] - start[0]) * 10, (end[1] - start[1]) * 10] : [0, 0];
  });
  const delta: Point = [0, 0, 0];
  if (axis != null) {
    const [ax, ay] = axes[axis];
    const sum = ax * ax + ay * ay;
    delta[axis] = numeric ?? (sum > 0.01 ? (dx * ax + dy * ay) / sum : (axis === 0 ? dx : -dy) / screen.scale);
  } else {
    const [[ax, ay], [bx, by]] = axes;
    const det = ax * by - ay * bx;
    if (Math.abs(det) > 0.01) {
      delta[0] = (dx * by - dy * bx) / det;
      delta[1] = (dy * ax - dx * ay) / det;
    } else {
      delta[0] = dx / screen.scale;
      delta[1] = -dy / screen.scale;
    }
  }
  if (axis === 2) return { ...source, elevation_m: round(clamp((source.elevation_m ?? 0) + delta[2], -20, 40)) };
  return { ...source, x: round(clamp(source.x + delta[0] * Math.cos(stage.basis) + delta[1] * Math.sin(stage.basis), -60, 60)),
    z: round(clamp(startDepth - delta[0] * Math.sin(stage.basis) + delta[1] * Math.cos(stage.basis), 0.06, 120)) };
}

export function PrevisViewport({ layout, selected, disabled, onSelect, onTransform, actions }: {
  layout: PrevisLayout; selected?: PrevisSelection; disabled: boolean; onSelect: (selection?: PrevisSelection) => void;
  onTransform: (selection: PrevisSelection, item: Placeable) => void; actions?: ReactNode;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const mouse = useRef<Screen | undefined>(undefined);
  const navigation = useRef<Navigation | undefined>(undefined);
  const [size, setSize] = useState<Screen>([720, 460]);
  const [view, setView] = useState<View>(initialView);
  const [tool, setTool] = useState<Tool | "select">("select");
  const [move, setMove] = useState<Move>();
  const stage = useMemo(() => scene(layout), [layout]);
  const props = layout.set ?? [];
  const pointFor = (item: Placeable) => stage.world(item.x, item.z || stage.placement.distance, item.elevation_m);
  const radius = Math.max(2, Math.min(20, stage.distance * 1.1), ...layout.subjects.map(actor => Math.hypot(...pointFor(actor))),
    ...props.map(prop => Math.hypot(...pointFor(prop)) + Math.max(prop.w, prop.d, prop.h) / 2));
  const screen = projection(stage, view, size, radius);
  const moved = move && transformed(move, stage, screen);
  const actors = moved && "height_cm" in moved ? layout.subjects.map((actor, i) => i === move!.selection.index ? moved : actor) : layout.subjects;
  const objects = moved && "w" in moved ? props.map((prop, i) => i === move!.selection.index ? moved : prop) : props;
  const selectedItem = selected && (selected.kind === "subject" ? layout.subjects[selected.index] : props[selected.index]);
  const hits = useRef<{ points: Screen[]; selection: PrevisSelection }[]>([]);

  useEffect(() => {
    const surface = canvas.current;
    if (!surface) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width && height) setSize([width, height]);
    });
    observer.observe(surface);
    const zoom = (event: WheelEvent) => {
      event.preventDefault();
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? surface.clientHeight : 1);
      setView(current => ({ ...current, zoom: clamp(current.zoom * Math.exp(-delta * 0.0015), 0.15, 12) }));
    };
    surface.addEventListener("wheel", zoom, { passive: false });
    return () => { observer.disconnect(); surface.removeEventListener("wheel", zoom); };
  }, []);

  useEffect(() => {
    const surface = canvas.current;
    const ctx = surface?.getContext("2d");
    if (!surface || !ctx) return;
    const labelFont = "12px " + getComputedStyle(surface).fontFamily;
    const [width, height] = size;
    const density = window.devicePixelRatio || 1;
    const px = Math.round(width * density), py = Math.round(height * density);
    if (surface.width !== px) surface.width = px;
    if (surface.height !== py) surface.height = py;
    ctx.setTransform(density, 0, 0, density, 0, 0);
    hits.current = [];
    ctx.clearRect(0, 0, width, height);
    const path = (points: Point[], stroke: string, weight = 1, fill?: string) => {
      const mapped = points.map(screen.project);
      if (mapped.some(point => !point)) return;
      ctx.beginPath();
      mapped.forEach((point, index) => {
        if (!point) return;
        if (index) ctx.lineTo(...point); else ctx.moveTo(...point);
      });
      if (fill) { ctx.closePath(); ctx.fillStyle = fill; ctx.fill(); }
      ctx.strokeStyle = stroke;
      ctx.lineWidth = weight;
      ctx.stroke();
    };
    const area = Math.max(5, Math.min(100, Math.ceil(radius * 1.6)));
    const step = Math.max(1, Math.round(area / 14));
    if (view.mode !== "camera") {
      for (let n = -area; n <= area; n += step) {
        path([[n, -area, 0], [n, area, 0]], "#adadb83a");
        path([[-area, n, 0], [area, n, 0]], "#adadb83a");
      }
      path([[-area, 0, 0], [area, 0, 0]], "#925357");
      path([[0, -area, 0], [0, area, 0]], "#437966");
      const depth = Math.max(0.4, stage.distance * 0.37);
      const halfH = depth * 12 / stage.lens;
      const halfW = halfH * 640 / 384;
      const at = stage.camera[2] + (stage.focus[2] - stage.camera[2]) * 0.37;
      const frustum = (x: number, z: number) => stage.world(x, depth, z, stage.yaw, stage.distance);
      const corners = [frustum(-halfW, at + halfH), frustum(halfW, at + halfH),
        frustum(halfW, at - halfH), frustum(-halfW, at - halfH)];
      corners.forEach(corner => path([stage.camera, corner], "#4e8b86"));
      path([...corners, corners[0]], "#86d3c8", 1.5);
      const p = screen.project(stage.camera);
      if (p) { ctx.fillStyle = "#9cddd4"; ctx.font = labelFont; ctx.fillText("相机", p[0] + 9, p[1] - 6); }
    } else if (screen.frame) {
      const [fw, fh] = screen.frame, [cx, cy] = screen.center;
      ctx.fillStyle = "#19242d";
      ctx.fillRect(cx - fw / 2, cy - fh / 2, fw, fh);
      ctx.strokeStyle = "#80bab4";
      ctx.strokeRect(cx - fw / 2, cy - fh / 2, fw, fh);
    }
    if (screen.frame) {
      const [fw, fh] = screen.frame, [cx, cy] = screen.center;
      ctx.save();
      ctx.beginPath();
      ctx.rect(cx - fw / 2, cy - fh / 2, fw, fh);
      ctx.clip();
    }
    const faces: { depth: number; draw: () => void }[] = [];
    const labels: { point: Point; text: string; color: string }[] = [];
    const box = (base: Point[], tall: number, stroke: string, fills: string[], selection: PrevisSelection) => {
      const top = base.map(([x, y, z]): Point => [x, y, z + tall]);
      const sides = base.map((point, n) => [point, base[(n + 1) % 4], top[(n + 1) % 4], top[n]]);
      [...sides, base, top].forEach((points, n) => {
        const mapped = points.map(screen.project);
        if (!mapped.every((point): point is Screen => !!point)) return;
        faces.push({ depth: points.reduce((sum, point) => sum + screen.depth(point), 0) / points.length,
          draw: () => {
            path(points, stroke, 1, fills[n % fills.length]);
            hits.current.push({ points: mapped, selection });
          } });
      });
    };
    for (const [index, prop] of objects.entries()) {
      const origin = pointFor(prop);
      const rad = (prop.rotation_deg ?? 0) * radians;
      const cos = Math.cos(rad), sin = Math.sin(rad);
      const base = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]): Point =>
        [origin[0] + x * prop.w / 2 * cos - y * prop.d / 2 * sin,
          origin[1] + x * prop.w / 2 * sin + y * prop.d / 2 * cos, origin[2]]);
      const highlight = selected?.kind === "prop" && selected.index === index;
      const stroke = highlight ? "#91e5d8" : "#7d8b95";
      box(base, prop.h, stroke, ["#77838c", "#606971", "#77838c", "#535d65", "#505a61", "#a2aeb6"], { kind: "prop", index });
      if (highlight) labels.push({ point: [origin[0], origin[1], origin[2] + prop.h], text: prop.label, color: stroke });
    }
    for (const [index, actor] of actors.entries()) {
      const [x, y, z] = pointFor(actor);
      const track = layout.motion?.tracks?.find(item => item.who === actor.who);
      const scale = actor.height_cm / 168;
      const color = track?.color ?? characterColors[index % characterColors.length];
      const fill = `rgb(${color.map(channel => Math.round(76 + channel * 177)).join(",")})`;
      const outline = selected?.kind === "subject" && index === selected.index ? "#9ce7dc" : "#c1ced7";
      const angle = ((track?.heading ?? 180) + (actor.rotation_deg ?? 0)) * radians + stage.basis;
      const c = Math.cos(angle), s = Math.sin(angle);
      const point = (across: number, front: number, height: number): Point => [
        x + (across * c - front * s) * scale, y + (across * s + front * c) * scale, z + height * scale,
      ];
      const selection: PrevisSelection = { kind: "subject", index };
      const limb = (across: number, front: number, bottom: number, w: number, d: number, h: number) => {
        const base = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([dx, dy]) =>
          point(across + dx * w / 2, front + dy * d / 2, bottom));
        box(base, h * scale, outline, [fill], selection);
      };
      const joint = (across: number, height: number, radius: number) => {
        const at = point(across, 0, height);
        faces.push({ depth: screen.depth(at), draw: () => {
          const center = screen.project(at);
          const rim = screen.project([at[0] + radius * scale, at[1], at[2]]);
          const top = screen.project([at[0], at[1], at[2] + radius * scale]);
          if (!center || !rim) return;
          const size = Math.max(1, Math.hypot(center[0] - rim[0], center[1] - rim[1]),
            top ? Math.hypot(center[0] - top[0], center[1] - top[1]) : 0);
          ctx.beginPath();
          ctx.arc(...center, Math.max(1, size), 0, Math.PI * 2);
          ctx.fillStyle = fill;
          ctx.fill();
          ctx.strokeStyle = outline;
          ctx.lineWidth = 1;
          ctx.stroke();
          hits.current.push({ points: [[center[0] - size, center[1] - size], [center[0] + size, center[1] - size],
            [center[0] + size, center[1] + size], [center[0] - size, center[1] + size]], selection });
        } });
      };
      limb(0, 0, .865, .43, .23, .48);
      joint(0, 1.505, .145);
      for (const side of [-1, 1]) {
        limb(side * .262, 0, 1.005, .127, .13, .26);
        limb(side * .295, .025, .752, .107, .116, .241);
        limb(side * .108, 0, .45, .159, .17, .404);
        limb(side * .108, 0, .07, .140, .143, .37);
        limb(side * .108, .043, .006, .149, .216, .071);
        joint(side * .108, .442, .0675);
      }
      labels.push({ point: point(0, 0, 1.68), text: actor.who, color: outline });
    }
    faces.sort((a, b) => b.depth - a.depth).forEach(face => face.draw());
    for (const { point, text, color } of labels) {
      const p = screen.project(point);
      if (p) { ctx.fillStyle = color; ctx.font = labelFont; ctx.fillText(text.slice(0, 28), p[0] + 8, p[1] - 5); }
    }
    if (screen.frame) ctx.restore();
  }, [actors, layout.motion, objects, radius, screen, size, stage, view.mode, selected]);

  const location = (event: PointerEvent<HTMLCanvasElement>): Screen => {
    const rect = event.currentTarget.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  };
  const chooseView = (mode: Mode) => {
    setView(current => ({ ...current, mode, zoom: 1, offset: [0, 0], focus: undefined }));
    canvas.current?.focus({ preventScroll: true });
  };
  const focusSelected = () => {
    if (!selectedItem) return;
    setView(current => ({ ...current, mode: "orbit", focus: pointFor(selectedItem), offset: [0, 0], zoom: 2 }));
    canvas.current?.focus({ preventScroll: true });
  };
  const begin = (tool: Tool) => {
    if (disabled || !selected || !selectedItem) return;
    const origin = mouse.current ?? [size[0] / 2, size[1] / 2];
    setMove({ tool, selection: selected, source: selectedItem, origin, cursor: origin, numeric: "" });
    canvas.current?.focus({ preventScroll: true });
  };
  const finish = (change = move) => {
    if (!change) return;
    if (change.numeric && !Number.isFinite(Number(change.numeric))) return;
    if (change.numeric || Math.hypot(change.cursor[0] - change.origin[0], change.cursor[1] - change.origin[1]) > 0.5) {
      onTransform(change.selection, transformed(change, stage, screen));
    }
    setMove(undefined);
  };
  const keyDown = (event: KeyboardEvent<HTMLCanvasElement>) => {
    const key = event.key.toLowerCase();
    if (move) {
      if (key === "escape") setMove(undefined);
      else if (key === "enter") finish();
      else if (key === "backspace") setMove({ ...move, numeric: move.numeric.slice(0, -1) });
      else if (move.tool === "g" && ["x", "y", "z"].includes(key)) {
        const axis = "xyz".indexOf(key) as Axis;
        setMove({ ...move, axis: move.axis === axis ? undefined : axis });
      } else if (move.tool === "r" && key === "z") setMove({ ...move, axis: 2 });
      else if (/^[0-9.-]$/.test(key) && move.numeric.length < 12) setMove({ ...move, numeric: move.numeric + key });
      else return;
      event.preventDefault();
      return;
    }
    if (["2", "4", "6", "8"].includes(key) && !event.metaKey && !event.altKey) {
      if (event.ctrlKey && !event.code.startsWith("Numpad")) return;
      const direction: Screen = key === "2" ? [0, 1] : key === "4" ? [-1, 0] : key === "6" ? [1, 0] : [0, -1];
      setView(current => event.ctrlKey
        ? { ...current, offset: [current.offset[0] + direction[0] * 30, current.offset[1] + direction[1] * 30] }
        : { ...current, mode: "orbit", yaw: turn(current.yaw + direction[0] * Math.PI / 12),
          pitch: turn(current.pitch - direction[1] * Math.PI / 12) });
      event.preventDefault();
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (["g", "r", "s"].includes(key)) begin(key as Tool);
    else if (["0", "1", "3", "7"].includes(key)) chooseView(views.find(entry => entry.key === key)!.id);
    else if (key === "home") setView(initialView);
    else if (event.code === "NumpadDecimal" || key === "." || key === "f") focusSelected();
    else return;
    event.preventDefault();
  };
  return <div className="previs-viewport">
    <canvas ref={canvas} tabIndex={0} aria-label="三维预演视口" data-view={view.mode} data-zoom={view.zoom.toFixed(3)}
      data-yaw={view.yaw.toFixed(3)} data-pitch={view.pitch.toFixed(3)} data-pan={view.offset.join(",")} data-tool={tool}
      onKeyDown={keyDown} onContextMenu={event => { event.preventDefault(); setMove(undefined); }}
      onPointerDown={event => {
        const cursor = location(event);
        mouse.current = cursor;
        event.currentTarget.focus({ preventScroll: true });
        if (move && move.pointer === undefined && event.button !== 1) {
          if (event.button === 0) finish();
          else if (event.button === 2) setMove(undefined);
          return;
        }
        const pick = () => {
          for (let index = hits.current.length - 1; index >= 0; index--) {
            const hit = hits.current[index];
            if (contains(hit.points, cursor)) return hit.selection;
          }
        };
        const target = event.button === 0 && !event.altKey ? pick() : undefined;
        if (event.button === 1 || event.button === 2 || event.button === 0 && (event.altKey || !target)) {
          event.preventDefault();
          if (event.button === 0 && !event.altKey) onSelect(undefined);
          navigation.current = { pointer: event.pointerId, origin: cursor, view, pan: event.shiftKey };
          event.currentTarget.setPointerCapture(event.pointerId);
          return;
        }
        if (!target) return;
        onSelect(target);
        if (tool !== "select" && !disabled) {
          const source = target.kind === "prop" ? props[target.index] : layout.subjects[target.index];
          setMove({ tool, selection: target, source, origin: cursor, cursor, numeric: "", pointer: event.pointerId });
          event.currentTarget.setPointerCapture(event.pointerId);
        }
      }}
      onPointerMove={event => {
        const cursor = location(event);
        mouse.current = cursor;
        const nav = navigation.current;
        if (nav) {
          const dx = cursor[0] - nav.origin[0], dy = cursor[1] - nav.origin[1];
          setView(nav.pan ? { ...nav.view, offset: [nav.view.offset[0] + dx, nav.view.offset[1] + dy] }
            : { ...nav.view, mode: "orbit", yaw: turn(nav.view.yaw + dx * 0.008), pitch: turn(nav.view.pitch + dy * 0.008) });
        } else if (move) setMove({ ...move, cursor });
      }}
      onPointerUp={event => {
        if (navigation.current?.pointer === event.pointerId) navigation.current = undefined;
        if (move?.pointer === event.pointerId) finish({ ...move, cursor: location(event) });
      }}
      onLostPointerCapture={() => { navigation.current = undefined; setMove(current => current?.pointer === undefined ? current : undefined); }}
      onBlur={() => { setMove(undefined); navigation.current = undefined; }} />
    <div className="previs-viewport-toolbar" role="group" aria-label="空间工具">
      <PrevisToolButton label="选择" aria-pressed={tool === "select"} onClick={() => setTool("select")}>
        <MousePointer2 size={18} />
      </PrevisToolButton>
      {tools.map(({ id, label, icon: Icon }) => <PrevisToolButton key={id} label={label} aria-keyshortcuts={id.toUpperCase()}
        aria-pressed={tool === id || move?.tool === id} disabled={disabled} onClick={() => setTool(id)}>
        <Icon size={18} />
      </PrevisToolButton>)}
      {actions && <div className="previs-tool-actions">{actions}</div>}
    </div>
    <div className="previs-view-switch" role="group" aria-label="视图">
      <select aria-label="视图方向" value={view.mode} onChange={event => chooseView(event.target.value as Mode)}>
        {views.map(entry => <option value={entry.id} key={entry.id}>{entry.label}</option>)}
      </select>
      <Button type="button" variant="ghost" title="聚焦所选 (F)" aria-label="聚焦所选" disabled={!selectedItem}
        onClick={focusSelected}><Maximize2 size={15} /></Button>
      <Button type="button" variant="ghost" title="重置视角 (Home)" aria-label="重置视角"
        onClick={() => setView(initialView)}><RotateCcw size={15} /></Button>
    </div>
    <div className="previs-viewport-hint" aria-live="polite">
      {move ? `${move.tool.toUpperCase()} · ${tools.find(tool => tool.id === move.tool)?.label}${move.axis == null ? "" : " · " + "XYZ"[move.axis]}${move.numeric ? " · " + move.numeric : ""}　Enter 确认 / Esc 取消`
        : "拖动空白或中键旋转 · Shift + 中键平移 · 滚轮缩放"}
    </div>
  </div>;
}
