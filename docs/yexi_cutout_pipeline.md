# 夜希绿幕抠图流程

本文记录当前验证过的夜希绿幕抠图流程。后续处理同类素材时，优先使用这里的流程，不要从零试错。

## 脚本边界

`scripts/yexi_extract_video_motion.py` 只负责从视频抽取原始 PNG 帧，不负责抠图，不加载 BiRefNet，不生成 alpha。

`scripts/yexi_split_combined_motion_video.py` 只负责把多个动作合成在一个透明 MOV 里的素材拆回单个动作视频。触发条件是：多个动作按顺序放在一个 ProRes 4444 alpha 视频里，中间用空白分隔段隔开。处理顺序是先扫描每一帧，识别不透明黑帧或全透明帧作为分隔段，再按时间线顺序导出 `segment_000.mov`、`segment_001.mov` 这类序号片段。只有明确知道每个片段的顺序和含义时，才传 `--names sad,happy,...` 输出语义文件名。通过标准是导出的片段保留 `yuva444p12le` alpha，开头和结尾不包含黑色分隔段；如果传了 `--names`，片段数量必须和名称数量一致。失败时先检查分隔段是否真的是黑帧或透明帧；如果不是，重新导出带清晰分隔段的合成视频。

`scripts/yexi_postprocess_video_frames.py` 是透明视频抽帧后的后处理入口。触发条件是：源视频本身已经带 alpha，但抽出来的 PNG 在背景壁纸上能看到整张画布的淡框，或半透明边缘带有明显黑底污染。处理顺序是先抽帧，再运行这个脚本把 `0 < alpha <= 8` 的像素设为完全透明，然后只对“半透明、RGB 很暗、附近能找到可靠前景颜色”的边缘像素做暗边修复。默认不改尺寸；只有运行时确实需要缩小画布时，才显式传 `--target-height 720`，缩放会按预乘 alpha 重采样，避免再引入黑边。通过标准是角色边缘不明显变薄，背景方框肉眼不可见，metrics 里的 `low_alpha_after` 为 `0`，`dark_edge_repaired` 只占少量边缘像素。失败时按顺序降级：如果 `8` 仍有方框，尝试 `--alpha-threshold 16`；如果黑发或黑衣服被改亮，先加 `--skip-dark-edge-repair` 或降低 `--dark-edge-strength`；如果人物细线被吃掉，降回 `8` 并从原始抽帧目录重新输出。

`scripts/yexi_compress_avatar_frames.py` 只负责把正式动作帧目录里的 PNG 压成 WebP，降低磁盘和打包体积。触发条件是：动作帧已经完成抽帧和后处理，并准备放入 `lumina_lite/assets/characters/yexi/<motion>`。处理顺序是先确认该目录只包含正确帧序列，再用 `quality=90` 转成同名 `.webp`，最后删除对应 `.png`，避免运行时同时读到两套帧。通过标准是 Qt 能读取 WebP、帧数不变、视觉没有明显劣化。失败时保留原 PNG，删除异常 WebP 后重新转换。注意：WebP 主要减少磁盘和安装包体积，解码成 `QPixmap` 后的运行内存不会按同等比例下降。

`scripts/yexi_green_screen_cutout.py` 是绿幕/绿底抠图入口，直接从 `--green-source` 指向的绿幕 RGB 图生成连续 alpha，并做绿底素材需要的边缘处理：

- 估计绿幕主色。
- 用绿色占比直接计算连续 alpha。
- 对半透明边缘做前景颜色反推。
- 单独清理手指/皮肤边缘的黄绿色残留。
- 保护黑色、蓝紫、暗绿发丝，不追求把头发里的绿色全部清掉。
- 做 `0.42px` 轻 feather 降低锯齿。

`scripts/yexi_green_screen_cutout.py` 也保留 `--base-rgba` 参数，只用于复现旧的 `clean_matte_v1 -> feather04 -> hairfix` 中间结果；日常处理绿幕素材时默认用 `--green-source`。它不是通用透明 PNG 后处理脚本，透明视频抽帧后的低 alpha 浮尘清理应放在单独后处理步骤里。

## 常用命令

