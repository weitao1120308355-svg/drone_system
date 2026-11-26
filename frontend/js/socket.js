// ============ Socket.IO 单例封装（同源连接） ============
// 事件：new_frame(帧) / stream_prepared / stream_stopping / video_finished / connection_status
const handlers = { frame: [], state: [], version: [], started: [], event: [] };
let socket = null;
let lastVersion = null;
let preparedStream = null;

//执行具体数组中注册的回调函数
function fire(type, ...args){
  for (const f of handlers[type]){ try { f(...args); } catch (e) { console.error(e); } }
}

export function getSocket(){
  if (socket) return socket;
  socket = io();   // 同源；前端独立部署时改 io('http://后端地址')
  socket.on('connect', () => fire('state', 'online'));
  socket.on('disconnect', () => {
    preparedStream = null;
    fire('state', 'offline');
  });
  socket.on('connection_status', (d) => { if (d && d.code_info) { lastVersion = d.code_info; fire('version', d.code_info); } });
  socket.on('new_frame', (d) => fire('frame', d));
  socket.on('stream_prepared', (data) => {
    preparedStream = data;
    fire('state', 'streaming', data);
  });
  socket.on('stream_started', (d) => fire('started', (d && d.client_id) || null));
  socket.on('event_created', (d) => fire('event', d || {}));
  socket.on('analysis_done', (d) => fire('event', d || {}));   // 分析完成 → 与 event_created 同走「该刷新 feed」通道
  socket.on('stream_stopping', () => {
    preparedStream = null;
    fire('state', 'stopping');
  });
  socket.on('video_finished', () => {
    preparedStream = null;
    fire('state', 'stopped');
  });
  socket.on('stream_error', (e) => {
    preparedStream = null;
    fire('state', 'error', e);
  });
  return socket;
}

//onFrame 将接收到的回调函数加入到handlers.frame数组中
export const onFrame   = (cb) => handlers.frame.push(cb);
export const offFrame  = (cb) => { const i = handlers.frame.indexOf(cb); if (i>=0) handlers.frame.splice(i,1); };
export const onState   = (cb) => handlers.state.push(cb);
export const offState  = (cb) => { const i = handlers.state.indexOf(cb); if (i>=0) handlers.state.splice(i,1); };
export const onVersion = (cb) => handlers.version.push(cb);
export const onStarted = (cb) => handlers.started.push(cb);
export const offStarted= (cb) => { const i = handlers.started.indexOf(cb); if (i>=0) handlers.started.splice(i,1); };
export const onEvent   = (cb) => handlers.event.push(cb);
export const offEvent  = (cb) => { const i = handlers.event.indexOf(cb); if (i>=0) handlers.event.splice(i,1); };

export function startStream(payload){ getSocket().emit('start_stream', payload); }
export function stopStream(){ preparedStream = null; getSocket().emit('stop_stream', { jobId: 'RES2' }); }
export function isConnected(){ return !!socket && socket.connected; }
export function lastSeenVersion(){ return lastVersion; }
export function currentPreparedStream(){ return preparedStream; }
