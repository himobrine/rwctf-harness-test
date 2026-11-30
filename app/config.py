from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _secret_from_env(name: str, file_name: str, default: str = "") -> str:
    file_path = os.getenv(file_name, "").strip()
    if file_path:
        path = Path(file_path)
        if not path.is_file():
            raise ValueError(f"{file_name} points to a missing file: {file_path}")
        return path.read_text(encoding="utf-8").strip()
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    """Runtime configuration.

    Secrets are read from environment variables only.  Nothing in this
    dataclass is written to logs or responses.
    """

    host: str = "0.0.0.0"
    port: int = 8000

    data_dir: Path = _PROJECT_ROOT / "data"
    tools_config: Path = _PROJECT_ROOT / "tools.yaml"

    auth_mode: str = "none"
    platform_secret: str = ""
    hmac_window_seconds: int = 300
    max_body_bytes: int = 1_048_576

    # Wall-clock control is the only hard stop.  Step/no-progress limits are
    # optional safety rails and default to disabled (0).
    max_steps_per_turn: int = 20
    max_steps_per_challenge: int = 0
    no_progress_limit: int = 0
    min_step_ms: int = 500
    idempotency_ttl_seconds: int = 86_400

    # Match-level budget (default 6 hours) and reserve for final submission.
    match_budget_ms: int = 6 * 60 * 60 * 1000
    match_reserve_ms: int = 5 * 60 * 1000

    # Public endpoint protections.
    rate_limit_per_minute: int = 120
    rate_limit_burst: int = 30
    trust_proxy_headers: bool = False
    metrics_enabled: bool = True
    metrics_token: str = ""

    # Log / evidence retention.
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 5
    evidence_ttl_seconds: int = 7 * 24 * 60 * 60
    evidence_max_bytes: int = 2 * 1024 * 1024 * 1024
    state_compress_bytes: int = 32 * 1024

    # Model routing.
    model_base_url: str = ""
    model_api_key: str = ""
    model_name: str = ""
    # Present only when MODEL_API_KEY was inferred from BENCHMARK_TOKEN.
    model_benchmark_token: str = ""
    # "env", "benchmark-inferred", or "" (heuristic fallback).
    model_source: str = ""
    fast_model_name: str = ""
    strong_model_name: str = ""
    model_timeout_seconds: float = 30.0
    routing_enabled: bool = True
    fast_model_remaining_ms: int = 5000
    strong_model_after_steps: int = 5
    model_input_cost_per_million: float = 0.0
    model_output_cost_per_million: float = 0.0

    # Remote attachments (disabled unless an allowlist is configured).
    attachment_download_enabled: bool = False
    attachment_allowed_hosts: tuple[str, ...] = ()
    attachment_max_bytes: int = 67_108_864
    attachment_timeout_seconds: float = 15.0

