# Lumina Lite

Lumina Lite 的新目标是一个轻量、本地优先、便于打包的桌面 AI 伴侣。

当前重构方向已经从 `Electron + React + Live2D + FastAPI + PostgreSQL` 收束为：

```text
Python 本地原生桌面应用
  + 透明角色窗口
  + 完整聊天控制台
  + CompanionRuntime
  + 图片帧角色基座
  + Markdown 记忆真源
  + 可选 STT/TTS/Vision worker
```

默认人物形象已经接入夜希，后续新增人物继续走图片帧 manifest，不恢复 Live2D 主链路。

## 当前状态

已落地的新基座：

- `lumina_lite/`：Python 原生应用基座。
- `CompanionRuntime`：伴侣行为唯一入口。
- `AvatarWindow`：透明角色窗口基座。
- `avatar registry`：扫描 `assets/characters/*/avatar.json`，支持用户切换人物形象。
- `ControlWindow`：聊天控制台基座。
- `MarkdownMemoryStore`：Markdown 记忆真源。
- `PollinationsLLMProvider`：OpenAI-compatible 远程 LLM provider。
- `none` STT/TTS/Vision provider：可选能力关闭时的正式降级边界。
- `edge` TTS provider：在线 Edge TTS，默认语音输出。
- `sapi` TTS provider：Windows 自带语音能力，作为备用方案。
- `sensevoice` STT provider：麦克风采集、VAD 分句和 SenseVoice 离线转写。
- `scripts/build_lite.ps1`：PyInstaller 打包入口。

旧 Electron/React/FastAPI/PostgreSQL/Live2D 主线已经从默认产品代码中删除。后续只在 [docs/companion-runtime-refactor.md](docs/companion-runtime-refactor.md) 中保留历史迁移边界说明。

## 新目录

```text
lumina_lite/
  main.py
  desktop/      PySide6 桌面窗口、托盘、设置和记忆面板
  companion/    CompanionRuntime、TurnService、事件
  avatar/       图片帧角色基座
  memory/       Markdown 记忆、索引、检索
  providers/    LLM/STT/TTS/Vision provider
  config/       lite 配置加载和写入
  packaging/    PyInstaller spec

config/
  lumina-lite.example.toml

scripts/
  setup_lite_env.ps1
  start_lite.ps1
  build_lite.ps1
```

## 安装 Lite 环境

依赖安装在项目内 `.venv-lite`，pip 缓存在 `.pip-cache`，避免占用 C 盘作为主要工作目录。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_lite_env.ps1
```

## 配置 LLM

默认 provider 是 Pollinations，走原来的免 key 匿名接口：

```text
https://text.pollinations.ai/openai
```

默认模型是 `openai-fast`，不填 key 也能直接发送文本消息。

如果你要切到带 key 的兼容接口，可以用环境变量提供 key：

```powershell
$env:LUMINA_LITE_LLM_API_KEY="your_api_key_here"
```

也可以复制并编辑：

```powershell
Copy-Item config\lumina-lite.example.toml config\lumina-lite.toml
```

## 语音输出

默认使用 `edge`。这会调用 Edge TTS 在线合成，默认音色是 `zh-CN-XiaoxiaoNeural`，质量比 Windows SAPI 更自然，但需要网络。

Windows SAPI 仍可在设置里选择为 `sapi`，它不需要网络，但声音比较像系统朗读。

当前语音播放是同步的，但运行在后台对话线程里，不会卡住 Qt 主界面。后续如果迁入更重的 TTS，再放入独立 worker。

## 语音输入

默认 STT provider 是 `sensevoice`。麦克风按钮会启动本机麦克风采集，VAD 检测到一句话结束后交给 SenseVoice 转写，转写文本会走同一个 `CompanionRuntime` 聊天入口。

首次使用时如果缺少模型，SenseVoice 模型会下载到项目目录下：

```text
data/models/sense-voice/
```

依赖由 Lite 环境脚本安装，pip 缓存仍放在项目 `.pip-cache`：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_lite_env.ps1
```

如果麦克风不是系统默认设备，可以在设置页 `Voice` 里填写设备名；留空时使用系统默认麦克风。

## 人物形象

当前默认人物是夜希：

```text
lumina_lite/assets/characters/yexi/avatar.json
lumina_lite/assets/characters/yexi/idle/
```

用户可以在设置页 `Character` tab 切换人物，保存后重启生效。新增人物时，把人物目录放到：

```text
lumina_lite/assets/characters/<character_id>/
```

并提供 `avatar.json`。详细规则见 [docs/avatar-character-switching.md](docs/avatar-character-switching.md)。

## 启动

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_lite.ps1
```

兼容入口也已切到 Lite：

```powershell
.\start_lumina.ps1
.\start_lumina.bat
npm start
```

这些入口不再启动 PostgreSQL、FastAPI、Electron、Vite。

开发 smoke test：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\.venv-lite\Scripts\python.exe -m lumina_lite.main
```

## 测试

```powershell
python -m compileall -q lumina_lite
python -m pytest tests\test_lumina_lite_runtime.py -q
```

## 打包

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_lite.ps1
```

兼容构建入口也已切到 Lite：

```powershell
.\build_release.ps1
npm run build
```

输出：

```text
dist_lite/LuminaLite/LuminaLite.exe
```

打包产物 smoke test：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\dist_lite\LuminaLite\LuminaLite.exe
```

## 重构原则

- 一个 CompanionRuntime，不做两套聊天流程。
- 两个窗口共享同一套 runtime。
- Markdown 文件是长期记忆唯一真源。
- 索引和缓存可以删除重建，不能成为真源。
- 图片帧角色基座替代 Live2D 主链路。
- STT、TTS、Vision 都是可选能力。
- 没有语音和视觉能力时，文本聊天仍可用。
- 迁移完成后删除旧架构，不保留兼容层。
