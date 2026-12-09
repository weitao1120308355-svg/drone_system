"""媒体运行时适配：本地 MediaMTX 与录像上传。

两个函数都延迟导入：
- `vp.runtime.mediamtx` 会起子进程，本地没装 MediaMTX 时不该在 import 阶段就炸；
- `vp.streaming.trans_video` 依赖 paramiko（SFTP），传输默认关闭，没必要常驻内存。
"""


def ensure_mediamtx_started():
    """按 VP_MEDIAMTX_AUTOSTART 决定是否拉起本地 MediaMTX；端口被占时自动跳过。"""
    from vp.runtime import mediamtx
    return mediamtx.ensure_started()


def transfer_video(video_id, local_save_dir):
    """把录像通过 SFTP 传到远端（VP_VIDEO_TRANSFER_ENABLE=false 时调用方不会进来）。"""
    from vp.streaming.trans_video import trans_video
    return trans_video(video_id, local_save_dir=local_save_dir)
