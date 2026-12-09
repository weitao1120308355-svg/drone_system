"""巡检问答 Agent，负责工具调用、只读查询和问答记录。"""

import json
import os
from datetime import date, datetime, time, timezone, timedelta
from pathlib import Path
from string import Template
from threading import Lock
from typing import Generator, Iterator, Optional

from sqlalchemy import case, func

from backend.db import Event, SessionLocal
from backend.db import qa_sessions
from backend.adapters.logging import setup_logger

logger = setup_logger()

BJ_TZ = timezone(timedelta(hours=8))
PROMPT_TEMPLATE_DIR = Path(__file__).resolve().parents[2] / 'prompt_template'
MAX_DETAIL_ROWS = 200    # 明细最多返回行数
MAX_AGENT_STEPS = 8      # 一次提问中主循环的模型调用上限。
UNCONFIRMED_QUERY_MESSAGE = '暂时无法确认查询结果。请补充要查询的时间范围、类别或统计方式。'
QUERY_MODES = ('count', 'aggregate', 'detail')
QUESTION_MODES = ('reply', *QUERY_MODES)
QUESTION_INTENT_SCHEMA = {
    'type': 'object',
    'properties': {
        'mode': {'type': 'string', 'enum': list(QUESTION_MODES)},
        'after_turn': {'type': ['integer', 'null'], 'minimum': 0},
    },
    'required': ['mode', 'after_turn'],
    'additionalProperties': False,
}
SEVERITY_LEVELS = ('低', '中', '高')
# group_by 取值 -> 聚合列
GROUP_BY_COLUMNS = {
    'category': Event.category,
    'day': func.date(Event.timestamp),
    'hour': func.strftime('%Y-%m-%d %H', Event.timestamp),
    'severity': Event.severity,
}

QUERY_FILTER_PROPERTIES = {
    'period': {'type': 'string'},
    'start': {'type': 'string'},
    'end': {'type': 'string'},
    'category': {'type': 'string'},
    'is_real': {'type': 'boolean'},
    'severity': {'type': 'string', 'enum': list(SEVERITY_LEVELS)},
    'min_severity': {'type': 'string', 'enum': list(SEVERITY_LEVELS)},
    'group_by': {'type': 'string', 'enum': list(GROUP_BY_COLUMNS)},
    'limit': {'type': 'integer', 'minimum': 1, 'description': '用户要列出的明细条数'},
}
FILTER_FIELDS = tuple(name for name in QUERY_FILTER_PROPERTIES if name != 'period')


EXECUTION_PROPERTIES = {
    'after_turn': {'type': 'integer', 'minimum': 0},
    'filters': {'type': 'object', 'properties': QUERY_FILTER_PROPERTIES, 'additionalProperties': False},
    'base_turn': {'type': 'integer', 'minimum': 0},
    'clear_filters': {'type': 'array', 'items': {'type': 'string', 'enum': list(FILTER_FIELDS)}},
    'answer': {'type': 'string'},
    'source_turns': {'type': 'array', 'items': {'type': 'integer', 'minimum': 1}},
}


class QueryPlanError(ValueError):
    """可以反馈给模型修正的工具参数或查询结果错误。"""


# ==================== LLM（纯文本，不带图） ====================

_llm = None
_session_lock = Lock()  # 同一个工作台会话按顺序完成提问和结束操作。


def _get_llm():
    """懒初始化 Ollama 客户端（读项目同款环境变量）。"""
    global _llm
    if _llm is None:
        if os.getenv('VP_LLM_ENABLE', 'true').strip().lower() in {'0', 'false', 'no', 'off'}:
            raise RuntimeError('LLM 已禁用（VP_LLM_ENABLE=false），问答不可用')
        from langchain_ollama import ChatOllama
        _llm = ChatOllama(
            model=os.getenv('VP_OLLAMA_MODEL', 'qwen3.5:9b'),
            temperature=0.0,
            num_ctx=8192,
            reasoning=False,
        )
    return _llm


