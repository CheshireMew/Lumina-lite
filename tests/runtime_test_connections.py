from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


def test_connection_view_model_preserves_a_saved_custom_chat_profile_when_other_routing_changes() -> None:
    from lumina_lite.desktop.connection_view_model import ConnectionViewModel

    snapshot = {
        "chatProfileId": "profile:deepseek",
        "executionProfileId": "",
        "cliId": "lumina_cli",
        "authMode": "api",
        "permissionMode": "plan",
        "profiles": [
            {
                "profile_id": "profile:deepseek",
                "name": "DeepSeek",
                "chat_supported": True,
                "supported_cli_ids": ["lumina_cli"],
            }
        ],
        "definitions": [],
        "clis": [
            {
                "cli_id": "lumina_cli",
                "name": "Lumina CLI",
                "installed": True,
                "probing": False,
                "auth_modes": ["api"],
                "permission_modes": ["plan"],
            }
        ],
        "connectionItems": [],
    }
    view_model = ConnectionViewModel(
        snapshot=lambda: snapshot,
        translate=lambda key: key,
    )

    assert view_model.state["chatProfileId"] == "profile:deepseek"
    assert any(
        choice["value"] == "profile:deepseek"
        for choice in view_model.state["chatChoices"]
    )

    view_model.update_routing({"auth_mode": "api"})

    assert view_model.routing_patch()["ai"]["chat_profile_id"] == "profile:deepseek"


