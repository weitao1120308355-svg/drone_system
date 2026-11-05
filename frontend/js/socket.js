// ============ Socket.IO 单例封装（同源连接） ============
// 事件：new_frame(帧) / stream_prepared / stream_stopping / video_finished / connection_status
const handlers = { frame: [], state: [], version: [] };
let socket = null;
let lastVersion = null;
let MY_SID = null;   // 本连接 sid（= 本次巡检的会话目录名，后端用同一个值）

function fire(type, ...args){
  for (const f of handlers[type]){ try { f(...args); } catch (e) { console.error(e); } }
}

export function getSocket(){
  if (socket) return socket;
  socket = io();   // 同源；前端独立部署时改 io('http://后端地址')
  socket.on('connect', () => fire('state', 'online'));
  socket.on('disconnect', () => fire('state', 'offline'));
  socket.on('connection_status', (d) => {
    if (d && d.client_id) MY_SID = d.client_id;
    if (d && d.code_info) { lastVersion = d.code_info; fire('version', d.code_info); }
  });
  socket.on('stream_started', (d) => { if (d && d.client_id) MY_SID = d.client_id; });
  socket.on('new_frame', (d) => fire('frame', d));
  socket.on('stream_prepared', () => fire('state', 'streaming'));
  socket.on('stream_stopping', () => fire('state', 'stopping'));
  socket.on('video_finished', () => fire('state', 'stopped'));
  socket.on('stream_error', (e) => fire('state', 'error', e));
  return socket;
}

export const onFrame   = (cb) => handlers.frame.push(cb);
export const offFrame  = (cb) => { const i = handlers.frame.indexOf(cb); if (i>=0) handlers.frame.splice(i,1); };
export const onState   = (cb) => handlers.state.push(cb);
export const offState  = (cb) => { const i = handlers.state.indexOf(cb); if (i>=0) handlers.state.splice(i,1); };
export const onVersion = (cb) => handlers.version.push(cb);

export function mySessionId(){ return MY_SID; }
export function startStream(payload){ getSocket().emit('start_stream', payload); }
export function stopStream(){ getSocket().emit('stop_stream', { jobId: 'RES2' }); }
export function isConnected(){ return !!socket && socket.connected; }
export function lastSeenVersion(){ return lastVersion; }
