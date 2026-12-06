"""Entry point of the ordi admin CLI inside the API container (`python -m app.admin_cli`)."""
from __future__ import annotations

import importlib
import os
import sys

from sqlalchemy.orm import Session

import app.models  # noqa: F401  (register every mapper)
from app.admin.core import GROUP_ORDER, REGISTRY, Abort, Ctx, remote

# Command modules register themselves on import. A module that is not there yet is skipped.
MODULES = ("merchants", "support", "growth", "risk", "ops", "report")
# A module that fails to import is reported in `ordi help` instead of breaking every command.
LOAD_ERRORS: dict[str, str] = {}
for _name in MODULES:
    try:
        importlib.import_module(f"app.admin.{_name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"app.admin.{_name}":
            LOAD_ERRORS[_name] = repr(exc)
    except Exception as exc:  # noqa: BLE001 - keep the rest of the tool usable
        LOAD_ERRORS[_name] = repr(exc)

# Commands that run in the Control Plane container or in the host wrapper: listed for help only.
_REMOTE = [
    ("user", "user <email>", "a dashboard user: status, team, sessions", "Users", "ordi user someone@mail.com"),
    ("team", "team <m>", "users of a merchant and their roles", "Users", "ordi team f054"),
    ("logout", "logout <email>", "sign a user out everywhere", "Users", "ordi logout someone@mail.com"),
    ("disable", "disable <email>", "block one user from signing in (and sign them out)", "Users", ""),
    ("enable", "enable <email>", "unblock a disabled user", "Users", ""),
    ("resend", "resend <email>", "send a new email-verification link to an unverified sign-up", "Users",
     "ordi resend someone@mail.com"),
    ("sessions", "sessions", "who is signed in to the dashboard now", "Users", ""),
    ("signups", "signups [days]", "sign-ups that never verified their email (default 30 days)", "Users",
     "ordi signups\nordi signups 7"),
    ("logs", "logs <service> [n]", "last lines of a service log: api web cp worker ops", "Server",
     "ordi logs api\nordi logs worker 300"),
    ("errors", "errors [hours]", "errors in every service log, grouped (default 24 h)", "Server", "ordi errors 6"),
    ("restart", "restart <service>", "restart one service (asks for a reason and yes)", "Server", "ordi restart worker"),
    ("disk", "disk", "disk space and docker usage", "Server", ""),
    ("cleanup", "cleanup", "delete unused docker images and build cache (never volumes or rollback copies)",
     "Server", ""),
    ("backup", "backup", "dump the API database to ~/ordium-backups (keeps the newest 10)", "Server", ""),
]
for _name, _usage, _summary, _group, _details in _REMOTE:
    if _name not in REGISTRY:
        remote(_name, _usage, _summary, group=_group, details=_details)


def help_text(name: str | None = None) -> str:
    if name and name in REGISTRY and not REGISTRY[name].hidden:
        spec = REGISTRY[name]
        text = f"ordi {spec.usage}\n  {spec.summary}"
        if spec.writes:
            text += "\n  (a change: asks for a reason and \"yes\"; add -r \"reason\" to skip the reason prompt)"
        if spec.details:
            text += "\n\nexamples:\n" + "\n".join(f"  {line}" for line in spec.details.splitlines())
        return text
    lines = ["ordi - Ordium admin", ""]
    width = max(len(s.usage) for s in REGISTRY.values() if not s.hidden) + 2
    for group in GROUP_ORDER:
        specs = [s for s in REGISTRY.values() if s.group == group and not s.hidden]
        if not specs:
            continue
        lines.append(group)
        lines += [f"  ordi {s.usage:{width}} {s.summary}" for s in specs]
        lines.append("")
    lines += ["<m> = first 4+ characters of the merchant id, or the email.",
              "Changes ask for a reason and \"yes\". Add  -r \"reason\"  to skip the reason prompt.",
              "ordi help <command>  shows examples."]
    for module, error in LOAD_ERRORS.items():
        lines.append(f"warning: commands in {module} could not load: {error}")
    return "\n".join(lines)


def _pop_reason(args: list[str]) -> tuple[str | None, str | None]:
    """Remove `-r reason` from args. Returns (reason, error)."""
    if "-r" not in args:
        return None, None
    i = args.index("-r")
    if i + 1 >= len(args):
        return None, "-r needs a reason"
    reason = args[i + 1].strip()
    del args[i:i + 2]
    return reason, None


def run(argv: list[str], db: Session, out=print, ask=input, actor: str = "unknown", color: bool = False) -> int:
    args = list(argv)
    reason, error = _pop_reason(args)
    if error:
        out(error)
        return 2
    if not args or args[0] in ("help", "-h", "--help"):
        out(help_text(args[1] if len(args) > 1 else None))
        return 0
    spec = REGISTRY.get(args[0])
    if spec is None:
        out(f"unknown command {args[0]} - see: ordi help")
        return 2
    if spec.remote:
        out(f"{spec.name} runs through the ordi wrapper on the server, not here")
        return 2
    rest = args[1:]
    if not spec.min_args <= len(rest) <= spec.max_args:
        out("usage: " + help_text(spec.name))
        return 2
    kwargs = {"reason": reason} if spec.writes else {}
    ctx = Ctx(db, out=out, ask=ask, actor=actor, color=color)
    try:
        spec.func(ctx, *rest, **kwargs)
    except Abort as exc:
        db.rollback()
        out(str(exc))
        return 1
    except (EOFError, KeyboardInterrupt):
        db.rollback()
        out("\ncancelled, nothing changed")
        return 1
    return 0


def main() -> int:
    from app.db.database import SessionLocal
    db = SessionLocal()
    try:
        return run(sys.argv[1:], db, actor=os.environ.get("ORDI_BY") or "unknown",
                   color=sys.stdout.isatty() and not os.environ.get("NO_COLOR"))
    finally:
        db.close()
