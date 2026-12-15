"""Settings, read from one TOML file. Keys never live in it: they come from the environment."""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

PAPER_HOST = "paper-api.alpaca.markets"
LIVE_HOST = "api.alpaca.markets"
DATA_HOST = "data.alpaca.markets"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RiskRules:
    max_position_pct: float = 5.0  # one symbol may hold at most this share of equity
    max_open_positions: int = 5
    daily_loss_limit_pct: float = 2.0  # equity down this much since yesterday's close: flatten and stop
    stop_loss_pct: float = 3.0  # every entry carries a stop this far under the fill price
    entry_pct: float = 2.5  # the size the example strategy asks for, never above max_position_pct


@dataclass(frozen=True)
class StrategyRules:
    watchlist: tuple[str, ...] = ("SPY", "QQQ", "AAPL", "MSFT", "NVDA")
    sma_days: int = 20


@dataclass(frozen=True)
class OptionRules:
    """The options leg. Off by default: a person turns it on in the config.

    Only a single leg long call or put bought to open is ever allowed (see `risk.check_option`); these are its limits.
    """

    enabled: bool = False
    max_premium_pct: float = 1.0  # all option premium held plus the new order, as a share of equity
    min_days_to_expiry: int = 7  # a contract about to expire is mostly time decay
    max_days_to_expiry: int = 45
    stop_premium_pct: float = 50.0  # the exit rule: sell to close when the premium falls this far under the entry
    limit_buffer_pct: float = 5.0  # the entry is a buy limit this far over the ask seen, because the free feed's quotes are modified
    feed: str = "indicative"  # Alpaca's free options feed; "opra" needs a subscription


@dataclass(frozen=True)
class MarketDataSettings:
    provider: str = "alpaca"  # alpaca, finnhub (FINNHUB_API_KEY in the environment) or polygon (POLYGON_API_KEY in the environment)
    finnhub_url: str = "https://finnhub.io"
    polygon_url: str = "https://api.massive.com"  # Polygon.io renamed itself Massive; https://api.polygon.io is documented as serving the same API


@dataclass(frozen=True)
class AirtableSettings:
    enabled: bool = False  # one summary row per routine run, written with AIRTABLE_TOKEN from the environment
    base_id: str = ""
    table: str = "Ledgerbell run log (test)"  # a table name or a table id (tbl...)
    api_url: str = "https://api.airtable.com"


@dataclass(frozen=True)
class AlertSettings:
    email_to: str = ""
    email_from: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    webhook_url: str = ""  # a chat service: Slack style JSON {"text": ...}
    sms_to: str = ""  # a text message to this number (E.164, +15558675310) through Twilio; TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN in the environment
    sms_from: str = ""  # a Twilio number the account owns
    twilio_url: str = "https://api.twilio.com"
    ses_to: str = ""  # an alert by Amazon SES to this address; AWS credentials come from the usual AWS environment or shared credentials file, never from here
    ses_from: str = ""  # a sender address or domain verified in SES (in the SES sandbox the recipient must be verified too)
    ses_region: str = ""  # empty means the AWS default region
    ses_endpoint_url: str = ""  # empty means the real SES endpoint; tests point it at a local stand-in


NAME_RE = re.compile(r"^[A-Za-z0-9-]{1,24}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)+$")  # an environment variable NAME such as ALPACA_ALPHA_KEY, never a key itself
DEFAULT_ACCOUNT = "default"


