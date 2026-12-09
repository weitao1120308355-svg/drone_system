"""
trans_video - 视频文件通过 SSH/SFTP 上传到远程服务器

2026-12-09 起这是**唯一实现**：算法侧的 `vp/streaming/trans_video.py` 已删除，
录像的存储与上传全部由后端负责（算法只产出 mp4，不管传到哪）。

契约：读 BE_SFTP_* 环境变量（旧名 VP_SFTP_* 仍兼容），把 `{local_save_dir}/{video_id}.mp4`
传到远端。调用方：`backend/streaming/job.py` 的 `_upload`（`BE_VIDEO_TRANSFER_ENABLE=true` 时）。
"""

import os

import paramiko

from backend.core.logging import setup_logger
logger = setup_logger()


def _env(names) -> str:
    """按顺序取第一个非空环境变量；names 可以是字符串或字符串元组。"""
    if isinstance(names, str):
        names = (names,)
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return ''


def _required_env(names) -> str:
    value = _env(names)
    if not value:
        first = names if isinstance(names, str) else names[0]
        raise RuntimeError(f"缺少环境变量: {first}")
    return value


def trans_video(video_id: str, local_save_dir: str = "video_results"):
    """
    通过 SSH/SFTP 上传本地视频到远程服务器。

    环境变量（BE_ 前缀是现行命名，VP_ 是旧名，两者都读）：
    - BE_SFTP_HOST / VP_SFTP_HOST
    - BE_SFTP_PORT / VP_SFTP_PORT，默认 22
    - BE_SFTP_USERNAME / VP_SFTP_USERNAME
    - BE_SFTP_PASSWORD / VP_SFTP_PASSWORD
    - BE_SFTP_REMOTE_DIR / VP_SFTP_REMOTE_DIR，默认 /video/uav

    Args:
        video_id: 视频唯一标识
        local_save_dir: 本地视频存储目录
    """
    host = _required_env(('BE_SFTP_HOST', 'VP_SFTP_HOST'))
    port = int(_env(('BE_SFTP_PORT', 'VP_SFTP_PORT')) or '22')
    username = _required_env(('BE_SFTP_USERNAME', 'VP_SFTP_USERNAME'))
    password = _required_env(('BE_SFTP_PASSWORD', 'VP_SFTP_PASSWORD'))
    remote_dir = _env(('BE_SFTP_REMOTE_DIR', 'VP_SFTP_REMOTE_DIR')) or '/video/uav'

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(hostname=host, port=port, username=username, password=password)

    scp = paramiko.SFTPClient.from_transport(ssh.get_transport())

    video_type = '.mp4'
    local_video_path = os.path.join(local_save_dir, video_id) + video_type

    remote_video_path = os.path.join(remote_dir, video_id) + video_type
    remote_video_path = remote_video_path.replace('\\', '/')

    logger.info("本地视频文件存储路径: %s", local_video_path)
    logger.info("远程视频文件存储路径: %s", remote_video_path)
    scp.put(local_video_path, remote_video_path)

    scp.close()
    ssh.close()