def handle_question(question: str) -> dict:
    """为普通 JSON 接口收集同一份问答结果。"""
    for event in stream_question(question):
        if event['type'] == 'done':
            return event['result']


def stream_question(question: str) -> Iterator[dict]:
    """发送会话和生成片段，保存完整答复后发送最终结果。"""
    with _session_lock:
        session = qa_sessions.get_or_create_session()
        yield {'type': 'start', 'session_id': session['id']}
        result = yield from _run_agent(question, session)
        saved_turn = qa_sessions.save_turn(session['id'], session['turn_count'] + 1, question, result)
    yield {'type': 'done', 'result': {'question': question, **result, **saved_turn}}


def end_current_session() -> bool:
    """在正在处理的问答保存后结束会话。"""
    with _session_lock:
        return qa_sessions.close_session()


def history_for_web() -> dict:
    """返回保存的查询表格，并按旧记录的筛选条件恢复缺失的表格。"""
    session = qa_sessions.active_history()
    for turn in session['history']:
        if turn['rows'] is not None or not turn['verified_query'] or turn['total'] == 0:
            continue
        filters = turn['filters']
        if turn['mode'] == 'detail':
            limit = filters.get('limit') or MAX_DETAIL_ROWS
            if turn['total'] is not None:
                limit = min(limit, turn['total'])
            turn['rows'] = query_events(filters, limit=limit)
        elif turn['mode'] == 'aggregate':
            turn['rows'] = aggregate_events(filters)
        else:
            continue
        turn['rows_reconstructed'] = True
    return session


def _classify_question(llm, question: str, session: dict) -> dict:
    """先确定本轮输出模式，以及需要从哪一轮开始读历史。"""
    prompt = (PROMPT_TEMPLATE_DIR / 'qa' / 'intent.txt').read_text(encoding='utf-8')
    overview = {'session_overview': session, 'question': question}
    intent = _invoke_structured(llm, prompt, overview, QUESTION_INTENT_SCHEMA)
    if intent.get('mode') not in QUESTION_MODES:
        raise QueryPlanError('模型没有给出有效的问答模式。')
    after_turn = intent.get('after_turn')
    if after_turn is not None and (type(after_turn) is not int or not 0 <= after_turn <= session['turn_count']):
        raise QueryPlanError('模型选择的历史起点超出了当前会话。')
    return intent


