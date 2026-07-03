# 夜希绿幕抠图流程

本文记录当前验证过的夜希绿幕抠图流程。后续处理同类素材时，优先使用这里的流程，不要从零试错。

## 脚本边界

`scripts/yexi_extract_video_motion.py` 只负责从视频抽取原始 PNG 帧，不负责抠图，不加载 BiRefNet，不生成 alpha。

`scripts/yexi_finalize_cutout.py` 是绿幕抠图入口，直接从 `--green-source` 指向的绿幕 RGB 图生成连续 alpha，并做最终边缘处理：

- 估计绿幕主色。
- 用绿色占比直接计算连续 alpha。
- 对半透明边缘做前景颜色反推。
- 单独清理手指/皮肤边缘的黄绿色残留。
- 保护黑色、蓝紫、暗绿发丝，不追求把头发里的绿色全部清掉。
- 做 `0.42px` 轻 feather 降低锯齿。

`scripts/yexi_finalize_cutout.py` 也保留 `--base-rgba` 参数，只用于复现旧的 `clean_matte_v1 -> feather04 -> hairfix` 中间结果；日常处理绿幕素材时默认用 `--green-source`。

## 当前推荐入口

使用：

```powershell
python scripts\yexi_finalize_cutout.py `
  --green-source "C:\Users\Lenovo\Downloads\夜希图片集\设定集\正身绿幕图.png" `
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
