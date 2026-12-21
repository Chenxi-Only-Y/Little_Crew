type Line = { speaker: string; line: string };
export type SoundPlan = { mode: "native" | "silent" | "external"; leadSec: number;
  lines: (Line & { startSec: number; endSec: number })[] };
export type VoiceRange = Line & { start: number; end: number };

export function placeVoice(clips: { seconds: number; soundPlan?: SoundPlan }[], ranges: VoiceRange[]) {
  let at = 0;
  const cues = clips.flatMap(clip => {
    const start = at;
    at += clip.seconds;
    return (clip.soundPlan?.lines ?? []).map(line => ({ ...line, at: start + line.startSec }));
  });
  if (!ranges.length || !cues.length) return [];
  if (ranges.length !== cues.length || ranges.some(({ speaker, line }, i) =>
    speaker.trim().toLowerCase() !== cues[i].speaker.trim().toLowerCase() || line.trim() !== cues[i].line.trim())) {
    throw new Error("独立配音与分镜的说话人、原句或顺序不一致，请在剪辑台手动对齐。");
  }
  return ranges.map(({ start, end }, i) => {
    const cue = cues[i];
    if (end - start < .05 || end - start > cue.endSec - cue.startSec + .001) {
      throw new Error(`请核对「${cue.speaker}」的配音时长与分镜时间。`);
    }
    return { start, end, at: Math.round(cue.at * 1000) / 1000 };
  });
}