def _run_agent(question: str, session: dict) -> Generator[dict, None, dict]:
    """先选模式和历史区间，再按照该模式执行工具。"""
    today = datetime.now(BJ_TZ).date()
    llm = _get_llm()
    try:
        intent = _classify_question(llm, question, session)
    except QueryPlanError as ex:
        logger.info('问答意图识别失败: %s', ex)
        return _direct_reply(UNCONFIRMED_QUERY_MESSAGE)

    planned_mode = intent['mode']
    after_turn = intent.get('after_turn')
    logger.info('问答意图: mode=%s after_turn=%s', planned_mode, after_turn)
    if planned_mode == 'reply' and after_turn is None:
        answer = yield from _stream_answer(llm, {'question': question})
        return _direct_reply(answer or UNCONFIRMED_QUERY_MESSAGE)

    execution_input = {'session_overview': session, 'planned_mode': planned_mode}
    history_turns = []
    earliest_after_turn = session['turn_count']
    if after_turn is not None and after_turn < session['turn_count']:
        history_turns = qa_sessions.read_turns(session['id'], after_turn, session['turn_count'])
        earliest_after_turn = after_turn
    if planned_mode == 'reply':
        actions = ['reply', 'read_history', 'clarify']
        required_fields = ['action', 'source_turns']
    else:
        actions = ['query', 'read_history', 'clarify']
        required_fields = ['action', 'filters', 'base_turn']
        if planned_mode in ('count', 'aggregate'):
            actions.append('reply')
    execution_schema = {
        'type': 'object',
        'properties': {**EXECUTION_PROPERTIES, 'action': {'type': 'string', 'enum': actions}},
        'required': required_fields,
        'additionalProperties': False,
    }
    prompt = _load_agent_prompt(today)

    for _ in range(MAX_AGENT_STEPS):
        try:
            execution_input['history'] = _history_tool_result(history_turns)
            arguments = _invoke_structured(llm, prompt, {**execution_input, 'question': question}, execution_schema)
            action = arguments.get('action')
            if action not in actions:
                raise QueryPlanError('该执行动作与本轮模式不符。')

            if action == 'read_history':
                after_turn = arguments.get('after_turn')
                if type(after_turn) is not int or not 0 <= after_turn < earliest_after_turn:
                    raise QueryPlanError(f'补读历史的 after_turn 必须小于 {earliest_after_turn}。如果没有更早的历史，请继续作答或澄清。')
                history_turns = qa_sessions.read_turns(session['id'], after_turn, session['turn_count'])
                earliest_after_turn = after_turn
                execution_input.pop('tool_error', None)
                continue

            if action == 'query':
                if 'filters' not in arguments or 'base_turn' not in arguments:
                    raise QueryPlanError('查询必须填写 filters 和 base_turn。独立查询的 base_turn 填 0。')
                query_plan = _prepare_query({**arguments, 'mode': planned_mode}, history_turns, today)
                query_result = _execute_query(query_plan)
                answer = ''
                if planned_mode == 'aggregate' and query_result['rows']:
                    evidence = {'query_result': query_result, 'question': question}
                    answer = yield from _stream_answer(llm, evidence)
                return _query_answer(query_result, answer)

            if action == 'clarify':
                answer = arguments.get('answer')
                if not isinstance(answer, str) or not answer.strip():
                    raise QueryPlanError('澄清时需要填写 answer。')
                return _direct_reply(answer.strip())

            source_turns = _reply_sources(arguments, history_turns, planned_mode)
            sources = [turn for turn in history_turns if turn['turn'] in source_turns]
            answer = yield from _stream_answer(llm, {'history': sources, 'question': question})
            return _direct_reply(answer or UNCONFIRMED_QUERY_MESSAGE, source_turns)
        except QueryPlanError as ex:
            execution_input['tool_error'] = str(ex)
            logger.info('问答执行参数校验失败: %s', ex)

    logger.info('问答达到 Agent 轮数上限: %s', MAX_AGENT_STEPS)
    return _direct_reply(UNCONFIRMED_QUERY_MESSAGE)


def _invoke_structured(llm, prompt: str, payload: dict, schema: dict) -> dict:
    """取得模型的结构化输出，供程序读取参数。"""
    response = llm.invoke(
        [('system', prompt), ('human', json.dumps(payload, ensure_ascii=False))],
        format=schema,
    )
    try:
        result = json.loads(response.content)
    except (TypeError, ValueError) as ex:
        raise QueryPlanError('模型没有返回可读取的参数。') from ex
    if not isinstance(result, dict):
        raise QueryPlanError('模型输出的参数必须是对象。')
    return result


def _reply_sources(arguments: dict, history_turns: list, planned_mode: str) -> list:
    """确认引用来自本轮已读记录，并返回对应轮次。"""
    source_turns = arguments.get('source_turns', [])
    history_by_turn = {turn['turn']: turn for turn in history_turns}
    if not isinstance(source_turns, list) or any(type(turn) is not int or turn not in history_by_turn for turn in source_turns):
        raise QueryPlanError('source_turns 必须是本轮已读的会话轮次。')
    if planned_mode in QUERY_MODES:
        if not source_turns or any(not history_by_turn[turn]['verified_query'] for turn in source_turns):
            raise QueryPlanError('复用统计结果需要引用已查库的历史轮次，否则请执行查询。')
    return sorted(set(source_turns))


def _stream_answer(llm, evidence: dict) -> Generator[dict, None, str]:
    """逐段发送模型正文，并返回用于保存的完整文本。"""
    prompt = (PROMPT_TEMPLATE_DIR / 'qa' / 'answer.txt').read_text(encoding='utf-8')
    messages = [('system', prompt), ('human', json.dumps(evidence, ensure_ascii=False))]
    pieces = []
    for chunk in llm.stream(messages):
        if isinstance(chunk.content, str) and chunk.content:
            pieces.append(chunk.content)
            yield {'type': 'delta', 'text': chunk.content}
    return ''.join(pieces).strip()