# Tool subprocess resource limits and optional sandbox backend.
    sandbox_backend: str = "local"
    tool_memory_limit_mb: int = 512
    tool_cpu_seconds: int = 60
    tool_file_size_mb: int = 64
    tool_nofile: int = 256

    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if self.auth_mode not in {"none", "bearer", "hmac"}:
            raise ValueError(f"unsupported AUTH_MODE: {self.auth_mode}")
        if self.max_body_bytes <= 0:
            raise ValueError("MAX_BODY_BYTES must be positive")
        if self.max_steps_per_turn <= 0:
            raise ValueError("MAX_STEPS_PER_TURN must be positive")
        if self.max_steps_per_challenge < 0:
            raise ValueError("MAX_STEPS_PER_CHALLENGE must be >= 0")
        if self.no_progress_limit < 0:
            raise ValueError("NO_PROGRESS_LIMIT must be >= 0")
        if self.auth_mode in {"bearer", "hmac"} and not self.platform_secret:
            raise ValueError("PLATFORM_SHARED_SECRET is required for bearer/hmac auth")
        if self.match_budget_ms <= self.match_reserve_ms:
            raise ValueError("MATCH_BUDGET_MS must be greater than MATCH_RESERVE_MS")
        if self.rate_limit_per_minute < 0 or self.rate_limit_burst < 0:
            raise ValueError("rate limits must not be negative")
        if self.log_backup_count < 0:
            raise ValueError("LOG_BACKUP_COUNT must not be negative")
        if self.evidence_ttl_seconds <= 0 or self.evidence_max_bytes <= 0:
            raise ValueError("evidence retention values must be positive")
        if self.state_compress_bytes <= 0:
            raise ValueError("STATE_COMPRESS_BYTES must be positive")
        if self.attachment_max_bytes <= 0 or self.attachment_timeout_seconds <= 0:
            raise ValueError("attachment limits must be positive")
        if self.attachment_download_enabled and not self.attachment_allowed_hosts:
            raise ValueError(
                "ATTACHMENT_ALLOWED_HOSTS is required when attachment download is enabled"
            )
        if self.sandbox_backend not in {"local", "bwrap"}:
            raise ValueError(f"unsupported SANDBOX_BACKEND: {self.sandbox_backend}")
        if self.tool_memory_limit_mb <= 0 or self.tool_cpu_seconds <= 0:
            raise ValueError("tool resource limits must be positive")
        if self.tool_file_size_mb <= 0 or self.tool_nofile <= 0:
            raise ValueError("tool file limits must be positive")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "memory.db"

    @property
    def evidence_dir(self) -> Path:
        return self.data_dir / "evidence"

    @property
    def workspace_dir(self) -> Path:
        return self.data_dir / "workspaces"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.evidence_dir,
            self.workspace_dir,
            self.attachments_dir,
            self.logs_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "Settings":
        benchmark_base = (
            os.getenv("BENCHMARK_BASE_URL", "").strip()
            or os.getenv("ARENA_SOLVER_BASE_URL", "").strip()
        ).rstrip("/")
        benchmark_token = (
            os.getenv("BENCHMARK_TOKEN", "").strip()
            or os.getenv("ARENA_SOLVER_TOKEN", "").strip()
        )
        explicit_model_base = (
            os.getenv("MODEL_BASE_URL", "").strip()
            or os.getenv("OPENAI_BASE_URL", "").strip()
            or os.getenv("OPENAI_API_BASE", "").strip()
        )
        explicit_model_key = (
            _secret_from_env("MODEL_API_KEY", "MODEL_API_KEY_FILE")
            or os.getenv("OPENAI_API_KEY", "").strip()
        )
        model_base = explicit_model_base
        model_key = explicit_model_key
        model_benchmark_token = ""
        model_source = "env" if explicit_model_base else ""
        if not model_base and benchmark_base:
            # The hosted sidecar is named model-proxy and exposes the Arena
            # contract; most deployments also expose an OpenAI-compatible
            # /v1 endpoint on the same host.
            model_base = benchmark_base + "/v1"
            model_source = "benchmark-inferred"
        if not model_key and benchmark_token:
            model_key = benchmark_token
            model_benchmark_token = benchmark_token
            if not model_source:
                model_source = "benchmark-inferred"
        model_name = (
            os.getenv("MODEL_NAME", "").strip()
            or os.getenv("OPENAI_MODEL", "").strip()
        )

        return cls(
            host=os.getenv("HOST", "0.0.0.0"),
            port=_env_int("PORT", 8000),
            data_dir=Path(os.getenv("DATA_DIR", str(_PROJECT_ROOT / "data"))),
            tools_config=Path(os.getenv("TOOLS_CONFIG", str(_PROJECT_ROOT / "tools.yaml"))),
            auth_mode=os.getenv("AUTH_MODE", "none").strip().lower(),
            platform_secret=_secret_from_env(
                "PLATFORM_SHARED_SECRET",
                "PLATFORM_SHARED_SECRET_FILE",
            ),
            hmac_window_seconds=_env_int("HMAC_WINDOW_SECONDS", 300),
            max_body_bytes=_env_int("MAX_BODY_BYTES", 1_048_576),
            max_steps_per_turn=_env_int("MAX_STEPS_PER_TURN", 20),
            max_steps_per_challenge=_env_int("MAX_STEPS_PER_CHALLENGE", 0),
            no_progress_limit=_env_int("NO_PROGRESS_LIMIT", 0),
            min_step_ms=_env_int("MIN_STEP_MS", 500),
            idempotency_ttl_seconds=_env_int("IDEMPOTENCY_TTL_SECONDS", 86_400),
            match_budget_ms=_env_int("MATCH_BUDGET_MS", 6 * 60 * 60 * 1000),
            match_reserve_ms=_env_int("MATCH_RESERVE_MS", 5 * 60 * 1000),
            rate_limit_per_minute=_env_int("RATE_LIMIT_PER_MINUTE", 120),
            rate_limit_burst=_env_int("RATE_LIMIT_BURST", 30),
            trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", False),
            metrics_enabled=_env_bool("METRICS_ENABLED", True),
            metrics_token=_secret_from_env("METRICS_TOKEN", "METRICS_TOKEN_FILE"),
            log_max_bytes=_env_int("LOG_MAX_BYTES", 10 * 1024 * 1024),
            log_backup_count=_env_int("LOG_BACKUP_COUNT", 5),
            evidence_ttl_seconds=_env_int("EVIDENCE_TTL_SECONDS", 7 * 24 * 60 * 60),
            evidence_max_bytes=_env_int("EVIDENCE_MAX_BYTES", 2 * 1024 * 1024 * 1024),
            state_compress_bytes=_env_int("STATE_COMPRESS_BYTES", 32 * 1024),
            model_base_url=model_base,
            model_api_key=model_key,
            model_name=model_name,
            model_benchmark_token=model_benchmark_token,
            model_source=model_source,
            fast_model_name=os.getenv("FAST_MODEL_NAME", "").strip(),
            strong_model_name=os.getenv("STRONG_MODEL_NAME", "").strip(),
            model_timeout_seconds=_env_float("MODEL_TIMEOUT_SECONDS", 30.0),
            routing_enabled=_env_bool("ROUTING_ENABLED", True),
            fast_model_remaining_ms=_env_int("FAST_MODEL_REMAINING_MS", 5000),
            strong_model_after_steps=_env_int("STRONG_MODEL_AFTER_STEPS", 5),
            model_input_cost_per_million=_env_float(
                "MODEL_INPUT_COST_PER_MILLION",
                0.0,
            ),
            model_output_cost_per_million=_env_float(
                "MODEL_OUTPUT_COST_PER_MILLION",
                0.0,
            ),
            attachment_download_enabled=_env_bool("ATTACHMENT_DOWNLOAD_ENABLED", False),
            attachment_allowed_hosts=tuple(
                host.strip()
                for host in os.getenv("ATTACHMENT_ALLOWED_HOSTS", "").split(",")
                if host.strip()
            ),
            attachment_max_bytes=_env_int("ATTACHMENT_MAX_BYTES", 67_108_864),
            attachment_timeout_seconds=_env_float("ATTACHMENT_TIMEOUT_SECONDS", 15.0),
            sandbox_backend=os.getenv("SANDBOX_BACKEND", "local").strip().lower(),
            tool_memory_limit_mb=_env_int("TOOL_MEMORY_LIMIT_MB", 512),
            tool_cpu_seconds=_env_int("TOOL_CPU_SECONDS", 60),
            tool_file_size_mb=_env_int("TOOL_FILE_SIZE_MB", 64),
            tool_nofile=_env_int("TOOL_NOFILE", 256),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        )