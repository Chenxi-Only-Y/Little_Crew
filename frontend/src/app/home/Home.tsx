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
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  useHomeScroll(landing);
  useHomeReveal(landing);

  const togglePlayback = () => {
    const element = video.current;
    if (!element) return;
    if (element.paused) void element.play().catch(() => setPlaying(false));
    else element.pause();
  };

  return <main ref={landing} className="landing">
    <section className="home-hero" aria-labelledby="home-title">
      <video ref={video} className="home-reel" autoPlay={!reducedMotion} muted={muted}
        playsInline loop preload="metadata" poster="/demo/poster.jpg" src="/demo/last-train.mp4#t=3"
        onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} aria-label="小剧组样片《最后一班》" />
      <div className="hero-scrim" />
      <div className="hero-copy">
        <p className="hero-caption"><span />AI 漫剧制作工作台</p>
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
  </main>;
}
