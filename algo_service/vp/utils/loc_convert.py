#世界坐标系->图像坐标系转换测试代码
import numpy as np
import math

def w2f(world_locs):
    #世界转相机
    #world_locs = np.array([0, 1, 1])  #世界坐标系 x y z 列向量

    #根据旋转角和平移向量确定转换矩阵
    #以相机作为世界坐标系原点 世界坐标系绕x轴旋转45°得到相机坐标系


    theta = math.radians(45)
    cos_theta = math.cos(theta)
    sin_theta = math.sin(theta)

    # 绕x轴的旋转矩阵 theta 逆时针旋转 z轴向下
    rotation_matrix = np.array([
        [1, 0, 0],
        [0, cos_theta, -sin_theta],
        [0, sin_theta, cos_theta]
    ])


    #相机坐标系
    camera_locs = np.matmul(rotation_matrix, world_locs)
    print(camera_locs)


    #相机转图像

    cx = 1920/2  #主点坐标 单位像素
    cy = 1080/2

    dx = 1920/8.59  #x轴方向每mm包含的像素个数
    dy = 1080/6.44
    F = 5.6   #实际焦距 单位mm

    #计算x y轴方向的焦距 单位像素
    fx = F*dx
    fy = F*dy

    #获取相机坐标系位置
    Zc = camera_locs[2]
    Xc = camera_locs[0]
    Yc = camera_locs[1]

    #利用相似三角形原理计算图像坐标 单位像素

    u = fx * Xc/Zc + cx
    v = fy * Yc/Zc + cy

    #注意若uv分别超出了原本的像素点最大值 则意味着该点处于相机视角范围之外 计算当前点位与z轴的夹角是否处于 +-artan(H/2F) 范围之内
    print("图像坐标系计算结果如下: \nx:{}\ny:{}".format(u,v))





#直接通过内参矩阵和外参矩阵进行世界坐标-图像坐标的转换
def w2f_matrix(world_locs):
    
    theta = math.radians(45)
    cos_theta = math.cos(theta)
    sin_theta = math.sin(theta)
    # 绕x轴的旋转矩阵 theta 逆时针旋转 z轴向下
    rotation_matrix = np.array([
        [1, 0, 0],
        [0, cos_theta, -sin_theta],
        [0, sin_theta, cos_theta]
    ])
    out_matrix = rotation_matrix #没有平移操作外参矩阵等于旋转矩阵

    camera_locs = np.matmul(rotation_matrix, world_locs)
    Zc = camera_locs[2]

    #外参矩阵计算
    cx = 1920/2  #主点坐标 单位像素
    cy = 1080/2

    dx = 1920/8.59  #x轴方向每mm包含的像素个数
    dy = 1080/6.44
    F = 5.6   #实际焦距 单位mm

    #计算x y轴方向的焦距 单位像素
    fx = F*dx
    fy = F*dy
    
    in_matrix = (1/Zc) * np.array([
        [fx, 0, cx],
        [0, fy, cy],
        [0, 0, 1]
    ])

    K = np.matmul(in_matrix, out_matrix)
    K_inverse = np.linalg.inv(K)
    result = np.matmul(K, world_locs)

    #print(result)


    return result, K_inverse






#图像坐标-世界坐标的转换
def f2w_matrix(fig_locs, Zw):
    
    theta = math.radians(30)
    cos_theta = math.cos(theta)
    sin_theta = math.sin(theta)
    # 绕x轴的旋转矩阵 theta 逆时针旋转 z轴向下
    rotation_matrix = np.array([
        [1, 0, 0],
        [0, cos_theta, -sin_theta],
        [0, sin_theta, cos_theta]
    ])
    out_matrix = rotation_matrix #没有平移操作外参矩阵等于旋转矩阵

    #外参矩阵计算
    cx = 1920/2  #主点坐标 单位像素
    cy = 1080/2

    dx = 1920/8.59  #x轴方向每mm包含的像素个数
    dy = 1080/6.44
    F = 5.6   #实际焦距 单位mm

    #计算x y轴方向的焦距 单位像素
    fx = F*dx
    fy = F*dy
    
    #注意这里没有引入Zc 因为在逆运算时Zc位置
    in_matrix = np.array([
        [fx, 0, cx],
        [0, fy, cy],
        [0, 0, 1]
    ])

    K = np.matmul(in_matrix, out_matrix)
    K_inverse = np.linalg.inv(K)

    abc = K_inverse @ fig_locs

    Zc = Zw/abc[2]
    Xw = abc[0]/abc[2]*Zw
    Yw = abc[1]/abc[2]*Zw

    #print([Xw, Yw, Zw])

    return [Xw, Yw]




#计算当前速度
def velocity_caculate(world_xyt_list, voc_bias = 9, read_fps_avg = 24.44):
    
    D_xyt = np.array(world_xyt_list[-1]) - np.array(world_xyt_list[0])
    
    idx_diff = D_xyt[2]   #帧间距
    cost_t = idx_diff * 1/read_fps_avg
    dx = D_xyt[0]
    dy = D_xyt[1]

    v_x = dx/cost_t
    v_y = dy/cost_t

    v_y = v_y + voc_bias

    abs_voc = np.sqrt(v_x**2 + v_y**2)
    
    #distance = np.sqrt(D_xyt[0]**2 + D_xyt[1]**2)


    #relative_voc = distance/cost_t
    if dy < 0:
        abs_voc = -abs_voc
    return abs_voc



if __name__ == "__main__":

    world_locs = np.array([0, 1, 50])  #世界坐标系 x y z 列向量

    w2f(world_locs)
    result, K_inverse = w2f_matrix(world_locs)

    #像素坐标反推世界坐标
    re_world_locs = K_inverse @ result
    print(re_world_locs)

    #像素坐标反推世界坐标 Zc未知 Zw作为输入参数
    result = [1920/2 + 32,0 + 32, 1]   #图像坐标的 (w/2, 0) 对应相机坐标的(0, 0)
    print(f2w_matrix(result, 50))


