from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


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

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-3-5-sonnet-latest"

    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    anomaly_window_size: int = 30
    anomaly_min_samples: int = 10
    anomaly_z_threshold: float = 3.0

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
