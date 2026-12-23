from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import List


class Settings(BaseSettings):
    allowed_origins: str = "http://localhost:5173,http://localhost:3000,http://127.0.0.1:5500"
    peak_grid_draw: float = 40.0
    max_carbon_emissions: float = 6000.0
    disable_background_refresh: bool = False
    cache_ttl_seconds: int = 300
    refresh_interval_seconds: int = 900
    refresh_retry_seconds: int = 300

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
