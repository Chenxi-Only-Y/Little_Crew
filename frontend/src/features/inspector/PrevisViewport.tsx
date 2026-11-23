import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import type { PrevisLayout, PrevisSubject } from "../../shared/api/client";
import { Button } from "../../shared/ui/primitives";

const coverage: Record<string, number> = {
  extreme_wide: 8, wide: 4, full: 1.15, medium_full: 1,
  medium: 0.7, medium_close: 0.5, close: 0.34, extreme_close: 0.2,
};
const radians = Math.PI / 180;
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
const round = (value: number) => Math.round(value * 100) / 100;
type Point = [number, number, number];
type Screen = [number, number];
type Mode = "orbit" | "front" | "right" | "top" | "camera";
type Axis = 0 | 1 | 2;
type Tool = "g" | "r" | "s";
type View = { mode: Mode; yaw: number; pitch: number; zoom: number; offset: Screen; focus?: Point };
type Move = { tool: Tool; actor: number; source: PrevisSubject; origin: Screen; cursor: Screen; axis?: Axis; numeric: string };
type Navigation = { pointer: number; origin: Screen; view: View; pan: boolean };
type Project = (point: Point) => Screen | undefined;
const initialView: View = { mode: "orbit", yaw: 0.6, pitch: 0.55, zoom: 1, offset: [0, 0] };
const views: { id: Mode; label: string; key: string }[] = [
  { id: "orbit", label: "自由视图", key: "" }, { id: "front", label: "前视", key: "1" },
  { id: "right", label: "右视", key: "3" }, { id: "top", label: "顶视", key: "7" },
  { id: "camera", label: "相机视图", key: "0" },
];
const tools: { id: Tool; label: string }[] = [{ id: "g", label: "移动" }, { id: "r", label: "旋转" }, { id: "s", label: "缩放" }];
const dot = (a: Point, b: Point) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const subtract = (a: Point, b: Point): Point => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const unit = (point: Point): Point => {
  const len = Math.hypot(...point) || 1;
  return [point[0] / len, point[1] / len, point[2] / len];
};

function scene(layout: PrevisLayout) {
  const yaw = layout.shot.azimuth_deg * radians;
  const pitch = layout.shot.angle_deg * radians;
  const tallest = layout.subjects.length ? Math.max(...layout.subjects.map(actor => actor.height_cm)) / 100 : 1.68;
  const lens = layout.shot.lens_mm;
  const distance = (coverage[layout.shot.shot_size] ?? 0.7) * tallest * lens / 24;
  const focus: Point = [0, 0, tallest * 0.55];
  const camera: Point = [Math.sin(yaw) * distance, -Math.cos(yaw) * distance, focus[2] + Math.sin(pitch) * distance];
  const world = (x: number, depth: number, elevation = 0): Point => [
    camera[0] + x * Math.cos(yaw) - depth * Math.sin(yaw),
    camera[1] + x * Math.sin(yaw) + depth * Math.cos(yaw), elevation,
  ];
  return { camera, focus, distance, world, yaw, lens };
}

function projection(stage: ReturnType<typeof scene>, view: View, size: Screen, radius: number) {
  const [width, height] = size;
  const cx = width / 2 + view.offset[0], cy = height / 2 + view.offset[1];
  const scale = Math.min(width, height) / (2.5 * radius) * view.zoom;
  let project: Project;
  let frame: Screen | undefined;
  if (view.mode === "camera") {
    const forward = unit(subtract(stage.focus, stage.camera));
    const right: Point = [Math.cos(stage.yaw), Math.sin(stage.yaw), 0];
    const up = unit([-right[1] * forward[2], right[0] * forward[2], right[1] * forward[0] - right[0] * forward[1]]);
    const frameHeight = Math.min(height - 46, (width - 46) * 384 / 640) * view.zoom;
    frame = [frameHeight * 640 / 384, frameHeight];
    const focal = frameHeight * stage.lens / 24;
    project = point => {
      const offset = subtract(point, stage.camera);
      const depth = dot(offset, forward);
      return depth > 0.08 ? [cx + dot(offset, right) * focal / depth, cy + dot(offset, up) * focal / depth] : undefined;
    };
  } else {
    const yaw = view.mode === "right" ? Math.PI / 2 : view.mode === "orbit" ? view.yaw : 0;
    const pitch = view.mode === "top" ? Math.PI / 2 : view.mode === "orbit" ? view.pitch : 0;
    const pivot = view.focus ?? stage.focus;
    const right: Point = [Math.cos(yaw), Math.sin(yaw), 0];
    const down: Point = [Math.sin(yaw) * Math.sin(pitch), -Math.cos(yaw) * Math.sin(pitch), -Math.cos(pitch)];
    project = point => {
      const delta = subtract(point, pivot);
      return [cx + dot(delta, right) * scale, cy + dot(delta, down) * scale];
    };
  }
  return { project, scale, frame, center: [cx, cy] as Screen };
}

