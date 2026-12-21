import type { NodeWorkflowResult } from "../../shared/api/client";
import type { EnginePlan, EngineNode } from "./enginePlan";
import type { ContinuityPair } from "./engineControls";
import { sameShotInput } from "./handoffChanges.ts";

export type Receipt = NodeWorkflowResult["nodes"][string] & {
  lastAttempt?: string; needsUpdate?: boolean; mediaRevision?: string;
};
type Fact = {
  group: "actor" | "scene" | "prop"; field: string; name: string; subject: string;
  label: string; last?: string; origin?: number; start?: string; end?: string; design?: string; inherited?: boolean;
};
type Issue = { owner: string; level: "block" | "check"; reason: string; previous?: number; node?: string };
export type LogRow = {
  id: string; number: number; scene: string; at: number; duration: number; continuous: boolean;
  cast: string[]; props: Record<string, string>; facts: Fact[]; issues: Issue[];
  place: { id?: string; location?: string; time?: string; weather?: string; version?: number };
  opening: string; ending: string; camera: string[]; story: string[]; change?: string; contact: string; handsCleared?: boolean;
};
export type Report = { planHash: string; rows: LogRow[]; hashes: Record<string,string> };
type Observation = { name: string; text: string; model?: string; node: string; hand?: string; propId?: string; end: boolean; label?: string };
type Review = { verdict?: string; model?: string; samplingIssues?: unknown[]; error?: string; motionPolicy?: string;
  observedState?: { character:string; propId:string; hand:string; visibility:string }[];
  findings?: { problem:string; severity:string }[] };
const handNames: Record<string,string> = { left: "左手", right: "右手", both: "双手", empty: "空手" };
const supports: Record<string,string> = { seat: "座面承重", floor: "地面承重", partner: "由同伴支撑" };
const sides: Record<string,string> = { left:"画左", right:"画右", center:"居中" };
const faces: Record<string,string> = { smile:"微笑", tense:"紧张", eyes_closed:"闭眼", neutral:"平静" };

