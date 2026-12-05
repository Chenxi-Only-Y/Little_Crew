import { CharacterMark, onReducedMotionChange, prefersReducedMotion, type CharacterState } from "@aora-bot/react";
import { useId, useSyncExternalStore } from "react";
import "./directorCompanion.css";

export function DirectorCompanion({ awake, expression, onWake }: { awake: boolean; expression?: CharacterState; onWake: () => void }) {
  const inkId = "xiaodao-ink-" + useId();
  const reducedMotion = useSyncExternalStore(onReducedMotionChange, prefersReducedMotion, () => true);
  return <button type="button" className="director-companion" data-awake={awake ? "true" : undefined}
    aria-controls="xiaodao-chat" aria-expanded={awake} aria-label={awake ? "让小导休息" : "唤醒小导"}
    title={awake ? "让小导休息" : "唤醒小导"} onClick={onWake}>
    <span className="director-companion-mark" aria-hidden="true">
      <svg width="0" height="0" className="director-companion-paint">
        <defs>
          <linearGradient id={inkId} x1="0%" y1="20%" x2="100%" y2="75%">
            <animateTransform attributeName="gradientTransform" type="rotate"
              from="0 .5 .5" to="360 .5 .5" dur={reducedMotion ? "30s" : "15s"} repeatCount="indefinite" />
            <stop offset="0%" stopColor="#7cf6d2" />
            <stop offset="19%" stopColor="#85dbf3" />
            <stop offset="35%" stopColor="#a4b1fa" />
            <stop offset="53%" stopColor="#c99bf8" />
            <stop offset="71%" stopColor="#efa0ea" />
            <stop offset="87%" stopColor="#fcb7c2" />
            <stop offset="100%" stopColor="#fccd9c" />
          </linearGradient>
        </defs>
      </svg>
      <CharacterMark shape="circle" color="cream" face="cute" sizePx={96}
        ink={{ flat: `url(#${inkId})` }} eyeColor="#252035"
        state={expression ?? (awake ? "waking" : "idle")} followPointer autoPause />
    </span>
  </button>;
}
