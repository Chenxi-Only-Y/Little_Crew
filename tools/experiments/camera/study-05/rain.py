"""雨廊 16 秒动作节奏练习。原创二维分层预演，复用第三次练习的画笔和侧脸。"""
from pathlib import Path
import math, sys, subprocess, tempfile, wave
from functools import lru_cache
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"study-03"))
from film import Pen, W,H,S,SR,FPS,glow,ease,sin,cos,pi

# time, hip distance to centre, height, lean, lead foot offset from centre,
# trailing foot offset, cuff gap to centre, cuff height above deck, back hand x/y from hip
BLUE=[
 (4,210,140,22,163,271,131,192,4,-14),
 (4.5,198,135,25,150,271,141,164,-26,-16),
 (5.25,215,117,14,150,271,162,181,-42,-21),
 (5.50,126,115,33,46,219,0,223,-36,-4),
 (5.58,126,115,33,46,219,0,223,-36,-4),
 (5.83,159,109,3,58,219,56,259,-55,-24),
 (6.38,225,123,-11,160,284,153,211,-51,-35),
 (7.25,226,137,12,160,284,144,168,5,-4),
 (8.58,226,135,14,160,284,142,168,4,-3),
 (8.88,238,119,-7,160,307,164,185,-45,-12),
 (9.13,257,80,36,151,336,150,136,-60,-9),
 (9.29,257,80,36,151,336,150,136,-60,-9),
 (9.88,214,126,19,151,284,153,198,-19,-8),
 (10.29,173,121,27,91,262,73,226,-12,-24),
 (10.42,173,121,27,91,262,73,226,-12,-24),
 (11.25,197,134,14,130,262,134,158,2,-4),
 (12,197,137,11,130,262,138,153,3,-1)]
RED=[
 (4,210,138,12,155,266,139,158,-11,-4),
 (4.58,202,136,9,155,266,136,169,1,-8),
 (5.08,202,136,9,155,266,136,169,1,-8),
 (5.50,118,128,22,42,201,0,223,-29,-14),
 (5.58,118,128,22,42,201,0,223,-29,-14),
 (5.92,151,123,-7,42,201,79,254,-41,-18),
 (6.63,213,130,-14,152,272,152,186,-60,-24),
 (7.58,216,136,10,152,272,147,166,-3,-2),
 (8.25,223,110,9,152,272,185,198,-53,-13),
 (8.67,223,110,9,152,272,185,198,-53,-13),
 (9.04,38,108,43,-57,151,-105,216,-36,-20),
 (9.17,38,108,43,-57,151,-105,216,-36,-20),
 (9.54,68,117,15,-25,151,-25,177,-5,-8),
 (10.25,113,128,-12,49,174,42,184,-55,-12),
 (10.54,147,125,-18,49,216,73,183,-58,-23),
 (11.58,178,134,9,116,237,108,156,8,-9),
 (12,178,136,10,116,237,112,154,9,-3)]

def pose(t,red,soft=False):
    keys=RED if red else BLUE
    # Same anchors and beat endpoints. A spreads the motion across the anticipation/hold.
    if soft:
        skip=(5.08,5.58,8.67,9.17) if red else (5.25,5.58,8.88,9.29,10.42)
        keys=[k for k in keys if k[0] not in skip]
    for a,b in zip(keys,keys[1:]):
        if t<=b[0]:
            u=max(0,(t-a[0])/(b[0]-a[0]))
            k=u if soft else u*u*(3-2*u)
            return np.array(a[1:])*(1-k)+np.array(b[1:])*k
    return np.array(keys[-1][1:])

class Brush(Pen):
    def __init__(self,im,x,y,side=1,zoom=1,tilt=0):
        super().__init__(im,x,y,zoom,side*tilt)
        self.side=side
    def p(self,x,y):
        return super().p(self.side*x,y)

