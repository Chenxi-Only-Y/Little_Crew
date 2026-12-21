"""Package reviewed drafts, the worked episode, and offline evidence. No registration."""
from html import escape as esc
from pathlib import Path
from markdown_it import MarkdownIt
from bs4 import BeautifulSoup
import json, yaml, zipfile, re, sys

script_dir = Path(__file__).resolve().parent
here = script_dir
if script_dir.parent.name == "camera":
    here = script_dir.parents[3] / "docs" / "skill-preview" / script_dir.name
root=here.parent
out=Path(sys.argv[1]).resolve()
assert not out.is_relative_to(root)
md=MarkdownIt('commonmark', {'html':False}).enable('table')
def read(p): return p.read_text(encoding='utf8')
piano=json.loads(read(here/'piano.json'))
report=json.loads(read(out/'report.json'))
def section(title,html):
    return '<details><summary>'+esc(title)+'</summary><article>'+html+'</article></details>'
def paper(p):
    title,body=read(p).split('\n',1)
    return section(title.lstrip('# '),md.render(body.split('[五场调度练习]')[0]))
def illustration(i):
    # One diagram per dramatic change. These coordinates are layout notes only.
    girl=[82,127,127,82][i]
    boy=[174,None,223,174][i]
    keys=''.join(f'<rect x="{39+8*j}" y="34" width="7" height="21" rx="1" fill="#eee6d1"/>' for j in range(23))
    keys+=''.join(f'<rect x="{44+8*j}" y="33" width="4" height="12" fill="#193535"/>' for j in range(22) if j%7 not in (2,6))
    svg=f'<svg role="img" aria-label="{piano["notes"][i]["title"]}的俯视站位示意" viewBox="0 0 260 176"><rect width="260" height="176" rx="10" fill="#153535"/><rect x="32" y="13" width="198" height="48" fill="#0b2122" rx="3"/>{keys}<path d="M9 35v60M251 110v41" stroke="#a0cbc0" stroke-width="3"/><rect x="51" y="96" width="154" height="36" rx="6" fill="#42635e"/><path d="M128 97v34" stroke="#97b6a8" stroke-dasharray="4 4"/>'
    for x,y,c,ch in [(girl,107,'#afe6d0','宁'),(boy,87 if i==2 else 107,'#efb977','远')]:
        if x is None: continue
        dx=-10 if x>200 else 0
        svg+=f'<path d="M{x-9} {y+3}l{dx} -30M{x+9} {y+3}l{dx} -30" stroke="{c}" stroke-width="5" stroke-linecap="round"/><circle cx="{x}" cy="{y}" r="17" fill="{c}"/><text x="{x}" y="{y+5}" fill="#153535" text-anchor="middle" font-size="14" font-weight="bold">{ch}</text>'
    if i>1:svg+='<path d="M118 17h21v13h-21z" fill="#fdf7db"/>'
    if i==3:svg+='<rect x="216" y="119" width="17" height="21" rx="4" fill="#daa674"/>'
    return svg+'<path d="M122 167l8 -11 8 11" stroke="#92a89c" fill="none"/></svg>'

