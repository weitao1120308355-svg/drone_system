"""
vp.runtime - 进程级运行时

pool    : master 侧的视觉流水线进程池（web/socket 转发 + 负载分配 + 存活看护）
worker  : worker 进程内的多路流水线（推理/后处理/编码）
"""