@lru_cache(2)
def hall(close):
    im=Image.new("RGB",(W*S,H*S))
    p=Pen(im)
    for j in range(H):
        u=min(1,j/360)
        if j>=360: u=.2+.48*abs(sin(j*.042))**8
        p.rect((int(12+90*u),int(24+126*u),int(43+117*u)),0,j,W,1)
    for i in range(3):
        p.poly(['#557688','#375769','#21384d'][i],(0,360),*[(x,189+i*56+43*sin(.012*x+3*i)+9*cos(x*.06)) for x in range(0,1050,10)],(1050,360))
    for x in range(0,1080,120):
        p.rect('#182537',x,310,9,52)
    p.rect('#192638',0,314,W,9)
    p.rect('#9f7c64',0,313,W,1.2)
    p.rect('#102032',0,353,W,18)
    p.rect('#0a1420',0,0,W,55)
    for i in range(0,W,32):
        p.rect('#182134',i,45,18,23)
    for y in (375,401,439,493):
        p.rect('#102133',0,y,W,3)
        p.rect('#6a8182',0,y+3,W,1)
    return im

def bg(t,close=False):
    im=hall(close).copy()
    p=Pen(im)
    shift=0 if t>=4 else 390*(4-t)**1.5/2
    for i in range(-1,4):
        x=63+443*i+shift%443
        if close: x-=182
        p.rect('#371e2b',x-19,0,38,378)
        p.rect('#713738',x-11,0,23,377)
        p.rect('#995340',x-10,0,3,370)
        p.rect('#141a26',x-24,339,48,39)
        for y in (76,84,337,372):
            p.rect('#b6754b',x-20,y,40,2)
        lx=x+88
        p.line('#2a1920',2,(lx,40),(lx,99))
        p.dot('#f89f57',lx,105,21)
        p.dot('#ffde9e',lx,105,16)
        p.rect('#4c2a21',lx-12,81,24,5)
        p.rect('#4c2a21',lx-12,124,24,5)
        p.rect('#da6636',lx-2,129,4,14)
        glow(im,lx,105,96,(255,174,83,94))
        for j in range(16):
            p.line('#a27d5c',1,(lx-14+9*cos(j*4),385+j*8),(lx+19+9*sin(j*8),385+j*8))
    for j in range(369):
        x=(j*617.7-70*t+.52*shift)%W
        y=(j*j*13.39+490*t)%350
        p.line('#829eac' if j%4 else '#486575',.55,(x,y),(x-1,y+8+j%6))
    if close: im=im.resize((128,64)).resize(im.size,Image.Resampling.BICUBIC)
    return im

def head(im,x,y,side,z,tilt,t,red,trail):
    p=Brush(im,x,y,side,z,tilt)
    sash='#fe9b62' if red else '#75e5cc'
    p.poly('#081a2e',(-25,-21),(-62,-27,-41,22,-81+trail,37),(-46+trail,32,-29,23,-19,-3))
    p.dot('#091c2b',-26,-31,14 if red else 10)
    if red:
        p.dot('#0c192d',-7,-43,12)
        p.line(sash,4,(-21,-37),(6,-37))
    p.line(sash,3,(-34,-21),(-19,-32))
    p.line(sash,2,(-32,-24),(-63,-26,-49,4,-76+trail,13))
    p.poly('#0c1e32',(-14,-28),(-48,-19,-32,23,-44,38),(-20,39),(-8,28),(16,-13))
    p.poly('#efbd8f',(-23,-10),(-13,-39,19,-33,23,-9),(22,-3),(29,6),(24,7),(22,12),(21,18),(16,23),(5,22),(-13,13))
    p.poly('#cf8467',(-23,-9),(-6,-21,19,-24,22,-9),(7,-5),(-6,8),(-2,18),(-17,13))
    p.poly('#102139',(-31,14),(-40,-11,-27,-38,1,-36),(14,-37,28,-23,26,-8),(22,-11),(16,-13),(10,-23),(13,-10),(-3,-6),(2,9),(-9,29),(-18,38),(-34,37))
    p.poly('#19364b',(-30,-5),(-31,-25,-12,-38,4,-32),(-18,-23,-14,12,-25,22))
    p.line('#b37852',1.3,(-22,-27),(-11,-39,21,-40,26,-12))
    p.line('#407082',1,(-33,13),(-38,-9,-27,-30,-15,-32))
    p.dot('#d68e67',-3,7,5.1)
    if not red: p.dot('#f4cb84',-3,13,1.55)
    p.line('#ffe3af',.85,(23,-9),(22,-2),(29,6),(24,7))
    look=1-ease(t,13.3,14.75)
    blink=max(1-abs(t-m)/.115 for m in (2.7,7.1,11.6,13.57,15.83))
    eye=max(0,1-max(0,blink))
    p.line('#5f3938',1.45,(9,-6-2*look),(14,-8-look,17,-6,20,-6+3*look))
    p.poly('#fff0c7',(10,2),(14,2-3.2*eye),(19,2-2.6*eye),(17,2+.8*eye))
    p.line('#3d2c34',1.15,(10,2),(14,2-3.2*eye),(19,2-2.6*eye),(21,1-2.1*eye))
    if eye>.43:
        p.dot('#202033',16.9,1.3-.7*look,1.85*eye)
        p.dot('#fff6d8',17.3,.65-.7*look,.48*eye)
    p.line('#a1584b',1.05,(17,13.3),(22,12.2))
    p.line('#975445',.6,(15,13.45),(19,13.35))
    p.line('#0b1d31',1.7,(-6,-16),(7,-12,-3,12,4,20+2*sin(3*t)))
    p.line('#0d1f32',1.45,(-25,-13),(-41,-3,-24,22,-47+3*sin(4*t),38))


