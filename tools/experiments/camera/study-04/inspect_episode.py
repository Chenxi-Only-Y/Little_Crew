"""Offline rehearsal against the local production contracts. No client or runner."""
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy
import sys
import json

script_dir = Path(__file__).resolve().parent
HERE = script_dir
if script_dir.parent.name == "camera":
    HERE = script_dir.parents[3] / "docs" / "skill-preview" / script_dir.name
if (HERE.parents[2] / 'src/little_crew').is_dir():
    sys.path.insert(0, str(HERE.parents[2] / 'src'))

from little_crew.agent.roles.producer_plan import normalize_plan
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.governance.plan_alloc import quotas_for, audit
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.prompt_compiler import video


def checked_plan(sample):
    records = sample['shots']
    index = {r['ref']: i for i, r in enumerate(records)}
    if len(index) != len(records):
        raise ValueError('重复镜号')
    proposal = deepcopy(sample['plan'])
    scene_map = {c['sceneId']: c for c in proposal['scenes']}
    links = []
    for item in sample['continuity']:
        a, b = index[item['from']], index[item['into']]
        if a + 1 != b:
            raise ValueError('非相邻交接')
        old, new = (records[i]['shot'] for i in (a,b))
        sid = new['sceneId']
        if old['sceneId']==sid or (item['kind']=='连续') != new['direction']['continuesPrevious']:
            raise ValueError('时间关系冲突')
        # These anchors test this authored fixture. Never infer story facts from strings.
        material = [r['shot'] for r in records[:b] if r['shot']['sceneId']==old['sceneId']]
        if not all(k in json.dumps(material, ensure_ascii=False) for k in item['keep']):
            raise ValueError('缺少前场依据')
        focus = item['carry']+' '+scene_map[sid]['focus']
        if len(focus)>160:
            raise ValueError('交接超长')
        scene_map[sid]['focus'] = focus
        links.append(sid)
    if links != list(scene_map)[1:]:
        raise ValueError('交接不完整')
    if sum(row['shot']['durationSec'] for row in records) != sample['seconds']:
        raise ValueError('锁定时长变化')
    plan = normalize_plan(proposal,total_shots=len(records))
    if plan['scenes']!=proposal['scenes']:
        raise ValueError('计划规整改变了锁定项')
    return plan


def run(sample):
    plan=checked_plan(sample)
    counts={s['sceneId']:s['shotBudget'] for s in plan['scenes']}
    raw=[r['shot'] for r in sample['shots']]
    scripts=[]
    for sid in counts:
        beats=[b for r in raw if r['sceneId']==sid for b in r['direction']['beats']]
        scripts.append({'scene_id':sid,'text':next(s['focus'] for s in sample['plan']['scenes'] if s['sceneId']==sid),
                        'dialogue':[{'character':b['speaker'],'line':b['line']} for b in beats if b.get('line')]})
    draft=SimpleNamespace(episode_id=sample['episodeId'],title=sample['title'],scenes=scripts)
    artist=StoryboardArtistLlm(client=SimpleNamespace(),strict_schema=True,plan=plan,fixed_counts=counts)
    batches,shots=[],[]
    for batch in artist._scene_batches(draft):
        names=[x['scene_id'] for x in batch.scenes]
        prompt=artist._build_prompt(batch)
        assert all(x in prompt for x in [plan['tone'],plan['pacing'],*plan['motifs']])
        assert all((s['focus'] in prompt)==(s['sceneId'] in names) for s in plan['scenes'])
        subset=[r for r in raw if r['sceneId'] in names]
        portion,issues=artist._to_shots({'shots':subset}, batch)
        if issues: raise ValueError('分镜约束 '+str(issues))
        batches.append({'scenes':names,'shots':len(portion)})
        shots.extend(portion)
    assert len(shots)==len(raw) and len(set(s.shot_id for s in shots))==len(raw)
    result=audit(quotas_for(plan,draft.scenes),shots)
    if result['findings']: raise ValueError('场级超限 '+str(result['findings']))
    briefs=[]
    for record,s in zip(sample['shots'],shots):
        src=record['shot']
        d=s.as_dict()
        assert s.direction==src['direction'] and s.description==src['description']
        beats=s.direction['beats']
        if not (beats[0]['startSec']==0 and beats[-1]['endSec']==s.duration_sec and
                all(a['endSec']==b['startSec'] for a,b in zip(beats,beats[1:]))):
            raise ValueError('节拍缺口')
        variants=[]
        for first in [False,True]:
            intent=ShotIntent(dict(d,motionBrief=''),s.duration_sec,('起幅示意',) if first else (),first_frame=first)
            p,meta=video(intent,s.description,'doubao-seedance-2.0-fast',duration=s.duration_sec,audio=True)
            assert all(b['action'] in p and b.get('sound','') in p and b.get('line','') in p for b in beats)
            assert meta['motion']['move']==s.camera_movement and p.count('主运镜：')==1
            assert all(x not in p for x in [plan['pacing'],s.direction['cutReason'],*[h['carry'] for h in sample['continuity']]])
            variants.append({'firstFrame':first,'prompt':p,'cue':meta['motion']})
        briefs.append({'ref':record['ref'],'shotId':s.shot_id,'variants':variants})
    assert '右手' in raw[0]['direction']['beats'][-1]['action'] and '右手' in raw[-1]['direction']['beats'][-1]['action']
    return dict(plan=plan,batches=batches,quota=result,compiled=briefs)


def negative_cases(sample):
    checks=[]
    for label,change in [
        ('非相邻交接', lambda s:s['continuity'][0].update(into='K06')),
        ('重复镜号', lambda s:s['shots'][2].update(ref='K02')),
        ('时间关系冲突',lambda s:s['shots'][2]['shot']['direction'].update(continuesPrevious=True)),
        ('交接超长',lambda s:s['continuity'][0].update(carry='长'*161)),
        ('交接不完整',lambda s:s['continuity'].pop()),
        ('锁定时长变化',lambda s:s.update(seconds=59)),
        ('节拍缺口',lambda s:s['shots'][0]['shot']['direction']['beats'][1].update(startSec=4.2)),
        ('分镜约束',lambda s:s['shots'][0]['shot'].update(cameraMovement='unknown')),
    ]:
        bad=deepcopy(sample)
        change(bad)
        try:
            run(bad)
        except ValueError as exc:
            assert str(exc).startswith(label),exc
            checks.append(label)
        else: raise AssertionError(label)
    return checks


if __name__=='__main__':
    sample=json.loads((HERE/'piano.json').read_text('utf8'))
    report=run(sample)
    report['negativeCases']=negative_cases(sample)
    print(report['batches'],report['quota']['complianceRate'],len(report['compiled'])*2,report['negativeCases'])
    if len(sys.argv)>1:
        path=Path(sys.argv[1])
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
