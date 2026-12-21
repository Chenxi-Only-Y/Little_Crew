import assert from "node:assert/strict";
import test from "node:test";
import { workflowChanges } from "../src/features/canvas/workflowComparison.ts";

test("compare a new preset to the last render without changing unsigned seeds", () => {
  const seed = "18446744073709551615";
  const changes = workflowChanges(
    { workflow: "comfyui:wf-12345678", parameters: { "LoRA 1": "1.15", width: 768, seed, cfg: 1 } },
    { workflow: "comfyui:wf-12345679", parameters: { "LoRA 1": "0", seed, cfg: "1" } });
  assert.deepEqual(changes, [
    { field: "工作流", old: "12345678", next: "12345679" },
    { field: "LoRA 1", old: "1.15", next: "0" },
    { field: "width", old: "768", next: "随底图" },
  ]);
});
test("do not invent a baseline for legacy or non-ComfyUI results", () => {
  const item = { workflow: "w", parameters: { steps: 8 } };
  assert.deepEqual(workflowChanges(item, item), []);
  assert.deepEqual(workflowChanges(undefined, item), []);
  assert.deepEqual(workflowChanges({ parameters: { steps: 4 } }, item), []);
});