export function projectLog(report: Report, nodes: EngineNode[], results: Record<string,Receipt>,
  active: ReadonlySet<EnginePlan["edges"][number]>, running: ReadonlySet<string>, boardId: string) {
  const board = results[boardId];
  const linked = new Set([...active].filter(e => e.from === boardId).map(e => e.to));
  const media = nodes.filter(n => ["shot.image","shot.video"].includes(n.artifact) && !n.freeCreation && linked.has(n.id));
  const rows = report.rows.map(row => {
    const issues = [...row.issues];
    const observations: Observation[] = [];
    const targets = media.filter(n => n.shotIdentity ? n.shotIdentity.id === row.id || n.pairedShot?.id === row.id :
      n.params.shotNumber === row.number);
    for (const node of targets) {
      const rec = results[node.id];
      if (!rec || running.has(node.id) || rec.status !== "ready" || rec.needsUpdate || rec.lastAttempt ||
          rec.handoff?.mode === "revision" || rec.handoff?.mode === "upload") continue;
      const source = rec.handoff?.inputs.find(r => r.nodeId === boardId);
      if (!source || !board || !sameShotInput(source, { ...board, shotHashes: report.hashes })) continue;
      const value = rec.value as { shotId?: string; shot?: {shotId?:string}; shotIds?: string[]; visualReview?: Review } | undefined;
      const review = value?.visualReview;
      if (!review || review.error || review.samplingIssues?.length) continue;
      const video = node.artifact === "shot.video";
      const ids = value?.shotIds ?? [value?.shotId ?? value?.shot?.shotId];
      if (!ids.includes(row.id) || (node.shotIdentity && ids[0] !== node.shotIdentity.id) ||
          ids[1] !== node.pairedShot?.id || ids.length > 2) continue;
      if (review.verdict === "reject" || review.verdict === "revise") {
        for (const f of review.findings ?? []) if (f.severity === "major")
          issues.push({ owner: video ? "摄影师" : "首帧设计师", level: video && review.verdict === "reject" &&
            ["motion-audit/v1","motion-audit/v2"].includes(review.motionPolicy ?? "") ? "block" : "check",
            node: node.id, reason: (ids.length === 2 ? "合拍片段 · " : "") + f.problem });
      }
      if (review.verdict !== "pass" || ids.at(-1) !== row.id || rec.handoff?.decision !== "produced") continue;
      if (video) {
        const seen = rec.handoff?.motion?.observedEnd ?? {};
        for (const [name, mark] of Object.entries(seen)) {
          if (!row.cast.includes(name)) continue;
          const actor = mark as {hand?:string; support?:string; side?:string; expression?:string};
          const hand = handNames[actor.hand ?? ""];
          const text = [sides[actor.side ?? ""], hand, supports[actor.support ?? ""], faces[actor.expression ?? ""]].filter(Boolean).join(" · ");
          if (text) observations.push({ name, text, node:node.id, model:review.model, hand, end:true });
        }
      } else {
        for (const obs of review.observedState ?? []) {
          const prop = row.props[obs.propId], hand = handNames[obs.hand];
          if (!prop || !hand || obs.visibility !== "visible" || !row.cast.includes(obs.character)) continue;
          observations.push({ name:obs.character, text:hand + " · " + prop, model:review.model, node:node.id,
            hand, propId:obs.propId, end:false });
        }
      }
    }
    return { ...row, issues, observations, targets };
  });
  const byShot = new Map(rows.map(row => [row.id, row]));
  for (const node of nodes) {
    if (node.artifact !== "continuity.report" || !linked.has(node.id)) continue;
    const receipt = results[node.id];
    if (!receipt?.handoff || receipt.status !== "ready" || receipt.needsUpdate || receipt.lastAttempt ||
        running.has(node.id) || !receipt.handoff.inputs.some(r => r.nodeId === boardId)) continue;
    // Never import a verdict from an older clip, an earlier shot order or an inactive wire.
    if (receipt.handoff.inputs.some(input => {
      const current = results[input.nodeId];
      return running.has(input.nodeId) || !current || current.needsUpdate || current.lastAttempt ||
        current.status !== "ready" || !input.contentHash || current.contentHash !== input.contentHash;
    })) continue;
    const pairs = (receipt.value as {pairs?: ContinuityPair[]})?.pairs;
    if (!Array.isArray(pairs)) continue;
    for (const pair of pairs) {
      const visual = pair.visual;
      if (!visual || visual.status === "unverified" || !pair.shotIds?.length ||
          pair.shotIds.some((id,i) => byShot.get(id)?.number !== pair.shotNumbers?.[i])) continue;
      for (const item of visual.checks ?? []) {
        const row = rows[item.shotNumber-1];
        if (!row || !pair.shotIds.includes(row.id) || item.verdict === "unknown" || !item.observed) continue;
        row.observations.push({ name:item.subject, text:item.observed, model:visual.model,
          node:node.id, end:false, label:"场记核验" });
      }
      if (visual.status !== "revise") continue;
      for (const finding of visual.findings ?? []) {
        const row = finding.shotId && byShot.get(finding.shotId);
        if (!row || !pair.shotIds.includes(row.id) || finding.severity !== "major" || !finding.targetNodeId) continue;
        const current = results[finding.targetNodeId]?.value as { image?:string; video?:string } | undefined;
        if (!finding.sourceMedia || finding.sourceMedia !== (visual.mode === "clips" ? current?.video : current?.image)
            || !receipt.handoff.inputs.some(r => r.nodeId === finding.targetNodeId)) continue;
        row.issues.push({level:"check",node:finding.targetNodeId,
          owner:visual.mode === "clips" ? "摄影师" : "首帧设计师", reason:"场记复核 · " + finding.problem});
      }
    }
  }
  for (const [i,row] of rows.entries()) {
    const prior = rows[i-1];
    const from = prior && row.continuous && !row.change ? prior.observations.filter(o => o.end) : [];
    for (const seen of [...row.observations.filter(o => !o.end), ...from]) {
      if (!seen.hand) continue;
      const expected = row.facts.filter(item => item.field === "holder" && item.start &&
        (seen.propId ? item.subject === seen.propId : item.start.startsWith(seen.name+" · ")));
      if (expected.length !== 1 || expected[0].start === seen.name+" · "+seen.hand) continue;
      row.issues.push({ level:"check", owner:"场记", node:seen.node, previous:seen.end ? prior.number : undefined,
        reason:(seen.end ? "上镜末帧" : "首帧") + "观察到" + seen.name + seen.hand + "，分镜记录为" + expected[0].start + "，请核对持物。" });
    }
  }
  return rows;
}

export function downstream(active: ReadonlySet<EnginePlan["edges"][number]>, roots: string[]) {
  const ids = new Set(roots);
  for (const id of ids) for (const edge of active) if (edge.from === id) ids.add(edge.to);
  for (const id of roots) ids.delete(id);
  return ids;
}
