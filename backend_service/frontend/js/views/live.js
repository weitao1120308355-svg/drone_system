// ============ ② 实时巡检 Live ============
import {
  startStream, stopStream, onFrame, offFrame, onState, offState, onStarted, offStarted,
  onEvent, offEvent, onDronePosition, offDronePosition, currentPreparedStream, latestInspection,
  currentDronePosition, currentDroneTrack,
} from '../socket.js';
import { api } from '../api.js';
import { catBadge, esc, toast, empty, folderStamp, fmtFolderTime } from '../ui.js';
import { eventBadges, eventSummary, openEventDetail, openBasicEventDetail, findEventByFolder } from '../event.js';
import { eventMapPanel, createEventMap } from './map.js';

export const skeleton = `
<div class="view-head live-heading">
  <div><h1 class="view-title">实时巡检</h1><p class="view-desc">查看算法画面、巡检事件与定位</p></div>
  <span class="live-state" id="lf-state" data-state="idle" role="status">待启动</span>
</div>
<div class="live">
  <section class="live-panel live-video" aria-labelledby="lf-video-title">
    <div class="live-panel-head">
      <h2 id="lf-video-title">处理后画面</h2>
      <span class="live-fps" id="lf-fps">FPS —</span>
    </div>
    <div class="stage">
      <video id="lf-video" aria-label="算法处理后的视频" autoplay muted playsinline></video>
      <div class="stage-idle" id="lf-idle" role="status">
        <span class="live-viewfinder" aria-hidden="true"></span>
        <strong id="lf-preview-title">视频待启动</strong>
        <p id="lf-message">输入 RTSP 地址或本地视频路径后开始巡检</p>
      </div>
    </div>
    <form class="live-ctrl" id="lf-controls">
      <label class="live-source">
        <span>视频源</span>
        <input class="input" id="lf-rtsp" placeholder="rtsp:// 或本地视频路径" value="E:/原始视频素材/5点位测试视频_720p/1.mp4">
      </label>
      <div class="live-actions">
        <button type="submit" class="btn primary" id="lf-start"><span class="live-play-icon" aria-hidden="true"></span>开始巡检</button>
        <button type="button" class="btn" id="lf-stop" disabled><span class="live-stop-icon" aria-hidden="true"></span>停止</button>
      </div>
    </form>
  </section>
  <div class="live-sidebar">
    <section class="live-panel live-events" aria-labelledby="lf-feed-title">
      <div class="live-panel-head">
        <div class="live-panel-titles">
          <h2 id="lf-feed-title">上次巡检事件</h2>
          <div class="live-panel-note" id="lf-feed-time" hidden></div>
        </div>
        <div class="live-feed-actions">
          <button type="button" class="btn ghost sm" id="lf-latest" hidden>回到最新</button>
          <span class="live-count" id="lf-count">—</span>
        </div>
      </div>
      <div class="feed-list" id="lf-feed"><div class="live-feed-message">正在读取事件…</div></div>
    </section>
    <section class="live-panel live-map" aria-labelledby="lf-map-title">
      <div class="live-panel-head">
        <h2 id="lf-map-title">巡检地图</h2>
        <div class="live-feed-actions">
          <span class="live-drone-status" id="lf-drone-status" hidden>等待无人机定位</span>
          <span class="live-count" id="lf-map-count">—</span>
        </div>
      </div>
      ${eventMapPanel}
    </section>
  </div>
</div>`;

let lastVideoSource = '';

function latestSnapshotSession(sessions){
  let latestSession = null;
  let latestTime = '';
  for (const session of sessions){
    let time = session.started_at || '';
    if (!time){
      if (!session.events?.length) continue;
      for (const event of session.events){
        const eventTime = folderStamp(event.folder);
        if (eventTime > time) time = eventTime;
      }
    }
    if (!latestSession || time > latestTime){
      latestSession = session;
      latestTime = time;
    }
  }
  return latestSession;
}

