"""半边雨 — original, deterministic limited animation for editorial comparisons.
Run python -B film.py NEW_OUTPUT_DIR. No model, browser or service needed.
Requires numpy, Pillow and imageio-ffmpeg. No input images, sound or fonts.
"""
from pathlib import Path
import sys, math, random, subprocess, wave, tempfile, json
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
import imageio_ffmpeg

W,H,FPS,SR = 1024,512,24,48000
S=2
T=12
sin,cos,pi=math.sin,math.cos,math.pi
def ease(t,a,b):
    v=min(1,max(0,(t-a)/(b-a)))
    return v*v*(3-2*v)
def curve(*points):
    p0=points[0]
    out=[p0]
    for p in points[1:]:
        if len(p)==2:
            out.append(p)
        else:
            for i in range(1,13):
                k=i/12
                u=1-k
                out.append(tuple(u**3*p0[j]+3*u*u*k*p[j]+3*u*k*k*p[2+j]+k**3*p[4+j] for j in (0,1)))
        p0=p[-2:]
    return out
class Pen:
    def __init__(self,image,x=0,y=0,zoom=1,angle=0):
        self.d=ImageDraw.Draw(image)
        self.x,self.y=x,y
        self.c,self.s=cos(angle)*zoom,sin(angle)*zoom
        self.z=zoom
    def p(self,x,y):
        return round(S*(self.x+self.c*x-self.s*y)),round(S*(self.y+self.s*x+self.c*y))
    def poly(self,col,*xy):
        self.d.polygon([self.p(*p) for p in curve(*xy)],fill=col)
    def line(self,col,w,*xy):
        self.d.line([self.p(*p) for p in curve(*xy)],fill=col,width=max(1,round(S*self.z*w)),joint="curve")
    def dot(self,col,x,y,r):
        a,b=self.p(x,y)
        q=max(1,round(r*S*self.z))
        self.d.ellipse([a-q,b-q,a+q,b+q],fill=col)
    def rect(self,col,x,y,w,h):
        self.poly(col,(x,y),(x+w,y),(x+w,y+h),(x,y+h))
def glow(im,x,y,r,col):
    n=round(r*S)
    p=np.linspace(-1,1,2*n,dtype=np.float32)
    d=np.maximum(0,1-p[:,None]**2-p[None,:]**2)
    halo=np.empty((2*n,2*n,4),np.uint8)
    halo[:,:,:3]=col[:3]
    halo[:,:,3]=(d**4*col[3]).astype('uint8')
    layer=Image.fromarray(halo)
    im.paste(layer,(round(x*S)-n,round(y*S)-n),layer)

@lru_cache(2)
def set_design(close):
    rng=random.Random(183)
    line=np.arange(H*S)
    levels=np.array([[12,26,45],[46,88,107],[116,149,150],[53,87,102],[19,38,54],[26,51,62],[11,21,36]])
    pixels=np.column_stack([np.interp(line,np.array([0,160,296,352,406,451,512])*S,c) for c in levels.T])
    im=Image.fromarray(np.repeat(pixels.astype('uint8')[:,None,:],W*S,axis=1))
    d=Pen(im)
    for j in range(2):
        for i in range(38):
            x=i*30+rng.randint(-20,8)
            y=rng.randint(90+80*j,290+20*j)
            color=rng.choice((['#305367','#334f63','#3b5e6e'],['#1a384f','#244658','#25485d'])[j])
            w=rng.randrange(25,72)
            d.rect(color,x,y,w,330-y)
            d.rect(color,x+6,y-10,6,14)
            for yy in range(y+7,318,11):
                if rng.random()>.56:
                    for xx in range(x+6,x+w-4,9):
                        if rng.random()>.68:
                            d.rect(rng.choice(['#78a4a5','#a69e8c','#548497']),xx,yy,4,3)
    for i in range(2):
        d.line('#1d3242',1.6,(-5,18+i*12),(309,122+i*12,528,142+i*12,1035,42+i*12))
    d.rect('#193342',0,311,W,65)
    for x in range(-60,1100,115):
        d.rect('#274755',x,314,108,54)
        d.rect('#789399',x,314,105,1)
        d.rect('#132d3d',x,292,96,20)
    for i in range(280):
        x=rng.uniform(-25,W)
        y=rng.uniform(403,512)
        d.line(rng.choice(['#335060','#162e42','#233c4b']),.6,(x,y),(x+rng.random()*77,y))
    for x in [158,762,918]:
        d.rect('#172c3c',x-2,161,4,217)
        d.line('#172c3c',3,(x,165),(x,146,x+3,142,x+21,142))
        d.rect('#d7bd95',x+13,142,23,4)
        glow(im,x+26,147,103,(255,171,103,125))
        d.dot('#ffe6b4',x+25,145,5)
        for i in range(65):
            y=rng.uniform(403,H)
            x1=x+12+rng.uniform(-15,25)
            d.line(rng.choice(['#907261','#c2996d','#806660','#536468']),rng.random()*1.8,(x1,y),(x1+rng.random()*32,y))
    im=im.filter(ImageFilter.GaussianBlur(S*2.3))
    d=Pen(im)
    for x in [-32,120,265,698,865,1015]:
        d.rect('#14283a',x,299,5,108)
    for y in [301,353,369]:
        d.rect('#14293a',0,y,W,4)
        d.rect('#50717a',0,y,W,1)
    for x in [66,902]:
        d.rect('#102132',x,-1,19,406)
        d.rect('#29414b',x+2,0,2,406)
        d.rect('#0d2031',x-6,386,32,23)
    d.rect('#0c1d2d',0,0,W,21)
    d.rect('#98593c',0,20,W,2)
    d.rect('#0c1d2d',867,45,88,68)
    d.line('#677170',1,(869,47),(953,47),(953,110),(869,110),(869,47))
    d.line('#e6bb88',3,(885,79),(935,79),(926,70))
    d.line('#e6bb88',3,(935,79),(926,88))
    if close:
        im=im.filter(ImageFilter.GaussianBlur(12*S))
        for i in range(42):
            x=rng.randrange(0,W)
            y=rng.uniform(120,413)
            glow(im,x,y,rng.randrange(25,100),rng.choice([(255,180,119,125),(115,199,210,102)]))
        im=im.filter(ImageFilter.GaussianBlur(3*S))
    return im

