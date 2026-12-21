// The HTTP service enforces the same limits independently of this UI.
export const episodeScriptLimit = 60_000;
export const seriesScriptLimit = 300_000;
export const directorMessageLimit = episodeScriptLimit + 1_000;
export const directorAttachmentLimit = 32;
