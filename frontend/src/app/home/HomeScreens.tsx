import { ArrowUpRight, Clapperboard, FileText, Film, Layers3, ListChecks, MapPin, Play, Workflow } from "lucide-react";
import { useState } from "react";
import { roles } from "../../features/crew/roles";
import { Button } from "../../shared/ui/primitives";

const featuredRoles = [
  { id: "screenwriter", icon: FileText, preview: "/demo/scene-2.jpg", alt: "深夜长椅的场景参考" },
  { id: "scene_designer", icon: MapPin, preview: "/demo/scene-1.jpg", alt: "末班车站台的空间参考" },
  { id: "storyboard_artist", icon: Clapperboard, preview: "/demo/shot-01.jpg", alt: "走进候车区的镜头首帧" },
  { id: "review_board", icon: ListChecks, preview: "/demo/shot-04.jpg", alt: "站台对话的镜头首帧" },
].map(example => ({ ...example, role: roles.find(role => role.id === example.id)! }));

const productionSteps = [
  { icon: FileText, title: "导入剧本", description: "粘贴或上传剧本，为这一集设置集号。" },
  { icon: Workflow, title: "安排职业", description: "按需把职业插件拖进本集画布。" },
  { icon: Layers3, title: "跟进制作", description: "运行本集，查看任务进度与交付产物。" },
  { icon: Film, title: "检查交付", description: "在画布内播放成片，需要时下载。" },
];

export function HomeScreens() {
  const [activeRole, setActiveRole] = useState(featuredRoles[1]);

  return <>
    <section id="workflow" className="home-screen" aria-labelledby="workflow-title" tabIndex={-1} data-home-screen>
      <div className="home-screen-inner">
        <header className="home-screen-heading" data-home-reveal="section">
          <h2 id="workflow-title">产物，直接在画布上看</h2>
          <p>把场景参考、镜头首帧和成片放在同一张画布。缩放画布或伸缩窗口时，媒体始终保持原有比例。</p>
        </header>
        <div className="home-media-layout">
          <figure className="home-media-card home-media-card--scene">
            <img src="/demo/scene-1.jpg" alt="湿润的地下站台、轨道和隧道" />
            <figcaption><span>场景参考</span><strong>末班车站台</strong></figcaption>
          </figure>
          <div className="home-media-shots">
            <figure className="home-media-card">
              <img src="/demo/shot-01.jpg" alt="人物走进冷光下的候车区" />
              <figcaption><span>镜头首帧</span><strong>走进候车区</strong></figcaption>
            </figure>
            <figure className="home-media-card">
              <img src="/demo/shot-04.jpg" alt="两个人在站台上低声交谈" />
              <figcaption><span>镜头首帧</span><strong>核对那条消息</strong></figcaption>
            </figure>
          </div>
        </div>
      </div>
    </section>

    <section id="crew" className="home-screen home-screen--crew" aria-labelledby="crew-title" tabIndex={-1} data-home-screen>
      <div className="home-screen-inner">
        <header className="home-screen-heading" data-home-reveal="section">
          <h2 id="crew-title">按这一集的需要组队</h2>
          <p>每个职业都是独立节点。点选查看职责，进入工作台即可把职业拖入画布。</p>
        </header>
        <div className="home-crew-layout">
          <div className="home-crew-list" role="group" aria-label="示例职业">
            {featuredRoles.map(example => <button key={example.id} className="home-crew-node" type="button"
              aria-controls="home-role-detail" aria-pressed={example === activeRole} onClick={() => setActiveRole(example)}>
              <span className="home-crew-icon"><example.icon size={21} /></span>
              <span>{example.role.title}</span><small>{example.role.department}</small>
            </button>)}
          </div>
          <figure className="home-crew-preview" id="home-role-detail">
            <img src={activeRole.preview} alt={activeRole.alt} loading="lazy" />
            <figcaption aria-live="polite"><strong>{activeRole.role.title}</strong><p>{activeRole.role.summary}</p></figcaption>
          </figure>
        </div>
      </div>
    </section>

    <section id="production" className="home-screen" aria-labelledby="production-title" tabIndex={-1} data-home-screen>
      <div className="home-screen-inner">
        <header className="home-screen-heading" data-home-reveal="section">
          <h2 id="production-title">从剧本到交付</h2>
          <p>一集从剧本开始。运行后，回到同一张画布查看任务、核对产物和播放成片。</p>
        </header>
        <div className="home-production-layout">
          <ol className="home-production-steps">
            {productionSteps.map(step => <li key={step.title}>
              <step.icon size={19} />
              <div><h3>{step.title}</h3><p>{step.description}</p></div>
            </li>)}
          </ol>
          <figure className="home-media-card">
            <video controls playsInline preload="none" src="/demo/last-train.mp4" poster="/demo/poster.jpg" aria-label="播放《最后一班》" />
            <figcaption><span>成片预览</span><strong>最后一班</strong></figcaption>
          </figure>
        </div>
      </div>
    </section>

    <section id="try" className="home-screen home-finale" aria-labelledby="try-title" tabIndex={-1} data-home-screen>
      <img className="home-finale-art" src="/demo/scene-2.jpg" alt="《最后一班》中雨后的长椅与路灯" loading="lazy" />
      <div className="home-screen-inner home-finale-copy">
        <header data-home-reveal="section">
          <p className="home-finale-label"><Play size={14} aria-hidden="true" />示例剧集</p>
          <h2 id="try-title">最后一班</h2>
          <p>打开一集已经完成的示例，移动一个职业节点，再从画布里播放成片。</p>
        </header>
        <Button asChild variant="primary"><a href="/workspace?sample=demo-last-train">打开示例画布 <ArrowUpRight size={17} /></a></Button>
      </div>
    </section>
  </>;
}