def umbrella(im,x,y,z,a):
    # Origin at hand. The shaft and canopy pivot together.
    p=Pen(im,x,y,z,a)
    p.line('#122338',4,(0,-244),(0,41))
    p.line('#fff1c5',1,(1.5,-241),(1.5,38))
    p.line('#0d1e2d',5,(0,39),(0,58,-23,55,-20,42))
    p=Pen(im,x+57*z*sin(a),y-57*z*cos(a),z,a)
    p.poly('#773834',(-197,-102),(-138,-112,133,-125,197,-102),(141,-84,-138,-87,-197,-102))
    for dx in [-190,-117,116,190]:
        p.line('#ce7246',1.1,(0,-67),(dx,-103))
    p.poly('#d77847',(-198,-102),(-165,-158,-72,-175,0,-178),(90,-175,159,-156,198,-102),(142,-114,111,-108,101,-102),(73,-114,21,-114,-2,-102),(-20,-115,-69,-116,-95,-102),(-124,-116,-173,-107,-198,-102))
    p.poly('#fac268',(-95,-102),(-78,-146,-41,-166,0,-178),(-9,-142,-6,-113,-2,-102),(-24,-115,-66,-116,-95,-102))
    p.poly('#f9a650',(-198,-102),(-165,-158,-72,-175,0,-178),(-61,-166,-88,-120,-95,-102),(-124,-116,-173,-107,-198,-102))
    p.poly('#e78f45',(-2,-102),(-5,-141,-2,-167,0,-178),(41,-160,82,-148,101,-102),(73,-114,21,-114,-2,-102))
    p.line('#fce7a8',1.2,(-198,-102),(-165,-158,-72,-175,0,-178),(90,-175,159,-156,198,-102))
    for dx in [-196,-95,-2,101,196]:
        p.dot('#ffe2ad',dx,-102,1.7)
    p.line('#1a2530',3,(0,-178),(0,-187))
