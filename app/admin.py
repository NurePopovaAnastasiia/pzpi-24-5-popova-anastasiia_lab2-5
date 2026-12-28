"""Local operator commands for accounts and versioned rule settings."""

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .db import engine
from .models import Audit, User
from .rules import active_rule, publish
from .schemas import RuleIn

METRICS = ("pulse", "surface_temp")


def change_account(db, email, action):
    account = db.scalar(select(User).where(User.email == email.strip().lower()).with_for_update())
    if account is None:
        raise SystemExit("Обліковий запис не знайдено.")
    field, value = {
        "promote": ("role", "admin"),
        "demote": ("role", "user"),
        "enable": ("active", True),
        "disable": ("active", False),
    }[action]
    if getattr(account, field) != value:
        setattr(account, field, value)
        account.auth_version += 1
        db.add(Audit(action=f"account.{action}", object_id=account.id))


def settings_export(db, out):
    data = {metric: active_rule(db, metric).margin for metric in METRICS}
    json.dump({"format": 1, "margins": data}, out, indent=2)
    out.write("\n")


def settings_import(db, inp):
    try:
        data = json.load(inp)
        if set(data) != {"format", "margins"} or data["format"] != 1:
            raise ValueError
        if set(data["margins"]) != set(METRICS):
            raise ValueError
        items = [RuleIn(metric=metric, margin=data["margins"][metric]) for metric in METRICS]
    except (KeyError, TypeError, ValueError):
        raise SystemExit("Некоректний формат налаштувань.") from None
    for item in items:
        publish(db, item)
    db.add(Audit(action="settings.import"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("promote", "demote", "enable", "disable"):
        commands.add_parser(action).add_argument("email")
    commands.add_parser("accounts")
    commands.add_parser("audit")
    for action in ("settings-export", "settings-import"):
        commands.add_parser(action).add_argument("path", nargs="?", type=Path)
    args = parser.parse_args()
    with Session(engine) as db, db.begin():
        if args.action == "accounts":
            for row in db.execute(select(User.id, User.role, User.active).order_by(User.id)):
                print(*row, sep="\t")
        elif args.action == "audit":
            events = db.scalars(
                select(Audit)
                .where(or_(
                    Audit.action.startswith("account."),
                    Audit.action.in_(("role.admin", "rule.publish", "settings.import")),
                ))
                .order_by(Audit.id.desc())
            )
            for event in events:
                print(event.created_at.isoformat(), event.action, event.actor_id, event.object_id, sep="\t")
        elif args.action == "settings-export":
            if args.path is None:
                settings_export(db, sys.stdout)
            else:
                with args.path.open("x", encoding="utf-8") as out:
                    settings_export(db, out)
        elif args.action == "settings-import":
            if args.path is None:
                settings_import(db, sys.stdin)
            else:
                with args.path.open(encoding="utf-8-sig") as inp:
                    settings_import(db, inp)
        else:
            change_account(db, args.email, args.action)


if __name__ == "__main__":
    main()
