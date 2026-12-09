// ============ ⑦ 设置 Settings：系统信息 + 前后端能力矩阵（只读） ============
import { lastSeenVersion, isConnected, onState, offState } from '../socket.js';
import { esc } from '../ui.js';

export const skeleton = `
<div class="view-head"><div><div class="view-title">系统信息</div><div class="view-desc">前后端能力对照 · 配置读写待后端补 API</div></div></div>
<div class="set-grid">
  <div>
    <div class="card"><div class="card-title"><span class="dot"></span>连接</div>
      <div class="info-rows">
        <div class="info-row"><span class="ir-k">后端版本</span><span class="ir-v" id="st-ver">—</span></div>
        <div class="info-row"><span class="ir-k">Socket.IO</span><span class="ir-v" id="st-conn">检测中…</span></div>
        <div class="info-row"><span class="ir-k">数据源</span><span class="ir-v">vp_data.db（只读）</span></div>
        <div class="info-row"><span class="ir-k">前端形态</span><span class="ir-v">静态站 · 无构建</span></div>
      </div>
    </div>
    <div class="card"><div class="card-title"><span class="dot"></span>后端待办</div>
      <ol class="todo-list">
        <li>配置读写接口 <code>GET/PUT /api/config</code>（config 表已建，接口未出）</li>
        <li><code>/api/events</code> 分页 / 全量（当前上限 200 条）</li>
        <li><code>video_runs</code> 落库（运行历史目前为空）</li>
        <li>更多事件经纬度回填（当前仅 29/369 有定位）</li>
      </ol>
    </div>
  </div>
  <div class="card">
    <div class="card-title"><span class="dot"></span>前后端能力矩阵</div>
    <table class="cap-tbl">
      <thead><tr><th>视图</th><th>数据源 / 接口</th><th>状态</th></tr></thead>
      <tbody>
        <tr><td>总览</td><td class="mono">/api/events · /api/snapshots</td><td><span class="status-dot ok"><i></i>已接</span></td></tr>
        <tr><td>实时巡检</td><td class="mono">Socket.IO · /api/snapshots</td><td><span class="status-dot ok"><i></i>已接</span></td></tr>
        <tr><td>事件</td><td class="mono">/api/events · /snapshots/*</td><td><span class="status-dot ok"><i></i>已接</span></td></tr>
        <tr><td>统计</td><td class="mono">/api/events（前端聚合）</td><td><span class="status-dot ok"><i></i>已接</span></td></tr>
        <tr><td>智能问答</td><td class="mono">POST /api/qa · /api/qa/history</td><td><span class="status-dot ok"><i></i>已接</span></td></tr>
        <tr><td>地图</td><td class="mono">/api/events 的 lat/lon</td><td><span class="status-dot part"><i></i>部分（29/369）</span></td></tr>
        <tr><td>设置</td><td class="mono">config 表（无 API）</td><td><span class="status-dot off"><i></i>只读占位</span></td></tr>
      </tbody>
    </table>
  </div>
</div>`;

export async function mount(el){
  const ver = el.querySelector('#st-ver');
  const conn = el.querySelector('#st-conn');
  const setVer = (v) => { if (v && (v.version || v.commit_time)) ver.textContent = [v.version, v.commit_time].filter(Boolean).join(' · '); };
  const setConn = (online) => { conn.textContent = online ? '已连接' : '未连接'; conn.style.color = online ? 'var(--good)' : 'var(--bad)'; };
  setVer(lastSeenVersion()); setConn(isConnected());
  const onS = (k) => { if (k === 'online' || k === 'offline') setConn(k === 'online'); };
  onState(onS);
  return () => offState(onS);
}
