# 夜希动画帧生产流程

这份文档是给新会话快速接手用的。当前已经验证通过的主线是：

```text
绿幕视频 -> ffmpeg 抽帧 -> BiRefNet 抠图 -> 绿色边缘精修 -> QA -> 写入角色资源
```

不要从聊天记录里倒推流程，以这份文档和脚本为准。

## 真源边界

主参考图：

```text
C:/Users/Lenovo/Downloads/夜希图片集/设定集/正身图.png
```

辅助参考图：

```text
C:/Users/Lenovo/Downloads/夜希图片集/设定集/三视图.png
```

不使用：

```text
C:/Users/Lenovo/Downloads/夜希图片集/JSON 提示词.txt
C:/Users/Lenovo/Downloads/夜希图片集/设定集/错误的三视图.png
```

原因：`JSON 提示词.txt` 里有太多会把生成结果带偏的解释性设定，例如过度强调 Q 版、柴郡猫哲学、复杂胸饰描述。当前生成动作时只让模型看正身参考图和必要的动作说明。

## 已验证结论

- 视频生成比横向动作 strip 更适合当前任务。视频帧连续性更好，动作更自然。
- 绿幕色统一用 `#00FF00`。
- 普通角色动作优先只用 `BiRefNet`，不要默认叠 luma。luma 适合光效、火焰、粒子，不适合这类角色主体；白底图和绿幕图不是像素级一致时，luma 会引入重影。
- BiRefNet 抠完后必须做绿色边缘精修。当前主要问题不是 alpha 形状，而是手、发丝和裙边的高 alpha 绿幕溢色。
- GPU 必须使用 CUDA 版 PyTorch。CPU 版会非常慢。
- 站立挥手、呼吸、待机这类脚不动动作，不能用“整个人物 bbox center”做横向对齐锚点。
- 正确做法是先找视频里的稳定点，再对齐。当前脚本默认 `--anchor-x auto`。

## 环境

资产处理依赖：

```powershell
.\.venv-lite\Scripts\python.exe -m pip install -r requirements-assets.txt --cache-dir .pip-cache
```

确认 CUDA：

```powershell
@'
import torch
print(torch.__version__)
print(torch.cuda.is_available())
print(torch.version.cuda)
print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else "")
'@ | .\.venv-lite\Scripts\python.exe -
```

当前验证过的环境：

```text
torch 2.5.1+cu121
cuda_available True
GPU: NVIDIA GeForce RTX 2080 Super Max-Q 8GB
```

如果显示 `+cpu` 或 `cuda_available False`，先重装 CUDA 版 PyTorch：

```powershell
.\.venv-lite\Scripts\python.exe -m pip uninstall -y torch torchvision torchaudio
.\.venv-lite\Scripts\python.exe -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu121 --cache-dir .pip-cache
```

## 视频生成提示词原则

给视频生成网站的说明要短，围绕参考图，不引入额外设定：

```text
请根据我上传的正身参考图，生成一段 6 秒无缝循环绿幕角色动作视频。

要求：
- 纯绿幕背景 #00FF00。
- 固定镜头，正面视角。
- 角色完整全身出镜，四周留大边距。
- 不要文字、边框、地面、阴影、渐变、道具或特效。
- 不要重新设计角色，不要改变头身比例、发型、猫耳、服装、袜子、鞋子和胸前饰品。
- 双脚固定站立，脚底基线稳定。
- 最后一帧回到第一帧姿势，方便循环。

动作：
角色从正身站姿开始，做轻微循环挥手或呼吸动作。
动作幅度不要太大，身体只允许自然随动，头发和裙边可以轻微二级运动。
```

如果网站只支持 6 秒和 10 秒，优先用 6 秒。10 秒适合更慢、更平滑的 idle。

## 主脚本

脚本：

```text
scripts/yexi_extract_video_motion.py
```

能力：

- 用 `ffmpeg` 从视频按目标帧数抽帧。
- 用 `BiRefNet` 抠主体。
- 做边缘 despill。
- 默认保留原视频画布尺寸和坐标，不裁切、不居中、不锚点重排。
- 只有使用 `--layout anchored` 时，才计算候选锚点：`foot`、`torso`、`bbox`。
- `--anchor-x auto` 会在 anchored 模式下自动选择最稳定锚点。
- 输出所有过程图、预览 GIF、contact sheet、sprite sheet 和 `metrics.json`。

## 绿色边缘精修

脚本：

```text
scripts/yexi_refine_green_edges.py
```

用途：

```text
清理透明 PNG 里的绿幕溢色。
不重算 alpha。
不改变帧画布尺寸。
不移动角色位置。
只修明显 green-dominant 的 RGB 边缘和可见绿点。
```

推荐命令：

```powershell
.\.venv-lite\Scripts\python.exe scripts\yexi_refine_green_edges.py `
  --motion idle `
  --motion wave `
  --run-name green_edge_refine_idle_wave_v2 `
  --edge-radius 5 `
  --green-margin 7 `
  --neighbor-blend 0.35 `
  --fps 12 `
  --apply
```

