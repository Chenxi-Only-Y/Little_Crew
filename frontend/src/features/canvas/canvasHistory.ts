import { useReducer, useRef } from "react";

// Applying a change returns its inverse, including any edits made before it was applied.
export type CanvasChange = () => CanvasChange;

export function useCanvasHistory(scope: string) {
  const histories = useRef(new Map<string, { past: CanvasChange[]; future: CanvasChange[] }>());
  const [, refresh] = useReducer((revision: number) => revision + 1, 0);
  let history = histories.current.get(scope);
  if (!history) {
    history = { past: [], future: [] };
    histories.current.set(scope, history);
  }
  const { past, future } = history;
  return {
    canUndo: past.length > 0,
    canRedo: future.length > 0,
    record(change: CanvasChange) {
      past.push(change);
      if (past.length > 50) past.shift();
      future.length = 0;
      refresh();
    },
    undo() {
      const change = past.pop();
      if (change) { future.push(change()); refresh(); }
    },
    redo() {
      const change = future.pop();
      if (change) { past.push(change()); refresh(); }
    },
  };
}

export type CanvasHistory = ReturnType<typeof useCanvasHistory>;