def _load_agent_prompt(today: date) -> str:
    """为 Agent 提示词填入日期、类别和筛选定义。"""
    categories = sorted(path.stem for path in PROMPT_TEMPLATE_DIR.glob('*.txt') if path.stem != 'conclusion')
    prompt_dir = PROMPT_TEMPLATE_DIR / 'qa'
    filters_text = (prompt_dir / 'filters.txt').read_text(encoding='utf-8').rstrip()
    filter_fields = Template(filters_text).substitute(categories=', '.join(categories))
    prompt = (prompt_dir / 'agent.txt').read_text(encoding='utf-8')
    return Template(prompt).substitute(today=today, year=today.year, filter_fields=filter_fields)


def _history_tool_result(turns: list) -> dict:
    """提供按时间排序的问答，以及可用于继承筛选条件的最新轮次。"""
    return {
        'latest_query_turn': next(
            (turn['turn'] for turn in reversed(turns) if turn['verified_query']),
            None,
        ),
        'turns': turns,
    }


def _prepare_query(arguments: dict, history_turns: Optional[list], today: date) -> dict:
    """校验参数，合并历史条件，生成 SQL 的最终筛选条件。"""
    mode = arguments.get('mode')
    if mode not in QUERY_MODES:
        raise QueryPlanError('mode 必须是 count、aggregate 或 detail。')

    changes = arguments.get('filters', {})
    if not isinstance(changes, dict) or any(name not in QUERY_FILTER_PROPERTIES for name in changes):
        raise QueryPlanError('filters 必须是包含已定义查询字段的对象。')
    changes = {name: value for name, value in changes.items() if value is not None}

    base_turn = arguments.get('base_turn')
    if history_turns is not None and base_turn is None:
        raise QueryPlanError('已读取历史。请用 base_turn 指定要沿用的问答编号，或用 0 发起独立查询。')

    inherited = {}
    if base_turn is not None:
        if type(base_turn) is not int or base_turn < 0:
            raise QueryPlanError('base_turn 必须是已读取的历史轮次，独立查询填 0。')
        if base_turn:
            base_query = next((turn for turn in history_turns or [] if turn['turn'] == base_turn), None)
            if base_query is None:
                raise QueryPlanError(f'第 {base_turn} 轮还未读取，请补读历史，将 after_turn 设为 {base_turn - 1}。')
            if not base_query['verified_query']:
                source_turns = base_query['source_turns']
                if source_turns:
                    raise QueryPlanError(f'第 {base_turn} 轮引用了 {source_turns}，请读取并选择原查询轮次。')
                raise QueryPlanError(f'第 {base_turn} 轮没有查询条件。请选择实际查库的轮次，独立查询填 0。')
            inherited = base_query['filters']

    clear_filters = arguments.get('clear_filters') or []
    if not isinstance(clear_filters, list) or any(name not in FILTER_FIELDS for name in clear_filters):
        raise QueryPlanError('clear_filters 必须是筛选字段名的列表。')

    raw_filters = {**inherited, **changes}
    if 'min_severity' in changes and 'severity' not in changes:
        raw_filters['severity'] = None
    if 'severity' in changes and 'min_severity' not in changes:
        raw_filters['min_severity'] = None
    for name in clear_filters:
        raw_filters[name] = None

    filters = _clean_filters(raw_filters)
    period = raw_filters.get('period')
    if period is not None:
        filters['start'], filters['end'] = _period_dates(period, today)
    if filters['start'] and filters['end'] and filters['start'] > filters['end']:
        raise QueryPlanError('开始日期必须早于或等于结束日期。')
    if mode != 'detail':
        filters['limit'] = None
    if mode != 'aggregate':
        filters['group_by'] = None
    elif not filters['group_by']:
        raise QueryPlanError('分组查询需要填写 group_by。')

    return {'mode': mode, 'filters': filters, 'base_turn': base_turn}


