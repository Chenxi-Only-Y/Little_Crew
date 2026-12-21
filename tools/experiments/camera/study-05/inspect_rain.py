"""离线核验。需在 Little_Crew 根目录运行，PYTHONPATH 指向 src。"""
import av, json, sys
from copy import deepcopy
from types import SimpleNamespace
from pathlib import Path
from rain import pose, FPS, np
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import timed_beats
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.prompt_compiler import video

script_dir = Path(__file__).resolve().parent
HERE = script_dir
if script_dir.parent.name == "camera":
    HERE = script_dir.parents[3] / "docs" / "skill-preview" / script_dir.name

def plan(simple=False):
    a,b,d=json.loads((HERE.parent/'rain-action.json').read_text('utf8'))['shots']
    c=deepcopy(b)
    a['description']='成年沈青穿青衣在左，成年贺川穿赭红在右，同向跑过雨廊。侧面低机位，湿地映灯。'
    a['direction']['beats'][-1]['action']='贺川向左回头，沈青开始收步'
    a['direction']['endState']='青衣沈青在左收步，赭红贺川在右回头，红柱在后。'
    b['description']='雨廊双人全景，脚和袖口都在画内，只有廊灯和檐雨。'
    c['description']='同一雨廊，青左红右，全身入画，背景红柱固定。'
    for shot,prev,beats,end,cut in [
        (b,a,[
         (1.25,'贺川回身，沈青先沉下身，两人之间留出空隙',''),
         (1.58,'青袖突然向前，红袖迎上，两袖在中央碰一下，短停','短促一声'),
         (4,'两人立刻分开，沈青在左先停，贺川稍后站稳，衣摆落下','檐雨')
        ],'沈青在左望右，贺川在右望左，两袖已分开。','站位清楚后交给贺川。'),
        (c,b,[
         (.67,'贺川略沉肩，沈青看着他',''),
         (1.29,'贺川突然前移，沈青低身避开，两袖错开，空隙可见','布声掠过'),
         (4,'沈青起身跟进又突然收住，仍留着距离','脚步止住')
        ],'沈青在左眉心紧，仍望向右边的贺川。','沈青收住后切她的反应。')]:
        start=0
        items=[]
        for stop,action,sound in beats:
            items.append(dict(startSec=start,endSec=stop,action=action,**({'sound':sound} if sound else {})))
            start=stop
        shot['direction']=dict(continuesPrevious=True,startState=prev['direction']['endState'],
                               beats=items,endState=end,cutReason=cut)
    if simple:
        b['direction']['beats'][0]['action']='贺川回身停在右侧，红袖等在中央'
        b['direction']['beats'][1]['action']='只有青袖迅速移来，与红袖相碰后短停'
        b['direction']['beats'][2]['action']='青袖立刻弹回，红袖随后收回，两人分开'
        c['direction']['beats'][1]['action']='红袖快速掠过，沈青稍低头，两袖之间留出空隙'
        c['direction']['beats'][2]['action']='沈青刚要上前就收住，仍与贺川隔开'
    d['direction']['startState']='沈青在左眉心紧，望向画外右侧的贺川。'
    d['direction']['beats'][-1]['action']='沈青眉心慢慢松开，肩膀放下，视线仍朝右'
    d['direction']['cutReason']='让观众看到停手后的神情变化。'
    for s in (a,b,c,d):
        for beat in s['direction']['beats']:
            if 'sound' in beat:
                beat['action']=beat['action'].rstrip('。')
    return dict(shots=[a,b,c,d])

def compile_check(data):
    artist=StoryboardArtistLlm(client=SimpleNamespace(),strict_schema=True,fixed_counts={'S01':4})
    shots,issues=artist._to_shots(data,SimpleNamespace(episode_id='E01',scenes=[{'scene_id':'S01'}]))
    assert not issues and len(shots)==4,issues
    prompts=[]
    for i,s in enumerate(shots):
        d=s.as_dict()
        assert s.direction==data['shots'][i]['direction']
        bs=timed_beats(d,4)
        assert s.duration_sec==4 and bs[0]['startSec']==0 and bs[-1]['endSec']==4
        assert all(l['endSec']==r['startSec'] for l,r in zip(bs,bs[1:]))
        for first in (False,True):
            intent=ShotIntent(dict(d,motionBrief=''),4,('起始帧',) if first else (),first_frame=first)
            p,m=video(intent,s.description,'doubao-seedance-2.0-fast',duration=4,audio=True)
            assert p.count('主运镜：')==1 and all(x['action'] in p for x in bs)
            assert all(w not in p for w in ['火花','光波','震屏','炸裂','粒子','残影','。。'])
            assert m['motion']['move']==d['cameraMovement']
            assert m['motion']['startSec']==(1.5 if i==3 else 0)
            if i in (1,2): assert '锁定机位' in p
            prompts.append(dict(shot=i+1,firstFrame=first,prompt=p))
    return prompts

def timing(soft):
    frames=np.arange(4*FPS,12*FPS)
    blue,red=(np.array([pose(i/FPS,r,soft) for i in frames]) for r in [False,True])
    dist=np.hypot(blue[:,5]+red[:,5],blue[:,6]-red[:,6])
    # Both tips are sampled to pixels. 5.58s is between frames 133 and 134.
    event=frames[dist<.5].tolist()
    assert event==([132] if soft else [132,133,134])
    assert np.all(blue[:,0]>0) and np.all(red[:,0]>0)
    separation=float(min(dist[frames>=8*FPS]))
    assert separation>40
    peak=float(max(-np.diff(blue[frames<=132,5])))
    return dict(meetFrames=event,secondMinTipDistancePx=round(separation,2),firstPeakPxPerFrame=round(peak,2))

def decode(path,seconds,audio):
    with av.open(str(path)) as v:
        assert bool(v.streams.audio)==audio
        pts=[float(f.pts*f.time_base) for f in v.decode(video=0)]
        assert len(pts)==seconds*FPS and np.allclose(pts,np.arange(seconds*FPS)/FPS)
    if audio:
        with av.open(str(path)) as v:
            audio_frames=list(v.decode(audio=0))
            assert abs(sum(f.samples/f.sample_rate for f in audio_frames)-seconds)<.05
    return len(pts)

if __name__=='__main__':
    out=Path(sys.argv[1])
    report=dict(main=decode(out/'rain.mp4',16,True),pair=decode(out/'timing.mp4',8,False),
                A=timing(True),B=timing(False))
    assert report['B']['firstPeakPxPerFrame']>report['A']['firstPeakPxPerFrame']
    for simple,name in [(False,'main'),(True,'alternative')]:
        data=plan(simple)
        prompts=compile_check(data)
        if simple: prompts=[p for p in prompts if p['shot'] in (2,3)]
        report[name+'Prompts']=len(prompts)
        (out/(name+'.json')).write_text(json.dumps(dict(**data,compiled=prompts),ensure_ascii=False,indent=2),'utf8')
    print(report)
    (out/'index.html').write_bytes((HERE/'index.html').read_bytes())
    (out/'report.json').write_text(json.dumps(report,indent=2),'utf8')
