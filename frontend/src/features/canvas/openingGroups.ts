import type { ContinuityPair } from "./engineControls";

export function openingGroups(pairs: ContinuityPair[]) {
  type Entry = { pair: ContinuityPair; pairIndex: number; findingIndex: number };
  const groups = new Map<string, Map<string, Entry>>();
  pairs.forEach((pair, pairIndex) => {
    if (pair.visual?.mode !== "frames" || pair.visual.status !== "revise") return;
    pair.visual.findings.forEach((item, findingIndex) => {
      if (item.basis !== "opening" || item.verdict !== "mismatch" || item.severity !== "major" ||
          !item.key || !item.subject || !item.expected || !item.targetNodeId) return;
      const signature = JSON.stringify([item.category, item.key, item.subject, item.expected]);
      const byNode = groups.get(signature) ?? new Map<string, Entry>();
      byNode.set(item.targetNodeId, { pair, pairIndex, findingIndex });
      groups.set(signature, byNode);
    });
  });
  return [...groups.values()].filter(group => group.size > 1).map(group => [...group.values()]);
}
