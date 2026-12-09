"""问答适配：转发 vp.llm.qa。

必须延迟导入：`vp.llm.qa` 会拉起 LangChain 与 Ollama 客户端，
在没有配 LLM 的机器上 import 阶段就可能抛错。让它只在真正有人提问时加载，
后端启动不受影响——这也解释了为什么 routes 里的问答路由能独立报错。

参数写成具体名字而不是 *args：这几个函数的签名就是文档，
改上游签名时这里会立刻报错，不会悄悄传错。
"""


def handle_question(question):
    """一次性问答，返回完整回答。"""
    from vp.llm.qa import handle_question as _func
    return _func(question)


def stream_question(question):
    """流式问答，返回事件生成器（NDJSON 逐行输出）。"""
    from vp.llm.qa import stream_question as _func
    return _func(question)


def history_for_web():
    """当前会话的历史消息，给前端渲染。"""
    from vp.llm.qa import history_for_web as _func
    return _func()


def end_current_session():
    """结束当前问答会话。"""
    from vp.llm.qa import end_current_session as _func
    return _func()
