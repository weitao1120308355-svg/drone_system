"""提示词拼接：读模板、注入上下文，产出给 VLM 的完整 user_text。

为什么放在后端：
    模板选择、上下文注入、给模型的措辞都是"怎么问"的问题，属于业务规则；
    算法服务只负责"拿图片和一段文字去推理"。所以 `/v1/analyze` 只接收拼好的
    `prompt`，不接收 `template` 名，也不自己读 `prompt_template/`。

拼接顺序与旧实现逐字一致（原 `vp/llm/client.py` 的 analyze）：
    context 文本 + 事件 txt + 模板全文 + （截图不足 4 张时的补充说明）
三段之间用换行连接，空段自动跳过。
"""

import json
import os

from backend.core.logging import setup_logger

logger = setup_logger(__name__)

# 项目根下的 prompt_template/（与 backend/llm/qa.py 用的同一个目录）
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROMPT_TEMPLATE_DIR = os.path.join(_PROJECT_ROOT, 'prompt_template')

# 事件通常会截 4 张图；不足时提示模型只按已有画面判断
EXPECTED_IMAGES = 4


def load_template(class_name):
    """读 prompt_template/<class_name>.txt；没有对应模板时返回空串。

    文件名允许带空格（如 'Road cracks.txt'），也允许调用方传不带的 .txt 后缀。
    """
    name = str(class_name or '').strip()
    if not name:
        return ''
    if not name.endswith('.txt'):
        name = name + '.txt'
    path = os.path.join(PROMPT_TEMPLATE_DIR, name)
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return handle.read()
    except OSError:
        # 没有模板不算错误：事件 txt 已经是完整的检测信息，模板只是补充判定口径
        logger.warning('没有找到提示词模板: %s', path)
        return ''


def context_text(context):
    """把 context 序列化成提示词开头的几行，格式与旧实现一致。"""
    if not context:
        return ''

    trigger = []
    if context.get('track_id') is not None:
        trigger.append('触发本次事件的目标ID:%s' % context.get('track_id'))
    if context.get('category'):
        trigger.append('目标类别:%s' % context.get('category'))
    if context.get('frame_id') is not None:
        trigger.append('帧序号:%s' % context.get('frame_id'))

    rest = {}
    for key, value in context.items():
        if key in ('track_id', 'category', 'frame_id'):
            continue
        rest[key] = value

    parts = []
    if trigger:
        parts.append('\n'.join(trigger) + '\n')
    if rest:
        parts.append(json.dumps(rest, ensure_ascii=False))
    return '\n'.join(parts)


def build_prompt(class_name, context=None, event_text='', image_count=None):
    """拼出完整的 user_text。

    Args:
        class_name: 目标类别，同时是模板文件名（如 'car'）
        context: 上下文 dict（track_id / category / frame_id 等）
        event_text: 事件目录下 txt 的内容（检测信息）
        image_count: 实际附带的截图张数；不足 4 张时末尾加一句说明
    """
    pieces = [
        context_text(context),
        event_text or '',
        load_template(class_name),
    ]
    text = '\n'.join(piece for piece in pieces if piece)

    if image_count is not None and image_count < EXPECTED_IMAGES:
        text += '\n本次实际提供 %d 张截图，请只根据已提供的画面判断。\n' % image_count
    return text
