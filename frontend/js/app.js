// ============ 工作台外壳：hash 路由 + 视图切换 + 状态条 ============
import { onState, onVersion, onFrame, getSocket, lastSeenVersion } from './socket.js';
import * as dashboard from './views/dashboard.js';
import * as live      from './views/live.js';
import * as events    from './views/events.js';
import * as analytics from './views/analytics.js';
import * as qa        from './views/qa.js';
import * as map       from './views/map.js';
import * as settings  from './views/settings.js';
import { esc } from './ui.js';

const VIEWS = { overview: dashboard, live, events, analytics, qa, map, settings };
const main = document.getElementById('main');
const tabs = [...document.querySelectorAll('.tab')];

function currentName(){
  const h = location.hash.replace(/^#\/?/, '');
  return VIEWS[h] ? h : 'overview';
}

let unmountFn = null;
async function render(){
  const name = currentName();
  tabs.forEach(t => t.classList.toggle('active', t.dataset.view === name));
  if (unmountFn){ try { unmountFn(); } catch(e){ console.error(e); } unmountFn = null; }

  const View = VIEWS[name];
  const sec = document.createElement('section');
  sec.className = 'view view-' + name;
  sec.innerHTML = View.skeleton || '';
  main.innerHTML = ''; main.appendChild(sec);

  try { unmountFn = await View.mount(sec) || null; }
  catch (e){ console.error(e); sec.innerHTML = `<div class="err-box">视图加载失败：${esc((e&&e.message)||e)}</div>`; }
  main.scrollTop = 0;
}

// ---- 状态条：全局，跨视图保持 ----
const sbVer    = document.getElementById('sb-version');
const sbStream = document.getElementById('sb-stream');
const sbFrame  = document.getElementById('sb-frame');
const conn     = document.getElementById('conn');
const connB    = conn.querySelector('b');

onVersion((v) => { if (v && (v.version || v.commit_time)) sbVer.textContent = [v.version, v.commit_time].filter(Boolean).join(' · '); });
const v0 = lastSeenVersion(); if (v0 && (v0.version || v0.commit_time)) sbVer.textContent = [v0.version, v0.commit_time].filter(Boolean).join(' · ');

onFrame(() => { sbFrame.textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false }); });

onState((k) => {
  if (k === 'online')        { conn.className = 'conn online';  connB.textContent = '已连接'; }
  else if (k === 'offline')  { conn.className = 'conn offline'; connB.textContent = '已断开'; }
  else if (k === 'streaming'){ sbStream.textContent = '巡检中'; sbStream.style.color = 'var(--good)'; }
  else if (k === 'stopped')  { sbStream.textContent = '已停止'; sbStream.style.color = 'var(--text-dim)'; }
  else if (k === 'stopping') { sbStream.textContent = '停止中'; }
});

getSocket();   // 建立连接（控制台常态在线）
window.addEventListener('hashchange', render);
if (!location.hash) location.hash = '#/overview';
render();