def lead(im,t,close,early):
    z=3.42 if close else 1.0
    x=371 if close else 348
    y=(250 if close else 169)+z*(.65*sin(t*2)+1.4*ease(t,9.2,10.8))
    gather=ease(t,3.85,5.2) if early else ease(t,9.4,10.75)
    angle=.125-.36*gather+.009*sin(t*2.4)
    hand=94-36*gather
    h=78+3*sin(.87*t)+4*gather
    if not close:
        p=Pen(im,x,169)
        for dx,lean in [(-19,-9),(10,12)]:
            p.poly('#142639',(dx-11,164),(dx+10,164),(dx+lean+6,263),(dx+lean-9,268))
            p.poly('#0b1b2c',(dx+lean-9,250),(dx+lean+6,250),(dx+lean+10,263),(dx+lean+24,269),(dx+lean+24,275),(dx+lean-12,275))
            p.line('#ba8659',1,(dx+lean-12,274),(dx+lean+24,274))
    umbrella(im,x+z*hand,y+z*h,z,angle)
    p=Pen(im,x,y,z)
    # Raincoat and the shoulder that carries the umbrella.
    p.poly('#d29a77',(-16,9),(8,18),(6,45),(23,55),(-27,51),(-12,34))
    p.poly('#113047',(-16,29),(-41,35,-46,49,-43,78),(-36,130),(-54+4*sin(2*t),221),(30,222),(27,126),(37,80),(31,54),(12,38))
    p.poly('#235268',(-35,49),(-26,54,-12,71,-13,128),(-24,209),(-45,220),(-33,131))
    p.poly('#276476',(-22,33),(14,30),(18,42),(30,53),(-46,60),(-52,51))
    p.line('#53928e',1.7,(-42,49),(-20,51),(17,39))
    p.line('#93bdab',1.1,(12,36),(30,53),(36,70))
    p.poly('#1c4c63',(-27,64),(4,43,24,75,31,99),(hand-10,h-9),(hand-4,h+16),(30,135),(3,126),(-27,88))
    p.poly('#366d77',(-21,65),(-5,46,12,68,31,99),(hand-10,h-9),(hand-8,h-3),(28,113))
    p.line('#7baba1',1.3,(-17,61),(3,54,16,85,31,99),(hand-10,h-9))
    p.poly('#e3ae80',(hand-11,h-7),(hand-4,h-14),(hand+5,h-14),(hand+6,h+2),(hand-8,h+9))
    p.line('#9d6951',1.4,(hand-4,h-6),(hand+5,h-6))
    p.line('#efca94',1,(hand-8,h-10),(hand+5,h-13))
    # Side profile. Eyes move before the head, the collar follows the chin.
    tilt=-.07+.125*ease(t,2.35,4.1)-.118*ease(t,8.32,8.85)+.212*ease(t,9.1,10.2)
    p=Pen(im,x,y,z,tilt)
    p.poly('#0c1e32',(-14,-28),(-48,-19,-32,23,-44,38),(-20,39),(-8,28),(16,-13))
    p.poly('#efbd8f',(-23,-10),(-13,-39,19,-33,23,-9),(22,-3),(29,6),(24,7),(22,12),(21,18),(16,23),(5,22),(-13,13))
    p.poly('#cf8467',(-23,-9),(-6,-21,19,-24,22,-9),(7,-5),(-6,8),(-2,18),(-17,13))
    p.poly('#102139',(-31,14),(-40,-11,-27,-38,1,-36),(14,-37,28,-23,26,-8),(22,-11),(16,-13),(10,-23),(13,-10),(-3,-6),(2,9),(-9,29),(-18,38),(-34,37))
    p.poly('#19364b',(-30,-5),(-31,-25,-12,-38,4,-32),(-18,-23,-14,12,-25,22))
    p.line('#b37852',1.3,(-22,-27),(-11,-39,21,-40,26,-12))
    p.line('#407082',1,(-33,13),(-38,-9,-27,-30,-15,-32))
    p.dot('#d68e67',-3,7,5.1)
    p.dot('#f4cb84',-3,13,1.55)
    p.line('#ffe3af',.85,(23,-9),(22,-2),(29,6),(24,7))
    look=ease(t,7.98,8.23)-1.55*ease(t,9.2,9.52)
    blink=max(1-abs(t-m)/.112 for m in (1.42,5.52,9.31,11.65))
    eye=max(0,1-max(0,blink))
    p.line('#5f3938',1.45,(9,-6-1.5*look),(14,-8-look,17,-6,20,-6))
    p.poly('#fff0c7',(10,2),(14,2-3.2*eye),(19,2-2.6*eye),(17,2+.8*eye))
    p.line('#3d2c34',1.15,(10,2),(14,2-3.2*eye),(19,2-2.6*eye),(21,1-2.1*eye))
    if eye>.43:
        p.dot('#202033',16.9,1.3-.7*look,1.85*eye)
        p.dot('#fff6d8',17.3,.65-.7*look,.48*eye)
    p.line('#a1584b',1.05,(17,13.3),(22,12.2))
    p.line('#975445',.6,(15,13.45),(19,13.35))
    p.line('#0b1d31',1.7,(-6,-16),(7,-12,-3,12,4,20+2*sin(3*t)))
    p.line('#0d1f32',1.45,(-25,-13),(-41,-3,-24,22,-47+3*sin(4*t),38))
    p.line('#0f263e',.9,(-19,22),(-30,40,-45,36,-47+5*sin(3*t),40))