输出：

```text
work/yexi-animation/edge-refine/<run-name>/<motion>/00_input/    原始正式帧备份
work/yexi-animation/edge-refine/<run-name>/<motion>/01_refined/  精修结果
work/yexi-animation/edge-refine/<run-name>/<motion>/02_qa/       QA 图
work/yexi-animation/edge-refine/<run-name>/metrics.json          指标
lumina_lite/assets/characters/yexi/previews/<motion>_source_preview.gif
lumina_lite/assets/characters/yexi/previews/<motion>_contact_sheet_24.png
```

通过标准：

```text
edge_green_pixels_after 接近 0。
high_alpha_edge_green_pixels_after 接近 0。
手指轮廓没有被吃掉。
红眼、胸饰、金属件、蓝黑发丝没有明显变灰或变脏。
```

当前已应用结果：

```text
idle:  edge_green 43737 -> 0
wave:  edge_green 8002 -> 3
```

## 运行时显示规则

当前优先方案是：

```text
生产阶段：按原视频尺寸逐帧抠图，保留 source layout。
运行阶段：用 manifest 里的 frame 底部中心锚点显示。
```

也就是说，脚本不再为了显示效果裁切、居中或重排每一帧。每帧保留视频原始画布，角色窗口在绘制时把下面这个锚点放到窗口的固定位置：

```json
"anchor": {
  "x": 0.5,
  "y": 1.0,
  "space": "frame"
}
```

这表示：

```text
x = 0.5：帧画布横向中心
y = 1.0：帧画布底部
space = frame：锚点按整张帧画布计算，不按 alpha bbox 计算
```

这样做的原因是：视频本身已经稳定，脚底没有动；如果再按 alpha 外接框中心重排，挥手时伸出的手臂会改变 bbox 中心，反而把整个人物拖漂。

推荐命令：

```powershell
$env:HF_HOME='D:\Code\Lumina-lite\work\models\huggingface'
$env:TRANSFORMERS_CACHE='D:\Code\Lumina-lite\work\models\huggingface\transformers'
$env:HUGGINGFACE_HUB_CACHE='D:\Code\Lumina-lite\work\models\huggingface\hub'

.\.venv-lite\Scripts\python.exe scripts\yexi_extract_video_motion.py `
  --video 'C:\Users\Lenovo\Downloads\Imagine_3.mp4' `
  --motion wave_imagine3_72_cuda `
  --fps 12 `
  --layout source `
  --canvas-margin 72 `
  --device cuda `
  --model-size 1024 `
  --anchor-x auto
```

帧数选择：

默认不需要手动计算 `--target-frames`。脚本会用 `ffprobe` 读取实际采样时长，然后按：

```text
target_frames = round(sample_duration * fps)
```

自动抽帧。例如：

- `20.083333s` 视频、`--fps 12`：自动抽 `241` 帧。
- `6.041667s` 视频、`--fps 12`：自动抽 `72` 帧。

只有你明确想压缩或稀疏采样时，才手动传：

```powershell
--target-frames 72
```

不要抽 36 帧却用 12fps 当最终动作，除非你就是想把 6 秒动作压成 3 秒。

`--layout source` 是当前默认值，含义是：

```text
按原视频尺寸逐帧抠图
不裁切
不居中
不做锚点重排
```

如果视频本身生成稳定，这是最优先的方案。

只有在下面情况才改用：

```powershell
--layout anchored
```

- 视频里人物本身有漂移。
- 想裁掉大量绿幕空白，减小帧尺寸。
- 需要把不同动作的脚底落点统一到同一个小画布。

## 输出目录

默认输出：

```text
work/yexi-animation/video-runs/<motion>/
```

目录结构：

```text
00_originals/      原视频副本
01_raw/            ffmpeg 原始抽帧
02_alpha/          BiRefNet alpha
03_matted/         抠图透明帧，未重排画布
04_aligned/        锚点对齐后的正式候选帧
05_qa/             contact_sheet.png、preview.gif
06_sprite_sheet/   sheet.png、sheet.json
metrics.json       全流程指标
```

正式资源目录：

```text
lumina_lite/assets/characters/yexi/<motion>/
lumina_lite/assets/characters/yexi/previews/<motion>_preview.gif
```

只有 QA 通过后才复制到正式资源目录。

## 锚点对齐规则

锚点对齐不是默认步骤。当前优先策略是：

```text
如果视频本身稳定，保留原视频画布。
只有视频漂移或需要裁小画布，才启用锚点。
```

启用 `--layout anchored` 时，核心原则：

```text
不要先居中人物。
先找不动点，再建立统一画布。
```

候选锚点：

- `foot`：底部脚区的中位 x，适合站立、挥手、呼吸、idle。
- `torso`：躯干中段的中位 x，适合脚部被遮挡或脚部本身在动但身体稳定的动作。
- `bbox`：整个人物外接框中心，只适合轮廓左右扩张对称的素材。挥手动作不要用。

