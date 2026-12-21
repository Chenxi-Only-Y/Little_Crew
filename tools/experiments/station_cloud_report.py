"""Generate a portable HTML contact sheet from verified local receipts. No network or model use."""
import base64
from html import escape as esc
import json
from statistics import mean, median
from station_cloud_ab import KEYS, MODELS, ROOT, SOURCE, fingerprint, prepare, read
from station_cloud_review import check


def uri(path):
    data = path.read_bytes()
    mime = 'png' if data.startswith(b'\x89PNG') else 'jpeg'
    return f"data:image/{mime};base64," + base64.b64encode(data).decode()


def make():
    rows = prepare()
    notes = read(ROOT / 'notes.json') if (ROOT / 'notes.json').exists() else {}
    groups = {}
    blocks = []
    for group, model in MODELS.items():
        groupdata = groups[group] = dict(model=model, frames={})
        for key in KEYS:
            d = ROOT / f'{group}-{key}'
            if not (d / 'result.json').is_file():
                continue
            image, result = check(group, key, rows[key])
            info = groupdata['frames'][key] = result
            if (d / 'assessment.json').is_file():
                a = read(d / 'assessment.json')
                review, decision = a['report'], a['decision']
                assert review['inputs']['images'][0]['sha256'] == result['hash']
                info.update(usable=decision['usable'], decision=decision['action'], verdict=review['verdict'],
                            diagnostics=review.get('reviewDiagnostics', {}).get('code'),
                            error=review.get('error'), findings=review.get('findings', []),
                            reviewPrompt=review['inputs']['brief'])
        frames = list(groupdata['frames'].values())
        if frames:
            groupdata['stats'] = dict(returned=len(frames),
                usable=sum(f.get('usable') is True for f in frames),
                schema=sum(f.get('diagnostics') == 'schema' for f in frames),
                portrait=sum(f['format']['received'][0] < f['format']['received'][1] for f in frames),
                padded=sum(f['format']['fit'] == 'contain' for f in frames),
                near169=sum(f['format']['fit'] in ('native','resize') for f in frames),
                exact=sum(f['format']['received'] == [1536,1024] for f in frames),
                meanSeconds=round(mean(f['seconds'] for f in frames),1),
                medianSeconds=round(median(f['seconds'] for f in frames),1))
        for label in ('joint', 'transition'):
            file = ROOT / f'{group}-{label}.json'
            if file.exists():
                groupdata[label] = read(file)
    for key in KEYS:
        row = rows[key]
        cells = []
        left, right = (g['frames'].get(key, {}) for g in groups.values())
        if 'reviewPrompt' in left and 'reviewPrompt' in right:
            assert left['reviewPrompt'] == right['reviewPrompt']
        for group, data in groups.items():
            f = data['frames'].get(key)
            if not f:
                cells.append('<article>未取得首帧</article>')
                continue
            d = ROOT / f'{group}-{key}'
            fmt = f['format']
            width, height = fmt['received']
            verdict = {'revise':'建议修改','pass':'通过','reject':'驳回','unverified':'待核实'}.get(f.get('verdict'), '未审')
            state = '可保留' if f.get('usable') else '待核对'
            findings = ''.join('<li>'+esc(i.get('problem',''))+'<br><small>'+esc(i.get('suggestion',''))+'</small></li>'
                               for i in f.get('findings',[]))
            error = '<p>'+esc(f['error'])+'</p>' if f.get('error') else ''
            fit = {'contain':'模糊填充','cover':'居中裁切','resize':'等比适配','native':'原尺寸'}.get(fmt['fit'],'')
            cells.append(f"""<article><h3>GPT Image {group[0]}.{group[1]} <small>{width} × {height} · {fit} · {f['seconds']} 秒</small></h3>
            <a href="{d.name}/raw.png" target="_blank" rel="noopener"><img alt="{key} {group}" src="{uri(d/f['image'])}"></a>
            <div class="caption">DeepSeek Flash · {verdict}　/　制作门禁 · {state}</div>
            <details><summary>查看审片意见（{len(f.get('findings',[]))}）</summary>{error}<ol>{findings}</ol>
            <small>原图 SHA-256　{f['rawHash']}</small></details></article>""")
        blocks.append(f"""<section id="{key}"><h2>{key}　{esc(row['time'])}</h2>
          <p>{esc(row['contract']['opening'])}</p><div class="pair">{''.join(cells)}</div>
          <p class="note"><b>看图复核　</b>{esc(notes.get(key,''))}</p>
          <details><summary>两版共用的实际生成提示词</summary><pre>{esc(row['prompt'])}</pre></details></section>""")
    counts = {k:len(list(ROOT.glob(f'sent-{k}-*.json'))) for k in ('image','vision')}
    assert counts['image'] <= 12 and counts['vision'] <= 16
    manifest = dict(calls=counts, groups=groups, notes=notes)
    (ROOT/'summary.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf8')
    print(counts)
    stats, crosses = [], []
    for group, data in groups.items():
        title = 'GPT Image '+group[0]+'.'+group[1]
        z = data.get('stats',{})
        print(group, z)
        stats.append(f"<tr><th>{title}</th>"+''.join(f"<td>{z.get(k,'—')}</td>" for k in
                    ('returned','exact','near169','padded','usable','schema','medianSeconds'))+"</tr>")
        joint, boundary = data.get('joint',{}), data.get('transition',{})
        facts = ''.join('<p>'+esc(str(joint[k]))+'</p>' for k in ('identity','place','continuity','error') if joint.get(k))
        issues = ''.join('<li>'+esc(str(s))+'</li>' for s in joint.get('conflicts',[]) + joint.get('pending',[]))
        edge = (boundary.get('answer') or {}).get('evidence','边界证据不足')
        if isinstance(edge, dict):
            edge = ' '.join(str(v) for v in edge.values())
        status = {'pass':'通过', 'revise':'建议修改', 'unverified':'待核实'}.get(joint.get('verdict'), '未取得')
        crosses.append(f"""<article><h3>{title} · {status}</h3>{facts}
        <details><summary>联审冲突与待核实项</summary><ul>{issues}</ul></details>
        <h4>跨集切点 · 第 1 集末镜与第 2 集首镜</h4><p>{esc(str(edge))}</p></article>""")
    nav = ''.join(f'<a href="#{k}">{k}</a>' for k in KEYS)
    refs = ''.join(f'<img alt="参考素材" src="{uri(SOURCE/"out/_workflow_media"/name)}">' for name in rows[KEYS[0]]['images'])
    html = """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>站台来信 · 六镜首帧对照</title>
<style>
*{box-sizing:border-box}html{scroll-padding-top:68px}body{font:16px/1.65 system-ui,'Microsoft YaHei',sans-serif;background:#f7f7f4;color:#20252d;margin:auto;max-width:1420px;padding:24px 4vw 96px;font-variant-numeric:tabular-nums}
h1{font-size:clamp(29px,4vw,55px);letter-spacing:-.03em;line-height:1.15;margin:32px 0 18px}h2{font-size:23px}h3{font-weight:600;display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px}
small,details,header p{color:#59616b;font-size:14px;font-weight:400;overflow-wrap:anywhere}nav{position:sticky;top:0;background:#f7f7f4f7;display:flex;gap:24px;overflow:auto;padding:16px 0;border-bottom:1px solid #d4d7d7}
a{white-space:nowrap;color:#1f556d;text-decoration:none}a:hover,summary:hover{text-decoration:underline}section{padding:20px 0 32px;border-bottom:1px solid #d4d7d7}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:24px}article{min-width:0}img{width:100%;border-radius:9px;display:block}small,li,.caption{margin:10px 0}.caption{font-size:14px}pre{white-space:pre-wrap;line-height:1.6}summary{cursor:pointer}
.note{border-left:3px solid #32667c;padding:2px 16px;margin:24px 0 12px}table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:14px}td,th{border-bottom:1px solid #d4d7d7;padding:12px;text-align:right}th:first-child{text-align:left;padding-left:0}
@media(max-width:760px){.pair{grid-template-columns:1fr}nav{gap:18px}}
</style>"""
    html += f"""<header><small>LITTLE CREW　/　2026.12.16</small><h1>站台来信 · 六镜首帧对照</h1>
<p>同一分镜、同一对参考图、同一提示词。每版每镜一次。评审不接收出图模型名称。逐镜与跨集使用同一审片模型，未作独立人工签审。门禁允许保留的镜头仍有不确定项。</p></header>
<nav>{nav}<a href="#joint">跨集联审</a></nav><section><div style="overflow:auto"><table>
<tr><th>模型</th><th>回图</th><th>命中请求尺寸</th><th>接近 16∶9</th><th>需要填充</th><th>门禁可用</th><th>审片格式异常</th><th>耗时中位数 / 秒</th></tr>
{''.join(stats)}</table></div>
<p>提交 {counts['image']} 次生图、{counts['vision']} 次视觉请求。请求尺寸 1536 × 1024，成片画幅 1024 × 576。图中虚化边带来自画幅适配。点击画面可在原目录打开供应商原图。</p>
<p>{esc(notes.get('overall',''))}</p><details><summary>查看站台（768 × 1024）与角色（1024 × 576）参考图</summary><div class="pair">{refs}</div></details></section>
{''.join(blocks)}<section id="joint"><h2>跨集联审</h2><div class="pair">{''.join(crosses)}</div>
<p>{esc(notes.get('joint',''))}</p></section><p>单次样本仅用于发现问题。静态首帧无法验证运镜、表演过程或剪辑连续性。</p></html>"""
    (ROOT/'index.html').write_text(html, encoding='utf8')


if __name__ == '__main__':
    make()
