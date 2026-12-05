import { ArrowDown, Pause, Play, Volume2, VolumeX } from "lucide-react";
import { useRef, useState } from "react";
import { Button } from "../../shared/ui/primitives";
import { HomeScreens } from "./HomeScreens";
import { useHomeReveal } from "./useHomeReveal";
import { useHomeScroll } from "./useHomeScroll";
import "./home.css";

export function Home() {
  const landing = useRef<HTMLElement>(null);
  const video = useRef<HTMLVideoElement>(null);
  const [muted, setMuted] = useState(true);
  const [playing, setPlaying] = useState(false);
  const [showFrame, setShowFrame] = useState(false);
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const { pages, active } = useHomeScroll(landing);
  useHomeReveal(landing);

  const togglePlayback = () => {
    const element = video.current;
    if (!element) return;
    if (element.paused) void element.play().catch(() => setPlaying(false));
    else element.pause();
  };

  return <main ref={landing} className="landing">
    <section id="home-top" className="home-hero" aria-labelledby="home-title" tabIndex={-1}>
      <video ref={video} className="home-reel" autoPlay={!reducedMotion} muted={muted}
        playsInline loop preload="metadata" poster="/demo/poster.jpg" src="/demo/last-train.mp4#t=3"
        onPlay={() => setPlaying(true)} onPlaying={() => setShowFrame(true)} onPause={() => setPlaying(false)}
        onError={() => { setPlaying(false); setShowFrame(false); }} aria-label="小剧组样片《最后一班》" />
      {!showFrame && <img className="hero-media-poster" src="/demo/poster.jpg" alt="" />}
      <div className="hero-scrim" aria-hidden="true" />
      <div className="hero-copy">
        <img className="hero-brand" src="/brand/little-crew-lockup-white.png" alt="小剧组" width={768} height={247} />
        <p className="hero-caption">AI 漫剧制作工作台</p>
        <h1 id="home-title" data-home-reveal="hero">在一张画布上，<br />做完一集漫剧。</h1>
        <p className="hero-description">用职业节点串起剧本、场景、分镜和成片。</p>
      </div>
      <div className="hero-footer">
        <a href="#workflow" className="hero-next"><ArrowDown size={15} />探索制作流程</a>
        <div className="hero-controls">
          <Button variant="ghost" className="icon-button" onClick={togglePlayback} aria-label={playing ? "暂停样片" : "播放样片"}>
            {playing ? <Pause size={17} /> : <Play size={17} />}
          </Button>
          <Button variant="ghost" className="icon-button" onClick={() => setMuted(!muted)}
            aria-label={muted ? "打开声音" : "静音"}>{muted ? <VolumeX size={18} /> : <Volume2 size={18} />}</Button>
        </div>
      </div>
    </section>
    <HomeScreens />
    <nav className="home-pagination" aria-label="首页分页">
      {pages.map(({ id, title }, index) => <a key={id} href={"#" + id}
        aria-label={title || "第 " + (index + 1) + " 页"} title={title}
        aria-current={active === index ? "step" : undefined} />)}
    </nav>
  </main>;
}