@dataclass(frozen=True)
class AccountSpec:
    """One `[[accounts]]` table: which Alpaca account, where its keys are read from, and what differs from the shared rules."""

    name: str
    key_env: str  # the NAME of the environment variable holding the key id
    secret_env: str  # the NAME of the environment variable holding the secret
    max_position_pct: float | None = None
    max_open_positions: int | None = None
    daily_loss_limit_pct: float | None = None
    watchlist: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Config:
    mode: str = "paper"  # paper, live (needs live_confirmed) or standin (a local test server)
    live_confirmed: bool = False
    base_url: str = f"https://{PAPER_HOST}"
    data_url: str = f"https://{DATA_HOST}"
    feed: str = "iex"
    state_dir: Path = Path("state")
    timezone: str = "America/New_York"
    risk: RiskRules = field(default_factory=RiskRules)
    strategy: StrategyRules = field(default_factory=StrategyRules)
    alerts: AlertSettings = field(default_factory=AlertSettings)
    options: OptionRules = field(default_factory=OptionRules)
    market_data: MarketDataSettings = field(default_factory=MarketDataSettings)
    airtable: AirtableSettings = field(default_factory=AirtableSettings)
    accounts: tuple[AccountSpec, ...] = ()  # empty: one account named "default", exactly as before
    portfolio_loss_limit_pct: float | None = None  # a combined daily loss limit across accounts that engages the global kill
    account_name: str = DEFAULT_ACCOUNT  # which account this Config is for (set by for_account)
    root_state_dir: Path | None = None  # set on a per account Config: the folder that holds every account and the global kill

    @property
    def kill_file(self) -> Path:
        return self.state_dir / "KILL"

    @property
    def global_kill_file(self) -> Path:
        """The kill that stops every account. With one account it is the account's own KILL file."""
        return (self.root_state_dir or self.state_dir) / "KILL"

    @property
    def ledger_file(self) -> Path:
        return self.state_dir / "ledger.jsonl"

    @property
    def plan_file(self) -> Path:
        return self.state_dir / "plan.json"

    @property
    def labelled(self) -> bool:
        """Alerts and the run log name the account only when there is more than one to tell apart."""
        return len(self.accounts) > 1

    @property
    def order_prefix(self) -> str:
        """Start of every client_order_id: `lb` as ever for one account, `lb-<name>` once accounts are declared."""
        return "lb" if self.root_state_dir is None else f"lb-{self.account_name}"

    def for_account(self, spec: AccountSpec) -> Config:
        """The Config one account runs under: its own state folder, its own name and its overrides on the shared rules."""
        overrides = {k: getattr(spec, k) for k in ("max_position_pct", "max_open_positions", "daily_loss_limit_pct") if getattr(spec, k) is not None}
        risk = replace(self.risk, **overrides)
        if "max_position_pct" in overrides:
            risk = replace(risk, entry_pct=min(risk.entry_pct, risk.max_position_pct))  # an entry may never be bigger than the cap
        strategy = self.strategy if spec.watchlist is None else replace(self.strategy, watchlist=spec.watchlist)
        return replace(
            self, risk=validate_risk_for(spec.name, risk), strategy=strategy, state_dir=self.state_dir / "accounts" / spec.name,
            account_name=spec.name, root_state_dir=self.state_dir,
        )

    def per_account(self) -> list[Config]:
        """One Config per account: just this one when no `[[accounts]]` table exists."""
        return [self.for_account(s) for s in self.accounts] if self.accounts else [self]


def _section(raw: dict, name: str) -> dict:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return value


def _positive(name: str, value: float) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{name} must be a number above zero, got {value!r}")
    return float(value)


def validate_risk(risk: RiskRules) -> RiskRules:
    _positive("risk.max_position_pct", risk.max_position_pct)
    _positive("risk.daily_loss_limit_pct", risk.daily_loss_limit_pct)
    _positive("risk.stop_loss_pct", risk.stop_loss_pct)
    _positive("risk.entry_pct", risk.entry_pct)
    if risk.max_position_pct > 25:
        raise ConfigError("risk.max_position_pct above 25 is refused: one symbol would be a quarter of the account")
    if risk.stop_loss_pct >= 50:
        raise ConfigError("risk.stop_loss_pct of 50 or more is not a stop")
    if risk.entry_pct > risk.max_position_pct:
        raise ConfigError("risk.entry_pct is above risk.max_position_pct")
    if risk.max_open_positions < 1:
        raise ConfigError("risk.max_open_positions must be at least 1")
    return risk


