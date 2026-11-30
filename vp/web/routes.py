"""
Flask 路由和 Socket.IO 事件处理
"""

import json
import os

from flask import Response, request, send_from_directory, jsonify, redirect
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from vp.llm import simple_markdown
from vp.llm.markdown import extract_analysis_summary, parse_analyze_result
from vp.locate.telemetry import inspection_started_at
from vp.logging_config import setup_logger
import subprocess
from datetime import datetime, timezone, timedelta
from pathlib import Path


logger = setup_logger()

# 全局占位符，由 register() 填充
_app = None
_socketio = None


def _event_payload(event):
    """事件管理和单条事件卡片共用的字段。"""
    severity = event.severity
    if not severity and event.analyze_result:
        severity = parse_analyze_result(event.analyze_result)['severity']
    return {
        'id': event.id,
        'session_id': event.session_id,
        'trigger_id': event.trigger_id,
        'timestamp': event.timestamp.isoformat() if event.timestamp else None,
        'category': event.category,
        'det_confidence': event.det_confidence,
        'is_real': event.is_real,
        'analysis_confidence': event.analysis_confidence,
        'severity': severity,
        'lat': event.lat,
        'lon': event.lon,
        'alt_m': event.alt_m,
        'h_acc_m': event.h_acc_m,
        'summary': extract_analysis_summary(event.analyze_result),
        'attributes': event.attributes or {},
        'image_path': event.image_path,
        'analyze_result': event.analyze_result,
    }


