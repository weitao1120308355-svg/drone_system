"""
vp.qa - 历史数据问答模块

数据流（每个函数干一件事）：
  build_filter(question)        自然语言问题 -> 结构化筛选条件 dict（LLM 翻译）
  count_events(filters)         固定 SQL，满足条件的事件总数
  query_events(filters)         固定 SQL，取事件明细（最多 200 行）
  aggregate_events(filters)     固定 SQL，分组统计（category/day/hour/severity）
  build_answer(question, ...)   LLM 只根据查到的数据写自然语言回答
  handle_question(question)     整条流水线，返回 {条件, 数据, 回答} 全过程

LLM 只做两端的"翻译"（问题->条件、数据->回答），
真正查库的 SQL 全部固定在本模块，只读、可复现。
"""

import json
import os
import re
from datetime import datetime, timezone, timedelta

from sqlalchemy import case, func, select

from vp.db import Event, QAHistory, SessionLocal
from vp.logging_config import setup_logger

logger = setup_logger()

BJ_TZ = timezone(timedelta(hours=8))
MAX_DETAIL_ROWS = 200    # 明细最多返回行数
MAX_CONTEXT_ROWS = 100   # 进入 LLM 回答上下文的最多行数

# group_by 取值 -> 聚合列
GROUP_BY_COLUMNS = {
    'category': Event.category,
    'day': func.date(Event.timestamp),
    'hour': func.strftime('%Y-%m-%d %H', Event.timestamp),
    'severity': Event.severity,
}

# ==================== LLM（纯文本，不带图） ====================

_llm = None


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


def _ask(prompt: str) -> str:
    """发一次纯文本提示，返回模型回答文本。"""
    content = _get_llm().invoke(prompt).content
    return content if isinstance(content, str) else str(content)


# ==================== 第 1 步：问题 -> 筛选条件 ====================

def build_filter(question: str) -> dict:
    """LLM 把自然语言问题解析成结构化筛选条件。

    输入：问题文本
    输出：{"start": "YYYY-MM-DD"|None, "end": ..., "category": ...,
           "is_real": True/False/None, "severity": ..., "group_by": ...}
    """
    today = datetime.now(BJ_TZ).strftime('%Y-%m-%d')

    # 从库里取真实的类别、严重度取值和时间范围，写进提示词，不让模型猜
    db = SessionLocal()
    try:
        cats = db.execute(select(Event.category).distinct()).scalars().all()
        sevs = [s for s in db.execute(select(Event.severity).distinct()).scalars().all() if s is not None]
        span = db.execute(select(func.min(Event.timestamp), func.max(Event.timestamp))).one()
    finally:
        db.close()

    prompt = f"""你是无人机巡查事件数据库的查询条件解析器。只输出一个 JSON 对象，不要输出任何其他文字。
今天是 {today}。
数据库数据时间范围：{span[0]} 到 {span[1]}（相对时间如"上周""最近3天"请按今天推算成具体日期）。
数据库中类别的取值（category 字段，英文）：{', '.join(sorted(str(c) for c in cats))}。
数据库中严重度的取值（severity 字段）：{', '.join(sevs) or '（无）'}。

输出字段（问题没提到就填 null）：
- "start": 起始日期，"YYYY-MM-DD"
- "end": 结束日期，"YYYY-MM-DD"
- "category": 上面列出的某个类别取值
- "is_real": true 或 false（true=真实事件，false=误检）
- "severity": 上面列出的某个严重度取值
- "group_by": 统计的分组维度，category/day/hour/severity 之一；仅当问题要求"各类各多少""每天多少""按严重度统计"这类分组统计时才填，否则 null

用户问题：{question}"""

    raw_text = _ask(prompt)
    try:
        raw = _extract_json(raw_text)
    except Exception as ex:
        logger.warning("筛选条件解析失败: %s, 原文: %s", ex, raw_text[:200])
        raw = {}

    filters = _clean_filters(raw)
    logger.info("问答筛选条件: 问题=%r 条件=%s", question, filters)
    return filters


def _extract_json(text: str) -> dict:
    """从模型回答里取出第一个 JSON 对象。"""
    m = re.search(r'\{.*\}', text, re.S)
    if not m:
        raise ValueError('回答中没有 JSON 对象')
    return json.loads(m.group(0))


def _clean_filters(raw: dict) -> dict:
    """白名单校验：只保留认识到的字段和合法取值，其余一律丢弃。
    这样无论 LLM 怎么输出，都不可能拼出非法 SQL。"""

    def _date(v):
        if v is None:
            return None
        v = str(v)[:10]
        try:
            datetime.strptime(v, '%Y-%m-%d')
            return v
        except ValueError:
            return None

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
        return None

    sev = raw.get('severity')
    sev = str(sev).strip() if sev is not None else None
    if sev not in {'低', '中', '高'}:
        sev = None

    cat = raw.get('category')
    cat = str(cat).strip() if cat is not None else None

    gb = raw.get('group_by')
    gb = str(gb).strip() if gb is not None else None
    if gb not in GROUP_BY_COLUMNS:
        gb = None

    return {
        'start': _date(raw.get('start')),
        'end': _date(raw.get('end')),
        'category': cat,
        'is_real': _bool(raw.get('is_real')),
        'severity': sev,
        'group_by': gb,
    }