def visitor(im,t):
    if t>=5:return
    # Each supporting shoe is fixed in world space for half a stride.
    q=max(0,(t-1.86)*2.36)
    length=71
    x=523+length*q
    if x>W+89:return
    level=1-cos(min(q,1)*pi*.5)
    y=161+3.1*cos(q*2*pi)*level
    p=Pen(im,x,y)
    for k in [0,1]:
        n=math.floor((q+1.5-k)/2)
        base=2*n-1.5+k
        u=q-base
        foot=length*(base+.5+2*ease(u,1,2)-q)
        shift=(k*2-1)*10*(1-level)
        foot=foot*level+shift
        lift=15*max(0,sin((u-1)*pi))*level if u>1 else 0
        fy=443-y-lift
        # solve a bent knee at a two-segment leg
        hip=136
        dist=math.hypot(foot,fy-hip)
        bend=math.sqrt(max(0,76.5**2-dist**2/4))
        kneeX=foot*.5+bend*(fy-hip)/dist
        kneeY=(fy+hip)*.5-bend*foot/dist
        c=['#112134','#213246'][k]
        p.line(c,26,(0,hip),(kneeX,kneeY),(foot,fy-10))
        p.dot(c,kneeX,kneeY,13)
        p.poly('#081929',(foot-10,fy-15),(foot+7,fy-15),(foot+29,fy-4),(foot+28,fy+1),(foot-11,fy+1))
        p.line('#a17b5d',1,(foot-10,fy),(foot+28,fy))
    p.poly('#ae6b50',(-12,9),(9,9),(10,39),(-16,43))
    p.poly('#682f31',(-13,30),(-39,42,-41,68,-30,97),(-48-12*level,196),(38,201),(30,84),(37,60),(12,31))
    p.poly('#994638',(-13,30),(12,31),(36,59),(31,83),(40,201),(12,192),(9,98))
    a=36*sin(pi*q)*level
    p.poly('#ce8766',(a-5,144),(a+10,142),(a+19,158),(a+11,164),(a,161))
    p.poly('#85382e',(-25,58),(-20,30,11,47,8,65),(a*.45+14,105),(a+15,145),(a-9,153),(a*.46-15,103))
    p.line('#ce7350',2,(-24,53),(-15,33,10,50,8,63))
    p.poly('#eb9860',(-22,29),(16,28),(26,44),(1,39),(-26,42))
    p.poly('#c77349',(-19,36),(-69-10*level,48+5*sin(q*4)),(-66,57+3*sin(q*4)),(-14,42))
    p=Pen(im,x,y,1,.12+.14*sin(pi*ease(t,.9,1.9)))
    p.poly('#ebad7c',(-23,-9),(-3,-34,23,-30,21,-4),(28,6),(22,7),(19,22),(5,22),(-15,13))
    p.poly('#101b2d',(-21,15),(-36,-21,-25,-33,3,-32),(26,-32),(20,-26),(31,-24),(23,-11),(10,-13),(0,4),(-4,1),(-9,13))
    p.dot('#bc7855',-3,5,5)
    p.line('#342530',1.8,(11,0),(18,-1))
    p.line('#6e413b',1,(16,13),(21,13))
    p.line('#ef9660',1,(-23,-26),(-10,-34,15,-32,25,-32))
def frame(n, close=False, early=False):
    t=n/FPS
    im=set_design(close).copy()
    p=Pen(im)
    rng=random.Random(701)
    for i in range(120 if close else 420):
        speed=rng.uniform(285,591)
        y=(rng.uniform(0,H)+t*speed)%(H+60)-27
        x=rng.uniform(-6,W+90)-y*.16
        p.line('#638393' if not close else '#587a88',.6,(x,y),(x-2,y+12))
    if not close:
        for x1,w in ((347,102),(523+max(0,(t-1.86)*2.36)*71,82)):
            p.line('#112434',5,(x1-w*.6,444),(x1+w*.72,444))
            for i in range(47):
                y=rng.randrange(446,515)
                x=x1+rng.uniform(-.46,.33)*w+5*sin(y*3+n*.2)
                p.line('#122336',rng.uniform(1,4),(x,y),(x+rng.uniform(10,28),y))
        visitor(im,t)
    lead(im,t,close,early)
    # Foreground drops and a restrained luminance texture.
    for i in range(30):
        y=(rng.uniform(0,H)+t*840)%(H+72)-31
        x=rng.uniform(0,W+90)-y*.16
        if x<215 or x>590:
            p.line('#85a2a7',.74,(x,y),(x-4.2,y+27))
    arr=np.asarray(im.resize((W,H),Image.Resampling.LANCZOS))
    noise=np.random.default_rng(n).normal(0,1.85,(H,W,1)).astype(np.int16)
    return np.clip(arr+noise,0,255).astype('uint8')