def validate_risk_for(account: str, risk: RiskRules) -> RiskRules:
    """validate_risk, with the account named in the message so a bad override is easy to find."""
    try:
        return validate_risk(risk)
    except ConfigError as exc:
        raise ConfigError(f"accounts {account!r}: {exc}") from exc


_ACCOUNT_KEYS = {"name", "key_env", "secret_env", "max_position_pct", "max_open_positions", "daily_loss_limit_pct", "watchlist"}


def parse_accounts(raw_accounts: object) -> tuple[AccountSpec, ...]:
    """The `[[accounts]]` tables. Strict on purpose: a mistyped override key would otherwise quietly fall back to the shared rule."""
    if raw_accounts in (None, []):
        return ()
    if not isinstance(raw_accounts, list) or not all(isinstance(t, dict) for t in raw_accounts):
        raise ConfigError("accounts must be written as [[accounts]] tables")
    specs: list[AccountSpec] = []
    for table in raw_accounts:
        unknown = sorted(set(table) - _ACCOUNT_KEYS)
        if unknown:
            raise ConfigError(f"accounts: unknown setting {', '.join(unknown)} (allowed: {', '.join(sorted(_ACCOUNT_KEYS))})")
        name = table.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ConfigError(f"accounts: name must be 1 to 24 letters, digits or dashes, got {name!r}")
        for setting in ("key_env", "secret_env"):
            value = table.get(setting)
            if not isinstance(value, str) or not ENV_NAME_RE.match(value):
                raise ConfigError(
                    f"accounts {name!r}: {setting} must be the NAME of an environment variable (capitals and underscores, "
                    "for example ALPACA_ALPHA_KEY), never the key itself"
                )
        watch = table.get("watchlist")
        if watch is not None and (not isinstance(watch, list) or not watch):
            raise ConfigError(f"accounts {name!r}: watchlist must be a non empty list of symbols")
        for setting in ("max_position_pct", "daily_loss_limit_pct"):
            if setting in table:
                _positive(f"accounts {name!r} {setting}", table[setting])
        specs.append(AccountSpec(
            name=name, key_env=table["key_env"], secret_env=table["secret_env"],
            max_position_pct=None if "max_position_pct" not in table else float(table["max_position_pct"]),
            max_open_positions=None if "max_open_positions" not in table else int(table["max_open_positions"]),
            daily_loss_limit_pct=None if "daily_loss_limit_pct" not in table else float(table["daily_loss_limit_pct"]),
            watchlist=None if watch is None else tuple(str(s).upper() for s in watch),
        ))
    names = [s.name.lower() for s in specs]
    if len(set(names)) != len(names):
        raise ConfigError("accounts: two accounts share a name (names are compared without regard to case)")
    envs = [e for s in specs for e in (s.key_env, s.secret_env)]
    if len(set(envs)) != len(envs):
        raise ConfigError("accounts: two settings name the same environment variable, so two accounts would share keys")
    return tuple(specs)


def validate_options(opt: OptionRules) -> OptionRules:
    _positive("options.max_premium_pct", opt.max_premium_pct)
    _positive("options.stop_premium_pct", opt.stop_premium_pct)
    if not 0 <= opt.limit_buffer_pct <= 20:
        raise ConfigError("options.limit_buffer_pct must be between 0 and 20")
    if opt.max_premium_pct > 5:
        raise ConfigError("options.max_premium_pct above 5 is refused: option premium can go to zero")
    if opt.stop_premium_pct >= 100:
        raise ConfigError("options.stop_premium_pct of 100 or more is not a stop")
    if opt.min_days_to_expiry < 1 or opt.max_days_to_expiry < opt.min_days_to_expiry:
        raise ConfigError("options expiry window needs 1 <= min_days_to_expiry <= max_days_to_expiry")
    if opt.feed not in {"indicative", "opra"}:
        raise ConfigError(f"options.feed must be indicative or opra, got {opt.feed!r}")
    return opt


def _pick(cls, table: dict):
    return cls(**{k: v for k, v in table.items() if k in cls.__dataclass_fields__})