function transformed(move: Move, stage: ReturnType<typeof scene>, screen: ReturnType<typeof projection>): PrevisSubject {
  const { source, origin, cursor } = move;
  const numeric = move.numeric.trim() && Number.isFinite(Number(move.numeric)) ? Number(move.numeric) : undefined;
  const dx = cursor[0] - origin[0], dy = cursor[1] - origin[1];
  if (move.tool === "s") {
    const factor = numeric ?? Math.exp((dx - dy) / 180);
    return { ...source, height_cm: round(clamp(source.height_cm * factor, 10, 400)) };
  }
  if (move.tool === "r") {
    const angle = (source.rotation_deg ?? 0) + (numeric ?? dx * 0.7);
    return { ...source, rotation_deg: round(((angle + 180) % 360 + 360) % 360 - 180) };
  }
  const startDepth = source.z || stage.distance;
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
  return { ...source, x: round(clamp(source.x + delta[0] * Math.cos(stage.yaw) + delta[1] * Math.sin(stage.yaw), -60, 60)),
    z: round(clamp(startDepth - delta[0] * Math.sin(stage.yaw) + delta[1] * Math.cos(stage.yaw), 0.06, 120)) };
}

export function PrevisViewport({ layout, selected, disabled, onSelect, onTransform }: {
  layout: PrevisLayout; selected: number; disabled: boolean; onSelect: (index: number) => void;
  onTransform: (index: number, actor: PrevisSubject) => void;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const mouse = useRef<Screen | undefined>(undefined);
  const navigation = useRef<Navigation | undefined>(undefined);
  const [size, setSize] = useState<Screen>([720, 460]);
  const [view, setView] = useState<View>(initialView);
  const [move, setMove] = useState<Move>();
  const stage = scene(layout);
  const props = layout.set ?? [];
  const feet = layout.subjects.map(actor => stage.world(actor.x, actor.z || stage.distance, actor.elevation_m));
  const radius = Math.max(2, stage.distance * 1.1, ...feet.map(point => Math.hypot(...point)));
  const screen = projection(stage, view, size, radius);
  const actors = move ? layout.subjects.map((actor, i) => i === move.actor ? transformed(move, stage, screen) : actor) : layout.subjects;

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
      setView(current => ({ ...current, zoom: clamp(current.zoom * Math.exp(-event.deltaY * 0.0015), 0.15, 12) }));
    };
    surface.addEventListener("wheel", zoom, { passive: false });
    return () => { observer.disconnect(); surface.removeEventListener("wheel", zoom); };
  }, []);

  useEffect(() => {
    const surface = canvas.current;
    const ctx = surface?.getContext("2d");
    if (!surface || !ctx) return;
    const [width, height] = size;
    const density = window.devicePixelRatio || 1;
    const px = Math.round(width * density), py = Math.round(height * density);
    if (surface.width !== px) surface.width = px;
    if (surface.height !== py) surface.height = py;
    ctx.setTransform(density, 0, 0, density, 0, 0);
    ctx.fillStyle = "#10161d";
    ctx.fillRect(0, 0, width, height);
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
        path([[n, -area, 0], [n, area, 0]], "#293440");
        path([[-area, n, 0], [area, n, 0]], "#293440");
      }
      path([[-area, 0, 0], [area, 0, 0]], "#925357");
      path([[0, -area, 0], [0, area, 0]], "#437966");
      const depth = Math.max(0.4, stage.distance * 0.37);
      const halfH = depth * 12 / stage.lens;
      const halfW = halfH * 640 / 384;
      const at = stage.camera[2] + (stage.focus[2] - stage.camera[2]) * 0.37;
      const corners = [stage.world(-halfW, depth, at + halfH), stage.world(halfW, depth, at + halfH),
        stage.world(halfW, depth, at - halfH), stage.world(-halfW, depth, at - halfH)];
      corners.forEach(corner => path([stage.camera, corner], "#4e8b86"));
      path([...corners, corners[0]], "#86d3c8", 1.5);
      const p = screen.project(stage.camera);
      if (p) { ctx.fillStyle = "#9cddd4"; ctx.font = "12px sans-serif"; ctx.fillText("相机", p[0] + 9, p[1] - 6); }
    } else if (screen.frame) {
      const [fw, fh] = screen.frame, [cx, cy] = screen.center;
      ctx.fillStyle = "#19242d";
      ctx.fillRect(cx - fw / 2, cy - fh / 2, fw, fh);
      ctx.strokeStyle = "#80bab4";
      ctx.strokeRect(cx - fw / 2, cy - fh / 2, fw, fh);
    }
    const box = (base: Point[], tall: number, stroke: string, fill?: string) => {
      const top = base.map(([x, y, z]): Point => [x, y, z + tall]);
      path([...base, base[0]], stroke);
      if (fill) for (let n = 0; n < base.length; n++) {
        const next = (n + 1) % base.length;
        path([base[n], base[next], top[next], top[n]], stroke, 1, fill);
      }
      path([...top, top[0]], stroke, 1, fill);
      base.forEach((point, n) => path([point, top[n]], stroke));
    };
    for (const prop of props) {
      const front = (prop.z || stage.distance) - prop.d / 2;
      const left = prop.x - prop.w / 2, right = prop.x + prop.w / 2;
      box([stage.world(left, front), stage.world(right, front), stage.world(right, front + prop.d),
        stage.world(left, front + prop.d)], prop.h, "#788593", "#313e4a");
    }
    actors.forEach((actor, index) => {
      const [x, y, z] = stage.world(actor.x, actor.z || stage.distance, actor.elevation_m);
      const heightM = actor.height_cm / 100, widthM = heightM * 0.085;
      const outline = index === selected ? "#9ce7dc" : "#c1ced7";
      const base = Array.from({ length: 8 }, (_, i): Point => [x + Math.cos(i * Math.PI / 4) * widthM, y + Math.sin(i * Math.PI / 4) * widthM, z]);
      box(base, heightM, outline, index === selected ? "#518c87" : "#637381");
      const angle = (actor.rotation_deg ?? 0) * radians + stage.yaw;
      path([[x, y, z + heightM * 0.68], [x + Math.sin(angle) * widthM * 2, y - Math.cos(angle) * widthM * 2, z + heightM * 0.68]], outline, 2);
      const p = screen.project([x, y, z + heightM]);
      if (p) { ctx.fillStyle = outline; ctx.font = "12px sans-serif"; ctx.fillText(actor.who, p[0] + 8, p[1] - 5); }
    });
  }, [actors, props, radius, screen, size, stage, view.mode, selected]);

  const location = (event: PointerEvent<HTMLCanvasElement>): Screen => {
    const rect = event.currentTarget.getBoundingClientRect();
    return [event.clientX - rect.left, event.clientY - rect.top];
  };
  const chooseView = (mode: Mode) => {
    setView(current => ({ ...current, mode, zoom: 1, offset: [0, 0], focus: undefined }));
    canvas.current?.focus({ preventScroll: true });
  };
  const begin = (tool: Tool) => {
    if (disabled || !layout.subjects[selected]) return;
    const origin = mouse.current ?? [size[0] / 2, size[1] / 2];
    setMove({ tool, actor: selected, source: layout.subjects[selected], origin, cursor: origin, numeric: "" });
    canvas.current?.focus({ preventScroll: true });
  };
  const finish = () => {
    if (!move) return;
    if (move.numeric && !Number.isFinite(Number(move.numeric))) return;
    if (move.numeric || Math.hypot(move.cursor[0] - move.origin[0], move.cursor[1] - move.origin[1]) > 0.5) {
      onTransform(move.actor, transformed(move, stage, screen));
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
        : { ...current, mode: "orbit", yaw: current.yaw + direction[0] * Math.PI / 12,
          pitch: clamp(current.pitch - direction[1] * Math.PI / 12, -1.5, 1.52) });
      event.preventDefault();
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (["g", "r", "s"].includes(key)) begin(key as Tool);
    else if (["0", "1", "3", "7"].includes(key)) chooseView(views.find(entry => entry.key === key)!.id);
    else if (key === "home") setView(initialView);
    else if ((event.code === "NumpadDecimal" || key === ".") && feet[selected]) {
      setView(current => ({ ...current, mode: "orbit", focus: feet[selected], offset: [0, 0], zoom: 2 }));
    } else return;
    event.preventDefault();
  };
  return <div className="previs-viewport">
    <div className="previs-viewport-toolbar">
      <div className="previs-view-buttons" role="group" aria-label="视图">
        {views.map(entry => <Button type="button" variant="ghost" key={entry.id} aria-pressed={view.mode === entry.id}
          title={entry.key ? `小键盘 ${entry.key}` : undefined} onClick={() => chooseView(entry.id)}>{entry.label}</Button>)}
      </div>
      <div className="previs-view-buttons" role="group" aria-label="变换工具">
        {tools.map(tool => <Button type="button" variant="ghost" key={tool.id} title={tool.id.toUpperCase()}
          aria-pressed={move?.tool === tool.id} disabled={disabled || !layout.subjects[selected]}
          onClick={() => begin(tool.id)}>{tool.label}</Button>)}
      </div>
    </div>
    <canvas ref={canvas} tabIndex={0} aria-label="三维预演视口" data-view={view.mode} data-zoom={view.zoom.toFixed(3)}
      data-yaw={view.yaw.toFixed(3)} data-pan={view.offset.join(",")}
      onKeyDown={keyDown} onContextMenu={event => { event.preventDefault(); setMove(undefined); }}
      onPointerDown={event => {
        const cursor = location(event);
        mouse.current = cursor;
        event.currentTarget.focus({ preventScroll: true });
        if (move && event.button !== 1) {
          if (event.button === 0) finish();
          else if (event.button === 2) setMove(undefined);
          return;
        }
        if (event.button === 1 || event.button === 0 && event.altKey) {
          event.preventDefault();
          navigation.current = { pointer: event.pointerId, origin: cursor, view, pan: event.shiftKey };
          event.currentTarget.setPointerCapture(event.pointerId);
          return;
        }
        if (event.button !== 0) return;
        let nearest = 19;
        let actor = -1;
        feet.forEach((point, i) => {
          const bottom = screen.project(point);
          const top = screen.project([point[0], point[1], point[2] + layout.subjects[i].height_cm / 100]);
          if (!bottom || !top) return;
          const minY = Math.min(top[1], bottom[1]), maxY = Math.max(top[1], bottom[1]);
          const distance = Math.abs((top[0] + bottom[0]) / 2 - cursor[0]);
          if (cursor[1] >= minY - 12 && cursor[1] <= maxY + 12 && distance < nearest) { nearest = distance; actor = i; }
        });
        if (actor >= 0) onSelect(actor);
      }}
      onPointerMove={event => {
        const cursor = location(event);
        mouse.current = cursor;
        const nav = navigation.current;
        if (nav) {
          const dx = cursor[0] - nav.origin[0], dy = cursor[1] - nav.origin[1];
          setView(nav.pan ? { ...nav.view, offset: [nav.view.offset[0] + dx, nav.view.offset[1] + dy] }
            : { ...nav.view, mode: "orbit", yaw: nav.view.yaw + dx * 0.008, pitch: clamp(nav.view.pitch + dy * 0.008, -1.5, 1.52) });
        } else if (move) setMove({ ...move, cursor });
      }}
      onPointerUp={event => { if (navigation.current?.pointer === event.pointerId) navigation.current = undefined; }}
      onLostPointerCapture={() => { navigation.current = undefined; }}
      onBlur={() => { setMove(undefined); navigation.current = undefined; }} />
    <div className="previs-viewport-hint" aria-live="polite">
      {move ? `${move.tool.toUpperCase()} · ${tools.find(tool => tool.id === move.tool)?.label}${move.axis == null ? "" : " · " + "XYZ"[move.axis]}${move.numeric ? " · " + move.numeric : ""}　Enter 确认 / Esc 取消`
        : "中键旋转 · Shift + 中键平移 · 滚轮缩放 · G / R / S 变换"}
    </div>
  </div>;
}
