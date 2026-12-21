/** Session and token consumers share one connection. A late subscriber may
 * need a rewind, so each consumer tracks its own last processed sequence. */
type Listener = {
  seq: number;
  receive: (data: unknown, event: MessageEvent) => void;
  retry?: () => void;
};
type Feed = { stream: EventSource; seq: number; listeners: Set<Listener> };
const feeds = new Map<string, Feed>();

export function directorEvents(session: string, after: number,
  receive: Listener["receive"], retry?: Listener["retry"]) {
  const listener = { seq: after, receive, retry };
  const existing = feeds.get(session);
  const listeners = existing?.listeners ?? new Set<Listener>();
  if (!existing || after < existing.seq) {
    existing?.stream.close();
    const stream = new EventSource("/v1/director/" + encodeURIComponent(session) + "/events?after=" + after);
    const feed = { stream, seq: after, listeners };
    feeds.set(session, feed);
    stream.onmessage = event => {
      if (feeds.get(session) !== feed) return;
      const seq = Number(event.lastEventId);
      if (!Number.isSafeInteger(seq) || seq <= feed.seq) return;
      let data;
      try { data = JSON.parse(event.data); } catch { return; }
      if (!data || typeof data.kind !== "string") return;
      feed.seq = seq;
      for (const sub of listeners) {
        if (seq <= sub.seq) continue;
        sub.seq = seq;
        sub.receive(data, event);
      }
    };
    stream.onerror = () => {
      if (feeds.get(session) === feed) for (const sub of listeners) sub.retry?.();
    };
  }
  listeners.add(listener);
  return () => {
    if (!listeners.delete(listener) || listeners.size) return;
    feeds.get(session)?.stream.close();
    feeds.delete(session);
  };
}
