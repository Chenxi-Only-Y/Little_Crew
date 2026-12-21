// One-shot, in-memory navigation. A link cannot start a job or mutate a canvas.
export type TaskRecovery = { planHash: string; inFlight?: string[]; scope: {
  parallelism?: number; skipEditing?: boolean;
  target?: string; downstream?: boolean; force?: boolean; reuseInputs?: boolean; onlyTargets?: string[];
} };
type TaskIntent = { project: string; episode: string; nodeId?: string; versions: boolean; recovery?: TaskRecovery & { runId: string } };
const reviewEvent = "little-crew:task-review";
export function reviewOriginalTask(runId: string) {
  window.dispatchEvent(new CustomEvent(reviewEvent, { detail: runId }));
}
export function onTaskReview(open: (runId: string) => void) {
  function receive(e: Event) {
    const id = (e as CustomEvent).detail;
    if (typeof id === "string" && /^[a-f0-9]{12}$/.test(id)) open(id);
  }
  window.addEventListener(reviewEvent, receive);
  return () => window.removeEventListener(reviewEvent, receive);
}

const event = "little-crew:task-focus";
let pending: TaskIntent | undefined;
export function sendTaskIntent(intent: TaskIntent) {
  pending = intent;
  window.dispatchEvent(new Event(event));
  window.setTimeout(() => { if (pending === intent) pending = undefined; }, 10000);
}
export function onTaskIntent(project: string, episode: string, apply: (intent: TaskIntent) => void) {
  function accept() {
    if (!pending || pending.project !== project || pending.episode !== episode) return;
    const intent = pending;
    pending = undefined;
    apply(intent);
  }
  accept();
  window.addEventListener(event, accept);
  return () => window.removeEventListener(event, accept);
}