def test_ollama_preset_discovers_models_and_reuses_real_chat_probe() -> None:
    from lumina_lite.config.ai_connections import (
        get_provider_definition,
        resolve_chat_connection,
    )
    from lumina_lite.connection_verification import test_openai_chat_connection
    from lumina_lite.config.models import AiSection, ModelProviderProfile
    from lumina_lite.config.ollama import discover_ollama_models

    envelope = _valid_conversation_envelope()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            assert self.path == "/api/tags"
            payload = json.dumps(
                {"models": [{"name": "qwen3:8b"}, {"model": "gemma3:4b"}]}
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            assert self.path == "/v1/chat/completions"
            size = int(self.headers.get("Content-Length") or 0)
            request = json.loads(self.rfile.read(size).decode("utf-8"))
            assert request["model"] == "qwen3:8b"
            assert request["stream"] is False
            payload = json.dumps(
                {
                    "choices": [
                        {"message": {"role": "assistant", "content": envelope}}
                    ]
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _format: str, *args: object) -> None:
            del args

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        endpoint = f"http://127.0.0.1:{port}/v1/chat/completions"
        discovered = discover_ollama_models(endpoint)
        assert discovered == {
            "ok": True,
            "endpoint": f"http://127.0.0.1:{port}/api/tags",
            "models": ["qwen3:8b", "gemma3:4b"],
            "reason": "",
        }
        definition = get_provider_definition("ollama")
        assert definition is not None
        assert definition.chat_requires_api_key is False
        profile = ModelProviderProfile(
            profile_id="ollama-local",
            name="Ollama local",
            provider_id="ollama",
            chat_endpoint=endpoint,
            chat_model="qwen3:8b",
        )
        connection = resolve_chat_connection(
            AiSection(chat_profile_id=profile.profile_id, profiles=(profile,)),
            environment={},
        )
        assert connection.available is True
        assert connection.api_key == ""
        result = test_openai_chat_connection(
            connection=connection,
            timeout_seconds=2,
        )
        assert result.ok is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _valid_conversation_envelope() -> str:
    return json.dumps(
        {
            "route": "conversation",
            "dialogue_act": "respond",
            "user_need": "connection",
            "response_mode": "engage",
            "speech": "你好，我在这里。",
            "affect": "neutral",
            "grounding": {
                "claims": [],
                "uncertain_points": [],
            },
            "task": None,
            "task_control": None,
            "memory_intent": None,
        },
        ensure_ascii=False,
    )


def test_chat_verification_fingerprint_tracks_the_effective_connection_without_leaking_secret() -> None:
    from dataclasses import replace

    from lumina_lite.config.ai_connections import resolve_chat_connection
    from lumina_lite.config.connection_fingerprint import chat_connection_fingerprint
    from lumina_lite.config.models import AiSection, ModelProviderProfile

    secret = "sk-private-connection-verification-secret"
    profile = ModelProviderProfile(
        profile_id="verified-profile",
        name="Verified",
        api_key=secret,
        chat_endpoint="https://example.test/v1/chat/completions",
        chat_model="model-a",
    )
    ai = AiSection(
        chat_profile_id=profile.profile_id,
        profiles=(profile,),
    )

    fingerprint = chat_connection_fingerprint(
        resolve_chat_connection(ai, environment={})
    )
    verified = replace(
        ai,
        chat_verified_fingerprint=fingerprint,
        chat_verification_revision=7,
    )

    assert fingerprint.startswith("sha256:")
    assert len(fingerprint) == 71
    assert secret not in fingerprint
    assert verified.chat_verified_fingerprint == chat_connection_fingerprint(
        resolve_chat_connection(verified, environment={})
    )
    assert chat_connection_fingerprint(
        resolve_chat_connection(
            replace(
                verified,
                profiles=(replace(profile, chat_model="model-b"),),
            ),
            environment={},
        )
    ) != fingerprint
    assert chat_connection_fingerprint(
        resolve_chat_connection(
            replace(
                verified,
                profiles=(replace(profile, api_key="different-secret"),),
            ),
            environment={},
        )
    ) != fingerprint


def test_chat_verification_metadata_round_trips_in_runtime_config(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.models import AiSection, AppConfig
    from lumina_lite.config.writer import save_config

    fingerprint = "sha256:" + ("a" * 64)
    config = AppConfig(
        ai=AiSection(
            chat_profile_id="builtin:echo",
            chat_verified_fingerprint=fingerprint,
            chat_verification_revision=3,
        )
    )
    path = tmp_path / "lumina-lite.toml"

    save_config(config, path=path, application_root_path=tmp_path)
    loaded = load_config(path)

    assert loaded.ai.chat_verified_fingerprint == fingerprint
    assert loaded.ai.chat_verification_revision == 3


def test_model_credentials_are_resolved_once_and_bound_to_one_profile(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.ai_connections import (
        LLM_API_KEY_ENV,
        LLM_API_KEY_PROFILE_ENV,
        resolve_chat_connection,
        resolve_cli_provider_config,
    )
    from lumina_lite.config.models import AiSection, AppConfig, ModelProviderProfile
    from lumina_lite.providers.registry import ProviderRegistry

    first = ModelProviderProfile(
        profile_id="profile-first",
        name="First",
        chat_endpoint="https://first.example/v1/chat/completions",
        chat_model="first-model",
        openai_base_url="https://first.example/v1",
        execution_model="first-execution-model",
    )
    second = ModelProviderProfile(
        profile_id="profile-second",
        name="Second",
        api_key="second-profile-key",
        chat_endpoint="https://second.example/v1/chat/completions",
        chat_model="second-model",
    )
    environment = {
        LLM_API_KEY_ENV: "profile-first-environment-key",
        LLM_API_KEY_PROFILE_ENV: first.profile_id,
        "LUMINA_LITE_ALLOW_TEST_PROVIDER": "1",
    }
    ai = AiSection(
        chat_profile_id=first.profile_id,
        execution_profile_id=first.profile_id,
        profiles=(first, second),
    )

    resolved_first = resolve_chat_connection(ai, environment=environment)
    resolved_second = resolve_chat_connection(
        ai,
        second.profile_id,
        environment=environment,
    )
    unresolved_without_binding = resolve_chat_connection(
        ai,
        environment={LLM_API_KEY_ENV: "must-not-leak"},
    )
    registry = ProviderRegistry(
        AppConfig(ai=ai),
        environment=environment,
    )
    cli_config = resolve_cli_provider_config(
        ai,
        "lumina_cli",
        "api",
        environment=environment,
    )

    assert resolved_first.api_key == "profile-first-environment-key"
    assert resolved_first.credential_source == "environment"
    assert resolved_second.api_key == "second-profile-key"
    assert resolved_second.credential_source == "profile"
    assert unresolved_without_binding.api_key == ""
    assert cli_config.api_key == resolved_first.api_key
    assert registry.chat_connection == resolved_first
    assert registry.llm.api_key == resolved_first.api_key


def test_chat_resolution_requires_a_complete_http_url_but_allows_keyless_custom_hosts() -> None:
    from lumina_lite.config.ai_connections import resolve_chat_connection
    from lumina_lite.config.models import AiSection, ModelProviderProfile

    invalid = ModelProviderProfile(
        profile_id="invalid-url",
        name="Invalid URL",
        provider_id="custom",
        chat_endpoint="https://",
        chat_model="local-model",
    )
    local = ModelProviderProfile(
        profile_id="local-keyless",
        name="Local keyless service",
        provider_id="custom",
        chat_endpoint="http://127.0.0.1:11434/v1/chat/completions",
        chat_model="local-model",
    )
    keyed = ModelProviderProfile(
        profile_id="deepseek-without-key",
        name="DeepSeek",
        provider_id="deepseek",
        chat_endpoint="https://api.deepseek.com/chat/completions",
        chat_model="deepseek-chat",
    )
    ai = AiSection(
        chat_profile_id=invalid.profile_id,
        profiles=(invalid, local, keyed),
    )

    malformed = resolve_chat_connection(ai)
    self_hosted = resolve_chat_connection(ai, local.profile_id)
    missing_key = resolve_chat_connection(ai, keyed.profile_id)

    assert malformed.available is False
    assert malformed.reason_code == "invalid_endpoint"
    assert self_hosted.available is True
    assert self_hosted.api_key == ""
    assert self_hosted.credential_source == "none"
    assert missing_key.available is False
    assert missing_key.reason_code == "missing_api_key"


def test_builtin_provider_templates_use_current_supported_model_ids() -> None:
    from lumina_lite.config.ai_connections import get_provider_definition

    expected = {
        "anthropic": {
            "execution_api": "anthropic-messages",
            "execution_model": "claude-sonnet-5",
            "heavy_model": "claude-opus-5",
            "balanced_model": "claude-sonnet-5",
            "light_model": "claude-haiku-4-5",
            "subagent_model": "claude-haiku-4-5",
        },
        "dashscope": {
            "execution_api": "anthropic-messages",
            "execution_model": "qwen3.7-plus",
            "heavy_model": "qwen3.7-plus",
            "balanced_model": "qwen3.7-plus",
            "light_model": "qwen3.7-plus",
            "subagent_model": "qwen3.7-plus",
        },
        "tencent": {
            "execution_api": "anthropic-messages",
            "execution_model": "tc-code-latest",
            "heavy_model": "tc-code-latest",
            "balanced_model": "tc-code-latest",
            "light_model": "tc-code-latest",
            "subagent_model": "tc-code-latest",
        },
        "moonshot": {
            "chat_model": "kimi-k3",
            "execution_model": "kimi-k3",
            "anthropic_base_url": "https://api.moonshot.cn/anthropic",
            "openai_base_url": "https://api.moonshot.cn/v1",
        },
        "siliconflow": {
            "chat_model": "deepseek-ai/DeepSeek-V3.2",
            "execution_model": "deepseek-ai/DeepSeek-V3.2",
        },
        "openrouter": {
            "chat_model": "deepseek/deepseek-v4-flash",
            "execution_api": "openai-responses",
            "execution_model": "openai/gpt-5.4",
        },
    }
    for provider_id, fields in expected.items():
        definition = get_provider_definition(provider_id)
        assert definition is not None
        assert {
            field_name: getattr(definition, field_name)
            for field_name in fields
        } == fields


def test_execution_resolution_validates_lumina_and_external_cli_urls_at_one_boundary() -> None:
    from lumina_lite.config.ai_connections import (
        resolve_cli_connection,
        resolve_cli_provider_config,
    )
    from lumina_lite.config.models import AiSection, CliProviderConfig, ModelProviderProfile

    profiles = (
        ModelProviderProfile(
            profile_id="invalid-openai",
            name="Invalid OpenAI-compatible endpoint",
            provider_id="custom",
            api_key="test-key",
            openai_base_url="https://",
            execution_model="execution-model",
        ),
        ModelProviderProfile(
            profile_id="invalid-anthropic",
            name="Invalid Anthropic-compatible endpoint",
            provider_id="custom",
            api_key="test-key",
            anthropic_base_url="http:///missing-host",
            execution_model="execution-model",
        ),
        ModelProviderProfile(
            profile_id="invalid-xai",
            name="Invalid xAI endpoint",
            provider_id="xai",
            api_key="test-key",
            openai_base_url="https://",
            execution_model="grok-model",
        ),
    )
    cases = (
        ("lumina_cli", profiles[0]),
        ("codex_cli", profiles[0]),
        ("claude_code", profiles[1]),
        ("grok_build", profiles[2]),
    )

    for cli_id, profile in cases:
        ai = AiSection(
            execution_profile_id=profile.profile_id,
            profiles=profiles,
        )
        resolved = resolve_cli_connection(ai, cli_id, "api")

        assert resolved.available is False
        assert resolved.reason_code == "invalid_endpoint"
        assert resolved.profile_id == profile.profile_id
        assert resolved.config.base_url
        assert resolve_cli_provider_config(ai, cli_id, "api") == CliProviderConfig()


def test_execution_resolution_exposes_account_support_and_api_credential_source() -> None:
    from lumina_lite.config.ai_connections import (
        LLM_API_KEY_ENV,
        LLM_API_KEY_PROFILE_ENV,
        resolve_cli_connection,
    )
    from lumina_lite.config.models import AiSection, ModelProviderProfile

    profile = ModelProviderProfile(
        profile_id="execution-profile",
        name="Execution profile",
        provider_id="custom",
        openai_base_url="https://agent.example/v1",
        execution_model="agent-model",
    )
    ai = AiSection(
        execution_profile_id=profile.profile_id,
        profiles=(profile,),
    )

    account = resolve_cli_connection(ai, "codex_cli", "account")
    unsupported_account = resolve_cli_connection(ai, "lumina_cli", "account")
    missing_key = resolve_cli_connection(ai, "lumina_cli", "api")
    configured = resolve_cli_connection(
        ai,
        "lumina_cli",
        "api",
        environment={
            LLM_API_KEY_PROFILE_ENV: profile.profile_id,
            LLM_API_KEY_ENV: "environment-key",
        },
    )

    assert account.available is True
    assert account.auth_mode == "account"
    assert unsupported_account.available is False
    assert unsupported_account.reason_code == "unsupported_auth_mode"
    assert missing_key.available is False
    assert missing_key.reason_code == "missing_api_key"
    assert configured.available is True
    assert configured.credential_source == "environment"
    assert configured.config.api_key == "environment-key"


def test_execution_profiles_are_matched_to_each_cli_wire_protocol() -> None:
    from lumina_lite.config.ai_connections import resolve_cli_connection
    from lumina_lite.config.models import AiSection, ModelProviderProfile

    completions = ModelProviderProfile(
        profile_id="completions",
        name="OpenAI Chat Completions",
        provider_id="custom",
        api_key="test-key",
        openai_base_url="https://completions.example/v1",
        execution_api="openai-completions",
        execution_model="completion-model",
    )
    responses = ModelProviderProfile(
        profile_id="responses",
        name="OpenAI Responses",
        provider_id="custom",
        api_key="test-key",
        openai_base_url="https://responses.example/v1",
        execution_api="openai-responses",
        execution_model="response-model",
    )
    anthropic = ModelProviderProfile(
        profile_id="anthropic",
        name="Anthropic Messages",
        provider_id="custom",
        api_key="test-key",
        anthropic_base_url="https://anthropic.example",
        execution_api="anthropic-messages",
        execution_model="claude-model",
    )
    xai_completions = ModelProviderProfile(
        profile_id="xai-completions",
        name="xAI Chat Completions",
        provider_id="xai",
        api_key="test-key",
        openai_base_url="https://api.x.ai/v1",
        execution_api="openai-completions",
        execution_model="grok-model",
    )
    xai_responses = ModelProviderProfile(
        profile_id="xai-responses",
        name="xAI Responses",
        provider_id="xai",
        api_key="test-key",
        openai_base_url="https://api.x.ai/v1",
        execution_api="openai-responses",
        execution_model="grok-model",
    )

    def resolve(profile: ModelProviderProfile, cli_id: str):
        return resolve_cli_connection(
            AiSection(
                execution_profile_id=profile.profile_id,
                profiles=(profile,),
            ),
            cli_id,
            "api",
        )

    lumina_completions = resolve(completions, "lumina_cli")
    codex_completions = resolve(completions, "codex_cli")
    codex_responses = resolve(responses, "codex_cli")
    lumina_responses = resolve(responses, "lumina_cli")
    claude_messages = resolve(anthropic, "claude_code")
    lumina_messages = resolve(anthropic, "lumina_cli")
    grok_completions = resolve(xai_completions, "grok_build")
    grok_responses = resolve(xai_responses, "grok_build")

    assert lumina_completions.available is True
    assert lumina_completions.config.api == "openai-completions"
    assert codex_completions.available is False
    assert codex_completions.reason_code == "incompatible_profile"
    assert codex_responses.available is True
    assert codex_responses.config.api == "openai-responses"
    assert lumina_responses.available is True
    assert lumina_responses.config.api == "openai-responses"
    assert claude_messages.available is True
    assert claude_messages.config.api == "anthropic-messages"
    assert lumina_messages.available is True
    assert lumina_messages.config.api == "anthropic-messages"
    assert lumina_messages.config.base_url == "https://anthropic.example"
    assert grok_completions.available is False
    assert grok_completions.reason_code == "incompatible_profile"
    assert grok_responses.available is True
    assert grok_responses.config.api == "openai-responses"


def test_fresh_config_has_no_chat_connection_and_does_not_consume_an_environment_key() -> None:
    from lumina_lite.config.ai_connections import (
        LLM_API_KEY_ENV,
        LLM_API_KEY_PROFILE_ENV,
        resolve_chat_connection,
    )
    from lumina_lite.config.models import AiSection, AppConfig
    from lumina_lite.providers.registry import ProviderRegistry
    environment = {
        LLM_API_KEY_ENV: "must-not-be-consumed-without-a-selected-profile",
        LLM_API_KEY_PROFILE_ENV: "profile_that_does_not_exist",
    }
    connection = resolve_chat_connection(AiSection(), environment=environment)
    registry = ProviderRegistry(AppConfig(), environment=environment)

    assert connection.profile_id == ""
    assert connection.available is False
    assert connection.reason_code == "not_configured"
    assert connection.api_key == ""
    assert connection.credential_source == "none"
    status = registry.capability_status()["llm"]
    assert status["provider"] == "unavailable"
    assert status["configured_provider"] == ""
    assert status["available"] is False
    assert status["reason_code"] == "not_configured"


def test_connection_probe_rejects_incomplete_http_endpoint_before_provider_start() -> None:
    from lumina_lite.config.ai_connections import ResolvedChatConnection
    from lumina_lite.connection_verification import test_openai_chat_connection

    result = test_openai_chat_connection(
        connection=ResolvedChatConnection(
            profile_id="profile-malformed",
            endpoint="https://",
            model="model",
            available=True,
        )
    )

    assert result.ok is False
    assert result.reason_code == "invalid_endpoint"


def test_connection_probe_uses_the_resolved_provider_and_real_role_harness_shape(
    monkeypatch,
) -> None:
    from lumina_lite.config.ai_connections import resolve_chat_connection
    from lumina_lite.connection_verification import test_openai_chat_connection
    from lumina_lite.config.models import AiSection, ModelProviderProfile
    from lumina_lite.providers.llm.openai_compatible import OpenAICompatibleLLMProvider

    profile = ModelProviderProfile(
        profile_id="profile-probe",
        name="Probe",
        api_key="probe-key",
        chat_endpoint="https://probe.example/v1/chat/completions",
        chat_model="probe-model",
        context_window_tokens=16_384,
        max_output_tokens=2_048,
    )
    connection = resolve_chat_connection(
        AiSection(chat_profile_id=profile.profile_id, profiles=(profile,))
    )
    seen: dict[str, object] = {}

    class ProbeProvider:
        def start(self) -> None:
            seen["started"] = True

        def generate_reply(self, context, pack) -> str:
            seen["context"] = context
            seen["pack"] = pack
            return _valid_conversation_envelope()

    def from_connection(resolved, *, timeout: float):
        seen["connection"] = resolved
        seen["timeout"] = timeout
        return ProbeProvider()

    monkeypatch.setattr(
        OpenAICompatibleLLMProvider,
        "from_connection",
        from_connection,
    )

    result = test_openai_chat_connection(
        connection=connection,
        timeout_seconds=17.0,
    )

    pack = seen["pack"]
    assert result.ok is True
    assert seen["connection"] is connection
    assert seen["timeout"] == 17.0
    assert seen["started"] is True
    assert pack.request_purpose == "conversation_turn"
    assert pack.input_token_estimate > 500
    assert connection.max_output_tokens == 2_048


def test_payment_required_is_presented_as_an_exhausted_service_quota() -> None:
    from lumina_lite.providers.llm.openai_compatible import _http_error

    error = _http_error(402, "API key budget too low")

    assert error.kind == "rate_limit"
    assert error.status_code == 402
    assert "budget too low" in error.detail


def test_recovered_config_is_archived_before_first_persistent_write(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.service import ConfigService

    config_path = tmp_path / "config" / "lumina-lite.toml"
    config_path.parent.mkdir(parents=True)
    damaged = b'[app\nname = "original damaged config"\n'
    config_path.write_bytes(damaged)
    service = ConfigService.load(config_path)

    assert service.config.config_recovery.recovered is True
    updated = service.update({"app": {"setup_completed": True}})

    archives = list((config_path.parent / "archive").glob("*.recovered"))
    assert len(archives) == 1
    assert archives[0].read_bytes() == damaged
    assert Path(updated.config_recovery.archive_path) == archives[0]
    assert config_path.read_bytes() != damaged

    service.update({"app": {"name": "After recovery"}})
    assert list((config_path.parent / "archive").glob("*.recovered")) == archives


def test_recovered_config_is_not_overwritten_when_archiving_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import lumina_lite.config.service as service_module
    from lumina_lite.config.service import ConfigService

    config_path = tmp_path / "lumina-lite.toml"
    damaged = b"[app\ninvalid"
    config_path.write_bytes(damaged)
    service = ConfigService.load(config_path)

    def fail_archive(_path):
        raise OSError("archive unavailable")

    monkeypatch.setattr(service_module, "archive_config", fail_archive)

    try:
        service.update({"app": {"setup_completed": True}})
    except OSError as exc:
        assert "archive unavailable" in str(exc)
    else:
        raise AssertionError("damaged config was overwritten without a recovery archive")
    assert config_path.read_bytes() == damaged


def test_recovered_config_write_failure_atomically_restores_the_source(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import lumina_lite.config.service as service_module
    from lumina_lite.config.service import ConfigService

    config_path = tmp_path / "lumina-lite.toml"
    damaged = b"[app\noriginal damaged bytes"
    config_path.write_bytes(damaged)
    service = ConfigService.load(config_path)
    recovery = service.config.config_recovery

    def fail_save(*_args, **_kwargs):
        raise OSError("new config unavailable")

    monkeypatch.setattr(service_module, "save_config", fail_save)

    with pytest.raises(OSError, match="new config unavailable"):
        service.update({"app": {"setup_completed": True}})

    assert service.config.config_recovery == recovery
    assert config_path.read_bytes() == damaged
    assert list((config_path.parent / "archive").glob("*.recovered")) == []


def test_oversized_config_recovers_and_moves_the_complete_source_before_repair(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.defaults import DEFAULT_CONFIG
    from lumina_lite.config.file_io import CONFIG_MAX_BYTES
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.service import ConfigService

    config_path = tmp_path / "lumina-lite.toml"
    oversized = (
        b'[app]\nname = "This value must never be parsed"\n#'
        + b"x" * CONFIG_MAX_BYTES
    )
    config_path.write_bytes(oversized)

    service = ConfigService.load(config_path)

    recovery = service.config.config_recovery
    assert service.config.app.name == DEFAULT_CONFIG["app"]["name"]
    assert recovery.recovered is True
    assert recovery.reason == "config_too_large"
    assert recovery.source_path == str(config_path.resolve())
    assert recovery.archive_path == ""

    updated = service.update({"app": {"setup_completed": True}})

    archive_path = Path(updated.config_recovery.archive_path)
    assert archive_path.is_file()
    assert archive_path.read_bytes() == oversized
    assert config_path.read_bytes() != oversized
    assert config_path.stat().st_size <= CONFIG_MAX_BYTES
    assert load_config(config_path).app.setup_completed is True


def test_oversized_hot_update_never_replaces_the_healthy_source(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import (
        MAX_SYSTEM_PROMPT_CHARACTERS,
        ConfigValueBoundaryError,
    )

    config_path = tmp_path / "lumina-lite.toml"
    original = b'[app]\nname = "Healthy source"\n'
    config_path.write_bytes(original)
    service = ConfigService.load(config_path)
    previous = service.config

    with pytest.raises(
        ConfigValueBoundaryError,
        match="companion.system_prompt.*131072 characters",
    ) as error:
        service.update(
            {
                "companion": {
                    "system_prompt": "x" * (MAX_SYSTEM_PROMPT_CHARACTERS + 1),
                }
            }
        )

    assert error.value.field == "companion.system_prompt"
    assert service.config == previous
    assert config_path.read_bytes() == original


def test_aggregate_generated_config_over_the_file_limit_keeps_the_healthy_source(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.file_io import (
        CONFIG_MAX_BYTES,
        ConfigFileTooLargeError,
    )
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import (
        MAX_AI_PROFILES,
        MAX_API_KEY_CHARACTERS,
    )

    config_path = tmp_path / "lumina-lite.toml"
    original = b'[app]\nname = "Healthy source"\n'
    config_path.write_bytes(original)
    service = ConfigService.load(config_path)
    previous = service.config
    profiles = [
        {
            "profile_id": f"aggregate-{index}",
            "name": f"Aggregate {index}",
            "api_key": "k" * MAX_API_KEY_CHARACTERS,
        }
        for index in range(MAX_AI_PROFILES)
    ]

    with pytest.raises(ConfigFileTooLargeError, match="exceeds.*byte limit"):
        service.update({"ai": {"profiles": profiles}})

    assert service.config == previous
    assert config_path.read_bytes() == original
    assert sum(len(profile["api_key"]) for profile in profiles) == CONFIG_MAX_BYTES


def test_portable_data_dir_remains_relative_after_save(tmp_path: Path) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.paths import AppPaths
    from lumina_lite.config.service import ConfigService

    root = tmp_path / "portable-app"
    config_path = root / "config" / "lumina-lite.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        '[app]\nname = "Lumina Lite"\ndata_dir = "./data"\n',
        encoding="utf-8",
    )
    paths = AppPaths.discover(
        "config/lumina-lite.toml",
        root=root,
        environment={},
    )
    loaded = load_config(paths=paths)
    service = ConfigService(
        config=loaded,
        path=paths.config_path,
        paths=paths,
    )

    service.update({"app": {"name": "Portable Lumina"}})

    text = config_path.read_text(encoding="utf-8")
    assert 'data_dir = "./data"' in text
    assert str(root.resolve()).replace("\\", "\\\\") not in text
    assert load_config(paths=paths).app.data_dir == (root / "data").resolve()


def test_persistent_config_rejects_every_internal_workspace_overlap(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from lumina_lite.config.models import (
        AgentSection,
        AppConfig,
        AppSection,
        MemorySection,
        ProvidersSection,
    )
    from lumina_lite.config.service import ConfigService

    data_dir = (tmp_path / "data").resolve()
    workspace = data_dir / "agent-workspace"
    memory = data_dir / "memory"
    stt_models = data_dir / "models" / "sense-voice"
    config_path = (tmp_path / "config" / "lumina-lite.toml").resolve()
    config = AppConfig(
        app=AppSection(data_dir=data_dir),
        agent=AgentSection(workspace_root=workspace),
        memory=MemorySection(path=memory),
        providers=ProvidersSection(stt_model_dir=str(stt_models)),
    )
    service = ConfigService(config=config, path=config_path)

    unsafe_workspaces = (
        data_dir,
        data_dir.parent,
        memory,
        memory / "nested",
        data_dir / "agent-cli",
        data_dir / "agent-cli" / "codex-home",
        data_dir / "tasks",
        data_dir / "audit",
        data_dir / "logs",
        data_dir / "diagnostics",
        stt_models,
        config_path.parent,
    )
    for unsafe in unsafe_workspaces:
        with pytest.raises(ValueError, match="must not overlap"):
            service.prepare_update(
                {"agent": {"workspace_root": str(unsafe)}}
            )

    with pytest.raises(ValueError, match="memory directory"):
        service.prepare_update({"memory": {"path": str(workspace)}})

    invalid_direct_commit = replace(
        service.config,
        agent=replace(
            service.config.agent,
            workspace_root=service.config.memory.path,
        ),
    )
    with pytest.raises(ValueError, match="memory directory"):
        service.commit(invalid_direct_commit, persist=False)
    relative_direct_commit = replace(
        service.config,
        agent=replace(
            service.config.agent,
            workspace_root=Path("memory"),
        ),
    )
    with pytest.raises(ValueError, match="memory directory"):
        service.commit(relative_direct_commit, persist=False)

    safe = service.prepare_update(
        {"agent": {"workspace_root": str(data_dir / "another-workspace")}}
    )
    assert safe.agent.workspace_root == data_dir / "another-workspace"


def test_workspace_overlap_validation_resolves_symlinks(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.models import (
        AgentSection,
        AppConfig,
        AppSection,
        MemorySection,
    )
    from lumina_lite.config.service import ConfigService

    data_dir = tmp_path / "data"
    memory = data_dir / "memory"
    memory.mkdir(parents=True)
    workspace_link = tmp_path / "workspace-link"
    try:
        workspace_link.symlink_to(memory, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks are unavailable on this platform: {exc}")

    service = ConfigService(
        config=AppConfig(
            app=AppSection(data_dir=data_dir),
            agent=AgentSection(workspace_root=data_dir / "agent-workspace"),
            memory=MemorySection(path=memory),
        ),
        path=tmp_path / "config" / "lumina-lite.toml",
    )

    with pytest.raises(ValueError, match="memory directory"):
        service.prepare_update(
            {"agent": {"workspace_root": str(workspace_link)}}
        )


def test_loader_recovers_overlapping_workspace_to_a_safe_sibling(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.paths import (
        AppPaths,
        workspace_boundary_conflict,
    )

    config_path = tmp_path / "config" / "lumina-lite.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        "\n".join(
            (
                "[app]",
                'data_dir = "./data"',
                "",
                "[agent]",
                'workspace_root = "."',
            )
        ),
        encoding="utf-8",
    )
    paths = AppPaths.discover(
        config_path,
        root=tmp_path,
        environment={},
    )

    loaded = load_config(paths=paths)

    assert loaded.config_recovery.recovered is True
    assert "agent.workspace_root" in loaded.config_recovery.invalid_fields
    assert loaded.agent.workspace_root == (tmp_path / "data" / "agent-workspace").resolve()
    assert (
        workspace_boundary_conflict(
            loaded,
            config_path=paths.config_path,
        )
        is None
    )


def test_loader_moves_workspace_away_from_its_own_config_file(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.paths import (
        AppPaths,
        workspace_boundary_conflict,
    )

    data_dir = (tmp_path / "data").resolve()
    config_path = data_dir / "agent-workspace" / "lumina-lite.toml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        "\n".join(
            (
                "[app]",
                f'data_dir = "{data_dir.as_posix()}"',
                "",
                "[agent]",
                'workspace_root = "agent-workspace"',
            )
        ),
        encoding="utf-8",
    )
    paths = AppPaths.discover(
        config_path,
        root=tmp_path,
        environment={},
    )

    loaded = load_config(paths=paths)

    assert loaded.config_recovery.recovered is True
    assert loaded.agent.workspace_root == (data_dir / "agent-workspace-1").resolve()
    assert (
        workspace_boundary_conflict(
            loaded,
            config_path=config_path,
        )
        is None
    )


def test_config_path_environment_override_is_used_only_without_explicit_path(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from lumina_lite.config.paths import CONFIG_PATH_ENV, AppPaths
    from lumina_lite.config.service import ConfigService

    isolated = tmp_path / "smoke" / "lumina-lite.toml"
    isolated.parent.mkdir(parents=True)
    isolated.write_text(
        '[app]\nname = "Isolated Smoke"\ndata_dir = "./data"\n',
        encoding="utf-8",
    )
    explicit = tmp_path / "explicit.toml"
    explicit.write_text(
        '[app]\nname = "Explicit"\ndata_dir = "./data"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(CONFIG_PATH_ENV, str(isolated))

    loaded = ConfigService.load()
    explicit_paths = AppPaths.discover(
        explicit,
        environment={CONFIG_PATH_ENV: str(isolated)},
    )

    assert loaded.path == isolated.resolve()
    assert loaded.config.app.name == "Isolated Smoke"
    assert explicit_paths.config_path == explicit.resolve()


def test_loader_recovers_each_oversized_config_field_without_losing_valid_siblings(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.defaults import DEFAULT_CONFIG
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.value_boundaries import (
        MAX_API_KEY_CHARACTERS,
        MAX_PATH_CHARACTERS,
        MAX_SYSTEM_PROMPT_CHARACTERS,
    )

    config_path = tmp_path / "bounded-load.toml"
    config_path.write_text(
        "\n".join(
            (
                "[app]",
                'name = "Kept application name"',
                f'data_dir = "{"d" * (MAX_PATH_CHARACTERS + 1)}"',
                "setup_completed = true",
                "",
                "[companion]",
                'display_name = "Kept companion name"',
                f'system_prompt = "{"p" * (MAX_SYSTEM_PROMPT_CHARACTERS + 1)}"',
                "",
                "[[ai.profiles]]",
                'profile_id = "oversized-secret"',
                'name = "Oversized secret"',
                f'api_key = "{"k" * (MAX_API_KEY_CHARACTERS + 1)}"',
            )
        ),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.app.name == "Kept application name"
    assert loaded.app.setup_completed is True
    assert loaded.companion.display_name == "Kept companion name"
    assert loaded.companion.system_prompt == DEFAULT_CONFIG["companion"]["system_prompt"]
    assert loaded.ai.profiles == ()
    assert {
        "app.data_dir",
        "companion.system_prompt",
        "ai.profiles.0.api_key",
    } <= set(loaded.config_recovery.invalid_fields)
    assert loaded.config_recovery.reason == "invalid_fields"


def test_loader_rejects_oversized_profile_collections_before_visiting_entries(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.value_boundaries import MAX_AI_PROFILES

    config_path = tmp_path / "too-many-profiles.toml"
    blocks = [
        "\n".join(
            (
                "[[ai.profiles]]",
                f'profile_id = "profile-{index}"',
                f'name = "Profile {index}"',
                'unknown_field = "must not be visited"',
            )
        )
        for index in range(MAX_AI_PROFILES + 1)
    ]
    config_path.write_text("\n\n".join(blocks), encoding="utf-8")

    loaded = load_config(config_path)

    assert loaded.ai.profiles == ()
    assert loaded.config_recovery.invalid_fields == ("ai.profiles",)


def test_recovery_invalid_field_metadata_is_bounded(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.value_boundaries import MAX_RECOVERY_INVALID_FIELDS

    config_path = tmp_path / "many-invalid-fields.toml"
    config_path.write_text(
        "\n".join(
            f'unknown_{index} = "value"'
            for index in range(MAX_RECOVERY_INVALID_FIELDS + 50)
        ),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert len(loaded.config_recovery.invalid_fields) == MAX_RECOVERY_INVALID_FIELDS
    assert loaded.config_recovery.invalid_fields[-1] == "config.invalid_fields"


@pytest.mark.parametrize(
    ("patch", "field"),
    (
        (
            lambda limits: {
                "app": {
                    "name": "x" * (limits.MAX_ORDINARY_TEXT_CHARACTERS + 1),
                }
            },
            "app.name",
        ),
        (
            lambda limits: {
                "ai": {
                    "chat_profile_id": "x"
                    * (limits.MAX_IDENTIFIER_CHARACTERS + 1),
                }
            },
            "ai.chat_profile_id",
        ),
        (
            lambda limits: {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "bounded-model",
                            "name": "Bounded model",
                            "chat_model": "x"
                            * (limits.MAX_MODEL_NAME_CHARACTERS + 1),
                        }
                    ],
                }
            },
            "ai.profiles.0.chat_model",
        ),
        (
            lambda limits: {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "bounded-key",
                            "name": "Bounded key",
                            "api_key": "x" * (limits.MAX_API_KEY_CHARACTERS + 1),
                        }
                    ],
                }
            },
            "ai.profiles.0.api_key",
        ),
        (
            lambda limits: {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "bounded-url",
                            "name": "Bounded URL",
                            "chat_endpoint": "x"
                            * (limits.MAX_URL_CHARACTERS + 1),
                        }
                    ],
                }
            },
            "ai.profiles.0.chat_endpoint",
        ),
        (
            lambda limits: {
                "memory": {
                    "path": "x" * (limits.MAX_PATH_CHARACTERS + 1),
                }
            },
            "memory.path",
        ),
        (
            lambda limits: {
                "companion": {
                    "system_prompt": "x"
                    * (limits.MAX_SYSTEM_PROMPT_CHARACTERS + 1),
                }
            },
            "companion.system_prompt",
        ),
    ),
)
def test_hot_updates_reject_every_text_category_without_mutating_the_source(
    patch,
    field: str,
) -> None:
    import lumina_lite.config.value_boundaries as limits
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import ConfigValueBoundaryError

    service = ConfigService.in_memory(AppConfig())
    previous = service.config

    with pytest.raises(ConfigValueBoundaryError) as error:
        service.update(patch(limits), persist=False)

    assert error.value.field == field
    assert field in str(error.value)
    assert service.config == previous


def test_hot_update_profile_count_is_checked_before_entries_are_converted() -> None:
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import (
        MAX_AI_PROFILES,
        ConfigValueBoundaryError,
    )

    service = ConfigService.in_memory(AppConfig())
    previous = service.config

    with pytest.raises(ConfigValueBoundaryError) as error:
        service.update(
            {
                "ai": {
                    "profiles": [object()] * (MAX_AI_PROFILES + 1),
                }
            },
            persist=False,
        )

    assert error.value.field == "ai.profiles"
    assert service.config == previous


def test_loader_recovers_numeric_values_above_runtime_limits_per_field(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.defaults import DEFAULT_CONFIG
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.value_boundaries import (
        MAX_AGENT_COMMAND_TIMEOUT_SECONDS,
        MAX_CHAT_VERIFICATION_REVISION,
        MAX_CONTEXT_WINDOW_TOKENS,
        MAX_MIN_SPEECH_FRAMES,
        MAX_RECENT_TURN_LIMIT,
    )

    config_path = tmp_path / "oversized-numbers.toml"
    config_path.write_text(
        "\n".join(
            (
                "[app]",
                'name = "Valid sibling"',
                "",
                "[agent]",
                (
                    "command_timeout_seconds = "
                    f"{MAX_AGENT_COMMAND_TIMEOUT_SECONDS + 1}"
                ),
                "",
                "[memory]",
                f"recent_turn_limit = {MAX_RECENT_TURN_LIMIT + 1}",
                "",
                "[audio]",
                f"min_speech_frames = {MAX_MIN_SPEECH_FRAMES + 1}",
                "",
                "[ai]",
                (
                    "chat_verification_revision = "
                    f"{MAX_CHAT_VERIFICATION_REVISION + 1}"
                ),
                "",
                "[[ai.profiles]]",
                'profile_id = "oversized-context"',
                'name = "Oversized context"',
                f"context_window_tokens = {MAX_CONTEXT_WINDOW_TOKENS + 1}",
                "max_output_tokens = 2048",
            )
        ),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.app.name == "Valid sibling"
    assert (
        loaded.agent.command_timeout_seconds
        == DEFAULT_CONFIG["agent"]["command_timeout_seconds"]
    )
    assert loaded.memory.recent_turn_limit == DEFAULT_CONFIG["memory"]["recent_turn_limit"]
    assert loaded.audio.min_speech_frames == DEFAULT_CONFIG["audio"]["min_speech_frames"]
    assert (
        loaded.ai.chat_verification_revision
        == DEFAULT_CONFIG["ai"]["chat_verification_revision"]
    )
    assert loaded.ai.profiles == ()
    assert {
        "agent.command_timeout_seconds",
        "memory.recent_turn_limit",
        "audio.min_speech_frames",
        "ai.chat_verification_revision",
        "ai.profiles.0.context_window_tokens",
    } <= set(loaded.config_recovery.invalid_fields)


@pytest.mark.parametrize(
    ("patch", "field"),
    (
        (
            lambda limits: {
                "agent": {
                    "command_timeout_seconds": (
                        limits.MAX_AGENT_COMMAND_TIMEOUT_SECONDS + 1
                    ),
                }
            },
            "agent.command_timeout_seconds",
        ),
        (
            lambda limits: {
                "memory": {
                    "recent_turn_limit": limits.MAX_RECENT_TURN_LIMIT + 1,
                }
            },
            "memory.recent_turn_limit",
        ),
        (
            lambda limits: {
                "audio": {
                    "min_speech_frames": limits.MAX_MIN_SPEECH_FRAMES + 1,
                }
            },
            "audio.min_speech_frames",
        ),
        (
            lambda limits: {
                "ai": {
                    "chat_verification_revision": (
                        limits.MAX_CHAT_VERIFICATION_REVISION + 1
                    ),
                }
            },
            "ai.chat_verification_revision",
        ),
        (
            lambda limits: {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "oversized-context",
                            "name": "Oversized context",
                            "context_window_tokens": (
                                limits.MAX_CONTEXT_WINDOW_TOKENS + 1
                            ),
                        }
                    ],
                }
            },
            "ai.profiles.0.context_window_tokens",
        ),
        (
            lambda limits: {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "oversized-output",
                            "name": "Oversized output",
                            "context_window_tokens": (
                                limits.MAX_CONTEXT_WINDOW_TOKENS
                            ),
                            "max_output_tokens": limits.MAX_OUTPUT_TOKENS + 1,
                        }
                    ],
                }
            },
            "ai.profiles.0.max_output_tokens",
        ),
    ),
)
def test_hot_updates_reject_numeric_resource_limits_without_mutating_the_source(
    patch,
    field: str,
) -> None:
    import lumina_lite.config.value_boundaries as limits
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import ConfigValueBoundaryError

    service = ConfigService.in_memory(AppConfig())
    previous = service.config

    with pytest.raises(ConfigValueBoundaryError) as error:
        service.update(patch(limits), persist=False)

    assert error.value.field == field
    assert service.config == previous


def test_hot_profile_update_rejects_long_integer_literals_before_conversion() -> None:
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import (
        MAX_NUMERIC_LITERAL_CHARACTERS,
        ConfigValueBoundaryError,
    )

    service = ConfigService.in_memory(AppConfig())
    previous = service.config

    with pytest.raises(ConfigValueBoundaryError) as error:
        service.update(
            {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "long-number",
                            "name": "Long number",
                            "context_window_tokens": "9"
                            * (MAX_NUMERIC_LITERAL_CHARACTERS + 1),
                        }
                    ],
                }
            },
            persist=False,
        )

    assert error.value.field == "ai.profiles.0.context_window_tokens"
    assert service.config == previous


