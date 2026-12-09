"""
trans_video - 视频文件通过 SSH/SFTP 上传到远程服务器

本文件是 `vp/streaming/trans_video.py` 的后端副本：后端不再 import vp。
契约不变——读 VP_SFTP_* 环境变量，把 `{local_save_dir}/{video_id}.mp4` 传到远端。
"""

import os

import paramiko

from backend.core.logging import setup_logger
logger = setup_logger()


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"缺少环境变量: {name}")
    return value


def trans_video(video_id: str, local_save_dir: str = "video_results"):
    """
    通过 SSH/SFTP 上传本地视频到远程服务器。

    需要通过环境变量配置远程服务器，避免把账号密码写进代码：
    - VP_SFTP_HOST
    - VP_SFTP_PORT，默认 22
    - VP_SFTP_USERNAME
    - VP_SFTP_PASSWORD
    - VP_SFTP_REMOTE_DIR，默认 /video/uav

    Args:
        video_id: 视频唯一标识
        local_save_dir: 本地视频存储目录
    """
    host = _required_env('VP_SFTP_HOST')
    port = int(os.getenv('VP_SFTP_PORT', '22'))
    username = _required_env('VP_SFTP_USERNAME')
    password = _required_env('VP_SFTP_PASSWORD')
    remote_dir = os.getenv('VP_SFTP_REMOTE_DIR', '/video/uav')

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