合成动作视频拆分：

```powershell
python scripts\yexi_split_combined_motion_video.py `
  --video "<local-assets>\五个表情合集.mov" `
  --output-dir "work\yexi-animation\split-motions" `
  --overwrite
```

如果已经明确知道每段顺序，再显式命名：

```powershell
python scripts\yexi_split_combined_motion_video.py `
  --video "<local-assets>\五个表情合集.mov" `
  --output-dir "work\yexi-animation\split-motions" `
  --names sad,happy,listening,thinking,sleepy `
  --overwrite
```

透明视频抽帧后的清理：

```powershell
python scripts\yexi_postprocess_video_frames.py `
  --input-dir "work\yexi-animation\video-runs\speaking_prores_alpha_auto\01_raw" `
  --output-dir "work\yexi-animation\video-runs\speaking_prores_alpha_auto\01_postprocessed" `
  --metrics "work\yexi-animation\video-runs\speaking_prores_alpha_auto\postprocess_metrics.json"
```

如果确实要在后处理阶段同步缩到 720 高，再显式加参数：

```powershell
python scripts\yexi_postprocess_video_frames.py `
  --input-dir "work\yexi-animation\video-runs\speaking_prores_alpha_auto\01_raw" `
  --output-dir "work\yexi-animation\video-runs\speaking_prores_alpha_auto\01_postprocessed_720" `
  --target-height 720
```

如果已经确认目标目录正确，也可以原地清理：

```powershell
python scripts\yexi_postprocess_video_frames.py `
  --input-dir "lumina_lite\assets\characters\yexi\speaking" `
  --in-place
```

正式动作帧压缩入口：

```powershell
python scripts\yexi_compress_avatar_frames.py `
  --input-dir "lumina_lite\assets\characters\yexi\wave" `
  --quality 90 `
  --delete-source `
  --overwrite
```

## 当前推荐入口

使用：

```powershell
python scripts\yexi_green_screen_cutout.py `
  --green-source "<local-assets>\夜希图片集\设定集\正身绿幕图.png" `
  --output "outputs\yexi_cutout_recommended\正身绿幕_recommended_transparent.png" `
  --preview "outputs\yexi_cutout_recommended\preview_dark.png" `
  --metrics "outputs\yexi_cutout_recommended\metrics.json"
```

当前推荐输出：

- `outputs/yexi_cutout_recommended/正身绿幕_recommended_transparent.png`
- `outputs/yexi_cutout_recommended/preview_dark.png`

## 流程顺序

1. 从原始绿幕图估计绿幕主色。
2. 用绿色占比生成连续 alpha，不走 0/255 硬阈值。
3. 对半透明边缘做前景反推：`foreground = (pixel - key * (1 - alpha)) / alpha`。
4. 对手指/皮肤边缘做黄绿色残留清理。
5. 只对 alpha 边缘做很轻的 `0.42px` feather。
6. 保护黑色、蓝紫、暗绿发丝；允许头发保留少量暗绿/蓝绿。
7. 只对明显凸出的绿色轻压 G 通道，不做全局去绿。

## 为什么这样做

头发细丝的关键问题不是普通绿边，而是 alpha 被扣得太低，导致发丝断裂。  
因此最终流程从第一次抠绿色时就保护发丝，再轻量修色。

不要对全身半透明边缘做绿幕反混合。之前的 `protected_v2` / `protected_v3` 试验会把黑发、蓝紫发尾和衣服暗边推成紫色，不作为推荐流程。

## 当前默认参数

- `feather_radius = 0.42`
- `hair_radius = 28`
- `hair_unmix_strength = 0.22`
- `hair_green_cap_threshold = 22`
- `hair_green_cap_margin = 22`

这些参数对应当前直接绿幕抠图流程。历史 `hairfix_v4` 是旧版后处理验证结果，只作为经验来源，不再作为脚本输入基底。

## 注意

这套规则适用于夜希当前设定：主体没有大面积绿色头发、绿色衣服或绿色眼睛。  
如果以后角色本身有绿色主体色，不能直接套用当前去绿规则，需要先重新划定哪些绿色是角色、哪些绿色是背景残留。
