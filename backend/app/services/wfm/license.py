"""Előfizetési licenc: sávok, fiók- és dolgozó-limitek, lejárat-kezelés.

A licenc egyetlen sor a license_settings táblában. Sor NÉLKÜL a rendszer
korlátlan (a saját példányunk); bérelt példányon az üzemeltető állítja be a
sávot a Beállításokban. Lejárat után türelmi idő jár (GRACE_DAYS), utána a
rendszer csak-olvasásra vált — adat nem vész el, csak az írás áll meg.
"""

from __future__ import annotations

import time as _time
from datetime import date

from fastapi import Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db
from app.models import Employee, LicenseSettings, User

# Kapcsolható extra modulok — minden más funkció az alap-csomag része.
# NULL enabled_modules = MINDEN modul megy (saját/X-Presso példány).
MODULES = (
    "billing", "gls", "labels", "ai", "portal", "support",
    "mpl", "foxpost", "dpd", "bugreport", "cashbook", "szamlazz",
    "cashbox", "stats", "tiered", "stocktake", "saferpay",
    "warehouse",  # raktár: saját raktár, átadások, raktármozgások (Flotta-kapcsoló)
    "parts",  # alkatrész-raktár (ERP-szerű helykódos készlet) — alapból KI
    "worktime",  # munkaidő-mérés munkalaponként (timer + vezetői statisztika) — alapból KI
    "tools",  # szerszám-nyilvántartás: kinél mi van, ellenőrzés/kalibrálás esedékesség (137. kör)
    "learning",  # X-Learning: oktatóanyagok, teszt, oklevél — külön felület a dolgozónak (142. kör)
    "mailing",  # Levélküldés: egyedi e-mail egy címre vagy minden e-mailes partnernek (158. kör)
    "warehouse_locations",  # Tárhelyezett raktár: sor/állás/szint/fakk, berakás, áthelyezés, címkék (161. kör)
    "integrations",  # Kimenő webhookok + olvasó API-kulcsok (187. kör)
    "fleet",  # Telemetria → Autók: iTrack flottakövetés (197. kör)
    "clock_location",  # Helyadat a blokkolásnál + telefonos blokkolás, távolság a telephelytől (191. kör)
    "price_indexation",  # Áremelés / indexálás: partner-kör, mérték, hatály, értesítő levél, visszavonás (184. kör)
    # 116. kör: MINDEN menüpont kapcsolható (többféle raktár-/szerviz-profil).
    # A vezérlőpult, a beállítások, a kézikönyv és a roadmap az alap — nem kapcsolható.
    "calendar", "tasks", "service", "intake", "handover", "pickup", "quotes",
    "employees", "schedule", "attendance", "timeoff", "payroll",
    "partners", "contracts", "machines", "products", "map",
    "settlements", "agent_report", "delivery", "orders", "import_export",
    "automation", "audit",
)

# Modul-függőségek: ha A be van kapcsolva, a felsoroltak is hatályosak
# (különben a felület lyukas lenne — pl. feladat dolgozó nélkül). A
# lezárást az effective_modules számolja, a pult csak jelzi.
MODULE_REQUIRES: dict[str, tuple[str, ...]] = {
    "tasks": ("employees",),
    "schedule": ("employees",),
    "attendance": ("employees",),
    "timeoff": ("employees",),
    "payroll": ("employees", "attendance"),
    "worktime": ("tasks",),
    "tools": ("employees",),
    "learning": ("employees",),
    "handover": ("tasks",),
    "pickup": ("tasks",),
    "service": ("machines", "partners"),
    "intake": ("machines",),
    "contracts": ("partners",),
    "price_indexation": ("contracts",),
    "clock_location": ("attendance",),
    "quotes": ("partners",),
    "settlements": ("partners", "products"),
    "tiered": ("settlements",),
    "agent_report": ("settlements",),
    "cashbox": ("employees",),
    "map": ("partners",),
    "delivery": ("partners", "products"),
    "orders": ("products", "partners"),
    "stocktake": ("warehouse",),
    "warehouse_locations": ("warehouse",),
    "parts": ("warehouse",),
    "portal": ("partners",),
    "support": ("machines",),
    "saferpay": ("machines",),
    "stats": ("settlements",),
    "cashbook": ("settlements",),
}