def joint(a,b,length,sign):
    d=b-a
    n=max(1,math.hypot(*d))
    return (a+b)*.5+np.array([-d[1],d[0]])*sign*math.sqrt(max(0,length**2-.25*n*n))/n

def actor(im,t,red,soft):
    run=t<4
    side=-1 if red and not run else 1
    dark,base,light,gold=('#4f1b26','#a6302b','#db5740','#ffb777') if red else ('#0b3946','#106671','#29aaa2','#b3fae3')
    g,h,lean,f,r,c,ch,bx,by=pose(t,red,soft)
    if run:
        phase=2*pi*(t*1.94-.48*max(0,t-2.5)**2)+2*red
        stride=sin(phase)
        g=185+75*(1-ease(t,1.6,4))
        h=122+14*stride**2
        lean=36-26*ease(t,2.75,4)
        feet=[(s*81*stride,h-58*max(0,s*cos(phase))) for s in (1,-1)]
        c=g-44+57*stride
        ch=h+49-33*stride
        bx,by=41+56*stride,-44-27*stride
        trail=-54
    else:
        def foot(i):
            delta=pose(t+.06,red,soft)[i]-pose(t-.06,red,soft)[i]
            return (g-(f if i==3 else r),h-min(28,abs(delta)*.82))
        feet=[foot(3),foot(4)]
        trail=(pose(t,red,soft)[0]-pose(t-.14,red,soft)[0])*.57
    x=512+g*(1 if red else -1)
    y=433-h
    p=Brush(im,x,y,side)
    p.d.ellipse([int((x-114)*S),426*S,int((x+114)*S),446*S],fill='#0d1a28')
    for i in (1,0):
        a=np.array([-5 if i else 7,0])
        b=np.array(feet[i])-[0,9]
        k=joint(a,b,81,-1)
        ink='#091825' if i else '#18283a'
        p.line(ink,35,a,k)
        p.line(ink,23,k,b)
        p.dot(ink,*k,17)
        p.line(base if not i else dark,3,k,.6*b+.4*k)
        p.line('#0a1320',15,b-[5,0],b+[20,3])
        p.line('#b19376',1.6,b+[-10,8],b+[25,8])
    a=np.array([lean,-79])
    def sleeve(b,front):
        k=joint(a,b,58,1 if b[0]>lean else -1)
        ink=base if front else dark
        p.line(dark,44,a,k,b)
        p.dot(dark,*k,22)
        p.line(ink,38,a,k,b)
        p.dot(ink,*b,19)
        p.dot(ink,*k,19)
        v=(b-k)/max(1,math.dist(b,k))
        n=np.array([-v[1],v[0]])
        p.poly(ink,k-n*16,b-n*19,b+n*19,k+n*20+[0,12+trail*.13])
        p.line(light if front else base,3,a-[0,17],k-[0,17],b-n*18)
        for d in (1,8):
            p.line(gold if front else light,2,b-v*d+n*19,b-v*d-n*19)
    sleeve(np.array([bx,by]),False)
    drift=-54+trail+4*sin(t*4)
    p.poly(dark,(-19,-41),(drift,69),(47,46),(29,-8))
    p.poly(base,(-25,-29),(-42,12,drift-13,22,drift-37,52),(drift+3,56),(11,26),(24,-18))
    p.line(light,2,(-22,-4),(drift,47,drift-9,34,drift-31,50))
    p.poly(base,(lean-35,-82),(lean-6,-108),(lean+23,-89),(27,5),(-31,5))
    p.line(gold,6,(lean+18,-88),(-6,-21))
    p.line(dark,9,(lean-26,-88),(lean+6,-61))
    p.line('#132336',16,(-33,-20),(29,-15))
    p.line(gold,2,(-32,-20),(29,-15))
    p.line(gold,3,(-28,-21),(-64,-25,-75+trail,25,-95+trail,15+7*sin(t*7)))
    head(im,x+side*(lean+6),y-118,(-1 if red and 3.7<=t<4 else side),.88,.04+.005*lean,t,red,trail*.5)
    sleeve(np.array([g-c-19,h-ch]),True)

