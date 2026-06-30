"""
坐标变换工具 - 图像坐标↔世界坐标、掩码坐标变换、车道判断
"""

import math

import cv2
import numpy as np


def f2w_matrix(fig_locs, Zw, theta):
    """
    图像坐标 → 世界坐标变换

    Args:
        fig_locs: [x, y, 1] 图像齐次坐标
        Zw: 目标相对于地面的高度
        theta: 俯仰角（度）

    Returns:
        [Xw, Yw] 世界坐标
    """
    theta = math.radians(theta)
    cos_theta = math.cos(theta)
    sin_theta = math.sin(theta)

    rotation_matrix = np.array([
        [1, 0, 0],
        [0, cos_theta, -sin_theta],
        [0, sin_theta, cos_theta],
    ])
    out_matrix = rotation_matrix

    # 相机内参矩阵
    cx = 1920 / 2
    cy = 1080 / 2
    dx = 1920 / 8.59
    dy = 1080 / 6.44
    F = 5.6

    fx = F * dx
    fy = F * dy

    in_matrix = np.array([
        [fx, 0, cx],
        [0, fy, cy],
        [0, 0, 1]
    ])

    K = in_matrix @ out_matrix
    K_inverse = np.linalg.inv(K)

    abc = K_inverse @ fig_locs

    Zc = Zw / abc[2]
    Xw = abc[0] / abc[2] * Zw
    Yw = abc[1] / abc[2] * Zw

    return [Xw, Yw]


def transform_box_to_mask_coords(boxes_xywh, orig_shape, target_shape=(640, 640)):
    """
    将检测框从原始图像坐标系转换到分割掩码坐标系

    Args:
        boxes_xywh: [N, 4] 的 xywh 坐标
        orig_shape: 原始图像尺寸 (height, width)
        target_shape: 目标尺寸，默认 (640, 640)

    Returns:
        转换后的 xywh 坐标
    """
    h, w = orig_shape
    target_h, target_w = target_shape

    gain = min(target_h / h, target_w / w)
    pad_w = (target_w - w * gain) / 2
    pad_h = (target_h - h * gain) / 2

    transformed = boxes_xywh.copy().astype(np.float32)
    transformed[:, [0, 2]] *= gain
    transformed[:, [1, 3]] *= gain
    transformed[:, 0] += pad_w
    transformed[:, 1] += pad_h

    return transformed.astype(np.int32)


def get_mask_box_int(mask, box):
    """
    计算 mask 和 box 的重叠占 box 本身的比例

    Args:
        mask: 二值掩码数组
        box: [x, y, w, h] 检测框

    Returns:
        重叠比例 IoU
    """
    x1 = int(box[0] - box[2] / 2)
    x2 = int(box[0] + box[2] / 2)
    y1 = int(box[1] - box[3] / 2)
    y2 = int(box[1] + box[3] / 2)

    box_mask = np.zeros_like(mask, dtype=np.uint8)
    box_mask = cv2.rectangle(box_mask, (x1, y1), (x2, y2), 1, thickness=-1)

    intersection = np.logical_and(mask, box_mask)
    area_inter = np.sum(intersection)
    area_box = np.sum(box_mask)

    return area_inter / area_box if area_box != 0 else 0


def location_judge(seg_results, boxes_xywh, orig_shape=(1080, 1920)):
    """
    车道判断：检测框是否在分割出的车道区域上

    Args:
        seg_results: 分割模型输出结果
        boxes_xywh: 检测框 xywh 坐标
        orig_shape: 原始图像尺寸

    Returns:
        与 boxes 等长的数组，数值表示所在车道类别，-1 表示不在任何车道
    """
    masks = seg_results.masks.cpu().numpy()
    class_indices = seg_results.boxes.cls.cpu().numpy().astype(np.uint8)
    target_lane_idx = np.where(class_indices == 0)[0].astype(np.uint8)
    target_mask = masks.data

    new_boxes_xywh = transform_box_to_mask_coords(
        boxes_xywh, orig_shape=orig_shape, target_shape=(640, 640)
    )

    occupied_array = np.zeros((len(boxes_xywh),), dtype=np.int8)

    for b_idx, box_xywh in enumerate(new_boxes_xywh):
        for m_idx in range(len(target_mask)):
            cur_mask = target_mask[m_idx, :, :]
            int_rate = get_mask_box_int(cur_mask, box_xywh)
            if int_rate > 0.5:
                occupied_array[b_idx] = class_indices[m_idx]
                break
        else:
            occupied_array[b_idx] = -1

    return occupied_array
