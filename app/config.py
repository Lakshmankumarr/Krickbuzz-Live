import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    app_name: str = "Krikbuzz Live"
    db_path: str = os.getenv("DATABASE_PATH", "data/krikbuzz.db")
    jwt_secret: str = os.getenv("JWT_SECRET", "dev-change-this-secret-in-production-krikbuzz-2026")
    jwt_ttl_seconds: int = int(os.getenv("JWT_TTL_SECONDS", str(60 * 60 * 24 * 7)))

    # Seeded admin credentials (always override via env in production)
    admin_email: str = os.getenv("ADMIN_EMAIL", "admin@krikbuzz.live")
    admin_password: str = os.getenv("ADMIN_PASSWORD", "Admin@12345")
    admin_name: str = os.getenv("ADMIN_NAME", "Match Official")

    # Seeded demo fan credentials
    demo_fan_email: str = os.getenv("DEMO_FAN_EMAIL", "fan@krikbuzz.live")
    demo_fan_password: str = os.getenv("DEMO_FAN_PASSWORD", "Fan@12345")
    demo_fan_name: str = os.getenv("DEMO_FAN_NAME", "Cricket Fan")

    # Ball simulator settings (always-live demo match)
    demo_match_id: str = os.getenv("DEMO_MATCH_ID", "demo")
    sim_interval_seconds: float = float(os.getenv("SIM_INTERVAL_SECONDS", "2.6"))
    sim_enabled: bool = os.getenv("SIM_ENABLED", "true").lower() in {"1", "true", "yes"}
    demo_innings_overs: int = int(os.getenv("DEMO_INNINGS_OVERS", "6"))

    # Optional Redis pub/sub for G1 multi-instance WS scaling
    redis_url: str = os.getenv("REDIS_URL", "").strip()

    # Optional free-tier LLM providers (Gemini or Groq); grounded fallback always works
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "").strip()
    groq_model: str = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant")

    # Rate limit: 5 chat messages per 10 seconds
    chat_rate_limit_count: int = int(os.getenv("CHAT_RATE_LIMIT_COUNT", "5"))
    chat_rate_limit_window: float = float(os.getenv("CHAT_RATE_LIMIT_WINDOW", "10.0"))

    # CORS
    cors_origins: str = os.getenv("CORS_ORIGINS", "*")


settings = Settings()
