import type { Board, BoardEdge, BoardItem } from "../../shared/workspace";
import { directorAssistantTitle } from "../crew/roles";

const internalArtifactTypes = new Set([
  "camera.parameters", "outfits.selection", "shot.ir", "render.gate.report", "vision.gate.report", "delivery.meta",
]);

export function isInternalWorkflowArtifact(type?: string) {
  return !!type && internalArtifactTypes.has(type);
}

export function presentWorkflow(board: Board): Board {
  const items = board.items.filter(item => !item.executionChannel &&
    (!isInternalWorkflowArtifact(item.artifactType) || item.upload || item.media));
  if (items.length === board.items.length) return board;

  const visible = new Map(items.map(item => [item.id, item]));
  const outgoing = new Map<string, BoardEdge[]>();
  for (const edge of board.edges) {
    const successors = outgoing.get(edge.from) || [];
    successors.push(edge);
    outgoing.set(edge.from, successors);
  }

  const edges = board.edges.filter(edge => visible.has(edge.from) && visible.has(edge.to));
  const pairs = new Set(edges.map(edge => `${edge.from}>${edge.to}`));
  for (const source of items) {
    const seen = new Set([source.id]);
    const hidden = (outgoing.get(source.id) || []).filter(edge => !visible.has(edge.to)).map(edge => edge.to);
    while (hidden.length) {
      const id = hidden.pop()!;
      if (seen.has(id)) continue;
      seen.add(id);
      for (const edge of outgoing.get(id) || []) {
        const target = visible.get(edge.to);
        if (!target) {
          hidden.push(edge.to);
          continue;
        }
        const pair = `${source.id}>${target.id}`;
        if (target.id === source.id || pairs.has(pair) || (source.kind === "crew" && target.kind === "crew")) continue;
        pairs.add(pair);
        edges.push({ from: source.id, to: target.id, derived: true });
      }
    }
  }

  const sections = board.sections?.map(section => ({ ...section, itemIds: section.itemIds.filter(id => visible.has(id)) }));
  return { ...board, items, edges, sections };
}

type Slot = { type: string; label: string };
type Group = { title: string; slots: readonly Slot[] };
export type GroupMember = { item: BoardItem; label: string };
export type GroupCard = { title: string; members: GroupMember[] };
type DisplayEdge = BoardEdge & { producedMembers?: string[] };

const groups: Group[] = [
  { title: directorAssistantTitle, slots: [{ type: "director", label: directorAssistantTitle }, { type: "episode.brief", label: "系列交接" }] },
  { title: "角色资产", slots: [{ type: "character.anchor_set", label: "参考图" }, { type: "character.sheet", label: "角色设定" }] },
  { title: "场记质检", slots: [{ type: "qc.report", label: "单镜问题" }, { type: "continuity.report", label: "跨镜问题" }] },
  { title: "场景资产", slots: [{ type: "scene.image", label: "参考图" }, { type: "scene.library", label: "场景设定" }] },
];

const assetSettings: Record<string, string> = {
  "character.sheet": "character.anchor_set",
  "scene.library": "scene.image",
};
const assetReferences = new Set(Object.values(assetSettings));

export function assetCompanionType(type: string) {
  return assetSettings[type] ?? Object.keys(assetSettings).find(setting => assetSettings[setting] === type);
}

export function assetProductOptions(types: string[]) {
  return types.flatMap(type => {
    const reference = assetSettings[type];
    if (reference && types.includes(reference)) return [];
    const label = type === "character.anchor_set" ? "角色资产" : type === "scene.image" ? "场景资产" : undefined;
    return [{ type, label }];
  });
}

export function groupSlot(item: BoardItem) {
  if (item.roleId === "director" && item.kind === "crew") return "director";
  if (item.artifactType === "scene.image" && (item.artifactStage === "final" || item.ownerId === "crew:workflow_concepts")) return;
  return item.artifactType;
}

export function groupDefinition(item: BoardItem) {
  return groups.find(group => group.slots.some(slot => slot.type === groupSlot(item)));
}

export function isEditableWorkflowDocument(item: BoardItem) {
  return item.kind === "data" && (!!groupDefinition(item) || item.artifactType === "shot.list" || item.artifactType === "review.verdict");
}

