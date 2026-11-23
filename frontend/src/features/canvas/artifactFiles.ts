import { useEffect, useState } from "react";
import type { BoardItem } from "../../shared/workspace";

type Upload = NonNullable<BoardItem["upload"]>;

function openFiles(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("little-crew-artifacts", 1);
    request.onupgradeneeded = () => request.result.createObjectStore("files");
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export function fileFamily(type: string) {
  if (/^(shot\.image|cover\.image|character\.anchor_set|scene\.image)$/.test(type)) return "image";
  if (type === "episode.master" || type === "shot.video") return "video";
  if (type === "shot.voice" || type === "shot.music") return "audio";
  return "document";
}

export function artifactUploadLabel(type?: string, isScene = false) {
  if (isScene || type === "character.anchor_set" || type === "scene.image") return "上传参考图";
  if (type === "shot.image") return "上传首帧";
  if (type === "character.sheet" || type === "scene.library") return "上传设定";
  if (!type) return "上传产物";
  return { image: "上传图片", video: "上传视频", audio: "上传音频", document: "上传文件" }[fileFamily(type)];
}

export function acceptedArtifactFiles(type: string, isScene = false) {
  const family = isScene ? "image" : fileFamily(type);
  if (family === "image") return ".png,.jpg,.jpeg,.webp,.gif";
  if (family === "video") return ".mp4,.webm,.mov";
  if (family === "audio") return ".wav,.mp3,.m4a,.ogg,.flac";
  return /^(source\.novel|script\.|episode\.brief$)/.test(type) ? ".json,.txt,.md" : ".json";
}

export async function saveArtifactFile(file: File, accepted: string): Promise<Upload> {
  const extension = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!file.size || !accepted.split(",").includes(extension)) throw new Error("请选择与产物类型匹配的文件。");
  if (extension === ".json") {
    try { const content = JSON.parse(await file.text()); if (!content || typeof content !== "object") throw new Error(); }
    catch { throw new Error("结构化产物需要可读取的 JSON 对象或数组。"); }
  }
  const id = crypto.randomUUID();
  const database = await openFiles();
  try {
    await new Promise<void>((resolve, reject) => {
      const transaction = database.transaction("files", "readwrite");
      transaction.objectStore("files").put(file, id);
      transaction.oncomplete = () => resolve();
      transaction.onabort = () => reject(transaction.error);
      transaction.onerror = () => reject(transaction.error);
    });
  } finally { database.close(); }
  return { id, name: file.name };
}

export function useArtifactFileUrls(uploads?: Record<string, Upload>) {
  const [urls, setUrls] = useState<Record<string, string>>({});
  useEffect(() => {
    const entries = Object.values(uploads || {});
    let disposed = false;
    const current: Record<string, string> = {};
    if (!entries.length) { setUrls({}); return; }
    void openFiles().then(async database => {
      try {
        await Promise.all(entries.map(({ id }) => new Promise<void>(resolve => {
          const request = database.transaction("files", "readonly").objectStore("files").get(id);
          request.onsuccess = () => {
            if (!disposed && request.result instanceof Blob) current[id] = URL.createObjectURL(request.result);
            resolve();
          };
          request.onerror = () => resolve();
        })));
        if (!disposed) setUrls(current);
      } finally { database.close(); }
    }).catch(() => { if (!disposed) setUrls({}); });
    return () => { disposed = true; Object.values(current).forEach(url => URL.revokeObjectURL(url)); };
  }, [uploads]);
  return urls;
}
