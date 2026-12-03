"""
VisionModel 工厂。

池模式（vp/runtime/worker.py）和进程内联模式（vp/streaming/service.py）共用这一份，
避免两处参数漂移（曾经 task_name 里解析 zoom 的两份实现就不一致）。

参数全部来自启动请求的参数字典，不再从 task_name 里猜任何东西。
"""

DEFAULT_TASK_NAME = "交安设施巡查变焦-8倍"


def build_vision_model(params, service):
    """按启动参数构造 VisionModel。

    输入 params（键均为可选，除 rtsp_url/client_id）：rtsp_url、client_id、job_id、
        stream_key、zoom_factor、height_bias、device_id、ocr、task_name、
        local_video_path、enable_snapshot、enable_local_video、encode_fps、height…
    输出：VisionModel 实例（未启动，调用方负责 vm() 开线程）。
    """
    from vp.streaming.vision_model import VisionModel

    task_name = params.get('task_name') or DEFAULT_TASK_NAME

    zoom_factor = params.get('zoom_factor')
    if zoom_factor is None:
        # 旧单体历史上把倍率藏在任务名末尾（"…变焦-8倍"），只在没显式传时兜底
        try:
            zoom_factor = int(task_name[-2])
        except (TypeError, ValueError, IndexError):
            zoom_factor = 8

    return VisionModel(
        source_path=params['rtsp_url'],
        local_video_path=params.get('local_video_path'),
        client_id=params['client_id'],
        task_name=task_name,
        stream_service=service,
        pil=True,
        seg=False,
        ocr=params.get('ocr', params.get('enable_ocr', True)),
        detect=True,
        zoom_factor=zoom_factor,
        height_bias=params.get('height_bias', 12),
        device_id=params.get('device_id', '001'),
        job_id=params.get('job_id'),
        enable_snapshot=params.get('enable_snapshot', True),
        enable_local_video=params.get('enable_local_video', True),
        stream_key=params.get('stream_key'),
        encode_fps=params.get('encode_fps'),
    )
