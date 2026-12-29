"""Reads and checks the .env file. Nothing secret is ever written in the code."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# .env name -> robot setting. Blank means "use the default".
SETTING_NAMES = {
    "ROBOT_LOT_SIZE": "lot", "LOT_MODE": "lot_mode", "RISK_PERCENT": "risk_pct", "MAX_OPEN_POSITIONS": "max_total",
    "MAX_POSITIONS_PER_SYMBOL": "burst", "TAKE_PROFIT_POINTS": "tp_points", "STOP_LOSS_POINTS": "sl_points",
    "TRAILING_STOP_POINTS": "trail_points", "MAX_SPREAD_POINTS": "max_spread_points", "MAGIC_NUMBER": "magic",
    "DAILY_LOSS_PERCENT": "daily_loss_pct",
}


def load_env_file(path: Path | None = None) -> None:
    """Load KEY=VALUE lines. Real environment variables win over the file."""
    path = path or ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
            value = value[1:value.find(value[0], 1)]
        else:
            value = "" if value.startswith("#") else value.split(" #", 1)[0].strip()
        os.environ.setdefault(key, value)


def env_first(*names: str) -> str:
    """First filled-in value among the given names. Example placeholders count as empty."""
    for name in names:
        value = os.environ.get(name, "").strip()
        if value and "your-" not in value.lower():
            return value
    return ""


def data_dir() -> Path:
    folder = Path(env_first("DATA_DIR") or ROOT / "data")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def mt5_credentials() -> dict:
    return {
        "login": env_first("MT5_LOGIN", "MT5_ACCOUNT"),
        "password": env_first("MT5_PASSWORD", "MT5_PASS"),
        "server": env_first("MT5_SERVER", "MT5_SERVER_NAME"),
        "path": env_first("MT5_PATH", "MT5_TERMINAL_PATH"),
    }


def live_allowed() -> bool:
    return env_first("BROKER_MODE").lower() == "live" and env_first("APP_ENV").lower() == "live"


def env_settings() -> dict:
    return {setting: env_first(name) for name, setting in SETTING_NAMES.items() if env_first(name)}


def check_env() -> list[str]:
    """Friendly messages for everything wrong in .env. Values of secrets are never shown."""
    from strategy import Settings, apply_settings
    problems = []
    for name, allowed in (("APP_ENV", ("demo", "live")), ("BROKER_MODE", ("demo", "live", "paper")), ("VECTOR_DB_PROVIDER", ("qdrant", "local", "off"))):
        value = env_first(name).lower()
        if value and value not in allowed:
            problems.append(f"{name} must be one of: {', '.join(allowed)}")
    if (env_first("BROKER_MODE").lower() == "live") != (env_first("APP_ENV").lower() == "live"):
        problems.append("For real money set BOTH APP_ENV=live and BROKER_MODE=live. For practice set both to demo.")
    port = env_first("PORT")
    if port and not (port.isdigit() and 1024 <= int(port) <= 65535):
        problems.append("PORT must be a number from 1024 to 65535, for example 5000")
    mt5 = mt5_credentials()
    if mt5["login"] and not mt5["login"].isdigit():
        problems.append("MT5_LOGIN must be your account number, digits only")
    filled = [bool(mt5[k]) for k in ("login", "password", "server")]
    if any(filled) and not all(filled):
        problems.append("Fill in MT5_LOGIN, MT5_PASSWORD and MT5_SERVER together, or leave all three empty to use the account open in MT5")
    if mt5["path"] and not Path(mt5["path"]).is_file():
        problems.append("MT5_PATH does not point to a file. It should end with terminal64.exe")
    for name, low, high in (("PAPER_BALANCE", 100, 10_000_000), ("REPLAY_HOURS", 1, 48)):
        try:
            if env_first(name) and not low <= float(env_first(name)) <= high:
                raise ValueError
        except ValueError:
            problems.append(f"{name} must be a number from {low} to {high}")
    url = env_first("QDRANT_URL")
    if url and not url.startswith(("http://", "https://")):
        problems.append("QDRANT_URL must start with http:// or https://")
    for name, setting in SETTING_NAMES.items():
        if env_first(name):
            try:
                apply_settings(Settings(), {setting: env_first(name)})
            except ValueError as exc:
                problems.append(f"{name}: {exc}")
    return problems


def check_env_or_exit() -> None:
    problems = check_env()
    if problems:
        print("\n  Please fix your .env file:\n" + "".join(f"   - {p}\n" for p in problems))
        sys.exit(1)