def _execute_query(plan: dict) -> dict:
    """按已准备的条件执行固定 SQL，检查返回的明细行数。"""
    mode = plan['mode']
    filters = plan['filters']
    logger.info('问答查询: 类型=%s 条件=%s', mode, filters)
    total = count_events(filters)
    rows = []
    if mode == 'detail':
        limit = filters['limit'] or MAX_DETAIL_ROWS
        rows = query_events(filters, limit=limit)
        if len(rows) != min(limit, MAX_DETAIL_ROWS, total):
            raise QueryPlanError('明细行数与匹配总数不一致，请按相同条件重新查询。')
    elif mode == 'aggregate':
        rows = aggregate_events(filters)
    return {**plan, 'total': total, 'rows': rows}


def _query_answer(query_result: dict, answer: str) -> dict:
    """组织查询回复，计数与明细使用 SQL 返回的数字。"""
    mode = query_result['mode']
    total = query_result['total']
    rows = query_result['rows']
    if mode == 'count':
        answer = f'共 {total} 条事件。'
    elif total == 0:
        answer = '没有符合条件的事件。'
    elif mode == 'detail':
        answer = f'已列出 {len(rows)} 条事件。'
    elif not answer:
        answer = f'共匹配 {total} 条事件，分组数据见下表。'
    return {
        'mode': mode, 'filters': query_result['filters'], 'total': total, 'rows': rows, 'answer': answer,
        'verified_query': True, 'source_turns': [],
    }


def _direct_reply(answer: str, source_turns: Optional[list] = None) -> dict:
    return {
        'mode': 'reply', 'filters': {}, 'total': None, 'rows': [], 'answer': answer,
        'verified_query': False, 'source_turns': source_turns or [],
    }


def _period_dates(period: str, today: date) -> tuple[Optional[str], Optional[str]]:
    """用北京时间的当天日期计算模型识别出的相对时段，首尾日期均包含。"""
    if period == 'all_time':
        return None, None
    day = timedelta(days=1)
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    previous_month_end = month_start - day
    next_month_start = (month_start + timedelta(days=32)).replace(day=1)
    periods = {
        'today': (today, today),
        'yesterday': (today - day, today - day),
        'day_before_yesterday': (today - 2 * day, today - 2 * day),
        'this_week': (week_start, week_start + 6 * day),
        'last_week': (week_start - 7 * day, week_start - day),
        'this_month': (month_start, next_month_start - day),
        'last_month': (previous_month_end.replace(day=1), previous_month_end),
    }
    if not isinstance(period, str) or period not in periods:
        raise QueryPlanError(f'period={period!r} 无法识别。请使用 {", ".join(periods)}、all_time 或 null。')

    start, end = periods[period]
    return start.isoformat(), end.isoformat()


def _clean_filters(raw: dict) -> dict:
    """校验查询字段，保留 SQL 支持的条件。"""

    def _date(v, field):
        if v is None:
            return None
        v = str(v)[:10]
        try:
            return datetime.strptime(v, '%Y-%m-%d').date().isoformat()
        except ValueError as ex:
            raise QueryPlanError(f'{field}={v!r} 无法识别。请使用 YYYY-MM-DD 或 null。') from ex

    def _bool(v):
        if v is None:
            return None
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in {'true', '1', 'yes'}:
            return True
        if s in {'false', '0', 'no'}:
            return False
        raise QueryPlanError(f'is_real={v!r} 无法识别。请使用 true、false 或 null。')

    severity_filters = {}
    for field in ('severity', 'min_severity'):
        value = raw.get(field)
        value = str(value).strip() if value is not None else None
        if value is not None and value not in SEVERITY_LEVELS:
            raise QueryPlanError(f'{field}={value!r} 无法识别。请使用低、中、高或 null。')
        severity_filters[field] = value
    if severity_filters['severity'] and severity_filters['min_severity']:
        raise QueryPlanError('severity 和 min_severity 只能设置一个。单一等级用 severity，指定等级及以上用 min_severity。')

    cat = raw.get('category')
    if cat is not None and (not isinstance(cat, str) or not cat.strip()):
        raise QueryPlanError('category 需要类别英文名或 null。')
    cat = cat.strip() if cat is not None else None

    gb = raw.get('group_by')
    gb = str(gb).strip() if gb is not None else None
    if gb is not None and gb not in GROUP_BY_COLUMNS:
        raise QueryPlanError(f'group_by={gb!r} 无法识别。请使用 category、day、hour、severity 或 null。')

    limit = raw.get('limit')
    if limit is not None and (type(limit) is not int or limit < 1):
        raise QueryPlanError(f'limit={limit!r} 无法识别。请填写正整数或 null。')

    return {
        'start': _date(raw.get('start'), 'start'),
        'end': _date(raw.get('end'), 'end'),
        'category': cat,
        'is_real': _bool(raw.get('is_real')),
        **severity_filters,
        'group_by': gb,
        'limit': limit,
    }