def load(path: str | Path) -> Config:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    alpaca = _section(raw, "alpaca")
    risk = RiskRules(**{k: v for k, v in _section(raw, "risk").items() if k in RiskRules.__dataclass_fields__})
    strat = _section(raw, "strategy")
    strategy = StrategyRules(
        watchlist=tuple(str(s).upper() for s in strat.get("watchlist", StrategyRules.watchlist)),
        sma_days=int(strat.get("sma_days", StrategyRules.sma_days)),
    )
    alerts = AlertSettings(**{k: v for k, v in _section(raw, "alerts").items() if k in AlertSettings.__dataclass_fields__})
    mode = str(alpaca.get("mode", "paper"))
    if mode not in {"paper", "live", "standin"}:
        raise ConfigError(f"alpaca.mode must be paper, live or standin, got {mode!r}")
    options = validate_options(_pick(OptionRules, _section(raw, "options")))
    market_data = _pick(MarketDataSettings, _section(raw, "market_data"))
    if market_data.provider not in {"alpaca", "finnhub", "polygon"}:
        raise ConfigError(f"market_data.provider must be alpaca, finnhub or polygon, got {market_data.provider!r}")
    airtable = _pick(AirtableSettings, _section(raw, "airtable"))
    if airtable.enabled and not airtable.base_id:
        raise ConfigError("airtable.enabled needs airtable.base_id (python scripts/airtable_setup.py makes the base)")
    accounts = parse_accounts(raw.get("accounts"))
    portfolio = _section(raw, "portfolio")
    portfolio_limit = None
    if "daily_loss_limit_pct" in portfolio:
        portfolio_limit = _positive("portfolio.daily_loss_limit_pct", portfolio["daily_loss_limit_pct"])
    defaults = Config()
    cfg = Config(
        mode=mode,
        live_confirmed=bool(alpaca.get("live_confirmed", False)),
        base_url=str(alpaca.get("base_url", defaults.base_url)),
        data_url=str(alpaca.get("data_url", defaults.data_url)),
        feed=str(alpaca.get("feed", "iex")),
        state_dir=Path(_section(raw, "paths").get("state_dir", "state")),
        timezone=str(raw.get("timezone", defaults.timezone)),
        risk=validate_risk(risk),
        strategy=strategy,
        alerts=alerts,
        options=options,
        market_data=market_data,
        airtable=airtable,
        accounts=accounts,
        portfolio_loss_limit_pct=portfolio_limit,
    )
    for sub in cfg.per_account():  # every override is checked now, not at the first order
        validate_risk_for(sub.account_name, sub.risk)
    return cfg


def credentials(env: dict[str, str] | None = None) -> tuple[str, str]:
    """Trade-only keys from the environment. Nothing else is ever read, so nothing else can be leaked."""
    env = os.environ if env is None else env
    key, secret = env.get("APCA_API_KEY_ID", ""), env.get("APCA_API_SECRET_KEY", "")
    if not key or not secret:
        raise ConfigError("set APCA_API_KEY_ID and APCA_API_SECRET_KEY (trade-only keys, paper account)")
    return key, secret


def credentials_for(spec: AccountSpec, env: dict[str, str] | None = None) -> tuple[str, str]:
    """One account's keys, read from the two environment variables its `[[accounts]]` table NAMES. The values live nowhere else."""
    env = os.environ if env is None else env
    key, secret = env.get(spec.key_env, ""), env.get(spec.secret_env, "")
    if not key or not secret:
        raise ConfigError(f"account {spec.name!r}: set {spec.key_env} and {spec.secret_env} (trade-only keys for that paper account)")
    return key, secret


def secret_from_env(name: str, env: dict[str, str] | None = None) -> str:
    """A key for an optional service (FINNHUB_API_KEY, POLYGON_API_KEY, AIRTABLE_TOKEN, TWILIO_AUTH_TOKEN). Never read from the config file."""
    env = os.environ if env is None else env
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"set {name} in the environment")
    return value
