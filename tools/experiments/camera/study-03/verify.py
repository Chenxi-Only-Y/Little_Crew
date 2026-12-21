"""Check decoded picture, sound, physical blocking and reproducibility of the preview."""
import hashlib
import json
from pathlib import Path
import sys
data_dir = Path(__file__).resolve().parent
if data_dir.parent.name == "camera":
    data_dir = data_dir.parents[3] / "docs" / "skill-preview" / "study-03"
import av
import numpy as np
from film import FPS, T, SR, W, H, sound
import blocking, doorway

def inspect(p):
    hashes=[]
    m=[]
    with av.open(str(p)) as ctx:
        assert (ctx.streams.video[0].width,ctx.streams.video[0].height)==(W,H)
        for i,f in enumerate(ctx.decode(video=0)):
            assert abs(float(f.time)-i/FPS)<1e-5
            rgb=f.to_ndarray(format="rgb24")
            hashes.append(hashlib.sha256(rgb.tobytes()).digest())
            small=rgb[::8,::8,:].astype('int16')
            if i:
                m.append(float(np.mean(abs(small-prev))))
            prev=small
        assert len(hashes)==FPS*T
    with av.open(str(p)) as ctx:
        assert ctx.streams.audio[0].rate==SR
        a=np.concatenate([f.to_ndarray() for f in ctx.decode(audio=0)],axis=1)
        assert a.shape[0]==2 and 0<=a.shape[1]-T*SR<1024
    # Measure the first chime via a narrow band around its fundamental.
    samples=a[1,:T*SR].reshape(T*FPS,-1)
    power=abs(samples@np.exp(2j*np.pi*659.255*np.arange(samples.shape[1])/SR))/samples.shape[1]
    chime=int(power.argmax())
    cut=int(np.argmax(m))+1
    print(p.name,len(hashes),'frames; detected cut',cut,'tone',chime)
    assert chime == (210 if p.stem=='C' else 180)
    assert cut == (120 if p.stem=='A' else 168)
    return hashes,a

def verify(p):
    film={k:inspect(p/f'{k}.mp4') for k in 'ABCD'}
    assert film['B'][0]==film['C'][0]
    clips=lambda k: np.array([pair[0]!=pair[1] for pair in zip(film[k][0],film['B'][0])])
    a=clips("A")
    d=clips("D")
    assert a[120:168].all() and not a[:120].any() and not a[168:].any()
    assert d[132:205].all() and not d[:72].any() and not d[264:].any()
    for k in 'AD':
        assert np.array_equal(film['B'][1],film[k][1])
    assert not np.array_equal(film['B'][1],film['C'][1])
    for late in (False,True):
        master=np.frombuffer(sound(late),dtype='<i2').reshape(-1,2).T/32768.
        decoded=film['C' if late else 'B'][1][:,:SR*T]
        assert np.corrcoef(master.ravel(),decoded.ravel())[0,1]>.91
    blocking.check()
    stored=json.loads((data_dir/'blocking.json').read_text('utf8'))
    assert stored==json.loads(json.dumps(blocking.build()))
    door_data=doorway.build()
    doorway.check(door_data)
    assert json.loads((data_dir/'doorway.json').read_text('utf8'))==json.loads(json.dumps(door_data))
    print('Matched B/C video, A/B/D sound, timing controls, 2001 blocking samples, 4 door views.')

if __name__=='__main__':
    verify(Path(sys.argv[1]))
