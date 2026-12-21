import { readJson } from "./client";
import { episodeScriptLimit, seriesScriptLimit } from "../productionLimits";

export const documentAccept = ".docx,.doc,.pdf,.txt,.md,.markdown,.text,.rtf,.odt,.pptx,.xlsx,.csv,.tsv,.srt,.vtt,.html,.htm,.fdx,.fountain";
export const documentHint = "Word、PDF、TXT、Markdown、RTF、ODT、PPTX、XLSX、CSV、字幕和剧本文件";
const extensions = new Set(documentAccept.split(","));
export const isDocument = (name: string) => extensions.has(name.slice(name.lastIndexOf(".")).toLowerCase());

export type DocumentText = {
  text: string; format: string; label: string; category: string; pages: number;
  ocrPages: number[]; blankPages: number[];
};

export function documentNotice(doc: DocumentText) {
  const pages = (numbers:number[]) => numbers.length>10 ? numbers.slice(0,10).join("、")+" 等 "+numbers.length+" 页"
    : numbers.join("、")+" 页";
  return [
    doc.ocrPages?.length && "第 "+pages(doc.ocrPages)+" 由本机 OCR 识别，请核对人名、标点和数字。",
    doc.blankPages?.length && "第 "+pages(doc.blankPages)+" 未识别到文字。",
  ].filter(Boolean).join(" ");
}

export async function readDocument(file: File): Promise<DocumentText> {
  if (!isDocument(file.name)) throw new Error("支持"+documentHint+"。");
  if (!file.size || file.size>24*1024*1024) throw new Error("请选择非空且不超过 24 MB 的文档。");
  const data=await new Promise<string>((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>resolve(String(reader.result).split(",",2)[1]);
    reader.onabort=reader.onerror=()=>reject(new Error("无法读取此文档。"));
    reader.readAsDataURL(file);
  });
  return readJson<DocumentText>("/v1/script-file/parse",{
    method:"POST", headers:{"Content-Type":"application/json","X-Little-Crew-Workspace":"1"},
    body:JSON.stringify({name:file.name,data})
  });
}

// Keep each existing text attachment inside the established single-document limit.
export function attachmentParts(doc: DocumentText, filename: string) {
  if (doc.text.length>seriesScriptLimit) throw new Error("文档超过 30 万字，请分批上传。");
  const pieces: string[]=[];
  for (let at=0;at<doc.text.length;) {
    let end=Math.min(at+episodeScriptLimit,doc.text.length);
    if (end<doc.text.length) {
      const newline=doc.text.lastIndexOf("\n",end-1);
      if (newline>at+episodeScriptLimit/2) end=newline+1;
      else if (/[\uD800-\uDBFF]/.test(doc.text[end-1])) end--;
    }
    pieces.push(doc.text.slice(at,end));
    at=end;
  }
  const dot=filename.lastIndexOf(".");
  const ext=filename.slice(dot);
  return pieces.map((text,i)=>{
    const part=pieces.length>1?" · "+(i+1)+"-"+pieces.length:"";
    const name=filename.slice(0,dot).slice(0,128-part.length-ext.length)+part+ext;
    return {kind:"text" as const,name,text,label:doc.label,notice:documentNotice(doc),pages:doc.pages};
  });
}