def test_loader_recovers_when_an_integer_literal_exceeds_the_parser_limit(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.defaults import DEFAULT_CONFIG
    from lumina_lite.config.loader import load_config

    config_path = tmp_path / "integer-parser-limit.toml"
    config_path.write_text(
        "[memory]\nrecent_turn_limit = " + ("9" * 5_000),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.config_recovery.recovered is True
    assert loaded.config_recovery.reason in {"damaged_toml", "invalid_fields"}
    assert loaded.memory.recent_turn_limit == DEFAULT_CONFIG["memory"]["recent_turn_limit"]


@pytest.mark.parametrize("frame_duration_ms", (10, 20, 30))
def test_audio_minimum_speech_frames_follow_the_shared_duration_limit(
    frame_duration_ms: int,
) -> None:
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService
    from lumina_lite.config.value_boundaries import ConfigValueBoundaryError
    from lumina_lite.contracts.speech import max_speech_frames

    service = ConfigService.in_memory(AppConfig())
    maximum = max_speech_frames(frame_duration_ms)
    accepted = service.update(
        {
            "audio": {
                "frame_duration_ms": frame_duration_ms,
                "min_speech_frames": maximum,
            }
        },
        persist=False,
    )

    assert accepted.audio.min_speech_frames == maximum
    previous = service.config
    with pytest.raises(ConfigValueBoundaryError) as error:
        service.update(
            {
                "audio": {
                    "min_speech_frames": maximum + 1,
                }
            },
            persist=False,
        )

    assert error.value.field == "audio.min_speech_frames"
    assert service.config == previous


@pytest.mark.parametrize("frame_duration_ms", (10, 20, 30))
def test_loader_recovers_dynamic_minimum_speech_frame_overflow(
    tmp_path: Path,
    frame_duration_ms: int,
) -> None:
    from lumina_lite.config.defaults import DEFAULT_CONFIG
    from lumina_lite.config.loader import load_config
    from lumina_lite.contracts.speech import max_speech_frames

    config_path = tmp_path / f"audio-{frame_duration_ms}.toml"
    config_path.write_text(
        "\n".join(
            (
                "[audio]",
                f"frame_duration_ms = {frame_duration_ms}",
                (
                    "min_speech_frames = "
                    f"{max_speech_frames(frame_duration_ms) + 1}"
                ),
            )
        ),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.audio.frame_duration_ms == frame_duration_ms
    assert loaded.audio.min_speech_frames == DEFAULT_CONFIG["audio"]["min_speech_frames"]
    assert "audio.min_speech_frames" in loaded.config_recovery.invalid_fields


def test_direct_save_rejects_minimum_speech_longer_than_maximum_recording(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.value_boundaries import ConfigValueBoundaryError
    from lumina_lite.config.writer import save_config
    from lumina_lite.contracts.speech import max_speech_frames

    target = tmp_path / "invalid-audio.toml"
    original = b"healthy source"
    target.write_bytes(original)
    base = AppConfig()
    invalid = replace(
        base,
        audio=replace(
            base.audio,
            frame_duration_ms=30,
            min_speech_frames=max_speech_frames(30) + 1,
        ),
    )

    with pytest.raises(ConfigValueBoundaryError) as error:
        save_config(invalid, path=target, application_root_path=tmp_path)

    assert error.value.field == "audio.min_speech_frames"
    assert target.read_bytes() == original


def test_vad_forced_end_uses_the_shared_maximum_duration_boundary() -> None:
    import numpy as np

    from lumina_lite.contracts.speech import (
        MAX_SPEECH_DURATION_MS,
        max_speech_frames,
    )
    from lumina_lite.providers.stt.vad_processor import VADProcessor

    frame_duration_ms = 30
    maximum = max_speech_frames(frame_duration_ms)
    vad = VADProcessor(
        frame_duration_ms=frame_duration_ms,
        min_speech_frames=maximum,
        window_size=5,
        speech_start_threshold=0.8,
        speech_end_threshold=0.2,
    )
    vad.vad = None
    timeline = np.arange(vad.frame_size, dtype=np.float32) / vad.sample_rate
    voiced = (0.04 * np.sin(2 * np.pi * 220 * timeline)).astype(np.float32)
    result = None

    for _index in range(maximum + vad.window_size):
        candidate = vad.process_frame(voiced)
        if candidate.status == "speech_end":
            result = candidate
            break

    assert result is not None
    assert result.end_reason == "max_duration"
    assert result.audio_data is not None
    assert len(result.audio_data) == maximum * vad.frame_size
    assert maximum * frame_duration_ms <= MAX_SPEECH_DURATION_MS
    assert (maximum + 1) * frame_duration_ms > MAX_SPEECH_DURATION_MS
    assert vad.is_speaking is False


def test_direct_save_rejects_oversized_values_before_touching_the_target(
    tmp_path: Path,
) -> None:
    from dataclasses import replace

    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.value_boundaries import (
        MAX_PATH_CHARACTERS,
        ConfigValueBoundaryError,
    )
    from lumina_lite.config.writer import save_config

    target = tmp_path / "direct-save.toml"
    original = b"healthy source"
    target.write_bytes(original)
    base = AppConfig()
    oversized = replace(
        base,
        memory=replace(
            base.memory,
            path=Path("x" * (MAX_PATH_CHARACTERS + 1)),
        ),
    )

    with pytest.raises(ConfigValueBoundaryError) as error:
        save_config(oversized, path=target, application_root_path=tmp_path)

    assert error.value.field == "memory.path"
    assert target.read_bytes() == original


def test_non_finite_config_numbers_are_rejected_on_load_and_update(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.defaults import DEFAULT_CONFIG
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService

    config_path = tmp_path / "non-finite.toml"
    config_path.write_text(
        "\n".join(
            (
                "[agent]",
                "command_timeout_seconds = inf",
                "",
                "[audio]",
                "speech_start_threshold = nan",
            )
        ),
        encoding="utf-8",
    )
    loaded = load_config(config_path)

    assert loaded.config_recovery.reason == "invalid_fields"
    assert {
        "agent.command_timeout_seconds",
        "audio.speech_start_threshold",
    } <= set(loaded.config_recovery.invalid_fields)
    assert (
        loaded.agent.command_timeout_seconds
        == DEFAULT_CONFIG["agent"]["command_timeout_seconds"]
    )
    assert (
        loaded.audio.speech_start_threshold
        == DEFAULT_CONFIG["audio"]["speech_start_threshold"]
    )

    for patch in (
        {"agent": {"command_timeout_seconds": float("nan")}},
        {"agent": {"command_timeout_seconds": float("inf")}},
        {"audio": {"speech_start_threshold": float("-inf")}},
        {
            "ai": {
                "profiles": [
                    {
                        "profile_id": "profile-invalid",
                        "name": "Invalid",
                        "context_window_tokens": float("nan"),
                        "max_output_tokens": 2_048,
                    }
                ]
            }
        },
    ):
        service = ConfigService.in_memory(AppConfig())
        try:
            service.update(patch, persist=False)
        except ValueError:
            pass
        else:
            raise AssertionError(f"non-finite patch was accepted: {patch}")


def test_config_service_rejects_wrong_types_for_every_runtime_section() -> None:
    from dataclasses import replace
    from typing import cast

    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService

    invalid_patches = (
        {"app": {"name": 7}},
        {"app": {"data_dir": ["data"]}},
        {"app": {"setup_completed": "false"}},
        {"desktop": {"start_avatar_window": "false"}},
        {"desktop": {"start_control_window": 1}},
        {"desktop": {"avatar_always_on_top": 0}},
        {"desktop": {"background_image": False}},
        {"companion": {"display_name": ["Lumina"]}},
        {"companion": {"user_id": 9}},
        {"companion": {"user_name": True}},
        {"companion": {"system_prompt": {}}},
        {"agent": {"workspace_root": False}},
        {"agent": {"command_timeout_seconds": True}},
        {"memory": {"path": False}},
        {"memory": {"recent_turn_limit": True}},
        {"audio": {"input_device_id": 1}},
        {"audio": {"frame_duration_ms": True}},
        {"providers": {"tts_voice": ["voice"]}},
        {"providers": {"stt_model_dir": {"path": "model"}}},
    )
    for patch in invalid_patches:
        service = ConfigService.in_memory(AppConfig())
        try:
            service.prepare_update(patch)
        except ValueError:
            pass
        else:
            raise AssertionError(f"wrongly typed config patch was accepted: {patch}")

    service = ConfigService.in_memory(AppConfig())
    invalid_commit = replace(
        service.config,
        desktop=replace(
            service.config.desktop,
            start_avatar_window=cast(bool, "false"),
        ),
    )
    try:
        service.commit(invalid_commit, persist=False)
    except ValueError:
        pass
    else:
        raise AssertionError("direct commit bypassed strict section validation")


def test_loader_rejects_non_text_profile_fields_instead_of_stringifying_them(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config

    config_path = tmp_path / "invalid-profile-types.toml"
    config_path.write_text(
        "\n".join(
            (
                "[[ai.profiles]]",
                'profile_id = "typed-profile"',
                "name = 42",
                "provider_id = true",
                'chat_endpoint = ["https://example.test/v1/chat/completions"]',
                'chat_model = "model"',
                "api_key = { value = \"secret\" }",
            )
        ),
        encoding="utf-8",
    )

    loaded = load_config(config_path)

    assert loaded.ai.profiles == ()
    assert loaded.config_recovery.recovered is True
    assert {
        "ai.profiles.0.name",
        "ai.profiles.0.provider_id",
        "ai.profiles.0.chat_endpoint",
        "ai.profiles.0.api_key",
    }.issubset(set(loaded.config_recovery.invalid_fields))


def test_inactive_profile_urls_are_validated_before_persistence(
    tmp_path: Path,
) -> None:
    from lumina_lite.config.loader import load_config
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService

    service = ConfigService.in_memory(AppConfig())
    try:
        service.prepare_update(
            {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "invalid-url",
                            "name": "Invalid URL",
                            "provider_id": "custom",
                            "chat_endpoint": "https://",
                            "chat_model": "model",
                        }
                    ]
                }
            }
        )
    except ValueError as exc:
        assert "complete HTTP or HTTPS" in str(exc)
    else:
        raise AssertionError("an incomplete inactive profile URL was persisted")

    config_path = tmp_path / "invalid-profile-url.toml"
    config_path.write_text(
        "\n".join(
            (
                "[[ai.profiles]]",
                'profile_id = "invalid-url"',
                'name = "Invalid URL"',
                'provider_id = "custom"',
                'chat_endpoint = "https://"',
                'chat_model = "model"',
            )
        ),
        encoding="utf-8",
    )
    loaded = load_config(config_path)
    assert loaded.ai.profiles == ()
    assert "ai.profiles.0.chat_endpoint" in loaded.config_recovery.invalid_fields


def test_integral_qml_profile_numbers_are_normalized_without_truncation() -> None:
    from lumina_lite.config.models import AppConfig
    from lumina_lite.config.service import ConfigService

    service = ConfigService.in_memory(AppConfig())
    updated = service.update(
        {
            "ai": {
                "chat_profile_id": "profile-qml",
                "profiles": [
                    {
                        "profile_id": "profile-qml",
                        "name": "QML",
                        "chat_endpoint": "https://qml.example/v1/chat/completions",
                        "chat_model": "qml-model",
                        "context_window_tokens": "16384.0",
                        "max_output_tokens": 2048.0,
                    }
                ],
            }
        },
        persist=False,
    )

    assert updated.ai.profiles[0].context_window_tokens == 16_384
    assert updated.ai.profiles[0].max_output_tokens == 2_048

    try:
        service.update(
            {
                "ai": {
                    "profiles": [
                        {
                            "profile_id": "profile-qml",
                            "name": "QML",
                            "context_window_tokens": 16_384.5,
                            "max_output_tokens": 2_048,
                        }
                    ]
                }
            },
            persist=False,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("fractional token budget was silently truncated")


def _run_qt_script(script: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_sensevoice_cancellation_is_reset_only_when_a_new_session_starts(monkeypatch, tmp_path: Path) -> None:
    from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider

    monkeypatch.setattr(SenseVoiceSTTProvider, "available", property(lambda self: True))
    provider = SenseVoiceSTTProvider(model_dir=tmp_path)
    provider.start()
    provider.stop()

    try:
        provider.transcribe_audio(object())
    except InterruptedError:
        pass
    else:
        raise AssertionError("a cancelled STT session silently restarted itself")

    provider.start()
    assert not provider._stop_event.is_set()


def test_sensevoice_missing_model_never_starts_an_implicit_download(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import lumina_lite.providers.stt.sensevoice as sensevoice_module
    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        ModelNotPreparedError,
        SenseVoiceSTTProvider,
    )

    monkeypatch.setattr(sensevoice_module, "_SHERPA_ONNX_AVAILABLE", True)
    monkeypatch.setattr(sensevoice_module, "_NUMPY_AVAILABLE", True)
    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("transcription started an implicit model download")
        ),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")
    provider.start()

    try:
        provider.transcribe_audio([0.1, -0.1])
    except ModelNotPreparedError as exc:
        assert "Prepare the model" in str(exc)
    else:
        raise AssertionError("missing model did not stop transcription")
    assert provider.model_preparation_status().phase == "idle"


def test_sensevoice_inactive_cancel_does_not_poison_the_next_preparation(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = archive_buffer.getvalue()
    download_attempts = 0

    class Response:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self._sent = False

        def read(self, _amount: int = -1) -> bytes:
            if self._sent:
                return b""
            self._sent = True
            return payload

        def close(self) -> None:
            return None

    def download(*_args, **_kwargs):
        nonlocal download_attempts
        download_attempts += 1
        return Response()

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        download,
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")
    provider.start()

    provider.cancel_model_preparation()
    ready = provider.prepare_model()

    assert ready.phase == "ready"
    assert download_attempts == 1


def test_sensevoice_model_preparation_reports_progress_and_installs_one_verified_archive(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = archive_buffer.getvalue()

    class Response:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self._sent = False

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            self.close()

        def read(self, _amount: int = -1) -> bytes:
            if self._sent:
                return b""
            self._sent = True
            return payload

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")
    statuses = []

    result = provider.prepare_model(statuses.append)

    assert result.phase == "ready"
    assert provider.model_ready is True
    model_path = provider._models.find_model_file()
    active_dir = provider._models.active_model_dir()
    assert model_path is not None
    assert active_dir is not None
    assert model_path.read_bytes() == b"model"
    assert (active_dir / "tokens.txt").read_bytes() == b"tokens"
    assert [status.phase for status in statuses] == [
        "downloading",
        "downloading",
        "verifying",
        "extracting",
        "ready",
    ]
    downloading = [status for status in statuses if status.phase == "downloading"][-1]
    assert downloading.downloaded_bytes == len(payload)
    assert downloading.total_bytes == len(payload)


def test_sensevoice_only_exposes_one_complete_activated_generation(
    tmp_path: Path,
) -> None:
    from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider

    digest = "a" * 64

    legacy_root = tmp_path / "legacy-root"
    legacy_root.mkdir()
    (legacy_root / "model.int8.onnx").write_bytes(b"legacy-model")
    (legacy_root / "tokens.txt").write_text("legacy-tokens", encoding="utf-8")
    legacy_provider = SenseVoiceSTTProvider(model_dir=legacy_root)
    assert legacy_provider.model_ready is False
    assert legacy_provider._models.active_model_dir() is None
    assert legacy_provider._models.find_model_file() is None

    oversized_marker_root = tmp_path / "oversized-marker"
    oversized_marker_root.mkdir()
    (oversized_marker_root / "active-model.sha256").write_bytes(b"a" * 1_000_000)
    oversized_marker_provider = SenseVoiceSTTProvider(
        model_dir=oversized_marker_root
    )
    assert oversized_marker_provider._models.active_model_dir() is None

    masquerade_root = tmp_path / "directory-masquerade"
    masquerade_generation = masquerade_root / "versions" / digest
    (masquerade_generation / "model.int8.onnx").mkdir(parents=True)
    (masquerade_generation / "tokens.txt").mkdir()
    (masquerade_root / "active-model.sha256").write_text(
        digest,
        encoding="utf-8",
    )
    masquerade_provider = SenseVoiceSTTProvider(model_dir=masquerade_root)
    assert masquerade_provider.model_ready is False
    assert masquerade_provider._models.active_model_dir() is None

    installing_root = tmp_path / "installing-only"
    installing_generation = (
        installing_root / "versions" / f".installing-{digest}"
    )
    installing_generation.mkdir(parents=True)
    (installing_generation / "model.int8.onnx").write_bytes(b"new-model")
    (installing_generation / "tokens.txt").write_text(
        "new-tokens",
        encoding="utf-8",
    )
    installing_provider = SenseVoiceSTTProvider(model_dir=installing_root)
    assert installing_provider.model_ready is False
    assert installing_provider._models.active_model_dir() is None

    incomplete_root = tmp_path / "incomplete-generation"
    incomplete_generation = incomplete_root / "versions" / digest
    incomplete_generation.mkdir(parents=True)
    (incomplete_generation / "model.int8.onnx").write_bytes(b"new-model")
    (incomplete_root / "tokens.txt").write_text(
        "unrelated-old-tokens",
        encoding="utf-8",
    )
    (incomplete_root / "active-model.sha256").write_text(
        digest,
        encoding="utf-8",
    )
    incomplete_provider = SenseVoiceSTTProvider(model_dir=incomplete_root)
    assert incomplete_provider.model_ready is False
    assert incomplete_provider._models.active_model_dir() is None
    assert incomplete_provider._models.find_model_file() is None


def test_sensevoice_cancelled_download_keeps_partial_and_resumes_with_range(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = archive_buffer.getvalue()
    split = len(payload) // 2
    requests = []

    class Response:
        def __init__(self, content: bytes, *, status: int, headers: dict[str, str]) -> None:
            self.status = status
            self.headers = headers
            self._content = content
            self._sent = False

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            self.close()

        def read(self, _amount: int = -1) -> bytes:
            if self._sent:
                return b""
            self._sent = True
            return self._content

        def close(self) -> None:
            return None

    def urlopen(request, *, timeout: float):
        requests.append((request, timeout))
        if len(requests) == 1:
            return Response(
                payload[:split],
                status=200,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(len(payload)),
                },
            )
        return Response(
            payload[split:],
            status=206,
            headers={
                "Content-Length": str(len(payload) - split),
                "Content-Range": f"bytes {split}-{len(payload) - 1}/{len(payload)}",
            },
        )

    monkeypatch.setattr(sensevoice_model_module.urllib.request, "urlopen", urlopen)
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    def cancel_after_first_chunk(status) -> None:
        if status.phase == "downloading" and status.downloaded_bytes:
            provider.cancel_model_preparation()

    cancelled = provider.prepare_model(cancel_after_first_chunk)
    partial = provider.model_dir / "model.tar.bz2.part"

    assert cancelled.phase == "cancelled"
    assert cancelled.resumable is True
    assert partial.stat().st_size == split

    ready = provider.prepare_model()

    assert ready.phase == "ready"
    assert provider.model_ready is True
    assert len(requests) == 2
    assert requests[1][0].get_header("Range") == f"bytes={split}-"


def test_sensevoice_unknown_download_length_stays_bounded_and_installs(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = archive_buffer.getvalue()

    class Response:
        status = 200
        headers = {"Accept-Ranges": "bytes"}

        def __init__(self) -> None:
            self.sent = False

        def read(self, _amount: int = -1) -> bytes:
            if self.sent:
                return b""
            self.sent = True
            return payload

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")
    statuses = []

    result = provider.prepare_model(statuses.append)

    assert result.phase == "ready"
    assert provider.model_ready
    downloading = [status for status in statuses if status.phase == "downloading"]
    assert downloading[-1].downloaded_bytes == len(payload)
    assert downloading[-1].total_bytes == 0


def test_sensevoice_fake_large_tar_member_is_rejected_without_extraction(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import bz2
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SENSEVOICE_STORAGE_POLICY,
        SenseVoiceSTTProvider,
    )

    member = tarfile.TarInfo(f"{MODEL_FOLDER}/model.int8.onnx")
    member.size = SENSEVOICE_STORAGE_POLICY.max_model_bytes + 1
    payload = bz2.compress(member.tobuf() + b"\0" * 1024)

    class Response:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self.sent = False

        def read(self, _amount: int = -1) -> bytes:
            if self.sent:
                return b""
            self.sent = True
            return payload

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    result = provider.prepare_model()

    assert result.phase == "error"
    assert result.reason_code == "archive_member_too_large"
    assert "member limit" in result.error
    assert not (provider.model_dir / "model.tar.bz2.part").exists()
    assert not (provider.model_dir / "model.tar.bz2").exists()
    assert not (provider.model_dir / "versions").exists()


def test_sensevoice_tar_member_count_is_bounded_without_getmembers(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SENSEVOICE_STORAGE_POLICY,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for index in range(SENSEVOICE_STORAGE_POLICY.max_member_count + 1):
            member = tarfile.TarInfo(f"{MODEL_FOLDER}/extra-{index}/")
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
    payload = archive_buffer.getvalue()

    class Response:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self.sent = False

        def read(self, _amount: int = -1) -> bytes:
            if self.sent:
                return b""
            self.sent = True
            return payload

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    result = provider.prepare_model()

    assert result.phase == "error"
    assert result.reason_code == "archive_member_count_exceeded"
    assert not (provider.model_dir / "model.tar.bz2.part").exists()


def test_sensevoice_declared_archive_over_limit_fails_before_body_write(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        SENSEVOICE_STORAGE_POLICY,
        SenseVoiceSTTProvider,
    )

    class Response:
        status = 200
        headers = {
            "Content-Length": str(
                SENSEVOICE_STORAGE_POLICY.max_archive_bytes + 1
            )
        }

        def read(self, _amount: int = -1) -> bytes:
            raise AssertionError("oversized response body was read")

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    result = provider.prepare_model()

    assert result.phase == "error"
    assert result.reason_code == "archive_too_large"
    assert not (provider.model_dir / "model.tar.bz2.part").exists()


def test_sensevoice_low_disk_fails_before_opening_the_download(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import shutil

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    import lumina_lite.providers.stt.sensevoice_model_archive as sensevoice_archive_module
    from lumina_lite.providers.stt.sensevoice import (
        SENSEVOICE_STORAGE_POLICY,
        SenseVoiceSTTProvider,
    )

    usage_type = type(shutil.disk_usage(tmp_path))
    monkeypatch.setattr(
        sensevoice_archive_module.shutil,
        "disk_usage",
        lambda _path: usage_type(
            SENSEVOICE_STORAGE_POLICY.min_free_bytes,
            1,
            SENSEVOICE_STORAGE_POLICY.min_free_bytes - 1,
        ),
    )
    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("download opened before the disk reservation check")
        ),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    result = provider.prepare_model()

    assert result.phase == "error"
    assert result.reason_code == "insufficient_disk_space"
    assert "only" in result.error
    assert result.resumable is False


def test_sensevoice_rechecks_disk_after_each_written_download_block(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import shutil
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    import lumina_lite.providers.stt.sensevoice_model_archive as sensevoice_archive_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SENSEVOICE_STORAGE_POLICY,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = archive_buffer.getvalue()

    class Response:
        status = 200
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(len(payload)),
        }

        def __init__(self) -> None:
            self.sent = False

        def read(self, _amount: int = -1) -> bytes:
            if self.sent:
                return b""
            self.sent = True
            return payload

        def close(self) -> None:
            return None

    usage_type = type(shutil.disk_usage(tmp_path))
    checks = 0

    def disk_usage(_path):
        nonlocal checks
        checks += 1
        free = (
            8 * 1024 * 1024 * 1024
            if checks <= 3
            else SENSEVOICE_STORAGE_POLICY.min_free_bytes - 1
        )
        return usage_type(8 * 1024 * 1024 * 1024, 0, free)

    monkeypatch.setattr(sensevoice_archive_module.shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    result = provider.prepare_model()

    assert checks >= 4
    assert result.phase == "error"
    assert result.reason_code == "insufficient_disk_space"
    assert result.resumable is True
    assert (provider.model_dir / "model.tar.bz2.part").read_bytes() == payload


def test_sensevoice_reserves_space_again_before_extracting_verified_files(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import shutil
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    import lumina_lite.providers.stt.sensevoice_model_archive as sensevoice_archive_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SENSEVOICE_STORAGE_POLICY,
        SenseVoiceSTTProvider,
    )

    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")
    provider.model_dir.mkdir(parents=True)
    archive_path = provider.model_dir / "model.tar.bz2"
    with tarfile.open(archive_path, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))

    usage_type = type(shutil.disk_usage(tmp_path))
    monkeypatch.setattr(
        sensevoice_archive_module.shutil,
        "disk_usage",
        lambda _path: usage_type(
            SENSEVOICE_STORAGE_POLICY.min_free_bytes,
            1,
            SENSEVOICE_STORAGE_POLICY.min_free_bytes - 1,
        ),
    )
    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("verified archive unexpectedly started a download")
        ),
    )

    result = provider.prepare_model()

    assert result.phase == "error"
    assert result.reason_code == "insufficient_disk_space"
    assert result.resumable is True
    assert archive_path.is_file()
    assert provider.model_ready is False


def test_sensevoice_non_resumable_cancel_discards_the_partial_archive(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io
    import tarfile

    import lumina_lite.providers.stt.sensevoice_model as sensevoice_model_module
    from lumina_lite.providers.stt.sensevoice import (
        MODEL_FOLDER,
        SenseVoiceSTTProvider,
    )

    archive_buffer = io.BytesIO()
    with tarfile.open(fileobj=archive_buffer, mode="w:bz2") as archive:
        for name, content in (
            (f"{MODEL_FOLDER}/model.int8.onnx", b"model"),
            (f"{MODEL_FOLDER}/tokens.txt", b"tokens"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = archive_buffer.getvalue()

    class Response:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self) -> None:
            self.sent = False

        def read(self, _amount: int = -1) -> bytes:
            if self.sent:
                return b""
            self.sent = True
            return payload[: len(payload) // 2]

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        sensevoice_model_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(),
    )
    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model")

    def cancel_after_chunk(status) -> None:
        if status.phase == "downloading" and status.downloaded_bytes:
            provider.cancel_model_preparation()

    result = provider.prepare_model(cancel_after_chunk)

    assert result.phase == "cancelled"
    assert result.resumable is False
    assert not (provider.model_dir / "model.tar.bz2.part").exists()


def test_sensevoice_cuda_probe_failure_falls_back_to_cpu(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import subprocess

    import lumina_lite.providers.stt.sensevoice as sensevoice_module
    from lumina_lite.providers.stt.sensevoice import SenseVoiceSTTProvider

    fake_package = type(
        "FakeSherpa",
        (),
        {
            "__version__": "1.0+cuda",
            "__file__": str(tmp_path / "sherpa_onnx" / "__init__.py"),
        },
    )
    monkeypatch.setattr(sensevoice_module, "_SHERPA_ONNX_AVAILABLE", True)
    monkeypatch.setattr(sensevoice_module, "sherpa_onnx", fake_package)
    monkeypatch.setattr(
        sensevoice_module,
        "run_external_process",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            subprocess.TimeoutExpired("nvidia-smi", 3)
        ),
    )

    provider = SenseVoiceSTTProvider(model_dir=tmp_path / "model", device="auto")

    assert provider._cuda_runtime_available() is False
    assert provider._select_provider() == "cpu"


def test_sapi_stop_uses_the_shared_bounded_process_terminator(monkeypatch) -> None:
    import lumina_lite.providers.tts.sapi as sapi_module
    from lumina_lite.providers.tts.sapi import SapiTTSProvider

    class RunningProcess:
        def poll(self):
            return None

    process = RunningProcess()
    terminated = []
    monkeypatch.setattr(
        sapi_module,
        "terminate_external_process",
        lambda target: terminated.append(target),
    )
    provider = SapiTTSProvider()
    provider._process = process

    provider.stop()

    assert terminated == [process]
    assert provider._process is None


def test_run_external_process_releases_frozen_dll_guard_before_waiting(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import lumina_lite.subprocess_environment as process_environment

    bundle = tmp_path / "bundle"
    host_bin = tmp_path / "host-bin"
    dll_calls: list[str | None] = []
    captured: dict[str, object] = {}

    class FinishedProcess:
        returncode = 0

        def communicate(self, *, input=None, timeout=None):
            captured["input"] = input
            captured["timeout"] = timeout
            assert dll_calls == [None, str(bundle.resolve())]
            return "ready", ""

    def fake_popen(command, **options):
        captured["command"] = command
        captured["environment"] = options["env"]
        assert dll_calls == [None]
        return FinishedProcess()

    monkeypatch.setattr(process_environment.sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        process_environment.sys,
        "_MEIPASS",
        str(bundle),
        raising=False,
    )
    monkeypatch.setattr(process_environment.os, "name", "nt")
    monkeypatch.setattr(
        process_environment,
        "_set_windows_dll_directory",
        lambda value: dll_calls.append(value),
    )
    monkeypatch.setattr(process_environment.subprocess, "Popen", fake_popen)
    environment = {
        "PATH": os.pathsep.join((str(bundle), str(host_bin))),
        "LD_LIBRARY_PATH": "bundled",
        "LD_LIBRARY_PATH_ORIG": "host",
    }

    result = process_environment.run_external_process(
        ["slow-installer", "--version"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.stdout == "ready"
    assert result.returncode == 0
    child_environment = captured["environment"]
    assert isinstance(child_environment, dict)
    assert child_environment["PATH"] == str(host_bin)
    assert child_environment["LD_LIBRARY_PATH"] == "host"
    assert dll_calls == [None, str(bundle.resolve())]


def test_run_external_process_cancellation_terminates_a_running_child() -> None:
    import threading
    import time

    from lumina_lite.subprocess_environment import run_external_process

    cancelled = threading.Event()
    timer = threading.Timer(0.2, cancelled.set)
    timer.start()
    started_at = time.monotonic()
    try:
        with pytest.raises(InterruptedError, match="cancelled"):
            run_external_process(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                capture_output=True,
                text=True,
                timeout=60,
                cancel_event=cancelled,
            )
    finally:
        timer.cancel()

    assert time.monotonic() - started_at < 5


def test_claude_code_accepts_workspace_scoped_edit_permissions() -> None:
    from lumina_lite.config.models import AgentSection, AppConfig
    from lumina_lite.config.service import ConfigService

    service = ConfigService.in_memory(
        AppConfig(agent=AgentSection(cli_id="claude_code", auth_mode="api"))
    )

    updated = service.update({"agent": {"permission_mode": "accept_edits"}}, persist=False)
    assert updated.agent.permission_mode == "accept_edits"

    try:
        service.update(
            {
                "agent": {
                    "auth_mode": "account",
                }
            },
            persist=False,
        )
    except ValueError as exc:
        assert "does not support" in str(exc)
    else:
        raise AssertionError("an unsupported CLI model source entered the execution boundary")


def test_changing_data_dir_rebases_only_paths_derived_from_the_old_data_dir(tmp_path: Path) -> None:
    from lumina_lite.config.models import (
        AgentSection,
        AppConfig,
        AppSection,
        MemorySection,
        ProvidersSection,
    )
    from lumina_lite.config.paths import AppPaths
    from lumina_lite.config.service import ConfigService

    old_data = tmp_path / "old-data"
    service = ConfigService(
        config=AppConfig(
            app=AppSection(data_dir=old_data),
            agent=AgentSection(workspace_root=old_data / "workspace"),
            memory=MemorySection(path=old_data / "memory"),
            providers=ProvidersSection(stt_model_dir=str(old_data / "models")),
        ),
        path=None,
        paths=AppPaths.in_memory(root=tmp_path),
    )

    updated = service.update({"app": {"data_dir": "new-data"}}, persist=False)

    assert updated.app.data_dir == (tmp_path / "new-data").resolve()
    assert updated.agent.workspace_root == (tmp_path / "new-data/workspace").resolve()
    assert updated.memory.path == (tmp_path / "new-data/memory").resolve()
    assert Path(updated.providers.stt_model_dir) == (tmp_path / "new-data/models").resolve()

    external = tmp_path / "external-memory"
    updated = service.update(
        {
            "app": {"data_dir": "third-data"},
            "memory": {"path": str(external)},
        },
        persist=False,
    )
    assert updated.memory.path == external.resolve()


def _resolve_lite_environment_paths(*, venv_path: str, cache_path: str) -> subprocess.CompletedProcess[str]:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell is not None, "PowerShell is required to validate the Lite environment scripts"
    setup = Path(__file__).resolve().parents[1] / "scripts" / "setup_lite_env.ps1"
    return subprocess.run(
        [
            shell,
            "-NoLogo",
            "-NoProfile",
            "-File",
            str(setup),
            "-VenvPath",
            venv_path,
            "-CachePath",
            cache_path,
            "-ResolvePathsOnly",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_lite_environment_paths_resolve_without_installing_dependencies(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    relative_venv = ".venv-path-regression"
    relative_cache = ".cache-path-regression"
    relative_result = _resolve_lite_environment_paths(venv_path=relative_venv, cache_path=relative_cache)

    assert relative_result.returncode == 0, relative_result.stderr
    relative_paths = json.loads(relative_result.stdout)
    assert os.path.normcase(relative_paths["venv_path"]) == os.path.normcase(str((root / relative_venv).resolve()))
    assert os.path.normcase(relative_paths["cache_path"]) == os.path.normcase(str((root / relative_cache).resolve()))
    assert not (root / relative_venv).exists()
    assert not (root / relative_cache).exists()

    if os.name == "nt":
        absolute_venv = rf"D:\Tools\lumina-lite-path-regression\{tmp_path.name}\venv"
        absolute_cache = rf"D:\Tools\lumina-lite-path-regression\{tmp_path.name}\cache"
    else:
        absolute_venv = f"/tmp/lumina-lite-path-regression/{tmp_path.name}/venv"
        absolute_cache = f"/tmp/lumina-lite-path-regression/{tmp_path.name}/cache"
    absolute_result = _resolve_lite_environment_paths(venv_path=absolute_venv, cache_path=absolute_cache)

    assert absolute_result.returncode == 0, absolute_result.stderr
    absolute_paths = json.loads(absolute_result.stdout)
    assert os.path.normcase(os.path.normpath(absolute_paths["venv_path"])) == os.path.normcase(
        os.path.normpath(absolute_venv)
    )
    assert os.path.normcase(os.path.normpath(absolute_paths["cache_path"])) == os.path.normcase(
        os.path.normpath(absolute_cache)
    )
    assert not Path(absolute_venv).exists()
    assert not Path(absolute_cache).exists()

    setup_text = (root / "scripts" / "setup_lite_env.ps1").read_text(encoding="utf-8-sig")
    assert '. $pathHelpers' in setup_text
    assert setup_text.count("Resolve-WorkspaceOrAbsolutePath") == 2


def test_qt_packaging_uses_one_closed_runtime_allowlist() -> None:
    root = Path(__file__).resolve().parents[1]
    allowlist_path = root / "lumina_lite" / "packaging" / "qt_runtime_allowlist.json"
    allowlist = json.loads(allowlist_path.read_text(encoding="utf-8"))
    plugins = set(allowlist["plugin_files"])
    modules = set(allowlist["module_files"])

    assert {
        "platforms/qwindows.dll",
        "platforms/qoffscreen.dll",
        "imageformats/qjpeg.dll",
        "imageformats/qwebp.dll",
        "multimedia/ffmpegmediaplugin.dll",
        "multimedia/windowsmediaplugin.dll",
        "styles/qmodernwindowsstyle.dll",
        "tls/qschannelbackend.dll",
    } <= plugins
    assert not any(plugin.startswith("generic/") for plugin in plugins)
    assert {
        "Qt6Qml.dll",
        "Qt6Quick.dll",
        "Qt6QuickControls2.dll",
        "Qt6QuickLayouts.dll",
        "QtQml.pyd",
        "QtQuick.pyd",
        "QtQuickControls2.pyd",
    } <= modules

    spec_text = (root / "lumina_lite" / "packaging" / "lumina_lite.spec").read_text(encoding="utf-8")
    build_text = (root / "scripts" / "build_lite.ps1").read_text(encoding="utf-8-sig")
    assert "qt_runtime_allowlist.json" in spec_text
    assert '"PySide6.QtQuick"' in spec_text
    assert '"lumina_lite" / "desktop" / "qml"' in spec_text
    assert "qt_runtime_allowlist.json" in build_text
    assert "in ALLOWED_QT_PLUGIN_FILES" in spec_text
    assert "$allowedQtPlugins -notcontains $_" in build_text
    assert "UNUSED_QT_RUNTIME_FILES" not in spec_text
    assert "$unexpectedQtFiles" not in build_text


# Qt Quick replacements for the retired dialog-specific tests above.
def test_connection_check_runs_without_blocking_the_dialog() -> None:
    result = _run_qt_script(
        r'''
import time
from pathlib import Path
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication
import lumina_lite.desktop.qml_bridge as bridge_module
import lumina_lite.desktop.connection_verification_controller as verification_module
from lumina_lite.connection_verification import ConnectionTestResult
from lumina_lite.config.models import AppConfig,AppSection
from lumina_lite.desktop.avatar_playback import AvatarPlaybackController
from lumina_lite.shutdown import ShutdownDeadline

class FakeRuntime:
    def __init__(self): self.config=AppConfig(app=AppSection(data_dir=Path.cwd()/".tmp-qml-connection"))
    def recent_history(self,limit,*,before=None): return []
    def memory_snapshot(self): return {}
    def conversation_curation_recovery(self): return {"required":False,"count":0,"reason_codes":[]}
    def memory_items_page(self,**kwargs):
        return {
            "items": [],
            "page": 1,
            "page_size": 60,
            "total": 0,
            "has_previous": False,
            "has_next": False,
        }
    def cancel_audio(self): pass

def slow_work(connection):
    def run(): time.sleep(.35); return ConnectionTestResult(True,endpoint=connection.endpoint,status_code=200)
    return run

verification_module.connection_test_work=slow_work
app=QApplication.instance() or QApplication([]);runtime=FakeRuntime();playback=AvatarPlaybackController();bridge=bridge_module.QmlBridge(runtime=runtime,playback=playback)
results=[];bridge.connections.connectionTestFinished.connect(lambda ok,msg:results.append((ok,msg)))
start=time.perf_counter();bridge.connections.testProvider({"chat_endpoint":"https://example.test/v1/chat/completions","chat_model":"test"});assert time.perf_counter()-start<.15
deadline=time.time()+3
while not results and time.time()<deadline: app.processEvents();time.sleep(.01)
assert results and results[0][0] and "https://example.test/v1/chat/completions" in results[0][1]
QThreadPool.globalInstance().waitForDone(3000)
bridge.request_shutdown()
bridge.wait_for_shutdown(ShutdownDeadline.after_milliseconds(3000))
playback.stop()
print("async-qml-connection-test-ok")
'''
    )
    assert result.returncode == 0, result.stderr
    assert "async-qml-connection-test-ok" in result.stdout


def test_agent_settings_show_only_fields_used_by_the_selected_engine() -> None:
    root = Path(__file__).resolve().parents[1]
    views = root / "lumina_lite/desktop/qml/views"
    qml = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (views / "SettingsView.qml", views / "SettingsAgentPage.qml")
    )
    routing = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            views / "ConnectionsView.qml",
            views / "ConnectionsRoutingPanel.qml",
        )
    )
    assert "agentEngine" not in qml
    assert "cliExecutable" not in qml
    assert "model: controller.snapshot.agent.permission_options || []" in qml
    assert 'objectName: "agentPermissionExplanation"' in qml
    assert "controller.selectedPermissionOption().detail" in qml
    assert 'snapshot.agent.cli_id === "claude_code"' not in qml
    assert "id: executionCli" in routing
    assert "id: authMode" in routing
    assert "id: executionAssignment" in routing
    assert "id: installDialog" in routing
    assert "bridge.connections.installCli(root.pendingInstallCli)" in routing


def test_connection_editor_uses_the_scroll_view_as_its_layout_boundary() -> None:
    root = Path(__file__).resolve().parents[1]
    views = root / "lumina_lite/desktop/qml/views"
    qml = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            views / "ConnectionsProfileEditor.qml",
            views / "ConnectionsRoutingPanel.qml",
        )
    )
    assert "id: editorScroll" in qml
    assert "width: editorScroll.availableWidth" in qml
    assert "id: chatAssignment" in qml
    assert "id: executionAssignment" in qml


def test_unverified_chat_connection_is_not_a_runtime_capability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from lumina_lite.config.ai_connections import resolve_chat_connection
    from lumina_lite.config.chat_availability import ALLOW_TEST_PROVIDER_ENV
    from lumina_lite.config.connection_fingerprint import chat_connection_fingerprint
    from lumina_lite.config.models import AiSection, AppConfig, ModelProviderProfile
    from lumina_lite.providers.registry import ProviderRegistry

    monkeypatch.delenv(ALLOW_TEST_PROVIDER_ENV, raising=False)
    profile = ModelProviderProfile(
        profile_id="profile_verified_gate",
        provider_id="openai_compatible",
        name="Verified gate",
        chat_endpoint="https://example.invalid/v1/chat/completions",
        chat_model="test-model",
        api_key="test-key",
    )
    config = AppConfig(
        ai=AiSection(
            chat_profile_id=profile.profile_id,
            profiles=(profile,),
        )
    )

    unverified = ProviderRegistry(config)
    assert unverified.capability_status()["llm"] == {
        "provider": "unavailable",
        "configured_provider": profile.profile_id,
        "available": False,
        "reason": "The selected chat connection has not passed its current connection test.",
        "reason_code": "connection_not_verified",
        "configured": True,
        "verified": False,
    }

    fingerprint = chat_connection_fingerprint(resolve_chat_connection(config.ai))
    verified_config = replace(
        config,
        ai=replace(
            config.ai,
            chat_verified_fingerprint=fingerprint,
            chat_verification_revision=1,
        ),
    )
    verified = ProviderRegistry(verified_config)
    assert verified.capability_status()["llm"]["available"] is True
    assert verified.capability_status()["llm"]["verified"] is True
