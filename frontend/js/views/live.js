// ============ ② 实时巡检 Live ============
import { startStream, stopStream, onFrame, offFrame, onState, offState, onStarted, offStarted, onEvent, offEvent, getSocket } from '../socket.js';
import { api } from '../api.js';
import { catBadge, esc, toast, empty } from '../ui.js';
import { eventBadges, openEventDetail, openBasicEventDetail, findEventByFolder } from '../event.js';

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
    <div class="feed-list" id="lf-feed"><div class="note">加载中…</div></div>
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
  let stopWatchdog = null;
  const setBtns = (running) => { startBtn.disabled = running; stopBtn.disabled = !running; };
  const onS = (k, extra) => {
    if (k === 'stopping' || k === 'stopped' || k === 'error') clearTimeout(stopWatchdog);
    if (k === 'streaming'){ stateEl.innerHTML = '<span class="pulse"></span>巡检中'; setBtns(true); }
    else if (k === 'stopped'){ stateEl.innerHTML = '已停止'; setBtns(false); fpsEl.textContent = 'FPS —'; }
    else if (k === 'stopping'){ stateEl.innerHTML = '停止中…'; }
    else if (k === 'error'){ stateEl.innerHTML = '错误'; setBtns(false); toast((extra && extra.error) || '流错误', 'bad'); }
  };
  onState(onS);

  // ---- 后端推送：确定本次会话 / 新事件落库 → 立即刷新（不等 2s 轮询）----
  const onSt = (cid) => { if (cid) serverSessId = cid; if (started) nudge(); };
  const onEv = (d) => { if (started) nudge(); };
  onStarted(onSt); onEvent(onEv);

  // ---- 事件 feed 状态：开始前=最近一次巡检；开始后=本次巡检 ----
  // 本次会话 = 本连接的会话目录名（后端 stream_started 下发，兜底 socket.id），按 id 精确匹配
  let seen = new Set(), timer = null, inFlight = false, EVENTS = [], SESSIONS = [];
  let serverSessId = null;   // 后端 stream_started 下发的本次会话 id（==会话目录名）
  function mySessId(){ if (serverSessId) return serverSessId; const s = getSocket(); return (s && s.id) || null; }
  let started = false;   // 是否已点开始
  let startTs = 0;       // 点开始的时刻（同标签页复用同一会话目录时，只展示此刻之后产生的事件）
  function latestSess(){ return SESSIONS[0] || null; }  // 后端按目录 mtime 倒序，[0]=最近一次

  // ---- 控制 ----
  startBtn.onclick = () => {
    const url = el.querySelector('#lf-rtsp').value.trim();
    if (!url){ toast('请输入 RTSP / 视频地址', 'bad'); return; }
    stateEl.innerHTML = '启动中…'; setBtns(true);
    startTs = Date.now();
    serverSessId = null; started = true; seen.clear();
    feedEl.innerHTML = '<div class="note">等待本次巡检生成事件…</div>'; countEl.textContent = '0 事件';
    nudge();   // 点击即触发一轮刷新（同时等后端 stream_started 确认会话）
    startStream({ jobId: 'RES2', rtsp_url: url });
  };
  stopBtn.onclick = () => {
    stateEl.innerHTML = '停止中…';
    startBtn.disabled = true; stopBtn.disabled = true;
    clearTimeout(stopWatchdog);
    // 看门狗：服务端无应答（流未注册等）→ 4s 后复位为"已停止"，按钮恢复可用
    stopWatchdog = setTimeout(() => {
      stateEl.innerHTML = '已停止';
      startBtn.disabled = false; stopBtn.disabled = true;
      fpsEl.textContent = 'FPS —';
    }, 4000);
    stopStream();
  };

  // ---- 渲染 feed ----
  function renderFeed(s, evs, fresh){
    feedEl.innerHTML = evs.length ? evs.map(e => {
      const cat = (e.folder || '').split('-').pop();
      const isNew = fresh.has(e.id + '/' + e.folder);
      const full = findEventByFolder(EVENTS, e.folder);
      const analyzed = !!(full && full.analyze_result) || !!e.has_analyze;   // 库里有结果或 md 有内容 = 已分析
      const badges = full
        ? eventBadges(full, analyzed)
        : catBadge(cat) + (e.has_analyze ? ' <span class="pill">已分析</span>' : ' <span class="pill">未分析</span>');
      return `<div class="feed-item ${isNew ? 'new' : ''}" data-folder="${esc(e.folder)}">
        <img class="fi-thumb" src="/snapshots/${esc(s.id)}/${esc(e.folder)}/1.jpg" loading="lazy" onerror="this.style.visibility='hidden'">
        <div class="fi-main">
          <div class="fi-top">${isNew ? '<span class="feed-new-tag">新</span>' : ''}${badges}</div>
          <div class="fi-time">${esc(e.timestamp)}</div>
        </div>
        <span class="ri-arrow">›</span>
      </div>`;
    }).join('') : (started ? '<div class="note">等待本次巡检生成事件…</div>' : empty('该会话暂无事件'));
    countEl.textContent = s.event_count + ' 事件';
    feedEl.querySelectorAll('.feed-item').forEach(it => it.onclick = () => {
      const folder = it.dataset.folder;
      const full = findEventByFolder(EVENTS, folder);
      if (full) openEventDetail(full);
      else openBasicEventDetail({ session: s.id, folder, has_analyze: evs.find(x => x.folder === folder)?.has_analyze });
    });
  }

  // ---- 轮询：会话列表 + 事件库 ----
  async function poll(){
    if (inFlight) return; inFlight = true;
    try {
      const [sessions, events] = await Promise.all([api.getSessions(), api.getEvents()]);
      SESSIONS = sessions; EVENTS = events;
      const s0 = latestSess();
      let s;
      if (started){
        // 本次巡检 = 本连接对应的会话目录（exact id 匹配，id 来自 stream_started 或 socket.id）
        const sid = mySessId();
        s = (sid && SESSIONS.find(x => x.id === sid)) || null;
        if (!s){ feedEl.innerHTML = '<div class="note">等待本次巡检生成事件…</div>'; countEl.textContent = '0 事件'; return; }
      } else {
        if (!s0){ feedEl.innerHTML = empty('暂无会话'); countEl.textContent = '0'; return; }
        s = s0;   // 未开始：最近一次巡检结果
      }
      let evs = (s.events || []).slice();
      // 目录层没有时间戳，按库里事件的 timestamp 倒序（库无记录的自然排后面）
      evs.sort((a, b) => {
        const ta = (findEventByFolder(EVENTS, a.folder) || {}).timestamp || '';
        const tb = (findEventByFolder(EVENTS, b.folder) || {}).timestamp || '';
        return String(tb).localeCompare(String(ta));
      });
      if (started && startTs){
        // 同一会话目录被复用时（同标签页连续两次巡检），只展示本次开始之后产生的事件
        const cutoff = startTs - 5000;
        evs = evs.filter(e => {
          const full = findEventByFolder(EVENTS, e.folder);
          return !full || (new Date(full.timestamp).getTime() >= cutoff);
        });
      }
      evs = evs.slice(0, 30);
      const fresh = new Set(evs.filter(e => !seen.has(e.id + '/' + e.folder)).map(e => e.id + '/' + e.folder));
      evs.forEach(e => seen.add(e.id + '/' + e.folder));
      renderFeed(s, evs, fresh);
    } catch (e) { /* 轮询失败静默，下次重试 */ }
    inFlight = false;
    if (timer) clearTimeout(timer);
    timer = setTimeout(poll, 2000);
  }
  function nudge(){ if (timer) clearTimeout(timer); timer = setTimeout(poll, 60); }
  poll();

  return () => { offFrame(onF); offState(onS); offStarted(onSt); offEvent(onEv); clearTimeout(timer); };
}
