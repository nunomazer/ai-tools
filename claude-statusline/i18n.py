"""
Output language for the ai-tools repository (en by default, pt-BR on request).

One setting for every tool in the repo, resolved in this order:
AI_TOOLS_LANG > "lang" in AI_TOOLS_CONFIG or ${XDG_CONFIG_HOME:-~/.config}/ai-tools/config
> LANGUAGE, LC_ALL, LC_MESSAGES, LANG > en.
"""

import os
from pathlib import Path
from typing import Mapping

LANG_ENV = "AI_TOOLS_LANG"
CONFIG_ENV = "AI_TOOLS_CONFIG"
DEFAULT_LANG = "en"
SUPPORTED_LANGS = ("en", "pt-BR")
SYSTEM_LOCALE_VARS = ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "col.account": "ACCOUNT",
        "col.plan": "PLAN",
        "col.five_hour": "5H",
        "col.week": "WEEK",
        "col.sessions": "SESSIONS",
        "col.data": "DATA",
        "age.now": "now",
        "age.minutes": "{n}min ago",
        "age.hours": "{n}h ago",
        "age.days": "{n}d ago",
        "dur.minutes": "for {n}min",
        "dur.hours": "for {n}h",
        "dur.days": "for {n}d",
        "window.reset": "reset",
        "row.no_data": "no data",
        "row.no_windows": "no window limits",
        "data.token_expired": "token expired",
        "data.fetch_failed": "fetch failed",
        "summary.running": "{n} running",
        "summary.idle.one": "1 idle",
        "summary.idle.other": "{n} idle",
        "summary.forgotten.one": "1 forgotten",
        "summary.forgotten.other": "{n} forgotten",
        "session.running": "running",
        "session.idle": "idle",
        "kind.interactive": "interactive",
        "session.opened": "opened {age}",
        "block.sessions.one": "{n} session",
        "block.sessions.other": "{n} sessions",
        "block.more.one": "… +{n} session",
        "block.more.other": "… +{n} sessions",
        "err.unconfigured": "Set {env} or use --accounts-dir.",
        "err.missing_dir": "Accounts directory not found.",
        "err.no_accounts": "No account with .credentials.json found.",
        "cli.description": "5h and weekly quota per Claude Code account.",
        "cli.accounts_dir": "directory with the accounts (default: ${env})",
        "cli.watch": "redraw every N seconds (default: {n})",
        "cli.sessions": "list each account's open sessions",
        "sl.session": "Session",
        "sl.week": "Week",
        "sl.quota_unavailable": "quota unavailable",
        "sl.no_data": "quota: no data",
        "sl.no_plan_quota": "no plan quota",
    },
    "pt-BR": {
        "col.account": "CONTA",
        "col.plan": "PLANO",
        "col.five_hour": "5H",
        "col.week": "SEMANA",
        "col.sessions": "SESSÕES",
        "col.data": "DADO",
        "age.now": "agora",
        "age.minutes": "há {n}min",
        "age.hours": "há {n}h",
        "age.days": "há {n}d",
        "dur.minutes": "há {n}min",
        "dur.hours": "há {n}h",
        "dur.days": "há {n}d",
        "window.reset": "reiniciou",
        "row.no_data": "sem dados",
        "row.no_windows": "sem limite de janela",
        "data.token_expired": "token vencido",
        "data.fetch_failed": "falha na consulta",
        "summary.running": "{n} rodando",
        "summary.idle.one": "1 parada",
        "summary.idle.other": "{n} paradas",
        "summary.forgotten.one": "1 esquecida",
        "summary.forgotten.other": "{n} esquecidas",
        "session.running": "rodando",
        "session.idle": "parada",
        "kind.interactive": "interativa",
        "session.opened": "aberta {age}",
        "block.sessions.one": "{n} sessão",
        "block.sessions.other": "{n} sessões",
        "block.more.one": "… +{n} sessão",
        "block.more.other": "… +{n} sessões",
        "err.unconfigured": "Defina {env} ou use --accounts-dir.",
        "err.missing_dir": "Diretório de contas não encontrado.",
        "err.no_accounts": "Nenhuma conta com .credentials.json encontrada.",
        "cli.description": "Quota de 5h e semanal por conta do Claude Code.",
        "cli.accounts_dir": "diretório com as contas (padrão: ${env})",
        "cli.watch": "redesenha a cada N segundos (padrão: {n})",
        "cli.sessions": "lista as sessões abertas de cada conta",
        "sl.session": "Sessão",
        "sl.week": "Semana",
        "sl.quota_unavailable": "quota indisponível",
        "sl.no_data": "quota: sem dados",
        "sl.no_plan_quota": "sem quota do plano",
    },
}

WEEKDAYS: dict[str, tuple[str, ...]] = {
    "en": ("mon", "tue", "wed", "thu", "fri", "sat", "sun"),
    "pt-BR": ("seg", "ter", "qua", "qui", "sex", "sáb", "dom"),
}

_active: str | None = None


def config_path(env: Mapping[str, str]) -> Path:
    if env.get(CONFIG_ENV):
        return Path(env[CONFIG_ENV]).expanduser()
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "ai-tools" / "config"


def read_config(path: Path) -> dict[str, str]:
    """Parse "key = value" lines; comments, blanks and malformed lines are ignored."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return {}
    config: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        config[key.strip().lower()] = value.strip().strip("\"'")
    return config


def normalize_lang(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    return "pt-BR" if value.strip().lower().startswith("pt") else "en"


def resolve_lang(env: Mapping[str, str]) -> str:
    candidates = [env.get(LANG_ENV), read_config(config_path(env)).get("lang")]
    for name in SYSTEM_LOCALE_VARS:
        value = env.get(name) or ""
        candidates.append(value.split(":")[0] if name == "LANGUAGE" else value)
    for candidate in candidates:
        lang = normalize_lang(candidate)
        if lang:
            return lang
    return DEFAULT_LANG


def active_lang() -> str:
    global _active
    if _active is None:
        _active = resolve_lang(os.environ)
    return _active


def set_active_lang(lang: str | None) -> None:
    global _active
    _active = lang


def t(key: str, **values: object) -> str:
    text = MESSAGES[active_lang()][key]
    return text.format(**values) if values else text


def tn(key: str, n: int) -> str:
    return t(f"{key}.one" if n == 1 else f"{key}.other", n=n)


def weekday_abbr(index: int) -> str:
    return WEEKDAYS[active_lang()][index]
