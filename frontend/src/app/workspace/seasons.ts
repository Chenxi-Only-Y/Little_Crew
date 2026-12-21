/** Stable season IDs live inside a work. Episode UUIDs remain the canvas/storage keys. */
export type Season = { id: string; title: string };
export type SeasonEpisode = { id: string; code: string; title: string; seasonId?: string };
export type Work = { id: string; title: string; seasons?: Season[]; episodes: SeasonEpisode[] };
export const firstSeason: Season = { id: "S01", title: "第一季" };
export const seasonsOf = (work?: Pick<Work, "seasons">) => work?.seasons?.length ? work.seasons : [firstSeason];
export const seasonOf = (work?: Pick<Work, "seasons">, episode?: { seasonId?: string }) =>
  seasonsOf(work).find(s => s.id === (episode?.seasonId ?? firstSeason.id)) ?? seasonsOf(work)[0];
export function seasonEpisodes<T extends { seasonId?: string }>(episodes: T[], seasonId: string): T[] {
  return episodes.filter(e => (e.seasonId ?? firstSeason.id) === seasonId);
}
export function nextSeason(work: Work): Season {
  let number = Math.max(...seasonsOf(work).map(s => Number(s.id.slice(1)))) + 1;
  while (work.episodes.some(e => e.code.toUpperCase().startsWith("S" + String(number).padStart(2, "0") + "-"))) number++;
  return { id: "S" + String(number).padStart(2, "0"), title: '第 ' + number + ' 季' };
}
export function episodeLabel(code: string, seasonId?: string) {
  return seasonId && seasonId !== firstSeason.id && code.startsWith(seasonId + "-") ? code.slice(seasonId.length + 1) : code;
}
export function episodeFolder(row: Pick<SeasonEpisode, "id" | "code" | "seasonId">) {
  return { boardId: row.id, season: row.seasonId ?? firstSeason.id, episode: episodeLabel(row.code, row.seasonId) };
}
export function seasonCodes(rows: Pick<SeasonEpisode, "code" | "seasonId">[], current: string) {
  const active = rows.find(e => e.code === current);
  return new Set(active ? seasonEpisodes(rows, active.seasonId ?? firstSeason.id).map(e => e.code) : [current]);
}
export function qualifiedCode(seasonId: string, label: string) {
  const code = seasonId === firstSeason.id ? label : seasonId + "-" + label;
  if (!/^[\p{L}\p{N}_-]+$/u.test(label) || /^S\d+-/i.test(label) || code.length > 32)
    throw new Error("请填写本季集号，例如 E01。集号含季编号不能超过 32 个字符。");
  return code;
}
export function nextInSeason(episodes: Pick<SeasonEpisode, "code" | "seasonId">[], seasonId: string) {
  const used = new Set(seasonEpisodes(episodes, seasonId).flatMap(e => {
    const digits = /^E?(\d+)$/i.exec(episodeLabel(e.code, seasonId))?.[1];
    return digits ? [BigInt(digits)] : [];
  }));
  let largest = 0n;
  for (const n of used) if (n > largest) largest = n;
  const format = (n: bigint) => "E" + String(n).padStart(2, "0");
  if (format(largest + 1n).length <= 32 - (seasonId === firstSeason.id ? 0 : seasonId.length + 1))
    return format(largest + 1n);
  let available = 1n;
  while (used.has(available)) available++;
  return format(available);
}
export type EpisodeSummary = { id: string; code: string; title: string; planId?: string;
  progress?: { total: number; ready: number; failed: number } };
export function workIndex(work: Work, current: Season) {
  return {
    title: work.title,
    seasons: seasonsOf(work).map(s => ({ ...s, count: seasonEpisodes(work.episodes, s.id).length })),
    episodes: seasonEpisodes(work.episodes, current.id).map(({ id, code, title }): EpisodeSummary => ({ id, code, title })),
  };
}
