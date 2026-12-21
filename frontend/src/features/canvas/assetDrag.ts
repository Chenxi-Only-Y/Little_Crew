import type { SeriesAsset } from "../../shared/api/client";
import type { NodeEdit, ReferenceKind } from "./engineControls";

export type DragMedia = Pick<SeriesAsset, "title" | "kind" | "url" | "type"> & { series: string; characterId?: string };
const mime = "application/x-little-crew-asset";
let active: { token: string; item: DragMedia } | undefined;

export function startAssetDrag(transfer: DataTransfer, item: DragMedia) {
  transfer.clearData();
  active = { token: crypto.randomUUID(), item };
  transfer.setData(mime, active.token);
  transfer.effectAllowed = "copy";
}
export function finishAssetDrag() { active = undefined; }
export function isAssetDrag(transfer: DataTransfer) {
  return !!active && transfer.types.includes(mime);
}
export function consumeAsset(transfer: DataTransfer) {
  if (!active || transfer.getData(mime) !== active.token) return;
  const item = active.item;
  finishAssetDrag();
  return item;
}
export function dropMedia(item: DragMedia, series?: string) {
  const file = /^\/v1\/workflow-media\/([a-f0-9]{32}\.(png|mp4|wav))$/.exec(item.url ?? "");
  if (!file || !series || item.series !== series) return;
  const [name, ext] = file.slice(1);
  let field: ReferenceKind, artifact: string, edit: NodeEdit;
  if (item.kind === "video" && ext === "mp4") {
    artifact = "shot.video"; field = "referenceVideo"; edit = { referenceVideo: name, adoptReference: true };
  } else if (item.kind === "audio" && ext === "wav") {
    artifact = item.type === "shot.voice" ? "shot.voice" : "shot.music";
    field = "referenceAudio"; edit = { referenceAudio: name };
  } else if (item.kind === "image" && ext === "png") {
    artifact = ["scene.image", "prop.image", "character.anchor_set", "cover.image"].includes(item.type) ? item.type : "shot.image";
    field = "referenceImage"; edit = item.characterId ? { seriesAssetId: item.characterId }
      : { referenceImages: [name], adoptReference: true };
  } else return;
  return { name, field, artifact, edit };
}
