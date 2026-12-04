from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LLM_PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "model": "llama3.2",
    },
    "offline": {
        "base_url": "",
        "model": "deterministic-offline-v1",
    },
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"

    database_url: str = "sqlite:///./gridguard.db"

    mqtt_enabled: bool = True
    mqtt_broker_host: str = "localhost"
    mqtt_broker_port: int = 1883
    mqtt_username: str = ""
    mqtt_password: str = ""
    mqtt_site: str = "lab1"
    mqtt_sim_node: str = "sim-01"
    mqtt_esp32_node: str = "esp32-01"
    default_active_source: Literal["simulator", "esp32"] = "simulator"

    policy_path: str = "config/policy.yaml"

    llm_provider: Literal["groq", "gemini", "openrouter", "ollama", "offline"] = "groq"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_s: float = 15.0
    llm_max_tool_rounds: int = 4
    llm_temperature: float = 0.1

    command_ttl_ms: int = 10_000
    command_ack_timeout_s: float = 3.0
    command_max_retries: int = 2
    recovery_window_s: float = 10.0
    incident_dedup_window_s: float = 30.0

    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    anomaly_window_size: int = 30
    anomaly_min_samples: int = 10
    anomaly_z_threshold: float = 3.0

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            return normalized if normalized else "groq"
        return value

    @property
    def resolved_llm_base_url(self) -> str:
        override = self.llm_base_url.strip().rstrip("/")
        if override:
            return override
        return LLM_PROVIDER_PRESETS[self.llm_provider]["base_url"]

    @property
    def resolved_llm_model(self) -> str:
        override = self.llm_model.strip()
        if override:
            return override
        return LLM_PROVIDER_PRESETS[self.llm_provider]["model"]

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def mqtt_host(self) -> str:
        return self.mqtt_broker_host

    @property
    def mqtt_port(self) -> int:
        return self.mqtt_broker_port

    @property
    def default_source(self) -> Literal["simulator", "esp32"]:
        return self.default_active_source


@lru_cache
def get_settings() -> Settings:
    return Settings()
