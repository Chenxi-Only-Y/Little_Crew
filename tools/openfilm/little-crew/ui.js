import * as React from 'react';
import { chat } from 'openfilm/studio';
import { cut } from 'openfilm/workbench/cut';

const h = React.createElement;
const seconds = ms => (ms / 1000).toFixed(3).replace(/0$/, '');

function brief(clips) {
  if (!clips.length || clips.length > 24) return '';
  const spans = [];
  for (const clip of clips) {
    const { startMs, endMs, id } = clip;
    if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || startMs < 0 || endMs <= startMs) return '';
    // Never send source paths, filenames, or project metadata to the composer.
    const label = /^(?:video|audio|shot)-\d{1,6}$/.test(id) ? id : '片段 ' + (spans.length + 1);
    spans.push(label + '（' + seconds(startMs) + '–' + seconds(endMs) + ' 秒）');
  }
  return '小导交接 · 请只读核对当前剪辑时间线。选中范围：' + spans.join('、') +
    '。检查切点、黑帧和音画衔接，按时间码列出问题和剪辑建议。无法核实的项目请注明。不要修改工程、生成素材或导出。';
}

function Handoff({ cut: selection }) {
  const text = brief(selection.clips);
  const [status, setStatus] = React.useState('');
  React.useEffect(() => setStatus(''), [selection.projectId, text]);
  const available = typeof chat?.ask === 'function';
  function prepare() {
    const now = cut.state();
    if (!text || !now || now.projectId !== selection.projectId || brief(now.clips) !== text) {
      setStatus('选区已变化，请重新选择。');
      return;
    }
    try {
      chat.ask({ text, refs: [] });
      setStatus('请在聊天框核对草稿，发送后才会开始。');
    } catch {
      setStatus('未能填写，请复制上方内容到聊天框。');
    }
  }
  return h('section', { style: { padding: 12, fontSize: 13, lineHeight: 1.65 } },
    h('p', { style: { userSelect: 'text' } }, text || '请选择 1 至 24 个时间范围有效的片段。'),
    h('button', { type: 'button', onClick: prepare, disabled: !available || !text,
      style: { padding: '7px 12px', borderRadius: 8, background: '#fff', color: '#181818', marginBlock: 10 } },
      '填入聊天草稿'),
    h('p', { role: 'status' }, available ? status : '当前环境没有桌面聊天入口，请复制上方内容。'));
}

export function activate({ plugin }) {
  cut.inspector.add({ plugin, id: 'handoff', title: { en: 'Little Crew', 'zh-CN': '小导' },
    when: clips => clips.length > 0, Section: Handoff });
}
