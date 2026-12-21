export function webUrl(input: unknown): URL | undefined {
  if (typeof input !== "string" || !/^https?:\/\//i.test(input)) return;
  try {
    const url = new URL(input);
    if (!url.username && !url.password) return url;
  } catch { return; }
}

export function mediaLink(input: unknown): string | undefined {
  if (typeof input === "string" && /^\/v1\/(?:workflow-media|canvas-images|series-assets)\/[a-zA-Z0-9_./-]+$/.test(input)
      && !input.includes("..")) return input;
  return webUrl(input)?.href;
}