export function reviewedShotList(board: Board, review?: BoardItem, recordedId?: string) {
  if (review?.artifactType !== "review.verdict") return;
  const reviewer = review.ownerId ?? board.edges.find(edge => edge.to === review.id &&
    board.items.some(item => item.id === edge.from && item.roleId === "review_board"))?.from;
  const incoming = new Set(board.edges.filter(edge => edge.to === reviewer && !edge.mode).map(edge => edge.from));
  const drafts = board.items.filter(item => item.artifactType === "shot.list" && item.artifactStage !== "final");
  const connected = drafts.filter(item => incoming.has(item.id));
  if (connected.length === 1) return connected[0];
  if (connected.length > 1) return connected.find(item => item.id === recordedId);
  return drafts.find(item => item.id === (recordedId ?? review.groupWith));
}

export function activeGroupMember(group: GroupCard | undefined, selected?: string | null) {
  const members = group?.members;
  return members?.find(({ item }) => item.id === selected)?.item
    ?? members?.find(({ item }) => item.kind === "crew" || item.media || (item.artifactStage === "final" && item.status === "ready"))?.item
    ?? members?.[0].item;
}

export function isEmptyAssetSetting(item: BoardItem, board: Board) {
  return !!assetSettings[item.artifactType ?? ""] && item.status === "waiting" && !item.document && !item.upload && !item.media &&
    board.edges.every(edge => edge.from !== item.id &&
      (edge.to !== item.id || (!edge.editable && !edge.derived && !edge.mode && edge.from === item.ownerId)));
}

const isTemplateCard = (item: BoardItem) => item.id.startsWith("product:complete:") || item.id.startsWith("product:template-");