# ==================== 只读 SQL 查询 ====================

def _apply_filters(query, filters: dict):
    """把筛选条件逐条加到查询上，所有条件都可选。"""
    if filters.get('start'):
        query = query.filter(Event.timestamp >= datetime.fromisoformat(filters['start']))
    if filters.get('end'):
        end_date = datetime.fromisoformat(filters['end']).date()
        query = query.filter(Event.timestamp <= datetime.combine(end_date, time.max))
    if filters.get('category'):
        query = query.filter(Event.category == filters['category'])
    if filters.get('is_real') is not None:
        query = query.filter(Event.is_real.is_(filters['is_real']))
    if filters.get('severity'):
        query = query.filter(Event.severity == filters['severity'])
    if filters.get('min_severity'):
        minimum_level_index = SEVERITY_LEVELS.index(filters['min_severity'])
        query = query.filter(Event.severity.in_(SEVERITY_LEVELS[minimum_level_index:]))
    return query


def count_events(filters: dict) -> int:
    """满足条件的事件总数（不管明细取多少行，总数都是准的）。"""
    db = SessionLocal()
    try:
        return _apply_filters(db.query(func.count(Event.id)), filters).scalar() or 0
    finally:
        db.close()


def query_events(filters: dict, limit: int = MAX_DETAIL_ROWS) -> list:
    """按时间倒序查询指定条数的明细，同一时间内按入库 ID 倒序。"""
    limit = min(limit, MAX_DETAIL_ROWS)
    db = SessionLocal()
    try:
        rows = _apply_filters(db.query(Event), filters) \
            .order_by(Event.timestamp.desc(), Event.id.desc()).limit(limit).all()
        return [_event_to_dict(e) for e in rows]
    finally:
        db.close()


def _event_to_dict(e: Event) -> dict:
    return {
        'id': e.id,
        'time': e.timestamp.strftime('%Y-%m-%d %H:%M') if e.timestamp else None,
        'category': e.category,
        'is_real': bool(e.is_real) if e.is_real is not None else None,
        'severity': e.severity,
        'det_confidence': e.det_confidence,
        'image_path': e.image_path,
    }


def aggregate_events(filters: dict, limit: int = 50) -> list:
    """分组统计：每个分组一行，含事件数、真实事件数、平均检测置信度。"""
    gb = filters.get('group_by') or 'category'
    group_col = GROUP_BY_COLUMNS[gb]

    db = SessionLocal()
    try:
        q = _apply_filters(db.query(
            group_col.label('group'),
            func.count().label('count'),
            func.sum(case((Event.is_real.is_(True), 1), else_=0)).label('real_count'),
            func.avg(Event.det_confidence).label('avg_det_confidence'),
        ), filters)
        rows = (q.group_by(group_col)
                .order_by(func.count().desc())
                .limit(limit)
                .all())
        return [_agg_to_dict(r) for r in rows]
    finally:
        db.close()


def _agg_to_dict(r) -> dict:
    return {
        'group': str(r.group),
        'count': r.count,
        'real_count': r.real_count,
        'avg_det_confidence': round(r.avg_det_confidence, 4) if r.avg_det_confidence is not None else None,
    }


