// ============ ② 实时巡检 Live ============
import { startStream, stopStream, onFrame, offFrame, onState, offState } from '../socket.js';
import { api } from '../api.js';
import { catBadge, esc, toast, empty } from '../ui.js';
import { openEventDetail, openBasicEventDetail, findEventByFolder } from '../event.js';

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">实时巡检</div><div class="view-desc">实时视频帧 + 事件流（点事件看详情）</div></div>
  <div class="map-stats"><span class="pill" id="lf-state"><span class="pulse"></span>待启动</span></div>
</div>
<div class="live">
  <div class="card live-video">
    <div class="stage">
      <img id="frame" alt="实时视频">
      <div class="stage-idle" id="lf-idle"><span class="ic">🛰</span><div>输入 RTSP / 视频地址后点击「开始巡检」</div></div>
      <div class="fps" id="lf-fps">FPS —</div>
      <div class="hud" id="lf-hud"></div>
    </div>
    <div class="live-ctrl">
      <input class="input" id="lf-rtsp" placeholder="rtsp:// 或本地视频路径" value="D:/原始视频素材/9.29/1.mp4">
      <button class="btn primary" id="lf-start">▶ 开始巡检</button>
      <button class="btn" id="lf-stop" disabled>■ 停止</button>
    </div>
  </div>
  <div class="card">
    <div class="live-feed-head"><div class="card-title" style="margin:0"><span class="dot"></span>实时事件</div><span class="pill" id="lf-count">—</span></div>
    <div class="feed-list" id="lf-feed"><div class="spin"></div></div>
  </div>
</div>`;

export async function mount(el){
  const img = el.querySelector('#frame');
  const fpsEl = el.querySelector('#lf-fps');
  const idleEl = el.querySelector('#lf-idle');
  const stateEl = el.querySelector('#lf-state');
  const startBtn = el.querySelector('#lf-start');
  const stopBtn = el.querySelector('#lf-stop');
  const feedEl = el.querySelector('#lf-feed');
  const countEl = el.querySelector('#lf-count');

  // ---- 帧渲染：只保留最新一帧，旧帧丢弃；blob 及时释放 ----
  let latest = null, scheduled = false, lastBlob = null, fc = 0, lt = performance.now();
  function toSrc(p){
    let data = p;
    if (data && typeof data === 'object' && !(data instanceof ArrayBuffer) && !ArrayBuffer.isView(data))
      data = data.frame || data.image || data.data || data.jpeg;
    if (data instanceof ArrayBuffer || ArrayBuffer.isView(data))
      return { src: URL.createObjectURL(new Blob([data], { type: 'image/jpeg' })), isBlob: true };
    if (typeof data === 'string')
      return { src: data.startsWith('data:') ? data : 'data:image/jpeg;base64,' + data, isBlob: false };
    return null;
  }
  function draw(){
    scheduled = false; if (!latest) return;
    const r = toSrc(latest); latest = null; if (!r) return;
    img.src = r.src; img.style.display = 'block'; idleEl.style.display = 'none';
    if (lastBlob) URL.revokeObjectURL(lastBlob);
    lastBlob = r.isBlob ? r.src : null;
  }
  const onF = (d) => {
    latest = d;
    if (d && typeof d.fps === 'number') fpsEl.textContent = 'FPS ' + d.fps.toFixed(1);
    else { fc++; const now = performance.now(); if (now - lt >= 1000){ fpsEl.textContent = 'FPS ' + (fc*1000/(now-lt)).toFixed(1); fc = 0; lt = now; } }
    if (!scheduled){ scheduled = true; requestAnimationFrame(draw); }
  };
  onFrame(onF);

  // ---- 状态 ----
  const setBtns = (running) => { startBtn.disabled = running; stopBtn.disabled = !running; };
  const onS = (k, extra) => {
    if (k === 'streaming'){ stateEl.innerHTML = '<span class="pulse"></span>巡检中'; setBtns(true); }
    else if (k === 'stopped'){ stateEl.innerHTML = '已停止'; setBtns(false); fpsEl.textContent = 'FPS —'; }
    else if (k === 'stopping'){ stateEl.innerHTML = '停止中…'; }
    else if (k === 'error'){ stateEl.innerHTML = '错误'; setBtns(false); toast((extra && extra.error) || '流错误', 'bad'); }
  };
  onState(onS);

  // ---- 控制 ----
  startBtn.onclick = () => {
    const url = el.querySelector('#lf-rtsp').value.trim();
    if (!url){ toast('请输入 RTSP / 视频地址', 'bad'); return; }
    stateEl.innerHTML = '启动中…'; setBtns(true);
    startStream({ jobId: 'RES2', rtsp_url: url });
  };
  stopBtn.onclick = () => { stateEl.innerHTML = '停止中…'; stopStream(); };

  // ---- 实时事件 feed：轮询会话列表 + 事件库，点事件看详情 ----
  let seen = new Set(), timer = null, EVENTS = [], curSess = '';
  async function poll(){
    try {
      const [sessions, events] = await Promise.all([api.getSessions(), api.getEvents()]);
      EVENTS = events;
      const s = sessions[0];
      if (!s){ feedEl.innerHTML = empty('暂无会话'); countEl.textContent = '0'; return; }
      curSess = s.id;
      const evs = (s.events || []).slice(0, 30);
      if (!seen.size) evs.forEach(e => seen.add(e.id));
      const fresh = evs.filter(e => !seen.has(e.id)); evs.forEach(e => seen.add(e.id));
      feedEl.innerHTML = evs.length ? evs.map(e => {
        const cat = (e.folder || '').split('-').pop();
        const isNew = fresh.some(f => f.id === e.id);
        return `<div class="feed-item ${isNew ? 'new' : ''}" data-folder="${esc(e.folder)}">
          <img class="fi-thumb" src="/snapshots/${esc(s.id)}/${esc(e.folder)}/1.jpg" loading="lazy" onerror="this.style.visibility='hidden'">
          <div class="fi-main">
            <div class="fi-top">${isNew ? '<span class="feed-new-tag">新</span>' : ''}${catBadge(cat)}${e.has_analyze ? '<span class="pill">已分析</span>' : '<span class="pill">未分析</span>'}</div>
            <div class="fi-time">${esc(e.timestamp)}</div>
          </div>
          <span class="ri-arrow">›</span>
        </div>`;
      }).join('') : empty('该会话暂无事件');
      countEl.textContent = s.event_count + ' 事件';
      feedEl.querySelectorAll('.feed-item').forEach(it => it.onclick = () => {
        const folder = it.dataset.folder;
        const full = findEventByFolder(EVENTS, folder);
        if (full) openEventDetail(full);
        else openBasicEventDetail({ session: curSess, folder, has_analyze: evs.find(x=>x.folder===folder)?.has_analyze });
      });
    } catch (e) { /* 轮询失败静默 */ }
    timer = setTimeout(poll, 2000);
  }
  poll();

  return () => { offFrame(onF); offState(onS); clearTimeout(timer); };
}
