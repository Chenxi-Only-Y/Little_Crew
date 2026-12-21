"""Build the static review page from the local geometry tests and markdown.
Usage: python -B preview.py DIRECTORY_WITH_THE_CLIPS
"""
from pathlib import Path
from urllib.parse import unquote
import json, re, math, sys, zipfile
from html import escape
from markdown_it import MarkdownIt
from bs4 import BeautifulSoup
import yaml
import blocking, doorway

script_dir = Path(__file__).resolve().parent
here = script_dir
if script_dir.parent.name == "camera":
    here = script_dir.parents[3] / "docs" / "skill-preview" / script_dir.name
drafts=here.parent
dest=Path(sys.argv[1]).resolve()
if dest.is_relative_to(drafts):
    raise SystemExit("Choose an output folder outside the source tree.")
md=MarkdownIt('commonmark', {'html':False}).enable('table')
def fmt(x):
    return f"{x:.3f}"
def coords(points):
    return ' '.join(f'{fmt(x)},{fmt(y)}' for x,y in points)
def draw_door(view,title):
    w=480 if view["aspect"]=='16:9' else 152
    h=270
    def pt(pt):return pt[0]*w,pt[1]*h
    def uv(k):
        v=view['points'][k]
        return pt((v['u'],v['v']))
    lines=[f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{title}" overflow="hidden"><rect width="{w}" height="{h}" fill="#efc589"/>']
    def line(c,pts,th):
        lines.append(f'<polyline fill="none" stroke="{c}" stroke-width="{th}" stroke-linecap="round" stroke-linejoin="round" points="{coords(pts)}"/>')
    def dot(c,xy,r):
        lines.append(f'<circle cx="{fmt(xy[0])}" cy="{fmt(xy[1])}" r="{r}" fill="{c}"/>')
    def person(prefix,c):
        eye,top,palm,foot=[uv(prefix+k) for k in ('Eye','Head','Hand','Feet')]
        r=eye[1]-top[1]
        side=1 if prefix=='near' else -1
        a,b=eye
        shoulder=(a,b+r*1.8)
        hip=(a,b+(foot[1]-b)*.5)
        line(c,[eye,shoulder,hip],r*1.75)
        for shift in (-1,1):
            line(c,[hip,(foot[0]+shift*r*.61,foot[1])],r*.76)
        dot(c,eye,r)
        line(c,[shoulder,palm],r*.62)
        if prefix=='far':
            line(c,[shoulder,uv('farElbow'),hip],r*.6)
    person('far','#8f412b')
    px,py=uv('prop')
    lines.append(f'<rect x="{px-5}" y="{py-3.2}" width="10" height="6.4" fill="#fff" stroke="#8a5730"/>')
    line('#977053',[(px-5,py-3),(px,py),(px+5,py-3)],.6)
    for name,solid in view["solids"].items():
        color={'sill':'#604941','lintel':'#252f34'}.get(name,'#303d40')
        lines.append(f'<polygon points="{coords(map(pt,solid))}" fill="{color}"/>')
    edges=list(map(pt,view["opening"]))
    line('#b6946c',edges+edges[:1],.75)
    person('near','#397e83')
    for k in ('nearEye','farEye','nearHand','farHand'):
        if view['points'][k]['visible']:
            dot('#fffde1',uv(k),2.05)
    lines.append('</svg>')
    return ''.join(lines)

def door_set(data):
    titles=['横屏原位','居中裁切','直退 2.10 米','再左移 0.85 米']
    desc=['门框遮肘，下扇遮脚。','近人的眼睛出了画。','远人的眼睛被挡。','视线避开右框。']
    views=[data['views']['wide'],data['views']['crop'],data['counterfactual'],data['views']['portrait']]
    figures=[]
    for i,v in enumerate(views):
        passed=sum(v['points'][k]['visible'] for k in data['keyPoints'])
        figures.append(f'<figure>{draw_door(v,titles[i])}<figcaption>{titles[i]} <small>{passed}/5</small></figcaption><small>{desc[i]}</small></figure>')
    return ''.join(figures)

def plan(data,r,k):
    cam=data['cameras'][k]
    xy=cam['xy']
    a=math.atan2(cam['target'][1]-xy[1],cam['target'][0]-xy[0])
    half=math.radians(cam['hfovDeg']/2)
    def pt(p):return (186+p[0]*45,138-p[1]*45)
    def edge(t):
        return pt((xy[0]+12*math.cos(t),xy[1]+12*math.sin(t)))
    view=r[k]
    lines=[f'<svg role="img" aria-label="{k} 机位 {r["t"]} 秒站位俯视图" viewBox="0 0 372 444" overflow="hidden"><rect width="372" height="444" fill="#122927"/>']
    lines.append(f'<polygon points="{coords([pt(xy),edge(a-half),edge(a+half)])}" fill="#254440"/>')
    for i in range(-7,5):
        lines.append(f'<path d="M0 {138+45*i}h372 M{186+45*i} 0v444" stroke="#f2edd9" stroke-opacity=".09" fill="none"/>')
    def stroke(p,q,c,pattern=''):
        lines.append(f'<polyline points="{coords([pt(p),pt(q)])}" fill="none" stroke="{c}" stroke-width="1.8" {pattern}/>')
    stroke(r['shen'],r['he'],'#f6eebc','stroke-dasharray="5 4"')
    for key,color in [('shen','#93dcd4'),('he','#ffb978')]:
        stroke(xy,r[key],color)
        stroke(data['samples'][0][key],data['samples'][-1][key],color,'opacity=".65" stroke-dasharray="2 4"')
    for p,c,label,rad in [(data['column']['xy'],'#a8533b','柱',data['column']['radius']*45),(r['shen'],'#9aede0','沈',12),(r['he'],'#ffb978','贺',12),(xy,'#f4f2de',k,13)]:
        x,y=pt(p)
        lines.append(f'<circle cx="{x}" cy="{y}" r="{rad}" fill="{c}"/><text x="{x}" y="{y+4.5}" text-anchor="middle" font-size="13" font-weight="bold" fill="{"white" if label=="柱" else "#102b28"}">{label}</text>')
    lines.append('</svg>')
    visible='通视' if view["he"]["visible"] else '被柱挡住'
    shen='通视' if r['shenSeesHe'] else '被柱挡住'
    return f'<figure><figcaption>机位 {k} <small>·  {r["t"]:g} 秒</small></figcaption>{"".join(lines)}<p>镜头到贺川　{visible}<br>沈青到贺川　{shen}</p></figure>'
def floor(data):
    controls=[]
    frames=[]
    for i,r in enumerate(data['samples']):
        state='checked' if i==1 else ''
        controls.append(f'<input type="radio" id="f{i}" name="mark" {state}><label for="f{i}">{r["t"]:g} s</label>')
        frames.append(f'<div class="pair frame{i}">'+plan(data,r,'A')+plan(data,r,'B')+'</div>')
    return ''.join(controls+frames)

def details(title,body,idx=''):
    return f'<details id="{idx}"><summary>{escape(title)}</summary><article>{body}</article></details>'
def render_doc(path):
    raw=path.read_text('utf8')
    body=md.render(raw.partition('\n')[2]).replace('href="./','href="source/study-03/' if path.parent==here else 'href="source/')
    return details(raw.splitlines()[0].lstrip('# '),body,path.stem)
def skills():
    src=(drafts/'预览.md').read_text('utf8')
    rows=[]
    for name,key,role in re.findall(r'\| \[([^\]]+)\]\(\./([a-z-]+)/SKILL.md\) \| ([^|]+) \|',src):
        _,header,body=(drafts/key/'SKILL.md').read_text('utf8').split('---',2)
        info=yaml.safe_load(header)
        assert info["metadata"]["status"]=="draft" and info["metadata"]["version"]=="0.3"
        rows.append(details(name+'　·　'+role,'<p>'+escape(info['description'])+'</p>'+md.render(body.strip().partition('\n')[2]),key))
    assert len(rows)==13
    rows.append(details('来源与改写记录',md.render(src.split('## 来源与改写记录')[1]),'original'))
    return ''.join(rows)
blocking.check()
floor_data=blocking.build()
doors=doorway.build()
doorway.check(doors)
for name,obj in [('blocking',floor_data),('doorway',doors)]:
    assert json.loads((here/(name+'.json')).read_text('utf-8'))==json.loads(json.dumps(obj))
page=(here/'layout.html').read_text('utf8')
resources=[here/'场面调度研究.md',here/'调度练习.md',here/'声画与时间.md',drafts/'镜头设计研究.md']
page=page.replace('DOOR_PANELS',door_set(doors)).replace('FLOOR_PANELS',floor(floor_data)).replace('READINGS',''.join(render_doc(p) for p in resources)).replace('SKILLS_HERE',skills())
if script_dir != here:
    for script in script_dir.parent.rglob("*.py"):
        target = dest / "source" / script.relative_to(script_dir.parent)
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(script.read_bytes())
for f in drafts.rglob('*'):
    if f.is_file() and f.suffix in {'.py','.md','.html','.json'}:
        copy=dest/'source'/f.relative_to(drafts)
        copy.parent.mkdir(exist_ok=True,parents=True)
        copy.write_bytes(f.read_bytes())
s=BeautifulSoup(page,'html.parser')
assert len(s.select('svg'))==14 and len(s.select('details'))==19
assert len(set(it['id'] for it in s.select('[id]')))==len(s.select('[id]'))
for node in s.select('[href],[src],[poster]'):
    for k in ('href','src','poster'):
        addr=node.get(k,'')
        if addr.startswith('#'):
            assert s.find(id=addr[1:]),addr
        elif addr and not addr.startswith('https://'):
            assert (dest/unquote(addr)).is_file(),addr
(dest/'index.html').write_text(page,encoding='utf8')
with zipfile.ZipFile(dest/'LittleCrew-03.zip','w',zipfile.ZIP_DEFLATED) as z:
    for f in dest.rglob('*'):
        if f.is_file() and (f.suffix in {'.jpg','.mp4'} or 'source' in f.relative_to(dest).parts or f==dest/'index.html'):
            z.write(f,f.relative_to(dest))
with zipfile.ZipFile(dest/'LittleCrew-03.zip') as z:
    assert not z.testzip()
    print('packaged',len(z.namelist()),'files,',len(s.select('article a[href^="https"]')),'source links')
