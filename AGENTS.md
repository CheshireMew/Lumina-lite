# Repository Guidelines

## 项目结构与模块组织

当前主线是 Lumina Lite：

- `lumina_lite/`：Python + PySide6 本地原生桌面应用。
- `lumina_lite/desktop/`：透明角色窗口、聊天控制台、托盘、设置和记忆面板。
- `lumina_lite/companion/`：`CompanionRuntime`、对话回合、上下文和事件。
- `lumina_lite/avatar/`：图片帧角色基座和 manifest。
- `lumina_lite/memory/`：Markdown 记忆真源、轻量索引和读写服务。
- `lumina_lite/providers/`：LLM、STT、TTS provider。
- `config/lumina-lite.example.toml`：Lite 配置示例。
- `scripts/`：Lite 环境、启动和打包脚本。
- `tests/`：Lite 测试。

旧 Electron、React、FastAPI、PostgreSQL、Live2D 主线已经删除，不要恢复兼容入口。

## 构建、测试与开发命令

- `powershell -ExecutionPolicy Bypass -File scripts/setup_lite_env.ps1`：安装 Lite 运行和打包依赖到 `.venv-lite`。
- `powershell -ExecutionPolicy Bypass -File scripts/start_lite.ps1`：启动 Lite 应用。
- `.\start_lumina.ps1`：兼容启动入口，实际转到 Lite。
- `python -m compileall -q lumina_lite`：Python 编译检查。
- `python -m pytest tests/test_lumina_lite_runtime.py -q`：运行 Lite 测试。
- `npm run lint`：等价于 Lite 编译检查。
- `npm test`：等价于 Lite 测试。
- `npm run build` 或 `powershell -ExecutionPolicy Bypass -File scripts/build_lite.ps1`：PyInstaller 打包。

## 编码风格与命名约定

遵循 `.editorconfig`：默认 4 空格缩进，`*.json`/`*.yml`/`*.md` 使用 2 空格，换行符为 LF。

Python 模块与函数使用 `snake_case`，类使用 `PascalCase`。配置项集中放在 `config/` 或 `lumina_lite/config/`，不要散落到 UI 或 provider 内。

## 测试指南

提交前至少运行：

```powershell
python -m compileall -q lumina_lite
python -m pytest tests/test_lumina_lite_runtime.py -q
```

涉及窗口、打包或资源路径时，还要运行：

```powershell
$env:QT_QPA_PLATFORM="offscreen"
$env:LUMINA_LITE_SMOKE_MS="300"
.\.venv-lite\Scripts\python.exe -m lumina_lite.main
npm run build
```

## 架构原则

- 一个 `CompanionRuntime`，不要新增第二套聊天入口。
- 两个窗口共享同一个 runtime。
- Markdown 文件是长期记忆唯一真源。
- 图片帧角色基座替代旧形象运行时。
- Agent 级任务执行能力必须进入同一个 `CompanionRuntime`，不要新增第二套聊天或任务入口。
- 默认是普通聊天模式；只有用户明确开启 Agent 模式时，才允许判断并执行本地操作。
- Agent 模式必须有授权文件夹；Agent 只能修改授权文件夹内的内容，不能修改文件夹外的路径。
- STT、TTS 是可选 provider；关闭时文本聊天和 Agent 任务必须可用。
- 内置 Pollinations 的唯一用途是提供免费、匿名、无需 API Key 的默认聊天能力。不得把它迁移到要求密钥、登录、额度或付费的接口；如果 Pollinations 不再支持匿名无密钥调用，应明确判定该内置方案不可用并寻找仍可匿名使用的 Pollinations 入口，不能静默改成需要密钥的版本。
- 不做 Vision、embedding 或向量库主线。
- 打包产物必须来自 `scripts/build_lite.ps1`。
- 不恢复旧前端、旧后端、旧数据库、旧动态资源运行时。

## 夜希图片抠图

处理夜希绿幕立绘或动作帧时，先阅读 `docs/yexi_cutout_pipeline.md`。`scripts/yexi_split_combined_motion_video.py` 负责把多个动作合成的透明 MOV 按黑帧或透明空帧分隔拆成单个动作视频；`scripts/yexi_extract_video_motion.py` 只负责抽取原始 PNG 帧，不负责抠图，默认按 `8fps` 抽帧；透明视频自带 alpha 时，抽帧后用 `scripts/yexi_postprocess_video_frames.py` 清理 `0 < alpha <= 8` 的整画布低 alpha 浮尘，并修复由黑底或预乘 alpha 导出的半透明暗边，默认不改尺寸，只有明确需要降低运行时画布尺寸时才传 `--target-height 720`；正式动作帧入库前用 `scripts/yexi_compress_avatar_frames.py` 转成 WebP，减少磁盘和打包体积，避免保留同帧 PNG+WebP 双份资源；`scripts/yexi_green_screen_cutout.py` 是绿幕/绿底抠图入口，直接从 `--green-source` 绿幕图生成连续 alpha，并做前景反推、手指/皮肤混绿清理、`0.42px` 轻 feather、头发细丝保护。当前通过标准是：第一次抠绿色时就保留干净边缘，头发细丝优先不断裂，允许少量暗绿/蓝绿作为发丝颜色，只轻压明显凸出的绿色。不要把 `protected_v2` / `protected_v3` 这类全局反混合试验版当作推荐流程。

## 安全与配置提示

不要提交真实 API Key。远程 LLM key 推荐通过 `LUMINA_LITE_LLM_API_KEY` 注入，或写入本地未跟踪的 `config/lumina-lite.toml`。

下载、安装和构建缓存优先放在项目目录下，例如 `.venv-lite`、`.pip-cache`、`.pyinstaller-cache`。