def frame(t,soft=False):
    im=bg(t,t>=12)
    if t<12:
        actor(im,t,True,soft)
        actor(im,t,False,soft)
    else:
        u=ease(t,13.5,15.93)
        z=4.5+.62*u
        x,y=415,231+9*u
        p=Brush(im,x,y,1,z)
        p.poly('#c78665',(-21,-3),(5,10),(3,46),(-26,48))
        p.poly('#0d5261',(-11,31),(-103,28+19*u),(-107,78),(30,81),(12,38))
        p.line('#289b9d',6,(-88,32+19*u),(-29,28),(2,57))
        p.line('#bff1cb',3,(9,35),(3,58))
        head(im,x,y,1,z,.14-.2*u,t,False,-5+5*sin(2*t))
    return im.resize((W,H),Image.Resampling.LANCZOS)

def audio(path):
    rng=np.random.default_rng(52)
    a=rng.normal(0,.018,16*SR)
    def hit(t,f,power,decay):
        start=round(t*SR)
        end=min(len(a),start+SR)
        u=np.arange(end-start)/SR
        a[start:end]+=power*np.exp(-decay*u)*(np.sin(2*pi*f*u+3*np.sin(39*u))+.38*rng.standard_normal(len(u))*np.exp(-u*65))
    for i in range(13):
        hit(.13+.248*i,105,.16,29)
        hit(.24+.248*i,132,.095,36)
    hit(3.4,54,.37,6)
    hit(5.5,81,.52,21)
    hit(6.38,98,.18,30)
    hit(6.63,111,.14,30)
    hit(9.04,102,.15,24)
    hit(10.29,112,.13,28)
    for start,vol in ((5.22,.063),(8.77,.075),(14,.024)):
        n=SR if start==14 else SR//3
        i=int(start*SR)
        a[i:i+n]+=vol*np.hanning(n)*np.convolve(rng.standard_normal(n),np.ones(9)/3,mode='same')
    with wave.open(str(path),'wb') as w:
        w.setparams((1,2,SR,0,'NONE',''))
        w.writeframes((np.clip(a,-1,1)*31000).astype('<i2').tobytes())

def encoder(dest,height,wav=None):
    return subprocess.Popen([imageio_ffmpeg.get_ffmpeg_exe(),'-v','error','-nostdin','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{height}','-framerate','24','-i','pipe:0',
        *(['-i',str(wav),'-c:a','aac','-b:a','160k'] if wav else []),'-pix_fmt','yuv420p','-c:v','libx264','-threads','3','-crf','17','-preset','fast','-movflags','+faststart',str(dest)],stdin=subprocess.PIPE)

def render(dest):
    dest.mkdir(parents=True,exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        wav=Path(tmp)/'sound.wav'
        audio(wav)
        main=encoder(dest/'rain.mp4',H,wav)
        pair=encoder(dest/'timing.mp4',2*H)
        try:
            for i in range(16*FPS):
                im=frame(i/FPS)
                main.stdin.write(im.tobytes())
                if 4*FPS<=i<12*FPS:
                    comp=Image.new('RGB',(W,H*2))
                    comp.paste(frame(i/FPS,True))
                    comp.paste(im,(0,H))
                    d=ImageDraw.Draw(comp)
                    for j,label in enumerate(['A','B']):
                        d.text((26,j*H+15),label,font_size=28,fill='#ffffff')
                    pair.stdin.write(comp.tobytes())
                if i==132: im.save(dest/'poster.jpg',quality=95)
        finally:
            for proc in (main,pair):
                proc.stdin.close()
            codes=[proc.wait() for proc in (main,pair)]
            if any(codes): raise RuntimeError(codes)

if __name__=='__main__':
    render(Path(sys.argv[1]))