def show_episode():
    sizes=dict(two_shot='双人',full='全景',medium_full='中全景',medium_close='近景',medium='中景',insert='局部')
    moves=dict(static='固定',truck_left='左移',tilt_down='下摇',push_in='推近')
    q=report['quota']['scenes']
    checks={b['ref']:b for b in report['compiled']}
    start=0
    scenes=[]
    rail=[]
    cards=[]
    for ix,(n,rec) in enumerate(zip(piano['notes'],q)):
        a=start
        sid=n['sceneId']
        clip=''
        for row in piano['shots']:
            s=row['shot']
            if s['sceneId']!=sid: continue
            r=row['ref']
            duration=s['durationSec']
            end=start+duration
            mark=f'{start:02d}–{end:02d}s'
            rail.append(f'<a href="#{r}" class="c{ix}" style="flex:{duration}" title="{mark} {row["title"]}">{r[1:]}</a>')
            d=s['direction']
            cues=''
            for b in d['beats']:
                line='「'+b['line']+'」' if 'line' in b else ''
                cues+=f'<p><time>{b["startSec"]:g}–{b["endSec"]:g}s</time>{esc(b["action"]+line)} <small>{esc(b.get("sound",""))}</small></p>'
            evidence=''.join(f'<h4>{"有首帧" if v["firstFrame"] else "无首帧"}</h4><pre>{esc(v["prompt"])}</pre>' for v in checks[r]['variants'])
            clip+=f'<div class="take" id="{r}"><div class="meta"><b>{r}　{row["title"]}</b><small>{mark}　{sizes[s["shotSize"]]} · {moves[s["cameraMovement"]]}</small></div><p>{esc(s["description"])}</p>{cues}<p class="why">剪点　{esc(d["cutReason"])}</p>'+section('核对两条离线编译文本',evidence)+'</div>'
            start=end
        summary=['两人并坐','右侧空出，姐姐移到正中','弟弟站着，姐姐居中','两人重新并坐'][ix]
        cards.append(f'<a href="#{sid}">{illustration(ix)}<h3>{n["title"]}</h3><small>{summary}</small></a>')
        bridge=report['plan']['scenes'][ix]['focus']
        scenes.append(f'<section id="{sid}"><div class="side"><small>{a:02d}–{start:02d} 秒　/　{rec["shots"]} 镜</small><h2>{n["title"]}</h2><p>{n["question"]}</p><p>{n["world"]}</p><p>{n["choice"]}</p><aside>交给本场分镜师<br>{bridge}</aside><a href="#top">回到全片</a></div><div>{clip}</div></section>')
    assert start==60
    return ''.join(cards),''.join(rail),''.join(scenes)

def skill_set():
    index=read(root/'预览.md')
    map_rows=re.findall(r'\| \[([^\]]+)\]\(\./([a-z-]+)/SKILL.md\) \| ([^|]+) \|',index)
    files=[here/'direct-episode'/'SKILL.md']+[root/key/'SKILL.md' for _,key,_ in map_rows]
    assert len(set(files))==14
    rows=[]
    for f in files:
        _,head,body=read(f).split('---',2)
        meta=yaml.safe_load(head)
        assert meta['metadata']['status']=='draft' and meta['name']==f.parent.name
        title,body=body.strip().split('\n',1)
        body=body.replace('references/handoff.md','#handoff')
        rows.append(section(title.lstrip('# ')+'　·　'+meta['name'],'<p>'+esc(meta['description'])+'</p>'+md.render(body)))
    return ''.join(rows),files

cards,rail,scenes=show_episode()
skills,files=skill_set()
sources=read(root/'预览.md').split('## 来源与改写记录')[1]
papers=[here/'导演工作法.md',here/'direct-episode/references/handoff.md',root/'study-03/场面调度研究.md',root/'study-03/调度练习.md',root/'study-03/声画与时间.md',root/'镜头设计研究.md']
docs=''.join(paper(p) for p in papers).replace('href="./rain-action.json"','href="rain-action.json"')
docs+=section('参考项目与来源',md.render(sources))
html=read(here/'page.html').replace('CARDS_HERE',cards).replace('RAIL_HERE',rail).replace('SCENES_HERE',scenes).replace('DOCS_HERE',docs).replace('SKILLS_HERE',skills)
s=BeautifulSoup(html,'html.parser')
assert len(s.select('.take'))==11 and len(s.select('pre'))==22 and len(s.select('.side'))==4
assert len(s.select('svg'))==4
for name in ('rain-action.json','station-beats.json'):
    (out/name).write_bytes((root/name).read_bytes())
for a in s.select('a[href]'):
    link=a['href']
    if link.startswith('#'): assert s.find(id=link[1:]),link
    else:assert link.startswith('https://') or (out/link).is_file(),link
(out/'index.html').write_text(html,encoding='utf8')
with zipfile.ZipFile(out/'LittleCrew-04.zip','w',compression=zipfile.ZIP_DEFLATED) as z:
    for file in ['index.html','report.json','rain-action.json','station-beats.json']:
        z.write(out/file,file)
    if script_dir != here:
        for script in script_dir.parent.rglob("*.py"):
            z.write(script, "source/" + script.relative_to(script_dir.parent).as_posix())
    for p in root.rglob('*'):
        if p.is_file() and p.suffix in {'.md','.py','.json','.html'}:
            z.write(p,'source/'+str(p.relative_to(root)).replace(chr(92),'/'))
with zipfile.ZipFile(out/'LittleCrew-04.zip') as z:
    assert not z.testzip()
    assert sum(k.endswith('/SKILL.md') for k in z.namelist())==14
    print('Review package:',len(z.namelist()),'entries;',len(s.select('details')),'panels')
