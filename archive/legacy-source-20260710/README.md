# Legacy source archive (2026-07-10)

这些文件已由 Lumina Lite 当前架构中的统一 AI connection、设置界面和 OpenAI-compatible provider 取代。
它们仅按项目“不直接删除文件”的规则保留，不属于 Python 包、运行时导入、测试或打包输入，也不提供兼容入口。

- `lumina_lite/config/llm_presets.py` → `lumina_lite/config/ai_connections.py`
- `lumina_lite/desktop/widgets/llm_config_dialog.py` → `lumina_lite/desktop/widgets/ai_connections_dialog.py` 与设置页
- `lumina_lite/providers/llm/pollinations.py` → `lumina_lite/providers/llm/openai_compatible.py`