def register(app, socketio):
    global _app, _socketio
    _app = app
    _socketio = socketio

    # 延迟导入 stream_service（避免循环导入）
    from vp.streaming import stream_service
    from vp.db.inspections import INSPECTION_START_FILE, inspection_events, inspection_ranges, record_inspection_start

    #浏览器打开127.0.0.1默认载入index.html
    @app.route('/')
    def home():
        return send_from_directory(_app.static_folder, 'index.html')

    @app.after_request
    def _no_cache(resp):
        # 本地工具：前端静态资源禁用缓存，避免浏览器跑旧 JS 造成行为对不上
        resp.headers.setdefault('Cache-Control', 'no-store')
        return resp

    @app.route('/snapshots/<path:path>')
    def serve_snapshots(path):
        # snapshots 在项目根目录，用 cwd() 获取绝对路径
        snapshots_dir = os.path.join(os.getcwd(), 'snapshots')
        return send_from_directory(snapshots_dir, path)

    @app.route('/snapshots')
    def snapshots_page():
        # 旧独立快照页已并入工作台「事件」视图
        return redirect('/#/events')

    @app.route('/api/snapshots')
    def api_get_snapshots():
        snapshots_dir = 'snapshots'
        logger.debug("api_get_snapshots cwd=%s snapshots_dir=%s exists=%s",
                     os.getcwd(), snapshots_dir, os.path.exists(snapshots_dir))
        if not os.path.exists(snapshots_dir):
            return jsonify({'sessions': []})

        sessions = []
        for session_id in os.listdir(snapshots_dir):
            session_path = os.path.join(snapshots_dir, session_id)
            if not os.path.isdir(session_path):
                continue

            has_conclusion = os.path.exists(os.path.join(session_path, 'conclusion.md'))
            try:
                started_at = (Path(session_path) / INSPECTION_START_FILE).read_text(encoding='ascii').strip()
            except OSError:
                started_at = None

            events = []
            for item_name in os.listdir(session_path):
                item_path = os.path.join(session_path, item_name)
                if os.path.isdir(item_path) and item_name.startswith('itemsID_'):
                    parts = item_name.replace('itemsID_', '').split('-')
                    event_id = parts[0] if parts else item_name
                    timestamp = '-'.join(parts[1:]) if len(parts) > 1 else ''

                    md_path = os.path.join(item_path, 'analyze_results.md')
                    has_analyze = os.path.exists(md_path) and os.path.getsize(md_path) > 0

                    events.append({
                        'id': event_id,
                        'timestamp': timestamp,
                        'folder': item_name,
                        'has_analyze': has_analyze,
                        'images': [f'{i}.jpg' for i in range(1, 5)],
                    })

            sessions.append({
                'id': session_id,
                'event_count': len(events),
                'has_conclusion': has_conclusion,
                'mtime': os.path.getmtime(session_path),
                'started_at': started_at,
                'events': events,
            })

        # 会话目录名是随机 socket client ID，字符串排序≠时间序；按目录修改时间取最新
        mtime = {x['id']: os.path.getmtime(os.path.join(snapshots_dir, x['id'])) for x in sessions}
        sessions.sort(key=lambda x: mtime[x['id']], reverse=True)
        return jsonify({'sessions': sessions})

    @app.route('/api/snapshots/<session_id>')
    def api_get_session(session_id):
        session_path = os.path.join('snapshots', session_id)
        if not os.path.exists(session_path):
            return jsonify({'error': 'Session not found'}), 404

        result = {
            'id': session_id,
            'events': [],
            'conclusion': None,
        }

        conclusion_path = os.path.join(session_path, 'conclusion.md')
        if os.path.exists(conclusion_path):
            with open(conclusion_path, 'r', encoding='utf-8') as f:
                conclusion_content = f.read()
            result['conclusion'] = simple_markdown(conclusion_content)

        for item_name in os.listdir(session_path):
            item_path = os.path.join(session_path, item_name)
            if not os.path.isdir(item_path) or not item_name.startswith('itemsID_'):
                continue

            event = {
                'folder': item_name,
                'images': [],
                'analyze': None,
            }

            for i in range(1, 5):
                img_path = os.path.join(item_path, f'{i}.jpg')
                if os.path.exists(img_path):
                    event['images'].append(f'{session_id}/{item_name}/{i}.jpg')

            analyze_path = os.path.join(item_path, 'analyze_results.md')
            if os.path.exists(analyze_path):
                with open(analyze_path, 'r', encoding='utf-8') as f:
                    analyze_content = f.read()
                event['analyze'] = simple_markdown(analyze_content)

            result['events'].append(event)

        return jsonify(result)

    @app.route('/api/inspections')
    def api_get_inspections():
        from vp.db import SessionLocal

        with SessionLocal() as db:
            inspections = inspection_ranges(db)
        active_starts = {
            (session_id, datetime.fromtimestamp(stream['start_time']))
            for session_id, stream in stream_service.active_streams.copy().items()
        }
        tasks = []
        for inspection in inspections:
            start = (inspection['session_id'], inspection['lower_bound'])
            tasks.append({
                'id': inspection['id'],
                'started_at': inspection['started_at'].isoformat(timespec='microseconds'),
                'task_name': inspection['task_name'],
                'legacy': inspection['lower_bound'] is None,
                'active': start in active_starts,
            })
        default_id = tasks[0]['id'] if tasks else None
        default_id = next((task['id'] for task in tasks if not task['active']), default_id)
        return jsonify({'inspections': tasks, 'default_id': default_id})

    @app.route('/api/inspections/<inspection_id>/events')
    def api_get_inspection_events(inspection_id):
        from vp.db import SessionLocal

        with SessionLocal() as db:
            inspection = next((item for item in inspection_ranges(db) if item['id'] == inspection_id), None)
            if inspection is None:
                return jsonify({'error': '没有找到这次巡检任务'}), 404
            rows = inspection_events(db, inspection)
            return jsonify({'events': [_event_payload(event) for event in rows]})

    @app.route('/api/events')
    def api_get_events():
        # 从数据库查询事件记录（只读，倒序，最多 200 条）
        from vp.db import Event, SessionLocal

        db = SessionLocal()
        try:
            query = db.query(Event)
            session_id = request.args.get('session_id')
            if session_id:
                query = query.filter(Event.session_id == session_id)
            rows = query.order_by(Event.timestamp.desc()).limit(200).all()
            return jsonify({'events': [_event_payload(event) for event in rows]})
        except Exception as ex:
            logger.error("api_get_events 查询失败: %s", ex)
            return jsonify({'error': str(ex)}), 500
        finally:
            db.close()

    @app.route('/api/events/summary')
    def api_event_summary():
        """查询总览使用的事件总数和入库事件所属的会话数。"""
        from vp.db import Event, SessionLocal

        with SessionLocal() as db:
            event_count, session_count = db.query(
                func.count(Event.id),
                func.count(Event.session_id.distinct()),
            ).one()
        return jsonify({'event_count': event_count, 'session_count': session_count})

    @app.route('/api/events/<int:event_id>')
    def api_get_event(event_id):
        from vp.db import Event, SessionLocal

        with SessionLocal() as db:
            event = db.get(Event, event_id)
            if event is None:
                return jsonify({'error': '找不到该事件'}), 404
            return jsonify({'event': _event_payload(event)})

    # ==================== Socket.IO 事件 ====================

    @app.route('/qa')
    def qa_page():
        # 旧独立问答页已并入工作台「智能问答」视图
        return redirect('/#/qa')

    @app.route('/api/qa', methods=['POST'])
    def api_qa():
        data = request.get_json(silent=True) or {}
        question = (data.get('question') or '').strip()
        if not question:
            return jsonify({'error': '请输入问题'}), 400

        from vp.llm.qa import handle_question
        try:
            return jsonify(handle_question(question))
        except Exception as ex:
            logger.error("api_qa 失败: %s", ex)
            return jsonify({'error': str(ex)}), 500

    @app.route('/api/qa/stream', methods=['POST'])
    def api_qa_stream():
        data = request.get_json(silent=True)
        question = data.get('question') if isinstance(data, dict) else None
        if not isinstance(question, str) or not question.strip():
            return jsonify({'error': '请输入问题'}), 400

        from vp.llm.qa import stream_question

        def generate():
            try:
                for event in stream_question(question.strip()):
                    yield json.dumps(event, ensure_ascii=False) + '\n'
            except Exception as ex:
                logger.exception('api_qa_stream 失败')
                yield json.dumps({'type': 'error', 'message': str(ex)}, ensure_ascii=False) + '\n'

        return Response(generate(), content_type='application/x-ndjson; charset=utf-8', headers={'X-Accel-Buffering': 'no'})

    @app.route('/api/qa/history')
    def api_qa_history():
        from vp.llm.qa import history_for_web
        return jsonify(history_for_web())

    @app.route('/api/qa/session', methods=['DELETE'])
    def api_qa_end_session():
        from vp.llm.qa import end_current_session
        return jsonify({'ended': end_current_session()})

    @socketio.on('connect')
    def handle_connect(auth=None):
        # Flask-SocketIO 5.x 客户端 connect 带 auth 时调用 handler(auth),不带时 handler()
        # 声明 auth=None 兼容两种,否则带 auth 的连接会抛 TypeError
        client_id = request.sid
        stream_service.handle_connect(client_id)
        code_info = get_git_version()
        # 必须 room 定向：广播会让其他客户端的 sid 覆盖本连接的，前端靠它锁定会话
        socketio.emit('connection_status', {
            'status': 'connected',
            'code_info':code_info,
            'client_id': request.sid,
        }, room=client_id)

    @socketio.on('disconnect')
    def handle_disconnect(reason=None):
        # socket.io 5.x 断开时会把 reason 传给 handler
        client_id = request.sid
        stream_service.handle_disconnect(client_id)
        socketio.emit('connection_closed', {'client_id': client_id}, room=client_id)

    @socketio.on('drone_info')
    def drone_info(data):
        client_id = request.sid
        stream_service.drone_info(data, client_id)

    @socketio.on('start_stream')
    def handle_start_stream(data):
        client_id = request.sid
        previous_stream = stream_service.active_streams.get(client_id)
        stream_service.handle_start_stream(data, client_id)
        stream = stream_service.active_streams.get(client_id)
        if stream is not None and stream is not previous_stream:
            # 与事件目录使用同一台服务器的本地时间和微秒格式。
            started_at = datetime.fromtimestamp(stream['start_time'])
            session_path = Path('snapshots') / client_id
            start_marker = inspection_started_at(stream['start_time'])
            try:
                session_path.mkdir(parents=True, exist_ok=True)
                (session_path / INSPECTION_START_FILE).write_text(start_marker, encoding='ascii')
            except OSError as exc:
                logger.warning('无法保存巡检开始时间 %s: %s', client_id, exc)
            task_name = data.get('wayName')
            if not isinstance(task_name, str):
                task_name = None
            try:
                record_inspection_start(client_id, started_at, task_name)
            except SQLAlchemyError as exc:
                logger.warning('无法记录巡检任务 %s: %s', client_id, exc)
            socketio.emit('stream_started', {'client_id': client_id, 'started_at': start_marker}, room=client_id)

    @socketio.on('stop_stream')
    def handle_stop_stream(data):
        client_id = request.sid
        if client_id in stream_service.active_streams:
            socketio.emit('stream_stopping', {'client_id': client_id}, room=client_id)
            stream_service.handle_stop_stream(data, client_id)
        else:
            # 流未注册（启动失败 / 尚未处理完）：直接回完成信号，前端不卡在"停止中"
            socketio.emit('video_finished', {'client_id': client_id}, room=client_id)

    @socketio.on('keepalive')
    def keepalive(data):
        pass

    logger.info("Web 路由注册完成")




def get_git_version() -> dict:
    VERSION = "v1.0"
    BJ_TZ = timezone(timedelta(hours=8))
    cwd = Path(__file__).resolve().parent
    try:
        ts = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct"],
            cwd=cwd, stderr=subprocess.DEVNULL, timeout=3,
        ).decode().strip()
        commit_time = datetime.fromtimestamp(int(ts), BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        commit_time = "unknown"
    return {"version": VERSION, "commit_time": commit_time}
