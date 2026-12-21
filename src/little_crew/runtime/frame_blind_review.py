"""Generate an offline, order-randomized review sheet for frame_calibration."""
import argparse
import base64
from hashlib import sha256
from html import escape
from io import BytesIO
import json
from pathlib import Path
import secrets

from little_crew.runtime.frame_calibration import calibrate
from little_crew.runtime.frame_review_labels import GRADE_NAMES, fields


def _preview(path, fingerprint):
    from little_crew.runtime.node_workflow_media import MAX_FRAME_PIXELS
    from PIL import Image, ImageOps
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != fingerprint:
        raise ValueError("图片与登记的指纹不同")
    with Image.open(BytesIO(raw)) as image, BytesIO() as stream:
        if image.width * image.height > MAX_FRAME_PIXELS:
            raise ValueError("盲评图片过大")
        pic = ImageOps.exif_transpose(image).convert("RGB")
        pic.thumbnail((1536,1536), Image.Resampling.LANCZOS)
        pic.save(stream, "JPEG", quality=94)
        return base64.b64encode(stream.getvalue()).decode("ascii")


def _select(key, title, choices):
    options = "".join(f'<option value="{k}">{escape(v)}</option>' for k, v in choices.items())
    return (f'<label>{escape(title)}<select data-key="{key}" aria-label="{escape(title)}">'
            f'<option value="">暂不判断</option>{options}</select></label>')


def _splits(samples):
    # Re-rendering the same set for another reviewer must not reshuffle the holdout.
    groups = sorted({sample["group"] for sample in samples}, key=lambda g: sha256(g.encode()).digest())
    return {g: "fit" if i % 2 == 0 else "holdout" for i,g in enumerate(groups)}


def sheet(samples, files):
    """Embed the brief and pixels only. Scores, group variants and findings stay out."""
    if not samples:
        raise ValueError("没有待评镜头")
    calibrate(samples)
    rng = secrets.SystemRandom()
    split = _splits(samples)
    ordered = list(samples)
    rng.shuffle(ordered)
    cards = []
    for i, sample in enumerate(ordered):
        key, c = sample["image"], sample["contract"]
        user = escape(c.get("user") or "")
        opening = escape(c.get("opening") or "")
        cue = escape((c.get("direction") or {}).get("composition") or "")
        goal = escape((c.get("visibility") or "").replace("无法核实的关键要求标 uncertain。", "无法核实请选暂不判断。"))
        pic = _preview(files[key], key)
        observations = "".join(_select(k, *v) for k, v in fields(c, sample.get("labelTargets", [])).items())
        cards.append(f"""<article data-image="{key}" data-hash="{escape(c['hash'])}" data-split="{split[sample['group']]}" hidden>
<img src="data:image/jpeg;base64,{pic}" alt="候选图 {i+1}"><aside>
<small>镜头 {i+1} / {len(ordered)}</small><h2>开场要求</h2><p>{opening}</p><p>{cue}</p>
<details><summary>创作要求与可见范围</summary><p>{user}</p><p>{goal}</p></details>
<fieldset class="facts"><legend>画面观察</legend>{observations}</fieldset>
<fieldset><legend>这张图可以继续制作吗？</legend>
<label><input type="radio" name="choice{i}" value="keep">保留</label>
<label><input type="radio" name="choice{i}" value="return">退回</label>
<label><input type="radio" name="choice{i}" value="skip" checked>暂不判断</label></fieldset>
<div class="facts">{_select("grade", "最严重问题（全图）", GRADE_NAMES)}</div>
<div role="alert"></div></aside></article>""")
    return _PAGE.replace("/*check-facts*/", _CHECK_FACTS).replace("<!--cards-->", "\n".join(cards))


_CHECK_FACTS = """function checkFacts(card){
  const field=k=>card.querySelector('[data-key="'+k+'"]');
  const band=field("headBand");
  if(band){
   band.disabled=field("crown").value==="clipped";
   if(band.disabled)band.value="";
  }
  const knees=field("knees");
  if(!knees)return false;
  const complete=knees.value==="complete";
  field("obstruction").disabled=complete;
  if(complete)field("obstruction").value="";
  const inconsistent=complete&&!["","knee","calf","feet"].includes(field("lowestVisible").value);
  card.querySelector("[role=alert]").textContent=inconsistent?"请核对双膝完整度与最低可见部位。":"";
  return inconsistent;
}"""


_PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>小剧组 · 首帧盲评</title><style>
*{box-sizing:border-box}body{background:#f6f7f9;color:#191b1d;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif;margin:0}
main{max-width:1520px;margin:auto;padding:24px 4vw}header,footer{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
h1{font-size:22px;margin-right:auto}article:not([hidden]){display:grid;grid-template-columns:2fr 1fr;gap:24px;align-items:center;margin:20px 0}
aside{background:white;padding:24px;border-radius:16px;overflow-wrap:anywhere}small,summary,output{color:#59636e}
img{width:100%;max-height:74vh;object-fit:contain;border-radius:10px}button,input{font:inherit}
button,input[type=text]{background:white;color:inherit;padding:9px 16px;border:1px solid #dedfe2;border-radius:24px}
button,summary,label{cursor:pointer}button:disabled{opacity:.45;cursor:default}
#export{background:#17181b;color:white}fieldset{border:none;padding:0;margin-top:24px}legend{font-weight:600;margin-bottom:12px}
label{display:inline-flex;align-items:center;gap:5px;margin-right:12px}select{font:inherit;border:1px solid #dedfe2;border-radius:8px;padding:6px}input[type=radio]{accent-color:#17181b}
.facts{display:grid;gap:10px;margin-inline:0}.facts label{justify-content:space-between;margin:0;gap:12px}
.facts select{background:#f4f5f7;border:0;min-width:9em;color:inherit}select:disabled{opacity:.45}
[role=alert]{color:#ac351e}img{position:sticky;top:16px;align-self:start}
@media(max-width:900px){img{position:static}.facts label{flex-wrap:wrap}}
@media(max-width:900px){article:not([hidden]){grid-template-columns:1fr}aside{padding:16px}}</style>
<main><header><h1>首帧盲评</h1><input type="text" id="name" placeholder="评审人或代号" aria-label="评审人" maxlength="64">
<button id="export" disabled>导出人工标签</button></header><!--cards-->
<footer><button id="prev">上一张</button><button id="next">下一张</button><output aria-live="polite"></output></footer>
<p>可只填写能看清的部分。构图等级只评取景和机位，全图等级还包括人物、场景等问题。关闭前请导出，未填写的图片会跳过。</p></main>
<script>
/*check-facts*/
const cards=Array.from(document.querySelectorAll("article")),byId=id=>document.getElementById(id);
let current=0;
function labels(){
 const reviewer=byId("name").value.trim();
 return cards.flatMap(card=>{
  const v=card.querySelector("input:checked").value;
  const {image,hash,split}=card.dataset;
  const values=Array.from(card.querySelectorAll("select")).filter(s=>s.value&&!s.disabled);
  const {grade,...facts}=Object.fromEntries(values.map(s=>[s.dataset.key,s.value]));
  if(v==="skip"&&!values.length)return [];
  return [{image,contractHash:hash,split,reviewer,...(v==="skip"?{}:{keep:v==="keep"}),
           ...(grade?{grade}:{}),...(Object.keys(facts).length?{facts}:{})}];
 });
}
function refresh(){
 let invalid=-1;
 cards.forEach((card,i)=>{
  card.hidden=i!==current;
  if(checkFacts(card)&&invalid===-1)invalid=i;
 });
 byId("prev").disabled=current===0;
 byId("next").disabled=current===cards.length-1;
 const count=labels().length;
 document.querySelector("output").textContent=invalid<0?"已标注 "+count+" / "+cards.length:"请核对第 "+(invalid+1)+" 张";
 byId("export").disabled=invalid>=0||!count||!byId("name").value.trim();
}
byId("prev").onclick=()=>{if(current>0)current--;refresh()};
byId("next").onclick=()=>{if(current<cards.length-1)current++;refresh()};
document.addEventListener("input",refresh);
byId("export").onclick=()=>{
 const a=document.createElement("a");
 a.href=URL.createObjectURL(new Blob([JSON.stringify(labels(),null,2)],{type:"application/json"}));
 a.download="labels.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
refresh();
</script></html>"""


def paired_sheet(samples, files):
    """Keep single-image decisions separate from preferences, including abstentions."""
    if not samples:
        raise ValueError("没有待评镜头")
    calibrate(samples)
    split = _splits(samples)
    groups = {}
    for row in samples:
        groups.setdefault(row["group"], []).append(row)
    pairs = list(groups.values())
    rng = secrets.SystemRandom()
    rng.shuffle(pairs)
    pages = []
    for i, pair in enumerate(pairs, 1):
        if len(pair) != 2 or pair[0]["contract"] != pair[1]["contract"]:
            raise ValueError("每组需两张使用同一验收要求的不同图片")
        rng.shuffle(pair)
        c = pair[0]["contract"]
        sides = []
        for name, sample in zip("AB", pair):
            key = sample["image"]
            picture = _preview(files[key], key)
            facts = "".join(_select(k, *v) for k, v in fields(c).items())
            sides.append(f"""<section data-image="{key}">
<button class="zoom" aria-label="放大候选 {name}"><img alt="候选 {name}" src="data:image/jpeg;base64,{picture}"><b>{name}</b></button>
{_select('keep', name+' · 能否继续制作', dict(keep='可以', reject='需要返修'))}
<details><summary>记录画面细节</summary>{facts}</details><div role="alert"></div></section>""")
        pages.append(f"""<article hidden data-split="{split[pair[0]['group']]}" data-hash="{escape(c['hash'])}">
<small>第 {i} 组 / 共 {len(pairs)} 组</small><h2>{escape(c.get('opening') or '按本镜要求判断')}</h2>
<details><summary>取景与创作要求</summary><p>{escape((c.get('direction') or {}).get('composition') or '')}</p>
<p>{escape(c.get('user') or '')}</p><p>{escape(c.get('visibility') or '')}</p></details>
<div class="pair">{''.join(sides)}</div>
<div class="vote">{_select('choice', '剪进本镜时更倾向哪张', dict(a='A', b='B', tie='两张相当', neither='两张都不合用'))}</div>
</article>""")
    return _PAIR_PAGE.replace("/*check-facts*/", _CHECK_FACTS).replace("<!--pairs-->", "\n".join(pages))


_PAIR_PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>首帧对照 · 匿名盲评</title>
<style>
*{box-sizing:border-box}body{font:15px/1.6 system-ui,sans-serif;color:#202329;background:#f7f8fa;margin:auto;max-width:1300px;padding:24px}
header,footer,label{display:flex;align-items:center;gap:12px;flex-wrap:wrap}header,footer{justify-content:space-between}
h1{font-size:23px;margin:0}h2{font-size:17px;font-weight:550;margin:4px 0 8px;overflow-wrap:anywhere}p,summary,small{color:#515964}
button,input,select{font:inherit;color:inherit;background:white;border:1px solid #dadde1;border-radius:10px;padding:7px 12px;max-width:100%}
button,summary,select{cursor:pointer}button:disabled{opacity:.35;cursor:default}article{margin:24px 0}details{margin:8px 0}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:18px 0}
section{min-width:0}.zoom{display:block;position:relative;cursor:zoom-in;width:100%;padding:0;overflow:hidden;background:#151719;border:none}
img{width:100%;height:clamp(220px,44vh,540px);object-fit:contain;display:block}b{position:absolute;top:10px;left:10px;background:#111b;color:white;border-radius:50%;width:30px;line-height:30px}
label{margin-top:10px;justify-content:space-between}.vote{border-top:1px solid #ddd;padding-top:6px;max-width:520px;margin:auto}
footer{border-top:1px solid #ddd;padding-top:16px}#save{background:#202329;color:white}dialog{padding:0;border:none;background:#151719}
dialog::backdrop{background:#000c}dialog img{width:94vw;height:88vh;cursor:zoom-out}input{width:165px}
@media(max-width:680px){body{padding:14px}.pair{gap:8px}section img{height:27vh}label{gap:4px}button,select{padding:6px}}
</style>
<header><h1>首帧对照</h1><input id="name" placeholder="评审代号" aria-label="评审代号" maxlength="60"></header>
<p>按开场要求判断，点击图片可放大。自然遮挡与画面裁切分开看。无法看清时保留“暂不判断”。</p>
<main><!--pairs--></main>
<footer><button id="prev">上一组</button><span id="status" role="status"></span>
<button id="next">下一组</button><button id="save">导出评审</button></footer>
<p>每张图的可用性与两张图的偏好独立记录。关闭前请导出，记录仅保存在本机。</p>
<dialog id="detail" aria-label="放大查看"><img alt="候选图大图"></dialog>
<script>
/*check-facts*/
const el=id=>document.getElementById(id), pages=Array.from(document.querySelectorAll("article"));
let current=0;
function collect(){
 const reviewer=el('name').value.trim(),labels=[],preferences=[];
 for(const page of pages){
   const contractHash=page.dataset.hash,split=page.dataset.split,images=[];
   for(const side of page.querySelectorAll('section')){
     const image=side.dataset.image, facts={};images.push(image);
     const label={reviewer,image,contractHash,split,facts};
     for(const input of side.querySelectorAll('select')){
       const key=input.dataset.key;
       if(!input.value||input.disabled)continue;
       if(key==='keep')label.keep=input.value==='keep';
       else facts[key]=input.value;
     }
     if('keep' in label||Object.keys(facts).length)labels.push(label);
   }
   const v=page.querySelector('[data-key="choice"]').value;
   if(v)preferences.push({reviewer,contractHash,images,choice:v==='a'?images[0]:v==='b'?images[1]:v});
 }
 return {format:"frame-pairs/v1",labels,preferences};
}
function refresh(){
 let invalid=-1;
 pages.forEach((p,i)=>{
  p.hidden=i!==current;
  for(const card of p.querySelectorAll('section'))if(checkFacts(card)&&invalid===-1)invalid=i;
 });
 el('save').disabled=invalid>=0;
 el('prev').disabled=current===0;el('next').disabled=current===pages.length-1;
 const r=collect();
 el('status').textContent=invalid>=0?'请核对第 '+(invalid+1)+' 组的画面细节':'已记录 '+r.labels.length+' 张 · '+r.preferences.length+' 组偏好';
}
el('prev').onclick=()=>{current--;refresh()};el('next').onclick=()=>{current++;refresh()};
document.addEventListener('change',refresh);
const detail=el('detail');
for(const button of document.querySelectorAll('.zoom'))button.onclick=()=>{
 detail.querySelector('img').src=button.querySelector('img').src;detail.showModal();
};
detail.onclick=()=>detail.close();
el('save').onclick=()=>{
 const data=collect();
 if(!el('name').value.trim()){el('name').focus();el('status').textContent='请先填写评审代号';return}
 if(!data.labels.length&&!data.preferences.length){el('status').textContent='尚未填写评审';return}
 const a=document.createElement('a');
 a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
 a.download='frame-pairs.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
refresh();
</script></html>"""


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paired", action="store_true", help="每个镜头并排盲评两张候选图")
    parser.add_argument("samples", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("media", nargs="+", type=Path)
    args=parser.parse_args()
    samples=json.loads(args.samples.read_text("utf8"))
    wanted={s["image"] for s in samples}
    files={}
    for directory in args.media:
        for file in directory.glob("*.png"):
            if not file.is_symlink() and file.is_file():
                key=sha256(file.read_bytes()).hexdigest()
                if key in wanted:
                    files[key]=file
    if wanted-set(files):
        parser.error("未找到指纹匹配的候选图")
    page = paired_sheet(samples, files) if args.paired else sheet(samples, files)
    with args.output.open("x", encoding="utf8") as f:
        f.write(page)


if __name__=="__main__":
    main()
