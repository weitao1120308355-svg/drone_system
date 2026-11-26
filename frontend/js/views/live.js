// ============ ② 实时巡检 Live ============
import { startStream, stopStream, onFrame, offFrame, onState, offState, onStarted, offStarted, onEvent, offEvent, currentPreparedStream } from '../socket.js';
import { api } from '../api.js';
import { catBadge, esc, toast, empty, folderStamp, fmtFolderTime } from '../ui.js';
import { eventBadges, openEventDetail, openBasicEventDetail, findEventByFolder } from '../event.js';

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">实时巡检</div><div class="view-desc">处理后的视频与实时事件</div></div>
  <div class="map-stats"><span class="pill" id="lf-state"><span class="pulse"></span>待启动</span></div>
</div>
<div class="live">
  <div class="card live-video">
    <div class="stage">
      <video id="lf-video" aria-label="算法处理后的视频" autoplay muted playsinline></video>
      <div class="stage-idle" id="lf-idle"><span class="ic">🛰</span><div id="lf-message" role="status">输入 RTSP / 视频地址后点击「开始巡检」</div></div>
      <div class="fps" id="lf-fps">FPS —</div>
      <div class="hud" id="lf-hud"></div>
    </div>
    <div class="live-ctrl">
      <input class="input" id="lf-rtsp" placeholder="rtsp:// 或本地视频路径" value="E:/原始视频素材/5点位测试视频_720p/1.mp4">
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
  const video = el.querySelector('#lf-video');
  const fpsEl = el.querySelector('#lf-fps');
  const idleEl = el.querySelector('#lf-idle');
  const messageEl = el.querySelector('#lf-message');
  const stateEl = el.querySelector('#lf-state');
  const startBtn = el.querySelector('#lf-start');
  const stopBtn = el.querySelector('#lf-stop');
  const feedEl = el.querySelector('#lf-feed');
  const countEl = el.querySelector('#lf-count');

  let hls = null;
  let playingStream = null;
  let stopRequested = false;
  function showVideoMessage(message){
    messageEl.textContent = message;
    idleEl.hidden = false;
  }

  function releaseVideo(){
    if (!playingStream) return;
    playingStream = null;
    video.onplaying = null;
    video.onerror = null;
    if (hls) hls.destroy();
    hls = null;
    video.pause();
    video.controls = false;
    video.removeAttribute('src');
    video.load();
  }

  function playStream(stream){
    if (stopRequested) return;
    releaseVideo();
    if (!stream?.hls_url){
      showVideoMessage('未收到 HLS 播放地址');
      return;
    }

    playingStream = stream;
    const playbackError = (error) => {
      if (playingStream !== stream) return;
      console.error('HLS 播放失败', error);
      releaseVideo();
      showVideoMessage('HLS 播放失败，请检查流媒体服务后重新巡检');
    };

    showVideoMessage('正在连接 HLS 视频流…');
    video.controls = true;
    video.onplaying = () => { idleEl.hidden = true; };
    video.onerror = () => playbackError(video.error);
    try {
      const url = new URL(stream.hls_url, window.location.href);
      // 局域网浏览器需连接运行 start.local.ps1 的主机，而非自己的回环地址。
      if (['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)){
        url.hostname = window.location.hostname;
      }

      const Hls = window.Hls;
      if (Hls?.isSupported()){
        hls = new Hls();
        hls.on(Hls.Events.ERROR, (_, error) => {
          if (error.fatal) playbackError(error);
        });
        hls.loadSource(url.href);
        hls.attachMedia(video);
      } else if (video.canPlayType('application/vnd.apple.mpegurl')){
        video.src = url.href;
      } else {
        releaseVideo();
        showVideoMessage('当前浏览器不支持 HLS 播放');
      }
    } catch (error) {
      playbackError(error);
    }
  }

  const onF = (d) => {
    if (!stopRequested && typeof d?.fps === 'number') fpsEl.textContent = 'FPS ' + d.fps.toFixed(1);
  };
  onFrame(onF);

  // ---- 状态 ----
  let stopWatchdog = null;
  const setBtns = (running) => { startBtn.disabled = running; stopBtn.disabled = !running; };
  const onS = (k, extra) => {
    if (k === 'streaming'){
      if (stopRequested) return;
      stateEl.innerHTML = '<span class="pulse"></span>巡检中';
      setBtns(true);
      playStream(extra);
    } else if (k === 'stopping'){
      stopRequested = true;
      stateEl.textContent = '停止中…';
      startBtn.disabled = true;
      stopBtn.disabled = true;
      releaseVideo();
      showVideoMessage('正在停止巡检…');
    } else if (k === 'stopped' || k === 'error' || k === 'offline'){
      clearTimeout(stopWatchdog);
      const message = { stopped: '巡检已停止', error: extra?.error || '巡检出错', offline: '后端连接已断开' }[k];
      releaseVideo();
      showVideoMessage(message);
      stateEl.textContent = { stopped: '已停止', error: '错误', offline: '已断开' }[k];
      fpsEl.textContent = 'FPS —';
      setBtns(false);
      if (k === 'error') toast(message, 'bad');
    }
  };
  onState(onS);
  const prepared = currentPreparedStream();
  if (prepared) onS('streaming', prepared);

  // ---- 实时事件 feed：始终显示"最近一次巡检"的事件 ----
  // 每次「开始巡检」后端都会新建一个会话目录（sid 随页面刷新/连接变化），
  // 后端 /api/snapshots 按目录 mtime 倒序 → SESSIONS[0] 即最近一次运行。
  // 只认"最新目录"，不依赖当前 socket.id（它每次刷新都会变，会指向旧目录）。
  let seen = new Set(), timer = null, inFlight = false, EVENTS = [], SESSIONS = [];
  function latestSess(){ return SESSIONS[0] || null; }

  // 后端推流开始 / 新事件落库 / 分析完成 → 立即刷新（不等 10s 兜底轮询）
  const nudge = () => { if (timer) clearTimeout(timer); timer = setTimeout(poll, 60); };
  const onSt = () => nudge();   // stream_started：新一次运行开始 → 重查最新目录
  const onEv = () => nudge();   // event_created / analysis_done：新事件落库、分析完成 → 立刻刷出来
  onStarted(onSt); onEvent(onEv);

  // ---- 控制 ----
  startBtn.onclick = () => {
    const url = el.querySelector('#lf-rtsp').value.trim();
    if (!url){ toast('请输入 RTSP / 视频地址', 'bad'); return; }
    stopRequested = false;
    releaseVideo();
    showVideoMessage('等待算法输出 HLS 视频流…');
    stateEl.innerHTML = '启动中…'; setBtns(true);
    seen.clear();   // 新一次运行：清掉"新事件"高亮标记，重新点亮
    startStream({ jobId: 'RES2', rtsp_url: url });
    nudge();        // 立即刷新，尽快切到新建的会话目录
  };
  stopBtn.onclick = () => {
    onS('stopping');
    clearTimeout(stopWatchdog);
    // 看门狗：服务端无应答（流未注册等）→ 4s 后复位为"已停止"，按钮恢复可用
    stopWatchdog = setTimeout(() => onS('stopped'), 4000);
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
          <div class="fi-time">${fmtFolderTime(folderStamp(e.folder))}</div>
        </div>
        <span class="ri-arrow">›</span>
      </div>`;
    }).join('') : '<div class="note">等待巡检产生事件…（产生后自动出现）</div>';
    countEl.textContent = s.event_count + ' 事件';
    feedEl.querySelectorAll('.feed-item').forEach(it => it.onclick = () => {
      const folder = it.dataset.folder;
      const full = findEventByFolder(EVENTS, folder);
      if (full) openEventDetail(full);
      else openBasicEventDetail({ session: s.id, folder, has_analyze: evs.find(x => x.folder === folder)?.has_analyze });
    });
  }

  // ---- 轮询：会话列表 + 事件库；始终渲染"最近一次巡检" ----
  async function poll(){
    if (inFlight) return; inFlight = true;
    try {
      const [sessions, events] = await Promise.all([api.getSessions(), api.getEvents()]);
      SESSIONS = sessions; EVENTS = events;
      const s = latestSess();   // 最近一次运行（后端 mtime 倒序，[0] 最新）
      if (!s){ feedEl.innerHTML = empty('暂无会话'); countEl.textContent = '0'; }
      else {
        let evs = (s.events || []).slice();
        // 最新事件在上：按文件夹名里的时间倒序（零填充定长串，字典序==时间序；
        // 比"查库取 timestamp"更可靠 —— 库里没记录的事件也有时间可排）
        evs.sort((a, b) => folderStamp(b.folder).localeCompare(folderStamp(a.folder)));
        evs = evs.slice(0, 30);
        const fresh = new Set(evs.filter(e => !seen.has(e.id + '/' + e.folder)).map(e => e.id + '/' + e.folder));
        evs.forEach(e => seen.add(e.id + '/' + e.folder));
        renderFeed(s, evs, fresh);
      }
    } catch (e) { /* 轮询失败静默，下次重试 */ }
    inFlight = false;
    if (timer) clearTimeout(timer);
    // 兜底保险丝：正常刷新靠上面的推送即时触发，这里只兜「推送丢了」的边缘场景
    // （页面刷新后 sid 变了 / 第二个标签页 / 非 web 路径启动），故放宽到 10s
    timer = setTimeout(poll, 10000);
  }
  poll();

  return () => {
    offFrame(onF);
    offState(onS);
    offStarted(onSt);
    offEvent(onEv);
    releaseVideo();
    clearTimeout(stopWatchdog);
    clearTimeout(timer);
  };
}