export function groupWorkflow(board: Board, savedLinks?: Record<string, string>) {
  const byId = new Map(board.items.map(item => [item.id, item]));
  const cards = new Map<string, GroupCard>();
  const hostByMember = new Map<string, string>();
  const replacedBy = new Map<string, string>();
  const inferredLinks = new Map<string, string>();
  const nodeId = (id: string) => hostByMember.get(id) ?? id;
  const keepsHandoffOrder = (left: string, right: string) => {
    const outgoing = new Map<string, string[]>();
    for (const edge of board.edges) {
      const from = nodeId(edge.from), to = nodeId(edge.to);
      if (from === to || (from === left && to === right) || (from === right && to === left)) continue;
      const targets = outgoing.get(from) ?? [];
      targets.push(to);
      outgoing.set(from, targets);
    }
    const reaches = (from: string, to: string) => {
      const seen = new Set<string>();
      const pending = [from];
      while (pending.length) {
        const id = pending.pop()!;
        if (id === to) return true;
        if (seen.has(id)) continue;
        seen.add(id);
        pending.push(...(outgoing.get(id) ?? []));
      }
      return false;
    };
    return !reaches(left, right) && !reaches(right, left);
  };
  const addMember = (item: BoardItem, host: BoardItem) => {
    if (host.groupWith || host.id === item.id) return false;
    const definition = groupDefinition(host);
    if (!definition || definition !== groupDefinition(item) || groupSlot(host) === groupSlot(item)) return false;
    if (!keepsHandoffOrder(host.id, item.id)) return false;
    const members = cards.get(host.id)?.members ?? [{ item: host, label: definition.slots.find(slot => slot.type === groupSlot(host))!.label }];
    const slot = definition.slots.find(slot => slot.type === groupSlot(item))!;
    const prior = members.find(member => groupSlot(member.item) === slot.type);
    if (prior) {
      if (!isEmptyAssetSetting(prior.item, board)) return false;
      members.splice(members.indexOf(prior), 1);
      for (const [replaced, replacement] of replacedBy) {
        if (replacement === prior.item.id) replacedBy.set(replaced, item.id);
      }
      replacedBy.set(prior.item.id, item.id);
    }
    members.push({ item, label: slot.label });
    members.sort((a, b) => definition.slots.findIndex(slot => slot.type === groupSlot(a.item)) -
      definition.slots.findIndex(slot => slot.type === groupSlot(b.item)));
    const suffix = host.title.startsWith(host.label) ? host.title.slice(host.label.length) : undefined;
    const defaultAssetName = assetCompanionType(host.artifactType ?? "") && suffix !== undefined && /^( \d+)?$/.test(suffix);
    const title = host.groupTitle || (isTemplateCard(host) ||
      host.kind === "crew" ? definition.title : defaultAssetName ? definition.title + suffix : definition.title + " · " + host.title);
    cards.set(host.id, { title, members });
    hostByMember.set(item.id, host.id);
    return true;
  };
  for (const item of board.items) {
    const host = item.groupWith && byId.get(item.groupWith);
    if (host && !savedLinks?.[item.id]) addMember(item, host);
  }
  for (const [itemId, hostId] of Object.entries(savedLinks ?? {})) {
    const item = byId.get(itemId);
    const host = byId.get(hostId);
    if (item && host) addMember(item, host);
  }

  // Old drafts can contain a standalone setting beside its own asset card.
  // Only infer that association when a single eligible reference is identifiable.
  const producers = new Map<string, Set<string>>();
  for (const edge of board.edges) {
    if (edge.derived || byId.get(edge.from)?.kind !== "crew") continue;
    const owners = producers.get(edge.to) ?? new Set<string>();
    owners.add(edge.from);
    producers.set(edge.to, owners);
  }
  const producer = (id: string) => {
    const owners = producers.get(id);
    return byId.get(id)?.ownerId ?? (owners?.size === 1 ? owners.values().next().value : undefined);
  };
  const matches = new Map<string, BoardItem[]>();
  for (const item of board.items) {
    const referenceType = assetSettings[item.artifactType ?? ""];
    if (!referenceType || hostByMember.has(item.id) || cards.has(item.id) || item.groupWith) continue;
    const owner = producer(item.id);
    const candidates = board.items.filter(reference => groupSlot(reference) === referenceType
      && !reference.groupWith && (!owner || producer(reference.id) === owner)
      && !cards.get(reference.id)?.members.some(member => member.item.artifactType === item.artifactType &&
        !isEmptyAssetSetting(member.item, board)));
    const withMedia = candidates.filter(reference => reference.media || reference.upload);
    const host = candidates.length === 1 ? candidates[0] : withMedia.length === 1 &&
      candidates.every(reference => reference === withMedia[0] || isTemplateCard(reference)) ? withMedia[0] : undefined;
    if (!host) continue;
    const list = matches.get(host.id) ?? [];
    list.push(item);
    matches.set(host.id, list);
  }
  for (const [host, matchesForHost] of matches) {
    if (matchesForHost.length === 1 && addMember(matchesForHost[0], byId.get(host)!)) {
      inferredLinks.set(matchesForHost[0].id, host);
    }
  }
  const sections = board.sections?.map(section => ({ ...section, itemIds: [...new Set(section.itemIds.map(nodeId))] }));
  const edges: DisplayEdge[] = [];
  const producerLinks = new Map<string, DisplayEdge>();
  for (const edge of board.edges) {
    if (replacedBy.has(edge.from) || replacedBy.has(edge.to)) continue;
    const target = nodeId(edge.to);
    if (nodeId(edge.from) === target) continue;
    // One producer line represents the contents it creates in this card.
    // Editable handoffs and indirect paths still point to their own slots.
    if (!cards.has(target) || byId.get(edge.from)?.kind !== "crew" || producer(edge.to) !== edge.from
      || edge.editable || edge.derived || edge.mode) {
      edges.push(edge);
      continue;
    }
    const key = JSON.stringify([edge.from, target]);
    const prior = producerLinks.get(key);
    if (prior) {
      prior.producedMembers = [...(prior.producedMembers ?? [prior.to]), edge.to];
    } else {
      const link: DisplayEdge = { ...edge };
      const type = byId.get(edge.to)?.artifactType ?? "";
      if (assetSettings[type] || assetReferences.has(type)) {
        link.producedMembers = [edge.to];
      }
      producerLinks.set(key, link);
      edges.push(link);
    }
  }
  return {
    cards, nodeId, sections, edges, replacedBy, inferredLinks,
    items: board.items.filter(item => !hostByMember.has(item.id) && !replacedBy.has(item.id)),
  };
}
