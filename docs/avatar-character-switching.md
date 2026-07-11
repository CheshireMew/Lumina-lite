# 人物形象接入和切换

这份文档说明 Lumina Lite 当前的人物形象边界。默认人物是夜希，后续新增人物必须走同一套目录和 manifest，不新增第二套角色加载入口。

## 当前默认人物

```text
character_id: yexi
display_name: 夜希
manifest: lumina_lite/assets/characters/yexi/avatar.json
default_motion: idle
```

默认空闲状态是：

```text
lumina_lite/assets/characters/yexi/idle/
```

这组 `idle` 来自动作视频抽帧，当前主线统一按 `8fps` 接入，并通过视频抽帧后处理把帧高降到 `720px`。

## 目录标准

每个人物一个目录：

```text
lumina_lite/assets/characters/<character_id>/
  avatar.json
  idle/
    frame_0000.png
    frame_0001.png
  wave/
    frame_0000.png
    frame_0001.png
  previews/
```

`avatar.json` 是运行时唯一入口。运行时不会扫描散落图片，也不会靠文件名猜人物。

## manifest 标准

最小结构：

```json
{
  "character_id": "yexi",
  "display_name": "夜希",
  "default_motion": "idle",
  "fallback_image": "",
  "motions": {
    "idle": {
      "path": "idle",
      "fps": 8,
      "loop": true,
      "anchor": {
        "x": 0.5,
        "y": 1.0,
        "space": "frame"
      }
    }
  }
}
```

当前视频抽帧主线使用 `source` layout，所以动作帧默认用 `frame` 底部中心锚点。不要改回 alpha bbox 居中。

## 启动加载顺序

启动时按配置读取：

```text
config/lumina-lite.toml -> [companion].character_id
```

解析顺序：

1. 先找 `assets/characters/<character_id>/avatar.json`。
2. 找不到时回退到 `yexi`。
3. 再找不到时回退到 `default`。
4. 仍找不到则报错。

## 用户切换人物

设置页 `Character` tab 会扫描：

```text
lumina_lite/assets/characters/*/avatar.json
```

用户选择后保存到：

```text
config/lumina-lite.toml
```

当前切换保存后立即生效。配置服务会更新同一个聊天 runtime 的 `character_id`，重新加载并校验 manifest，然后通过现有事件总线把默认动作同步到两个窗口。

## 新增人物通过标准

新增一个人物时，做到下面几点才算接入完成：

1. 新建 `assets/characters/<character_id>/avatar.json`。
2. 至少提供 `idle` motion。
3. `idle` 使用稳定 source-layout 帧，锚点为 `{"x": 0.5, "y": 1.0, "space": "frame"}`。
4. 设置页能列出这个人物。
5. 保存配置后，透明角色窗口立即显示该人物默认 idle。
6. 文本聊天不受影响。