def close_modules(keys: list[str]) -> list[str]:
    """Függőségekkel lezárt modul-lista (sorrend: katalógus szerint)."""
    wanted = {k for k in keys if k in MODULES}
    changed = True
    while changed:
        changed = False
        for k in list(wanted):
            for req in MODULE_REQUIRES.get(k, ()):
                if req not in wanted:
                    wanted.add(req)
                    changed = True
    return [m for m in MODULES if m in wanted]


# 140. kör: iparág-profilok — melyik modulok LÁTSZANAK (a többi elrejtve, a licenc
# marad). A függőségek (close_modules) visszahozzák, ami egy látható modulhoz kell.
INDUSTRY_PROFILES: dict[str, tuple[str, ...]] = {
    "coffee": tuple(MODULES),  # kávégép-bérlet és bizomány: minden
    "service": (
        "machines", "partners", "contracts", "service", "intake", "quotes", "handover", "pickup",
        "tasks", "parts", "tools", "worktime", "employees", "schedule", "attendance", "timeoff",
        "payroll", "calendar", "support", "stats", "automation", "audit", "import_export", "labels",
        "billing", "szamlazz", "ai", "bugreport", "warehouse", "stocktake", "products",
    ),
    "field": (
        "tasks", "map", "worktime", "tools", "parts", "service", "machines", "partners", "contracts",
        "employees", "schedule", "attendance", "timeoff", "payroll", "calendar", "stats", "automation",
        "audit", "support", "ai", "bugreport", "import_export", "warehouse", "products",
    ),
    "hr": (
        "employees", "schedule", "attendance", "timeoff", "payroll", "calendar", "worktime",
        "audit", "import_export", "bugreport",
    ),
}


def _licensed_modules(row: LicenseSettings | None) -> list[str] | None:
    """A licenc szerinti modul-lista (None = minden)."""
    if row is not None and row.enabled_modules is not None:
        if "*" in row.enabled_modules:  # explicit "minden modul" (X-Presso mód)
            return None
        return close_modules(list(row.enabled_modules))
    from app.core.config import get_settings
    env = get_settings().default_modules
    if env is None:
        return None
    return close_modules([p.strip() for p in env.split(",")])


def effective_modules(row: LicenseSettings | None) -> list[str] | None:
    """A hatályos modul-lista: a licenc-sor beállítása, annak hiányában a
    WFM_DEFAULT_MODULES env (bérelt példányon üres = csak alap), env nélkül
    None = minden modul (saját példány). 140. kör: a cég által elrejtett
    modulok (hidden_modules) kivonva — a függőségek lezárva."""
    base = _licensed_modules(row)
    hidden = set(row.hidden_modules or []) if row is not None else set()
    if not hidden:
        return base
    pool = base if base is not None else list(MODULES)
    return close_modules([m for m in pool if m not in hidden])


async def module_enabled(db: AsyncSession, key: str) -> bool:
    """Igaz, ha a modul elérhető ezen a példányon (üzleti logikán belüli
    ellenőrzéshez — router-szinten a require_module való)."""
    row = await get_license_row(db)
    modules = effective_modules(row)
    return modules is None or key in modules


def require_module(key: str):
    """Router-függőség: 403, ha a modul nincs bekapcsolva ezen a példányon."""

    async def dep(db: AsyncSession = Depends(get_db)) -> None:
        row = await get_license_row(db)
        modules = effective_modules(row)
        if modules is None:
            return  # tiltólista nélkül minden megy
        if key not in modules:
            raise HTTPException(
                status_code=403,
                detail={"code": "license.module_disabled", "module": key},
            )

    return dep


# Sávok: fiók = belépős felhasználó, dolgozó = aktív munkavállalói törzsadat.
PLANS: dict[str, dict] = {
    "s": {"max_users": 2, "max_employees": 5},
    "m": {"max_users": 5, "max_employees": 15},
    "l": {"max_users": 12, "max_employees": 40},
    "xl": {"max_users": None, "max_employees": None},
}
GRACE_DAYS = 14
# Próbaidő lejárta után rövidebb a türelmi idő — a próba nem nyúlik a végtelenbe.
TRIAL_GRACE_DAYS = 3

# A lejárat-középréteg minden írásnál fut — rövid ideig gyorsítótárazunk,
# hogy ne menjen kérésenként adatbázis-lekérdezés.
_CACHE_TTL = 60.0
_cache: dict = {"at": 0.0, "value": None}


