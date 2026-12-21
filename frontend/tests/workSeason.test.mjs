import test from "node:test";
import assert from "node:assert/strict";
import { firstSeason, nextSeason, qualifiedCode, nextInSeason, episodeLabel, seasonOf, seasonEpisodes,
  workIndex, episodeFolder, seasonCodes } from "../src/app/workspace/seasons.ts";

const first = { id: "old-uuid", title: "开场", code: "E01" };
const legacy = { id: "work", title: "旧作品", episodes: [first] };

test("legacy works become S01 in memory without changing any canvas key", () => {
  const before = JSON.stringify(legacy);
  assert.equal(seasonOf(legacy, first).id, "S01");
  assert.equal(workIndex(legacy, firstSeason).episodes[0].id, first.id);
  assert.equal(nextInSeason(legacy.episodes, "S01"), "E02");
  assert.equal(JSON.stringify(legacy), before);
});
test("new seasons can both start at E01 with different storage keys", () => {
  const s2 = nextSeason(legacy);
  const e = { id: "new-uuid", title: "开场", seasonId: s2.id, code: qualifiedCode(s2.id, "E01") };
  const work = { ...legacy, seasons: [firstSeason, s2], episodes: [first, e] };
  assert.equal(e.code, "S02-E01");
  assert.equal(episodeLabel(e.code, e.seasonId), first.code);
  assert.deepEqual(seasonEpisodes(work.episodes, "S01"), [first]);
  assert.deepEqual(workIndex(work, s2).episodes.map(x => x.id), [e.id]);
  assert.equal(nextInSeason(work.episodes, "S02"), "E02");
  assert.equal(nextInSeason(work.episodes, "S01"), "E02");
  assert.equal(nextSeason(work).id, "S03");
  assert.deepEqual(episodeFolder(first), { season: "S01", episode: "E01", boardId: first.id });
  assert.deepEqual(episodeFolder(e), { season: "S02", episode: "E01", boardId: e.id });
  assert.deepEqual([...seasonCodes(work.episodes, e.code)], ["S02-E01"]);
  assert.deepEqual([...seasonCodes(work.episodes, first.code)], ["E01"]);
});
test("custom legacy labels are not reinterpreted as season membership", () => {
  const work = { ...legacy, episodes: [{...first, code:"S02-E01"}] };
  assert.equal(nextSeason(work).id, "S03");
  assert.equal(seasonOf(work,work.episodes[0]).id, "S01");
  assert.equal(episodeLabel("S02-E01", "S01"), "S02-E01");
  assert.throws(() => qualifiedCode("S02","S03-E01"));
  assert.throws(() => qualifiedCode("S02","a".repeat(30)));
  assert.throws(() => qualifiedCode("S01",".."));
});
