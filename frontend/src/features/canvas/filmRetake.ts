// Short-lived handoff. No generated note can submit a director command.
export const retakeEvent = "lc:film-retake";
let pending: { board: string; node: string; reason: string; expires: number } | undefined;

export function queueRetake(board: string, node: string, reason: string) {
  pending = { board, node, reason: reason.slice(0, 700), expires: Date.now() + 30000 };
  window.dispatchEvent(new Event(retakeEvent));
}

export function takeRetake(board: string) {
  if (!pending || pending.board !== board) return;
  const entry = pending;
  pending = undefined;
  if (entry.expires >= Date.now()) return entry;
}