# ==================== 第 2 步：筛选条件 -> 数据（固定 SQL） ====================

def _apply_filters(query, filters: dict):
    """把筛选条件逐条加到查询上，所有条件都可选。"""
    if filters.get('start'):
        query = query.filter(Event.timestamp >= filters['start'])
    if filters.get('end'):
        query = query.filter(Event.timestamp <= filters['end'] + ' 23:59:59')
    if filters.get('category'):
        query = query.filter(Event.category == filters['category'])
    if filters.get('is_real') is not None:
        query = query.filter(Event.is_real.is_(filters['is_real']))
    if filters.get('severity'):
        query = query.filter(Event.severity == filters['severity'])
    return query


def count_events(filters: dict) -> int:
    """满足条件的事件总数（不管明细取多少行，总数都是准的）。"""
    db = SessionLocal()
    try:
        return _apply_filters(db.query(func.count(Event.id)), filters).scalar() or 0
    finally:
        db.close()


def query_events(filters: dict, limit: int = MAX_DETAIL_ROWS) -> list:
    """事件明细，按时间倒序，只保留统计需要的字段，不带长文本原文。"""
    db = SessionLocal()
    try:
        rows = _apply_filters(db.query(Event), filters) \
            .order_by(Event.timestamp.desc()).limit(limit).all()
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


# ==================== 第 3 步：数据 -> 回答 ====================

def build_answer(question: str, filters: dict, mode: str, total: int, rows: list) -> str:
    """LLM 把查询结果写成中文回答。只允许根据我们查到的数据作答。"""
    shown = rows[:MAX_CONTEXT_ROWS]
    context = json.dumps(shown, ensure_ascii=False, default=str)
    prompt = f"""你是无人机巡查事件数据库的问答助手。只根据下面的查询结果回答用户问题。
用中文，简洁，直接给出关键数字；查询结果为空或不足以回答问题时如实说明。
不要编造查询结果里没有的数据。

问题：{question}
查询条件：{json.dumps(filters, ensure_ascii=False)}
查询结果（共 {total} 条记录，下面展示 {len(shown)} 条）：
{context}"""
    try:
        return _ask(prompt).strip()
    except Exception as ex:
        logger.warning("回答生成失败: %s", ex)
        return '查询成功，但 LLM 回答生成失败（%s），请直接看下面的数据表。' % ex



def _save_history(question: str, filters: dict, mode: str, total: int, answer: str) -> None:
    """把这一问的答案存进 qa_history 表（保存失败不影响回答本身）。"""
    db = SessionLocal()
    try:
        db.add(QAHistory(question=question, filters=filters, mode=mode,
                         total=total, answer=answer))
        db.commit()
    except Exception as ex:
        db.rollback()
        logger.warning("保存问答历史失败: %s", ex)
    finally:
        db.close()


def history(limit: int = 50) -> list:
    """问答历史，新 -> 旧。"""
    db = SessionLocal()
    try:
        rows = db.query(QAHistory).order_by(QAHistory.created_at.desc()).limit(limit).all()
        return [_history_to_dict(h) for h in rows]
    finally:
        db.close()


def clear_history() -> int:
    """清空全部问答历史，返回删除条数。"""
    db = SessionLocal()
    try:
        n = db.query(QAHistory).delete()
        db.commit()
        return n
    except Exception as ex:
        db.rollback()
        logger.error("清空问答历史失败: %s", ex)
        raise
    finally:
        db.close()


def _history_to_dict(h: QAHistory) -> dict:
    return {
        'id': h.id,
        'time': h.created_at.strftime('%Y-%m-%d %H:%M') if h.created_at else None,
        'question': h.question,
        'filters': h.filters or {},
        'mode': h.mode,
        'total': h.total,
        'answer': h.answer,
    }

# ==================== 完整流水线 ====================

def handle_question(question: str) -> dict:
    """问答入口：问题 -> 条件 -> 查询 -> 回答。

    返回完整过程 {question, filters, mode, total, rows, answer}，
    页面上每一环都可以展开核对。
    """
    filters = build_filter(question)

    if filters['group_by']:
        mode = 'aggregate'
        rows = aggregate_events(filters)
    else:
        mode = 'detail'
        rows = query_events(filters)

    total = count_events(filters)
    answer = build_answer(question, filters, mode, total, rows)
    _save_history(question, filters, mode, total, answer)

    return {
        'question': question,
        'filters': filters,
        'mode': mode,
        'total': total,
        'rows': rows,
        'answer': answer,
    }