`--anchor-x auto` 会比较三者位移范围，并把结果写入：

```text
metrics.json -> alignment.anchor_ranges
metrics.json -> alignment.anchor_reason
metrics.json -> alignment.anchor_x_mode
```

这次漂移事故的根因：

```text
旧流程固定 full bbox center。
挥手时手臂伸出，bbox center 移动约 48px。
算法为了固定 bbox center，把身体和脚反向挪动，于是人物漂移。
```

修复后：

```text
foot_x range: 约 1.5px
torso_x range: 约 12px
```

这说明脚部稳定，躯干保留视频中的自然随动。

## QA 标准

至少检查：

```text
05_qa/contact_sheet.png
05_qa/preview.gif
metrics.json
```

通过标准：

- 动作连续，无明显跳帧。
- 脚底基线稳定。
- 脚部中心不漂。
- 躯干可以有自然随动，但不能被手臂外接框反向拖走。
- 头、脸、胸前饰品、袜鞋没有明显崩坏。
- 绿幕背景清除干净，没有明显绿边。
- 手、发丝、裙边边缘没有明显绿色描边。
- 首尾能自然循环。

如果发现漂移，先看：

```text
metrics.json -> alignment.anchor_ranges
metrics.json -> alignment.offsets
```

判断：

- `bbox` range 大，但 `foot` range 小：必须用 `foot`。
- `foot` range 大，但 `torso` range 小：改用 `--anchor-x torso`。
- 三者都大：视频本身有位移，优先保留原视频坐标或重新生成视频。

## 当前已生成动作

### idle

`idle` 已接入角色 manifest：

```text
lumina_lite/assets/characters/yexi/idle/
lumina_lite/assets/characters/yexi/previews/idle_source_preview.gif
lumina_lite/assets/characters/yexi/previews/idle_contact_sheet_24.png
```

过程目录：

```text
work/yexi-animation/video-runs/idle_20s_cuda_source_layout
```

当前正式 `idle` 帧使用 `source` layout，保留原视频画布：

```text
source video: C:/Users/Lenovo/Downloads/idle.mp4
source duration: 20.083333s
frame size: 816x1104
frame count: 241
fps: 12
duration: ~20.08s
anchor ranges: foot=1.00px, torso=3.00px, bbox=4.00px
green edge refine: edge_green 43737 -> 0
```

注意：用户口头描述是 12s，但 `ffprobe` 读取的实际视频时长是 `20.083333s`，本次按实际长度处理。

`avatar.json` 中配置：

```json
"idle": {
  "path": "idle",
  "fps": 12,
  "loop": true,
  "anchor": {
    "x": 0.5,
    "y": 1.0,
    "space": "frame"
  }
}
```

`wave` 已接入角色 manifest：

```text
lumina_lite/assets/characters/yexi/wave/
lumina_lite/assets/characters/yexi/previews/wave_source_preview.gif
```

`avatar.json` 中配置：

```json
"wave": {
  "path": "wave",
  "fps": 12,
  "loop": true,
  "fallback": "idle",
  "anchor": {
    "x": 0.5,
    "y": 1.0,
    "space": "frame"
  }
}
```

过程目录：

```text
work/yexi-animation/video-runs/wave_imagine3_72_cuda_source_layout
```

当前正式 `wave` 帧使用 `source` layout，保留原视频画布：

```text
frame size: 816x1104
frame count: 72
fps: 12
duration: ~6s
green edge refine: edge_green 8002 -> 3
```

## 已验证但不作为主线的内容

### BiRefNet + luma

脚本：

```text
scripts/yexi_birefnet_luma_composite.py
```

结论：

- BiRefNet 单独用于角色绿幕图已经够用。
- luma 只适合补光效、火焰、粒子等亮部素材。
- 如果白底图和绿幕图不是像素级一致，luma 会补出偏移重影。

保留这个脚本作为实验工具，不作为夜希角色动作主流程。

### 横向动作 strip

脚本：

```text
scripts/yexi_extract_green_strip.py
```

结论：

- 适合已经有高分辨率、帧间一致的动作条。
- 当前生成器输出 strip 容易分辨率低、帧间不稳定。
- 主流程改为视频抽帧后，这个脚本只作为备用工具。

## 新会话接手顺序

1. 读这份文档。
2. 确认 `torch.cuda.is_available()` 是 `True`。
3. 拿用户给的视频跑 `scripts/yexi_extract_video_motion.py`。
4. 看 `05_qa/preview.gif` 和 `contact_sheet.png`。
5. 跑 `scripts/yexi_refine_green_edges.py` 清绿边。
6. 看 edge refine 的 `contact_sheet_24.png` 和 `metrics.json`。
7. 看 `metrics.json` 里的 `alignment.anchor_reason`。
8. 通过后复制精修帧到正式 motion 目录。
9. 更新 `avatar.json`。
10. 不要重新启用 `JSON 提示词.txt`，不要用旧的 bbox center 对齐。