def sound(late=False):
    rng=np.random.default_rng(3029)
    a=rng.normal(0,.036,(T*SR,2))
    for k in range(2):
        a[:,k]=np.convolve(a[:,k],np.ones(7)/3,'same')
    t=np.arange(T*SR)/SR
    a+=(.022*np.sin(2*pi*57*t)+.012*np.sin(2*pi*85*t))[:,None]
    def mix(y,when,left,right):
        i=round(when*SR)
        a[i:i+len(y)] += y[:,None]*np.array([left,right])
    for _ in range(156):
        u=np.arange(3840)/SR
        mix(rng.uniform(.04,.125)*np.exp(-97*u)*np.sin(2*pi*rng.uniform(760,3200)*u),rng.uniform(0,11.87),rng.uniform(.2,1),rng.uniform(.2,1))
    for k in range(7):
        u=np.arange(14400)/SR
        y=(.18*np.sin(2*pi*99*u)+rng.normal(0,.088,len(u)))*np.exp(-23*u)*np.minimum(500*u,1)
        mix(y,1.86+(.5+k)/2.36,.88-.115*k,.9-.046*k)
    # Two offscreen notes. The exact waveform is shifted in the third cut.
    for i,hz in enumerate((659.255,493.883)):
        u=np.arange(SR*2)/SR
        y=(.14*np.sin(2*pi*hz*u)+.033*np.sin(2*pi*2.01*hz*u))*np.exp(-3.75*u)*np.minimum(200*u,1)
        mix(y,(8.75 if late else 7.5)+i*.29,.6,1)
    a*=np.minimum(1,np.minimum(t*9,(T-t)*5))[:,None]
    assert np.max(abs(a))<1
    return (a*32767).astype('<i2').tobytes()

def encode(out):
    out.mkdir(exist_ok=False, parents=True)
    binary=imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp)
        for late in (False,True):
            with wave.open(str(tmp/f'{late}.wav'),'wb') as w:
                w.setparams((2,2,SR,0,'NONE','none'))
                w.writeframes(sound(late))
        def pipe(path):
            # Disable temporal lookahead so later edits cannot alter earlier pictures.
            return subprocess.Popen([binary,'-loglevel','error','-nostdin','-f','rawvideo',
                '-pix_fmt','rgb24','-s',f'{W}x{H}','-framerate',str(FPS),'-i','pipe:0',
                '-an','-pix_fmt','yuv420p','-c:v','libx264','-threads','2','-qp','19',
                '-preset','fast','-x264-params','rc-lookahead=0:sync-lookahead=0:mbtree=0:aq-mode=0',
                '-g','24','-sc_threshold','0','-flags','+cgop','-bf','0',str(path)],stdin=subprocess.PIPE)
        streams={key:pipe(tmp/f'{key}.mp4') for key in 'ABD'}
        try:
            for n in range(T*FPS):
                b=frame(n,n>=7*FPS)
                a=frame(n,True) if 5*FPS<=n<7*FPS else b
                d=frame(n,n>=7*FPS,True) if 3.85<n/FPS<10.75 else b
                for key,f in zip('ABD',[a,b,d]):
                    streams[key].stdin.write(f.tobytes())
                    if (key,n) in [('B',24),('B',144),('B',204),('A',144),('D',144)]:
                        Image.fromarray(f).save(out/f'{key}{n}.jpg',quality=93)
        finally:
            for stream in streams.values():stream.stdin.close()
            for stream in streams.values():
                if stream.wait(): raise RuntimeError('video encode failed')
        for key in 'ABCD':
            visual='B' if key=='C' else key
            subprocess.run([binary,'-loglevel','error','-nostdin','-i',str(tmp/f'{visual}.mp4'),'-i',str(tmp/f'{key=="C"}.wav'),'-c:v','copy','-c:a','aac','-b:a','160k','-movflags','+faststart',str(out/f'{key}.mp4')],check=True)

if __name__=='__main__':
    encode(Path(sys.argv[1]))