export async function mount(el){
  const video = el.querySelector('#lf-video');
  const fpsEl = el.querySelector('#lf-fps');
  const idleEl = el.querySelector('#lf-idle');
  const previewTitle = el.querySelector('#lf-preview-title');
  const messageEl = el.querySelector('#lf-message');
  const stateEl = el.querySelector('#lf-state');
  const controls = el.querySelector('#lf-controls');
  const sourceInput = el.querySelector('#lf-rtsp');
  if (lastVideoSource) sourceInput.value = lastVideoSource;
  const startBtn = el.querySelector('#lf-start');
  const stopBtn = el.querySelector('#lf-stop');
  const feedEl = el.querySelector('#lf-feed');
  const latestBtn = el.querySelector('#lf-latest');
  const countEl = el.querySelector('#lf-count');
  const titleEl = el.querySelector('#lf-feed-title');
  const timeEl = el.querySelector('#lf-feed-time');
  const mapCountEl = el.querySelector('#lf-map-count');
  const droneStatus = el.querySelector('#lf-drone-status');
  const eventMap = createEventMap(el.querySelector('.live-map .event-map'));

  let hls = null;
  let playingStream = null;
  let stopRequested = false;

  let sessions = [];
  let events = [];
  let snapshotsLoaded = false;
  const seenEventFolders = new Set();
  let highlightNewEvents = !latestInspection()?.active;
  let timer = null;
  let inFlight = false;
  let refreshQueued = false;
  let disposed = false;

  function showDronePosition(position){
    const active = latestInspection()?.active && !stopRequested;
    const current = active ? position : null;
    droneStatus.hidden = !active;
    droneStatus.dataset.mode = current ? (current.simulated ? 'simulated' : 'live') : 'waiting';
    droneStatus.textContent = current ? (current.simulated ? '跟随模拟无人机' : '跟随无人机') : '等待无人机定位';
    droneStatus.title = current ? `${current.lat.toFixed(5)}, ${current.lon.toFixed(5)}` : '';
    eventMap.setDroneTrack(currentDroneTrack());
    eventMap.setDronePosition(current);
  }
  function showVideoMessage(title, detail = ''){
    previewTitle.textContent = title;
    messageEl.textContent = detail;
    messageEl.hidden = !detail;
    idleEl.hidden = false;
  }

  function showState(state, text){
    stateEl.dataset.state = state;
    stateEl.textContent = text;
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
      showVideoMessage('视频播放失败', '请检查流媒体服务后重新巡检');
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
  const setBtns = (running) => {
    startBtn.disabled = running;
    stopBtn.disabled = !running;
    sourceInput.disabled = running;
  };
  const onStreamState = (k, extra) => {
    if (k === 'streaming'){
      if (stopRequested) return;
      showState(k, '巡检中');
      setBtns(true);
      playStream(extra);
    } else if (k === 'stopping'){
      stopRequested = true;
      showState(k, '停止中…');
      startBtn.disabled = true;
      stopBtn.disabled = true;
      releaseVideo();
      showVideoMessage('正在停止巡检');
      showDronePosition(null);
      renderCurrentFeed();
    } else if (k === 'stopped' || k === 'error' || k === 'offline'){
      clearTimeout(stopWatchdog);
      const message = { stopped: '巡检已停止', error: extra?.error || '巡检出错', offline: '后端连接已断开' }[k];
      releaseVideo();
      showVideoMessage(k === 'error' ? '巡检出错' : message, k === 'error' ? extra?.error : '');
      showState(k, { stopped: '已停止', error: '错误', offline: '已断开' }[k]);
      fpsEl.textContent = 'FPS —';
      setBtns(false);
      showDronePosition(null);
      renderCurrentFeed();
      nudge();
      if (k === 'error') toast(message, 'bad');
    } else if (k === 'online' && stateEl.dataset.state === 'offline'){
      showState('idle', '待启动');
      showVideoMessage('视频待启动', '输入 RTSP 地址或本地视频路径后开始巡检');
    }
  };
  function nudge(){
    if (inFlight){
      refreshQueued = true;
      return;
    }
    clearTimeout(timer);
    timer = setTimeout(poll, 60);
  }

  function onInspectionStarted(){
    seenEventFolders.clear();
    highlightNewEvents = true;
    feedEl.scrollTop = 0;
    showDronePosition(null);
    showDronePosition(currentDronePosition());
    renderCurrentFeed();
    nudge();
  }

  // ---- 控制 ----
  controls.onsubmit = event => {
    event.preventDefault();
    if (startBtn.disabled) return;
    const url = sourceInput.value.trim();
    if (!url){ toast('请输入 RTSP / 视频地址', 'bad'); return; }
    lastVideoSource = url;
    stopRequested = false;
    releaseVideo();
    showVideoMessage('正在启动巡检', '等待算法输出视频流');
    showState('starting', '启动中…');
    setBtns(true);
    startStream({ jobId: 'RES2', rtsp_url: url });
  };

  function updateLatestButton(){
    latestBtn.hidden = feedEl.scrollTop <= 12;
  }
  feedEl.onscroll = updateLatestButton;
  latestBtn.onclick = () => {
    feedEl.scrollTop = 0;
    updateLatestButton();
  };
  stopBtn.onclick = () => {
    onStreamState('stopping');
    clearTimeout(stopWatchdog);
    // 看门狗：服务端无应答（流未注册等）→ 4s 后复位为"已停止"，按钮恢复可用
    stopWatchdog = setTimeout(() => onStreamState('stopped'), 4000);
    stopStream();
  };

  // ---- 渲染 feed ----
  function renderCurrentFeed(){
    const inspection = latestInspection();
    const active = inspection?.active && !stopRequested;
    titleEl.textContent = active ? '本次巡检事件' : '上次巡检事件';

    const session = inspection
      ? sessions.find(item => item.id === inspection.client_id)
      : latestSnapshotSession(sessions);
    const startedAt = inspection?.started_at || session?.started_at;
    let rows = session?.events || [];
    if (startedAt){
      // 同一个连接可以连续巡检多次，截图会写入同一个目录。
      rows = rows.filter(event => folderStamp(event.folder) >= startedAt);
    }
    rows = rows.slice().sort((a, b) => {
      const timeOrder = folderStamp(b.folder).localeCompare(folderStamp(a.folder));
      if (timeOrder || a.folder === b.folder) return timeOrder;
      // 与分析器一致，微秒相同的事件再按完整目录名倒序。
      return a.folder < b.folder ? 1 : -1;
    });

    const latestTime = rows.length ? folderStamp(rows[0].folder) : '';
    const time = startedAt || latestTime;
    timeEl.hidden = !time;
    timeEl.textContent = time ? `${startedAt ? '开始于' : '最近事件'} ${fmtFolderTime(time)}` : '';
    if (!snapshotsLoaded && !inspection) return;
    countEl.textContent = rows.length + ' 事件';
    const folders = new Set(rows.map(row => row.folder));
    const mapEvents = events.filter(event => event.session_id === session?.id &&
      folders.has(event.image_path?.split(/[\\/]/).at(-2)));
    const mapScope = `${inspection?.client_id || session?.id || ''}/${startedAt || ''}`;
    const locatedCount = eventMap.setEvents(mapEvents, mapScope);
    mapCountEl.textContent = `${locatedCount} / ${rows.length} 已定位`;
    if (!rows.length){
      feedEl.innerHTML = empty(active ? '等待本次巡检产生事件…' : '暂无巡检事件');
      latestBtn.hidden = true;
      return;
    }

    const visibleRows = rows.slice(0, 30);
    const fresh = new Set();
    if (active){
      for (const event of rows){
        if (highlightNewEvents && !seenEventFolders.has(event.folder)) fresh.add(event.folder);
        seenEventFolders.add(event.folder);
      }
    }
    renderFeed(session.id, visibleRows, fresh);
  }

  function renderFeed(sessionId, rows, fresh){
    const focused = document.activeElement;
    const focusedFolder = focused?.matches('.feed-item') && feedEl.contains(focused) ? focused.dataset.folder : null;
    // 阅读较早事件时，以当前第一张可见卡片为锚点，列表更新后回到同一条记录。
    const feedTop = feedEl.getBoundingClientRect().top;
    const anchor = feedEl.scrollTop > 12
      ? [...feedEl.querySelectorAll('.feed-item')].find(card => card.getBoundingClientRect().bottom > feedTop)
      : null;
    const anchorOffset = anchor ? anchor.getBoundingClientRect().top - feedTop : 0;
    feedEl.innerHTML = rows.map(e => {
      const cat = (e.folder || '').split('-').pop();
      const isNew = fresh.has(e.folder);
      const full = findEventByFolder(events, e.folder);
      const summary = full ? eventSummary(full) : null;
      const summaryText = summary && !summary.missing ? esc(summary.text) : '';
      const badges = full
        ? eventBadges(full, !!full.analyze_result)
        : catBadge(cat) + (e.has_analyze ? ' <span class="pill">已分析</span>' : ' <span class="pill">未分析</span>');
      const timestamp = folderStamp(e.folder);
      const [date, clock] = timestamp.split('_');
      const shortTime = timestamp ? `${date.slice(5)} ${clock.slice(0, 8).replaceAll('-', ':')}` : '—';
      return `<button type="button" class="feed-item ${isNew ? 'new' : ''}" data-folder="${esc(e.folder)}">
        <span class="fi-media">
          <img class="fi-thumb" src="/snapshots/${esc(sessionId)}/${esc(e.folder)}/1.jpg" alt="" loading="lazy" onerror="this.style.visibility='hidden'">
          ${isNew ? '<span class="feed-new-tag">新</span>' : ''}
        </span>
        <span class="fi-meta">
          <span class="fi-top">${badges}</span>
          <span class="fi-time" title="${fmtFolderTime(timestamp)}">${shortTime}</span>
        </span>
        <span class="fi-summary-box" title="${summaryText}">
          <span class="fi-summary-label">摘要</span>
          <span class="fi-summary${summaryText ? '' : ' muted'}">${summaryText || '暂无摘要'}</span>
        </span>
        <span class="ri-arrow" aria-hidden="true">›</span>
      </button>`;
    }).join('');
    const cards = [...feedEl.querySelectorAll('.feed-item')];
    if (anchor){
      const nextAnchor = cards.find(card => card.dataset.folder === anchor.dataset.folder);
      if (nextAnchor) feedEl.scrollTop += nextAnchor.getBoundingClientRect().top - feedTop - anchorOffset;
    } else {
      feedEl.scrollTop = 0;
    }
    updateLatestButton();
    if (focusedFolder) cards.find(card => card.dataset.folder === focusedFolder)?.focus({ preventScroll: true });
    cards.forEach(it => it.onclick = () => {
      const folder = it.dataset.folder;
      const full = findEventByFolder(events, folder);
      if (full) openEventDetail(full);
      else openBasicEventDetail({ session: sessionId, folder, has_analyze: rows.find(x => x.folder === folder)?.has_analyze });
    });
  }

  async function poll(){
    inFlight = true;
    try {
      const loadedSessions = await api.getSessions();
      if (disposed) return;
      const sessionId = latestInspection()?.client_id || latestSnapshotSession(loadedSessions)?.id;
      const loadedEvents = sessionId ? await api.getEvents(sessionId) : [];
      if (disposed) return;
      sessions = loadedSessions;
      events = loadedEvents;
      snapshotsLoaded = true;
      renderCurrentFeed();
      highlightNewEvents = true;
    } catch { /* 下次轮询重试 */ }
    finally {
      inFlight = false;
      if (!disposed){
        // 推送恰好在请求期间到达时，再查一次；平时靠轮询兜底。
        timer = setTimeout(poll, refreshQueued ? 60 : 10000);
        refreshQueued = false;
      }
    }
  }

  onState(onStreamState);
  onStarted(onInspectionStarted);
  onEvent(nudge);
  onDronePosition(showDronePosition);
  const prepared = currentPreparedStream();
  if (prepared){
    onStreamState('streaming', prepared);
  } else if (latestInspection()?.active){
    showState('starting', '启动中…');
    showVideoMessage('正在启动巡检', '等待算法输出视频流');
    setBtns(true);
  }
  showDronePosition(currentDronePosition());
  renderCurrentFeed();
  poll();

  return () => {
    disposed = true;
    offFrame(onF);
    offState(onStreamState);
    offStarted(onInspectionStarted);
    offEvent(nudge);
    offDronePosition(showDronePosition);
    eventMap.destroy();
    releaseVideo();
    clearTimeout(stopWatchdog);
    clearTimeout(timer);
  };
}