def invalidate_cache() -> None:
    _cache["at"] = 0.0
    _cache["value"] = None


async def get_license_row(db: AsyncSession) -> LicenseSettings | None:
    return (
        await db.execute(select(LicenseSettings).where(LicenseSettings.id == 1))
    ).scalar_one_or_none()


def limits_for(row: LicenseSettings | None) -> dict:
    """A hatályos limitek: sáv + esetleges egyedi felülírás. Ismeretlen
    (Flotta-oldali egyedi) csomagkódnál a limitek az override-okból jönnek —
    a Flotta hozzárendeléskor mindig explicit átküldi őket."""
    if row is None:
        return {"plan": "xl", "max_users": None, "max_employees": None,
                "learning_plan": None, "learning_max_users": None}
    base = PLANS.get(row.plan, {"max_users": None, "max_employees": None})
    lim = {
        "plan": row.plan,
        "max_users": row.max_users_override
        if row.max_users_override is not None else base["max_users"],
        "max_employees": row.max_employees_override
        if row.max_employees_override is not None else base["max_employees"],
        "learning_plan": row.learning_plan,
        "learning_max_users": row.learning_max_users,
    }
    # 142. kör: X-Learning csomag — a tanulói fiókok a fiók-limithez adódnak
    # (korlátlan X-Learning csomag = korlátlan fiók)
    if row.learning_plan:
        if row.learning_max_users is None:
            lim["max_users"] = None
        elif lim["max_users"] is not None:
            lim["max_users"] = lim["max_users"] + row.learning_max_users
    return lim


def license_state(row: LicenseSettings | None, today: date | None = None) -> dict:
    """ok | grace | expired — és hány nap van hátra (a türelmi időből is)."""
    today = today or date.today()
    if row is None or row.valid_until is None:
        return {"state": "ok", "days_left": None, "grace_days_left": None}
    days = (row.valid_until - today).days
    if days >= 0:
        return {"state": "ok", "days_left": days, "grace_days_left": None}
    grace = TRIAL_GRACE_DAYS if getattr(row, "is_trial", False) else GRACE_DAYS
    grace_left = grace + days  # days negatív
    if grace_left >= 0:
        return {"state": "grace", "days_left": days, "grace_days_left": grace_left}
    return {"state": "expired", "days_left": days, "grace_days_left": 0}


async def usage(db: AsyncSession) -> dict:
    # 170. kör: az üzemeltetői (X-systems) fiókok és kartonjaik nem számítanak
    # a cég licencébe
    users = (
        await db.execute(select(func.count()).select_from(User).where(User.is_operator.is_(False)))
    ).scalar_one()
    employees = (
        await db.execute(
            select(func.count()).select_from(Employee)
            .join(User, User.id == Employee.user_id)
            .where(Employee.status == "active", User.is_operator.is_(False))
        )
    ).scalar_one()
    return {"users": int(users), "employees": int(employees)}


async def check_capacity(db: AsyncSession, *, new_users: int = 0, new_employees: int = 0) -> None:
    """422, ha az új fiók/dolgozó már nem fér a licencbe."""
    row = await get_license_row(db)
    lim = limits_for(row)
    if lim["max_users"] is None and lim["max_employees"] is None:
        return
    used = await usage(db)
    if lim["max_users"] is not None and used["users"] + new_users > lim["max_users"]:
        raise HTTPException(
            status_code=422,
            detail={"code": "license.user_limit", "limit": lim["max_users"]},
        )
    if (
        lim["max_employees"] is not None
        and used["employees"] + new_employees > lim["max_employees"]
    ):
        raise HTTPException(
            status_code=422,
            detail={"code": "license.employee_limit", "limit": lim["max_employees"]},
        )


async def expired_now(session_factory) -> bool:
    """A lejárat-középréteg gyors kérdése (gyorsítótárral): írás-tiltás kell-e."""
    now = _time.monotonic()
    if _cache["value"] is not None and now - _cache["at"] < _CACHE_TTL:
        return _cache["value"]
    async with session_factory() as db:
        row = await get_license_row(db)
    value = license_state(row)["state"] == "expired"
    _cache["at"] = now
    _cache["value"] = value
    return value
