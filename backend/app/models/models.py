"""Database models — Iwfm workforce management.

Sensitive employee identifiers (adóazonosító jel, TAJ szám, bankszámlaszám,
bér) are stored Fernet-encrypted in ``*_encrypted`` LargeBinary columns and
never in plaintext. See app/core/crypto.py.

Types are kept portable (sa.Uuid / JSON / LargeBinary) so the same models run
on PostgreSQL (Railway) and SQLite (local dev/tests).
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    String,
    Text,
    Time,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class User(Base):
    """Login account. Every employee has one; admins/managers run the system."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        UniqueConstraint("username", name="uq_users_username"),
        Index("uq_users_ical_token", "ical_token", unique=True),
    )
    # A role bármely roles.key lehet (beépített + saját szerepkörök, RBAC v2)

    id: Mapped[uuid.UUID] = _uuid_pk()
    # Belépés email-lel VAGY sima felhasználónévvel — bármely szerepkörnél
    # elég az egyik (email nélküli dolgozónak felhasználónév jár).
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="employee")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 170. kör: üzemeltetői (X-systems) fiók — a Flotta-pultból kérve, a cég
    # adminjának jóváhagyásával jön létre; mindig admin jogkörű, nem számít a
    # licenc fiók-limitjébe, és a felületen piros sáv jelzi a belépését.
    is_operator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 180. kör: utoljára mikor járt a rendszerben (csak üzemeltetői fiókon tartjuk karban, 5 percenként)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A kiadott JWT-k érvényességi pecsétje: növelésekor minden korábbi token
    # érvénytelenné válik (jelszóváltás / kényszerített kijelentkeztetés).
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 148. kör: saját 6 jegyű szám a dolgozói karton nélküli (admin/vezetői) fiókoknak
    # is — ezzel kapcsolják össze a Telegramot a bottal (kétlépcsős belépés kódjai)
    user_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 182. kör: egyszeri, 10 percig élő összekapcsoló kód (a törzsszám helyett)
    tg_link_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    tg_link_code_expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 189. kör: privát iCal-előfizetési token (feladatok, műszakok, távollét a telefon naptárában)
    ical_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Elmentett aláírás-minta (PNG data URL) — munkalapon egy kattintással
    # beszúrható a dolgozói aláíráshoz.
    signature_sample: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Helyettes a távollét (jóváhagyott szabadság/betegség) idejére — a
    # felelős-képviselői értesítések ilyenkor hozzá futnak be.
    substitute_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_users_substitute"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Employee(Base):
    """Employee master record (HR törzsadat).

    Field set covers what Hungarian payroll (bérszámfejtés) needs: személyes
    adatok, azonosítók (adóazonosító jel, TAJ), lakcím, bankszámla, munkaügyi
    adatok (FEOR, munkakör, heti óraszám, bér). Sensitive identifiers are
    encrypted at rest; list/detail responses expose only masked values unless
    the caller has admin rights and explicitly requests reveal (audited).
    """

    __tablename__ = "employees"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_employees_user"),
        Index("uq_employees_code", "employee_code", unique=True),
        CheckConstraint(
            "employment_type IN ('full_time','part_time')", name="ck_employees_emp_type"
        ),
        CheckConstraint(
            "contract_type IN ('indefinite','fixed_term')", name="ck_employees_contract"
        ),
        CheckConstraint("wage_type IN ('monthly','hourly')", name="ck_employees_wage_type"),
        CheckConstraint("status IN ('active','inactive')", name="ck_employees_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # 6 jegyű törzsszám — a blokkoló-terminál (kiosk) azonosítója.
    # Nullable a meglévő sorok migrációja miatt; induláskor backfill tölti.
    employee_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    # A dolgozó privát Telegram-csevegése (a botnak küldött egyszeri kóddal
    # kapcsolódik, 182. kör) — a személyre szóló értesítések (pl. kiosztott feladat) ide.
    telegram_chat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tg_link_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    tg_link_code_expires: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # --- személyes adatok ---
    last_name: Mapped[str] = mapped_column(String(128), nullable=False)
    first_name: Mapped[str] = mapped_column(String(128), nullable=False)
    birth_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    mother_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    birth_place: Mapped[str | None] = mapped_column(String(128), nullable=True)
    birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    citizenship: Mapped[str] = mapped_column(String(64), nullable=False, default="magyar")

    # --- elérhetőség / cím ---
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    address: Mapped[str | None] = mapped_column(String(512), nullable=True)  # állandó lakcím
    residence_address: Mapped[str | None] = mapped_column(String(512), nullable=True)  # tartózkodási

    # --- érzékeny azonosítók (titkosítva) + maszkolt megjelenítés ---
    tax_id_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    tax_id_masked: Mapped[str | None] = mapped_column(String(16), nullable=True)
    taj_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    taj_masked: Mapped[str | None] = mapped_column(String(16), nullable=True)
    bank_account_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    bank_account_masked: Mapped[str | None] = mapped_column(String(16), nullable=True)
    wage_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)

    # --- munkaügyi adatok ---
    hire_date: Mapped[date] = mapped_column(Date, nullable=False)
    termination_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    job_title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    feor_code: Mapped[str | None] = mapped_column(String(8), nullable=True)  # FEOR-08
    employment_type: Mapped[str] = mapped_column(String(16), nullable=False, default="full_time")
    contract_type: Mapped[str] = mapped_column(String(16), nullable=False, default="indefinite")
    weekly_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=40)
    wage_type: Mapped[str] = mapped_column(String(16), nullable=False, default="monthly")
    annual_leave_days: Mapped[int] = mapped_column(Integer, nullable=False, default=20)  # Mt. 116.§ alapszabadság
    # Bérszámfejtés alapja: 'attendance' = blokkolás (jelenlét) szerint,
    # 'schedule' = a közzétett beosztás szerint — dolgozónként kapcsolható.
    payroll_source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="attendance"
    )
    # --- munkaidő-nyilvántartás (117. kör, spec 11.3: dolgozói réteg) ---
    # Telephely neve — a havi nyilvántartás PDF ez alapján csoportosít.
    site: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Vasárnapi pótlék (Mt. 140. §) jár-e: None = a céges alapértelmezés.
    sunday_bonus: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # 155. kör (8fba1fe9): havi béres dolgozó rögzített munkaideje — a munkaidő-
    # nyilvántartás PDF ezt mutatja minden munkanapra (blokkolás / beosztás helyett)
    fixed_work_start: Mapped[time | None] = mapped_column(Time, nullable=True)
    fixed_work_end: Mapped[time | None] = mapped_column(Time, nullable=True)
    # Műszakpótlékra jogosult (Mt. 141. §) — a lapon külön oszlop csak kérésre.
    shift_bonus: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # A pótlékok az alapbérbe építve (Mt. 145. §): az órák látszanak, a
    # bérprogram nem fizeti külön.
    bonus_in_base_salary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # Egyedi szünet-szabály: {minutes, per_hours, paid} — None = a céges.
    break_rule: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    # Alvállalkozó (számlás) — nem munkaviszonyos: csak név/cím/elérhetőség/
    # adószám/bankszámla kell; bármikor átváltható alkalmazottira és vissza.
    is_contractor: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Alvállalkozó CÉG: saját dolgozókkal — a munkalapot a cégre osztjuk,
    # belül ők döntik el, ki javít; minden más a külsős szervizessel azonos.
    is_company: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # Az alvállalkozó CÉG neve — a vezeték-/keresztnév a kapcsolattartóé.
    company_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Alvállalkozó CÉG szerelő-névsora (d8bde9e6): a munkalapon ebből választ,
    # az új beírt név automatikusan felkerül.
    company_technicians: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Alvállalkozó adószáma (ha számlaképes) — nem titkosított, céges adat.
    company_tax_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Heti elérhetőség a beosztás-generáláshoz: {"0": ["08:00","16:00"], …}
    # — kulcs a hét napja (0=hétfő … 6=vasárnap), érték [tól, ig]. None = nincs
    # megadva (a generálás kihagyja).
    availability: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Shift(Base):
    """One scheduled shift. ``end_time <= start_time`` means it crosses midnight.

    Draft shifts are visible only to managers; publishing (Mt. 97.§ (4): at
    least 168h before the shift starts, for at least one full week) makes them
    visible to the employee.
    """

    __tablename__ = "shifts"
    __table_args__ = (
        CheckConstraint("status IN ('draft','published')", name="ck_shifts_status"),
        CheckConstraint("break_minutes >= 0", name="ck_shifts_break"),
        Index("ix_shifts_employee_date", "employee_id", "work_date"),
        Index("ix_shifts_date", "work_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )
    work_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)
    break_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    role_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    location: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TimeOffRequest(Base):
    """Szabadság / távollét kérelem."""

    __tablename__ = "time_off_requests"
    __table_args__ = (
        CheckConstraint(
            "type IN ('annual','sick','unpaid','other','late_arrival','early_leave')", name="ck_timeoff_type"
        ),
        CheckConstraint(
            "status IN ('pending','approved','rejected','cancelled')", name="ck_timeoff_status"
        ),
        CheckConstraint("end_date >= start_date", name="ck_timeoff_range"),
        Index("ix_timeoff_employee", "employee_id", "start_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False, default="annual")
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 138. kör — részleges napi kérelem (később jövök / korábban megyek):
    at_time: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM"
    minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)  # mennyi időről van szó
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TimeEntry(Base):
    """Jelenléti bejegyzés (be-/kijelentkezés). Worked time = out - in - break."""

    __tablename__ = "time_entries"
    __table_args__ = (
        CheckConstraint("source IN ('self','manual')", name="ck_timeentry_source"),
        Index("ix_timeentry_employee", "employee_id", "clock_in"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )
    clock_in: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    clock_out: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    break_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shift_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("shifts.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="self")
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 160. kör (8fba1fe9): a dolgozó aláírása be- és kiblokkoláskor (PNG data URL) —
    # a munkaügyi ellenőrzés napi aláírt jelenlétet kér
    sign_in_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    sign_out_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 191. kör: helyadat be-/kiblokkoláskor {lat, lng, acc, site, dist_m, far, src, at}
    in_geo: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    out_geo: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    edited_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Task(Base):
    """Kiosztott feladat. A required_skill a későbbi AI-alapú, skill szerinti
    kiosztást készíti elő; most a kiosztó felületen segít szűrni."""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open','done','needs_more_work')", name="ck_tasks_status"
        ),
        Index("ix_tasks_employee_due", "employee_id", "due_date"),
        Index("ix_tasks_due", "due_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    # Elvégzés pillanatképe: mikor és ki zárta le (status -> done).
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Alvállalkozó CÉGEN BELÜL kiadva ennek a szerelőnek (87994b7c) — a
    # munkalap technician_name mezője ebből töltődik elő.
    technician_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    required_skill_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("skills.id", ondelete="SET NULL"), nullable=True
    )
    # Időkapu a partnernél + az átütemezés indoka (700ab5b2)
    visit_window: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reschedule_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # A szerelő átütemezés-kérése (113. kör): kötelező indok + javasolt nap.
    # A vezető a naptárban fogadja el (határidő-módosítás törli) vagy utasítja el.
    reschedule_request_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    reschedule_request_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reschedule_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Szervizjegyből kiosztott feladat: a jegy adatai (képekkel) a felelős
    # Feladataim nézetében is elérhetők — szerviz-jogosultság nélkül is.
    service_ticket_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("service_tickets.id", ondelete="SET NULL", name="fk_task_ticket"),
        nullable=True,
    )
    # Átvételből (elismervényből) kiadott munkalap-feladat — az átvétel-lista
    # ebből tudja, hogy a géphez MÁR van munkalap (nem adható ki még egyszer).
    intake_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("machine_intakes.id", ondelete="SET NULL", name="fk_task_intake"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    # 153. kör (x-presso 973cd4bb): automatikus átcsúsztatás — hányszor csúszott
    # a következő munkanapra, és mi volt az EREDETI határidő
    carry_over_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    original_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # 154. kör (Senzortech 481ab7f4): visszatérő / garanciális javítás — egy korábbi
    # munkához kellett visszamenni; a csapat- és egyéni statisztika ebből számol
    rework: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    rework_of_task_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OperatorUserRequest(Base):
    """170. kör: a Flotta-pult fiók-kérései és értesítései a cég adminjának.
    kind=create: új fiók kérése — pending → approved / declined / withdrawn /
    expired (az admin a felugró ablakban dönt). kind=delete: a pultból
    megszüntetett fiókról szóló értesítés — done → acked (az admin nyugtázta)."""

    __tablename__ = "operator_user_requests"
    __table_args__ = (Index("ix_opuserreq_status", "status"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="create")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    last_name: Mapped[str] = mapped_column(String(128), nullable=False)
    first_name: Mapped[str] = mapped_column(String(128), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="employee")
    with_employee: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_operator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    decline_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    reset_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LoginChallenge(Base):
    """Kétlépcsős belépés kihívása (147. kör): a jelszó után kiküldött egyszer
    használatos kód HASH-e, lejárattal és próbálkozás-számlálóval."""

    __tablename__ = "login_challenges"
    __table_args__ = (Index("ix_login_challenges_expires", "expires_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)  # telegram | email
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sends: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LearningMaterial(Base):
    """X-Learning tananyag (142. kör): szöveg (Markdown), YouTube-link, csatolmány;
    teszt-beállítás (véletlen kérdésszám), érvényesség hónapokban, külsős engedély,
    szerepkör szerinti automatikus kiosztás."""

    __tablename__ = "learning_materials"

    id: Mapped[uuid.UUID] = _uuid_pk()
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    video_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    validity_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    random_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    external_ok: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_roles: Mapped[list | None] = mapped_column(JSON, nullable=True)
    default_due_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 164. kör: rajzolt borító (ház-stílusú SVG) + halvány alapszín a csempéhez;
    # üresen a rendszer a címből/kategóriából választ illusztrációt
    cover_svg: Mapped[str | None] = mapped_column(Text, nullable=True)
    cover_color: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class LearningAttachment(Base):
    __tablename__ = "learning_attachments"
    __table_args__ = (Index("ix_learning_att_material", "material_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    material_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("learning_materials.id", ondelete="CASCADE"), nullable=False)
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LearningQuestion(Base):
    __tablename__ = "learning_questions"
    __table_args__ = (Index("ix_learning_q_material", "material_id", "sort"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    material_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("learning_materials.id", ondelete="CASCADE"), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # [{text, correct}]
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class LearningAssignment(Base):
    """Kiosztás dolgozónként — a dolgozó csak a sajátjait látja."""

    __tablename__ = "learning_assignments"
    __table_args__ = (
        UniqueConstraint("material_id", "employee_id", name="uq_learning_assignment"),
        Index("ix_learning_asg_employee", "employee_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    material_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("learning_materials.id", ondelete="CASCADE"), nullable=False)
    employee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")  # manual | role
    assigned_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    reminded_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LearningAttempt(Base):
    __tablename__ = "learning_attempts"
    __table_args__ = (Index("ix_learning_attempt_asg", "assignment_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    assignment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("learning_assignments.id", ondelete="CASCADE"), nullable=False)
    employee_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    score_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    answers: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Tool(Base):
    """Szerszám / mérőeszköz (137. kör): kinél van, állapot, következő
    ellenőrzés (kalibrálás, érintésvédelem…); a mozgások a ToolEvent-ben."""

    __tablename__ = "tools"
    __table_args__ = (
        Index("ix_tools_holder", "holder_employee_id"),
        Index("ix_tools_next_check", "next_check"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    serial_no: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    holder_employee_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    next_check: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_check: Mapped[date | None] = mapped_column(Date, nullable=True)
    check_interval_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ToolEvent(Base):
    """Szerszám-napló: átadás (kitől kinek), ellenőrzés, állapotváltás."""

    __tablename__ = "tool_events"
    __table_args__ = (Index("ix_tool_events_tool", "tool_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    tool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tools.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # handover | check | status
    from_employee_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    to_employee_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    actor_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TaskHelper(Base):
    """Csapatos munkavégzés (136. kör): a feladat fő felelőse mellett további
    szerelők — ők is látják a feladatot a Feladataim nézetben, kommentelhetnek,
    mérik a saját idejüket, a munkalap és a beépítés közös."""

    __tablename__ = "task_helpers"
    __table_args__ = (
        UniqueConstraint("task_id", "employee_id", name="uq_task_helper"),
        Index("ix_task_helpers_employee", "employee_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TaskComment(Base):
    """A dolgozó (vagy vezető) megjegyzése a feladathoz."""

    __tablename__ = "task_comments"
    __table_args__ = (Index("ix_task_comments_task", "task_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    text: Mapped[str] = mapped_column(String(1000), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Worksheet(Base):
    """Munkalap — egy feladathoz egy. A dolgozó tölti ki a telefonján
    (elvégzett munka, anyagok, óra, aláírások), a vezető PDF-ben letölti."""

    __tablename__ = "worksheets"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_worksheets_task"),
        UniqueConstraint("serial", name="uq_worksheets_serial"),
        Index("uq_worksheets_rating_token", "rating_token", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    task_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    serial: Mapped[str] = mapped_column(String(20), nullable=False)  # ML-2026-0001 / KSZ-2026-0001
    # Külső szerviznek átadott gép munkalapja — külön sorszám-tartomány (KSZ-)
    # és külön nézet a sima munkalapoktól.
    external_service: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # A munkalap tárgy-gépe (KSZ-nél kötelező jellegű): ebből jön a
    # karbantartási díj alapértéke ÉS az auto-számlázás partnere.
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="SET NULL", name="fk_worksheets_asset"),
        nullable=True,
    )
    # Karbantartási díj (nettó): a gép díjából előtöltve, szabadon átírható.
    maintenance_fee: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Kedvezmény: a díj elengedve — ilyenkor NEM készül automatikus számla.
    fee_discount: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Auto-számlázás nyoma (mindkét aláírás után): Billingó-bizonylat + e-mail.
    billingo_document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    invoice_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    work_description: Mapped[str] = mapped_column(Text, nullable=False)
    # [{"name": "...", "qty": "...", "unit": "db"}, ...]
    materials: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Elvégzett munkák tételesen: [{name, price_net}] — soronként ár (nettó Ft).
    works: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Tudástár-mezők (687f2352): a szervizes hibaleírása és a megoldás; a
    # megoldás az ügyfél-példányra csak print_solution-nel kerül rá.
    problem_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    solution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    print_solution: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # A KSZ ügyfél-példányára (−1) szánt megjegyzés — a képviselő írja; a
    # szervizes belső leírása SOSEM kerül az ügyfél elé.
    customer_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A SZERVIZES ügyfélnek szánt megjegyzése — a munkalap ügyfél-példányán
    # és az ajánlat-elfogadó oldalon is megjelenik (árat nem tartalmazhat).
    public_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # HELYSZÍNI javítás: egyszerűsített munkalap — nincs ajánlat-folyamat,
    # a helyszínen a partner/ügyfél ÉS a munkát végző is aláírja.
    onsite: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # Cseregép a javítás idejére: a kiadott gép + pillanatkép (vonalkód,
    # számláló-állások a kiadáskor).
    loaner_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("assets.id", ondelete="SET NULL", name="fk_ws_loaner_asset"),
        nullable=True,
    )
    loaner_barcode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    loaner_counters: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Alvállalkozó cégnél: a cégen BELÜLI szerelő, aki a munkát végezte —
    # a díj a cég folyószámláján marad, a bontás szerelőnként látszik.
    technician_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Javítási konstrukciók (alternatív ajánlatok árral): [{name, cost_net,
    # price_net}] — a szervizes a saját díjával viszi fel, az ügyfél-példányra
    # a képviselő által beállított ár kerül.
    repair_options: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Gazdasági totálkár: a szervizes jelöli — az ajánlaton az ügyfél CSAK két
    # opció közül választhat: bevizsgálási díj VAGY lemond a gép tulajdonjogáról.
    total_loss: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Ügyfél-árajánlat a konstrukciókból: publikus link (token), állapot
    # (none → sent → accepted), és az ügyfél által kiválasztott opció neve.
    quote_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    quote_status: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    quote_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    quote_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quote_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quote_selected_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    quote_accepted_by: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # 145. kör (7ca9c6f6): hivatalos ajánlat sorszáma (AJ-ÉÉÉÉ-NNNN, kiküldéskor) és
    # az ügyfél PO-száma (az elfogadó oldalon adja meg, utólag szerkeszthető) —
    # mindkettő a munkalapra és a számla megjegyzésébe kerül
    quote_serial: Mapped[str | None] = mapped_column(String(32), nullable=True)
    po_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # 152. kör: ki küldte ki az ajánlatot — az ő elmentett aláírása kerül a
    # hivatalos ajánlat-PDF-re (ha nincs neki, a beállításokban feltöltött)
    quote_sent_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # A kész gépet elhoztuk a külsős szerelőtől — ekkor kap az ügyfél e-mailt,
    # hogy a javítás elkészült és a gép átvehető.
    picked_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Átadás az ügyfélnek: fizetési mód (cash/card), kedvezmény (= nem készül
    # számla), a fizetett nettó végösszeg és a Billingó-bizonylat. Az átadással
    # a munkalap lezárul, a feladat done lesz.
    handed_over_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    handover_payment_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    handover_discount: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    handover_total_net: Mapped[float | None] = mapped_column(Float, nullable=True)
    handover_document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    handover_due_days: Mapped[int | None] = mapped_column(Integer, nullable=True)  # átutalásnál (12a07799)
    # 173. kör (8fb91fca): számláló-állás az átadáskor — kötelező; az átadási
    # elismervényen az átvételkori állással és a lefőzött adaggal együtt
    handover_counter: Mapped[int | None] = mapped_column(Integer, nullable=True)
    handover_counters: Mapped[list | None] = mapped_column(JSON, nullable=True)
    hours_spent: Mapped[float | None] = mapped_column(Float, nullable=True)
    client_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    client_location: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # 208. kör: megrendelő / számlázási partner — ha az ügyfél utólag cég nevére
    # kér számlát: az átadási számla ERRE a partnerre megy a gép partnere / az
    # átvételi adatok helyett.
    billing_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    # PNG data URL-ek a képernyős aláírásról (max ~200KB, szerveroldalon ellenőrizve)
    employee_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Az ügyfél-aláíráshoz KÖTELEZŐEN begépelt név — az azonosítás biztos.
    client_signer_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # 186. kör: ügyfél-értékelés (1–5 csillag + mondat), tokenes publikus linkről
    # vagy a szerelő eszközén aláírás után; egyszer adható.
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    rated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rating_source: Mapped[str | None] = mapped_column(String(8), nullable=True)  # device | link
    rating_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Skill(Base):
    """Képesítés / készség (pl. targoncavezető, pénztár, elsősegély)."""

    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("name", name="uq_skills_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EmployeeSkill(Base):
    """Dolgozó ↔ skill összerendelés."""

    __tablename__ = "employee_skills"

    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True
    )
    skill_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("skills.id", ondelete="CASCADE"), primary_key=True
    )


class EmailSettings(Base):
    """SMTP beállítások az értesítésekhez — egyetlen sor (id=1).
    A jelszó Fernet-titkosítva tárolódik, a GET sosem adja vissza."""

    __tablename__ = "email_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    host: Mapped[str | None] = mapped_column(String(256), nullable=True)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=587)
    username: Mapped[str | None] = mapped_column(String(256), nullable=True)
    password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    from_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    use_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AISettings(Base):
    """AI szolgáltatók (Anthropic Claude / Google Gemini) — egyetlen sor (id=1).
    Az API kulcsok Fernet-titkosítva tárolódnak, a GET sosem adja vissza őket."""

    __tablename__ = "ai_settings"
    __table_args__ = (
        CheckConstraint(
            "active_provider IN ('none','anthropic','gemini')", name="ck_ai_provider"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    active_provider: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    anthropic_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    anthropic_model: Mapped[str] = mapped_column(
        String(64), nullable=False, default="claude-opus-4-8"
    )
    gemini_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    gemini_model: Mapped[str] = mapped_column(
        String(64), nullable=False, default="gemini-3.5-flash"
    )
    # Szerkeszthető feladat-kiosztási prompt-sablon (None = beépített alapértelmezés)
    assign_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MachineLabelTemplate(Base):
    """202. kör: gépcímke-sablon (szerkeszthető elrendezés). A beépítettek
    (builtin_key: card | band | header) átírhatók és visszaállíthatók; a „card”
    elrendezése zárt, csak a szövegei módosíthatók. Egy sablon aktív."""

    __tablename__ = "machine_label_templates"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    builtin_key: Mapped[str | None] = mapped_column(String(16), nullable=True)
    layout: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sort: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now(),
        onupdate=func.now(), nullable=False,
    )


class WorksheetSettings(Base):
    """Munkalap-PDF testreszabás — egyetlen sor (id=1). Céglogo, fejléc/lábléc,
    akcentusszín és mező-kapcsolók a kiállított munkalap kinézetéhez."""

    __tablename__ = "worksheet_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    company_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    company_address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    footer_text: Mapped[str | None] = mapped_column(String(512), nullable=True)
    accent_color: Mapped[str] = mapped_column(String(7), nullable=False, default="#1e40af")
    logo_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    logo_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 145. kör: ügyvezetői aláírás + cégbélyegző képe az árajánlat-PDF-hez
    signature_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    signature_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stamp_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    stamp_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    signer_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    signer_title: Mapped[str | None] = mapped_column(String(128), nullable=True)
    show_materials: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    labor_cost_per_hour: Mapped[float | None] = mapped_column(Float, nullable=True)  # 178. kör: szerelői óra önköltsége (gép-jövedelmezőség)
    # 185. kör: céges alap SLA (óra, munkanapokon) — szerződés nélküli partnerek jegyeire
    sla_response_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sla_resolve_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    show_hours: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    show_client_signature: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    show_comments: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Fotó-kötelezettség a lezáráshoz (131. kör): none = nincs, service = csak
    # gépes / szervizjegyes feladatnál, all = minden feladatnál; photo_min db.
    photo_policy: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    photo_min: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Az ügyfél-munkalap (−1) aljára kerülő garanciális feltételek — üresen a
    # beépített alapszöveg megy ki; adminból szerkeszthető.
    customer_footer_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Az átvételi elismervény aljára kerülő záradék (60 napos tárolás) —
    # üresen a beépített alapszöveg; adminból szerkeszthető.
    intake_footer_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Felmérési díj (nettó Ft) — az árajánlat "nem kérem a javítást"
    # opciójához; None = beépített alapérték (5000).
    survey_fee: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 155. kör: az elkészült-gép értesítő időpont-egyeztető telefonszáma (c15e4a82)
    # és a Godex-címke ügyeleti száma a gyári szám helyett (c066dc6d)
    pickup_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    label_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 200. kör: a gépcímke mérete a címkenyomtatón — 70x40 (új, „Kártya”) | 51x25 (régi VOID)
    label_size: Mapped[str] = mapped_column(String(8), nullable=False, default="70x40", server_default="70x40")
    # 157. kör (ef1cea75): fizetési útmutató minden számla megjegyzésének elejére
    # (üres = beépített szöveg; „-” = kikapcsolva)
    invoice_payment_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CashTransfer(Base):
    """Készpénz-átadás képviselők között — a címzett ELFOGADÁSÁVAL válik
    érvényessé (mint a termék-átadás): addig függőben van."""

    __tablename__ = "cash_transfers"
    __table_args__ = (
        Index("ix_cash_transfers_to", "to_user_id", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    from_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE", name="fk_ct_from"), nullable=False
    )
    to_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE", name="fk_ct_to"), nullable=False
    )
    amount: Mapped[float] = mapped_column(Float, nullable=False)  # Ft, bruttó
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TechLedger(Base):
    """Külsős szerelő folyószámlája: cost = a szerelő saját pénzéből vett
    alkatrész/szolgáltatás (a tartozásunkat NÖVELI), payout = átadáskor
    készpénzben kifizetett összeg (CSÖKKENTI). Az egyenleg a munkalap-díjakkal
    együtt: díjak + cost − payout."""

    __tablename__ = "tech_ledger"
    __table_args__ = (
        Index("ix_tech_ledger_emp", "employee_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    employee_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="CASCADE", name="fk_tl_emp"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # cost | payout
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    supplier: Mapped[str | None] = mapped_column(String(256), nullable=True)
    receipt_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_tl_user"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class CounterReport(Base):
    """A partner által (QR-oldalon) bejelentett számláló-állás — az
    elszámolás-űrlap ebből tölt elő; feldolgozottá a mentés teszi."""

    __tablename__ = "counter_reports"
    __table_args__ = (
        Index("ix_counter_reports_partner", "partner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("partners.id", ondelete="CASCADE", name="fk_creport_partner"),
        nullable=True,
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("assets.id", ondelete="CASCADE", name="fk_creport_asset"),
        nullable=True,
    )
    barcode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    counters: Mapped[list | None] = mapped_column(JSON, nullable=True)  # állásonként
    total: Mapped[int] = mapped_column(Integer, nullable=False)
    stock_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    reporter_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    settlement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("settlements.id", ondelete="SET NULL", name="fk_creport_settlement"),
        nullable=True,
    )


class WorksheetPhoto(Base):
    """A szervizes által a munkalaphoz csatolt fotók (javítás közbeni
    állapot-dokumentáció) — az admin a feladatnál látja őket."""

    __tablename__ = "worksheet_photos"

    id: Mapped[uuid.UUID] = _uuid_pk()
    worksheet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("worksheets.id", ondelete="CASCADE", name="fk_photo_worksheet"),
        nullable=False,
        index=True,
    )
    image: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    mime: Mapped[str] = mapped_column(String(32), nullable=False, default="image/jpeg")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class IntakePhoto(Base):
    """A gépátvételkor készített/csatolt fotók — az átvételi jegyhez (és így
    a belőle készülő munkalaphoz) kapcsolódó állapot-dokumentáció."""

    __tablename__ = "intake_photos"

    id: Mapped[uuid.UUID] = _uuid_pk()
    intake_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("machine_intakes.id", ondelete="CASCADE", name="fk_photo_intake"),
        nullable=False,
        index=True,
    )
    image: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    mime: Mapped[str] = mapped_column(String(32), nullable=False, default="image/jpeg")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class MachineIntake(Base):
    """Gép-átvétel: az ügyfél behozott gépének rögzítése (tartozékok, hibák)
    + nyomtatható átvételi elismervény (AT-ÉÉÉÉ-NNNN)."""

    __tablename__ = "machine_intakes"
    __table_args__ = (UniqueConstraint("serial", name="uq_machine_intakes_serial"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    serial: Mapped[str] = mapped_column(String(20), nullable=False)
    # Átvételkor kiadott cseregép vonalkódja — a munkalap létrejöttekor a
    # cseregép-mezőbe kerül (255777ce).
    loaner_barcode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="SET NULL", name="fk_intakes_asset"),
        nullable=True,
    )
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL", name="fk_intakes_partner"),
        nullable=True,
    )
    client_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    client_company: Mapped[str | None] = mapped_column(String(256), nullable=True)
    client_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    client_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    client_address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    accessories: Mapped[str | None] = mapped_column(Text, nullable=True)  # tartozékok
    faults: Mapped[str | None] = mapped_column(Text, nullable=True)  # hibaleírás
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # 173. kör (8fb91fca): számláló-állás átvételkor — kötelező, nem nulla; több
    # számlálós gépnél a lista is (counters), a counter az összeg. Az elismervényre
    # kerül, az átadásnál a lefőzött adag ebből számolódik.
    counter: Mapped[int | None] = mapped_column(Integer, nullable=True)
    counters: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Helyszíni átvétel (113. kör): a képernyőn aláírt elismervény — ügyfél-
    # aláírás + begépelt név, átvevő aláírása, időbélyeg; e-mailben az ügyfélnek.
    on_site: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    client_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_signer_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    employee_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_intakes_user"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LicenseSettings(Base):
    """Előfizetési licenc: sáv (S/M/L/XL), limitek és érvényesség. Egyetlen
    sor (id=1); sor nélkül a rendszer korlátlan — a saját, nem bérelt
    példányunk így fut."""

    __tablename__ = "license_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # s | m | l | xl — a sávok limitjeit a license szolgáltatás definiálja
    plan: Mapped[str] = mapped_column(String(16), nullable=False, default="xl")
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    # egyedi megállapodás esetén a sáv-limit felülírható
    max_users_override: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_employees_override: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 142. kör: X-Learning csomag a Flottából — a tanulói fiókok a fiók-limithez
    # ADÓDNAK (learning_max_users; None a csomag mellett = korlátlan fiók)
    learning_plan: Mapped[str | None] = mapped_column(String(16), nullable=True)
    learning_max_users: Mapped[int | None] = mapped_column(Integer, nullable=True)
    customer_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Bekapcsolt extra modulok listája (billing/gls/labels/ai/portal/support).
    # NULL = MINDEN modul megy (a saját, X-Presso példány így fut — az új
    # modulok nála kapcsolgatás nélkül, azonnal élnek).
    enabled_modules: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 140. kör: a cég által elrejtett modulok (a licencen belül) + választott iparág-profil
    hidden_modules: Mapped[list | None] = mapped_column(JSON, nullable=True)
    industry_profile: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # A Flotta-pult által lenyomott csomag-katalógus (név/limit/ár lista) —
    # az ügyfél-oldali "Elérhető csomagok" kártyák ebből épülnek.
    plan_catalog: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # A Flotta-pult által lenyomott termék-roadmap (115. kör) — a 🗺 Roadmap
    # menü ebből olvas; termék-szintű, példány-adatot nem tartalmaz.
    roadmap: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # A Flotta-pultból lenyomott munkajogi szabály-felülírások (117. kör):
    # [{valid_from, sunday_pct, …}] — a labor_rules.rules_for() egyesíti a
    # kódban élő készletekkel; azonos hatály-dátumnál ez nyer.
    labor_rules_override: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Az ügyfél csomagváltás-kérése — a Flotta-pultban jelenik meg, a
    # jóváhagyás (operator licenc-mentés) törli.
    requested_plan: Mapped[str | None] = mapped_column(String(16), nullable=True)
    requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    requested_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Próbaidős példány (a Flotta állítja a regisztrációkor): külön banner a
    # felületen és rövidebb türelmi idő a lejárat után.
    is_trial: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # A csomagváltás-kéréshez választott számlázási ciklus: monthly | yearly
    requested_cycle: Mapped[str | None] = mapped_column(String(8), nullable=True)


class GlsSettings(Base):
    """MyGLS (GLS Hungary) integráció — egyetlen sor (id=1). A jelszó
    Fernet-titkosítva, write-only; a feladó-adatok a címkék PickupAddress-e."""

    __tablename__ = "gls_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    username: Mapped[str | None] = mapped_column(String(320), nullable=True)
    password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    client_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Címke-formátum: A4_2x2 | A4_4x1 | Thermo (MyGLS TypeOfPrinter)
    printer_type: Mapped[str] = mapped_column(String(16), nullable=False, default="A4_2x2")
    sender_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    sender_zip: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sender_city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sender_street: Mapped[str | None] = mapped_column(String(256), nullable=True)
    sender_house: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sender_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sender_email: Mapped[str | None] = mapped_column(String(320), nullable=True)


class BugReport(Base):
    """Hibabejelentés a tesztelőktől: oldal + leírás + képernyőkép +
    súlyosság; a triázs és a javítás-visszajelzés státusz-mezőn fut."""

    __tablename__ = "bug_reports"
    __table_args__ = (
        Index("ix_bugs_status", "status", "created_at"),
        Index("ix_bugs_kind", "kind", "created_at"),  # 118. kör: hiba / ötlet szűrés
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    page_url: Mapped[str] = mapped_column(String(512), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    # blocker | major | minor | cosmetic
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="minor")
    # 118. kör: a jegy fajtája — bug (hiba) | idea (fejlesztési ötlet). Az ötlet
    # ugyanazon a szálon fut (kérdés / válasz / felugró ablak), de más a
    # státusz-készlete: new → considering → planned → done | declined.
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="bug", server_default="bug")
    # Ötletnél: a bejelentő szerinti fontosság 1 (jó lenne) … 3 (nagyon kell).
    priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # new | confirmed | duplicate | rejected | resolved | closed | reopened
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new")
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    screenshot: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    screenshot_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reporter_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_bug_reporter"),
        nullable=True,
    )
    reporter_name: Mapped[str] = mapped_column(String(128), nullable=False, default="?")
    # összetartozó hibák kötegelése egy javítási feladatba
    fix_group: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=lambda: datetime.now(UTC)
    )
    # Párbeszéd-szál (114. kör): mikor látta utoljára a szálat a bejelentő,
    # ill. az üzemeltető — ebből számoljuk az „olvasatlan válasz” jelzést.
    reporter_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    operator_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BugComment(Base):
    """Hozzászólás egy hibajegyen (114. kör): az üzemeltető kérdez és
    visszadobja a jegyet (needs_info), a bejelentő válaszol (answered) — a
    teljes szál a jegy mellett marad, a pult és a bejelentő is látja."""

    __tablename__ = "bug_comments"
    __table_args__ = (Index("ix_bug_comments_bug", "bug_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    bug_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("bug_reports.id", ondelete="CASCADE", name="fk_bug_comment_bug"),
        nullable=False,
    )
    author_kind: Mapped[str] = mapped_column(String(16), nullable=False)  # operator | admin | reporter
    author_name: Mapped[str] = mapped_column(String(128), nullable=False, default="?")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class CourierSettings(Base):
    """Futár-hitelesítő adatok futáronként (mpl/foxpost/dpd) — a teljes
    konfiguráció Fernet-titkosított JSON, write-only."""

    __tablename__ = "courier_settings"

    carrier: Mapped[str] = mapped_column(String(16), primary_key=True)
    config_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SaferpaySettings(Base):
    """Saferpay (Worldline) QR-fizetés beállításai — egyetlen sor (id=1).
    Az API-jelszó Fernet-titkosítva, write-only. A kávégépes QR-fizetés
    (saferpay licenc-modul) hitelesítő adatai."""

    __tablename__ = "saferpay_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    customer_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    terminal_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    api_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    api_password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="HUF")
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=lambda: datetime.now(UTC)
    )


class PaymentProduct(Base):
    """QR-fizetéses kávégép-menü: terméknév + ár, opcionálisan egy gépre
    szűkítve (üres machine_code = minden gép). A gép a /api/pay/menu
    végpontról olvassa; rendelésnél az ár INNEN jön, nem a géptől."""

    __tablename__ = "payment_products"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    price_huf: Mapped[float] = mapped_column(Float, nullable=False)
    machine_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=lambda: datetime.now(UTC)
    )


class VendingMachine(Base):
    """Vending (kávé-) gép nyilvántartás + telemetria-pillanatkép. A gép a
    saját API-kulcsával jelent a /api/pay/telemetry végpontra; a kulcsot az
    admin generálja és viszi fel a gépre."""

    __tablename__ = "vending_machines"
    __table_args__ = (
        UniqueConstraint("machine_code", name="uq_vending_machine_code"),
        Index("ix_vending_machines_partner", "partner_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    api_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    telemetry: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # utolsó pillanatkép
    # 133. kör: melyik partnernél áll a gép → esedékességi lista / útvonal a telemetriából
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    # adminból sorba tett parancsok az ügynöknek (a következő pingnél elviszi)
    pending_commands: Mapped[list | None] = mapped_column(JSON, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)  # a gép publikus IP-je (utolsó kérés)
    geo: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # IP-alapú hely-becslés {city, country, lat, lon, ip, at}
    # Promóció: ha igaz, a gépen csak a mi képeink maradnak az adott mappában
    # (a gyári képeket az ügynök a saját mentés-mappájába teszi át).
    promo_exclusive_making: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    promo_exclusive_screensaver: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=lambda: datetime.now(UTC)
    )


class VendingPromo(Base):
    """Promóciós kép egy géphez: az admin tölti fel (1280×800 JPEG), az ügynök
    a gép Jetinno/MakingImage (készítés közbeni képek) vagy Jetinno/ScreenProtect
    (képernyővédő) mappájába teszi, és visszajelez (delivered/failed)."""

    __tablename__ = "vending_promos"
    __table_args__ = (
        Index("ix_vending_promos_machine", "machine_id", "slot", "sort_order"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vpromo_machine"),
        nullable=False,
    )
    slot: Mapped[str] = mapped_column(String(16), nullable=False)  # making | screensaver
    filename: Mapped[str] = mapped_column(String(128), nullable=False)  # a gépen: xadmin_…jpg
    title: Mapped[str] = mapped_column(String(256), nullable=False)  # eredeti fájlnév
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, default="image/jpeg")
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    width: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    height: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thumb: Mapped[str | None] = mapped_column(Text, nullable=True)  # data-URL bélyegkép
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # pending → delivered | failed; törléskor remove_pending → (ügynök visszajelez) → sor törölve
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentRelease(Base):
    """A gépekre telepíthető X-admin config (ügynök) APK-k: az admin tölti fel,
    a gép a saját kulcsával kérdezi a legújabbat és tölti le (online frissítés)."""

    __tablename__ = "agent_releases"
    __table_args__ = (UniqueConstraint("version_code", name="uq_agent_release_code"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    version_code: Mapped[int] = mapped_column(Integer, nullable=False)
    version_name: Mapped[str] = mapped_column(String(32), nullable=False)
    filename: Mapped[str] = mapped_column(String(128), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


# ─── Alkatrész-raktár (parts modul) — a termék-raktártól FÜGGETLEN ──────────


class PartsWarehouse(Base):
    """Alkatrész-raktár helykódos szerkezettel: oszlopok (A, B, C…) × sorok
    (1..N). kind: central (telephely) | vehicle (szerelő autója, owner_user_id)."""

    __tablename__ = "parts_warehouses"
    __table_args__ = (
        CheckConstraint("kind IN ('central','vehicle','quarantine')", name="ck_parts_wh_kind"),
        Index("ix_parts_warehouses_name", "name"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="central")
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_parts_wh_owner"), nullable=True
    )
    columns: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # ["A","B",…]
    rows: Mapped[int] = mapped_column(Integer, nullable=False, default=10)  # 1..rows (bővíthető)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Raktáronkénti jog: ha nem üres, csak ezek a user-ek (és az admin) mozgathatnak itt
    managers: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Part(Base):
    """Alkatrész-cikktörzs."""

    __tablename__ = "parts"
    __table_args__ = (
        UniqueConstraint("sku", name="uq_parts_sku"),
        Index("ix_parts_name", "name"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    manufacturer_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # 154. kör (Senzortech aa541fa1): opcionális vonalkód (EAN / gyári címke) —
    # a cikkszámtól független, szkennelésnél és keresésnél ez is találat
    barcode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="db")
    min_stock: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    price_net: Mapped[float | None] = mapped_column(Float, nullable=True)  # eladási nettó (ajánlatba)
    cost_net: Mapped[float | None] = mapped_column(Float, nullable=True)  # beszerzési nettó
    supplier: Mapped[str | None] = mapped_column(String(256), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # ERP-körök: garancia (hónap), preferált beszállító, újrarendelési célszint,
    # mozgó átlagár, csomagolási egység (1 pack_unit = pack_qty unit),
    # kompatibilis géptípusok, helyettesítő cikkek (id-k), ABC-osztály.
    warranty_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    reorder_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    pack_unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    pack_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    compatible_models: Mapped[list | None] = mapped_column(JSON, nullable=True)
    substitutes: Mapped[list | None] = mapped_column(JSON, nullable=True)
    abc_class: Mapped[str | None] = mapped_column(String(1), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PartsStock(Base):
    """Aktuális készlet: alkatrész × raktár × helykód (oszlop+sor; autós
    raktárnál a helykód üres). A mozgásokból újraszámolható."""

    __tablename__ = "parts_stock"
    __table_args__ = (
        UniqueConstraint("warehouse_id", "part_id", "location", name="uq_parts_stock"),
        Index("ix_parts_stock_wh", "warehouse_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_warehouses.id", ondelete="CASCADE", name="fk_parts_stock_wh"), nullable=False
    )
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_parts_stock_part"), nullable=False
    )
    location: Mapped[str] = mapped_column(String(16), nullable=False, default="")  # pl. "B-12"
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PartsMovement(Base):
    """Alkatrész-mozgás (append-only): receipt (vételezés) | issue (kiadás
    szerelőnek) | use (beépítés munkalapra) | transfer (áthelyezés) |
    adjust (leltári korrekció). A készlet ebből számolódik."""

    __tablename__ = "parts_movements"
    __table_args__ = (
        CheckConstraint("kind IN ('receipt','issue','use','transfer','adjust','return','scrap')", name="ck_parts_mv_kind"),
        Index("ix_parts_movements_asset", "asset_id"),
        Index("ix_parts_movements_wh", "warehouse_id", "created_at"),
        Index("ix_parts_movements_part", "part_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_parts_mv_part"), nullable=False
    )
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_warehouses.id", ondelete="CASCADE", name="fk_parts_mv_wh"), nullable=False
    )
    location: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity_delta: Mapped[float] = mapped_column(Float, nullable=False)  # + be, − ki
    unit_cost: Mapped[float | None] = mapped_column(Float, nullable=True)  # vételezésnél
    # use-mozgásnál a MI ügyfél-árunk pillanatképe (cikktörzsből, felülírható)
    price_net: Mapped[float | None] = mapped_column(Float, nullable=True)
    # áthelyezésnél a másik raktár / hely; beépítésnél a munkalap
    ref_warehouse_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    ref_location: Mapped[str | None] = mapped_column(String(16), nullable=True)
    worksheet_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    document_no: Mapped[str | None] = mapped_column(String(64), nullable=True)  # szállítólevél
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # beépítésnél: példány sorozatszáma, garancia vége, a gép (a munkalapból)
    serial_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    warranty_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # korrekció okkódja: count_error | damage | theft | expired | other
    reason: Mapped[str | None] = mapped_column(String(24), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PartsRequest(Base):
    """Kiadás-kérés (B fázis): a szerelő a saját autós raktárába kér
    alkatrészt a központból. pending → issued (a raktáros helykódról kiadja,
    a készlet azonnal az autóra kerül) → received (a szerelő nyugtázza);
    vagy declined / cancelled."""

    __tablename__ = "parts_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','issued','received','declined','cancelled')", name="ck_parts_req_status"
        ),
        Index("ix_parts_requests_status", "status", "created_at"),
        Index("ix_parts_requests_requester", "requester_user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_parts_req_part"), nullable=False
    )
    requester_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE", name="fk_parts_req_user"), nullable=False
    )
    warehouse_id: Mapped[uuid.UUID] = mapped_column(  # a cél (autós) raktár
        Uuid, ForeignKey("parts_warehouses.id", ondelete="CASCADE", name="fk_parts_req_wh"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending")
    decided_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    issued_from_warehouse_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    issued_from_location: Mapped[str | None] = mapped_column(String(16), nullable=True)
    issued_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorksheetTimer(Base):
    """Munkaidő-mérés munkalaponként és szerelőnként (worktime modul, C fázis).
    sessions: [{start, end|None, pauses: [{p, r|None}]}] — a kiszámolt
    összegek (active/pause_seconds, first/last) a gyors statisztikához."""

    __tablename__ = "worksheet_timers"
    __table_args__ = (
        UniqueConstraint("worksheet_id", "user_id", name="uq_ws_timer_ws_user"),
        Index("ix_ws_timers_started", "first_started_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    worksheet_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("worksheets.id", ondelete="CASCADE", name="fk_ws_timer_ws"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE", name="fk_ws_timer_user"), nullable=False
    )
    sessions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    active_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    pause_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    first_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Utólagos korrekció (szerelő kéri, vezető hagyja jóvá): ± másodperc
    correction_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    correction_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    correction_status: Mapped[str] = mapped_column(String(12), nullable=False, default="none")
    correction_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    correction_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PartsVehicleLevel(Base):
    """Autónkénti min/max szint egy cikkre — a feltöltőlista alapja."""

    __tablename__ = "parts_vehicle_levels"
    __table_args__ = (UniqueConstraint("warehouse_id", "part_id", name="uq_pvl_wh_part"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_warehouses.id", ondelete="CASCADE", name="fk_pvl_wh"), nullable=False
    )
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_pvl_part"), nullable=False
    )
    min_qty: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_qty: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)


class PartsSupplier(Base):
    """Beszállítói törzs."""

    __tablename__ = "parts_suppliers"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact: Mapped[str | None] = mapped_column(String(256), nullable=True)
    lead_days: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PartsSupplierPrice(Base):
    """Beszállítói árlista: cikk × beszállító → nettó ár, beszállítói cikkszám, MOQ."""

    __tablename__ = "parts_supplier_prices"
    __table_args__ = (UniqueConstraint("supplier_id", "part_id", name="uq_psp_supplier_part"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    supplier_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_suppliers.id", ondelete="CASCADE", name="fk_psp_supplier"), nullable=False
    )
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_psp_part"), nullable=False
    )
    price_net: Mapped[float] = mapped_column(Float, nullable=False)
    supplier_sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    moq: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    lead_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PartsPurchaseOrder(Base):
    """Beszerzési rendelés: draft → ordered → partial → received | cancelled."""

    __tablename__ = "parts_purchase_orders"
    __table_args__ = (
        UniqueConstraint("number", name="uq_ppo_number"),
        CheckConstraint("status IN ('draft','ordered','partial','received','cancelled')", name="ck_ppo_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    number: Mapped[str] = mapped_column(String(20), nullable=False)  # PO-2026-0001
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("parts_suppliers.id", ondelete="SET NULL", name="fk_ppo_supplier"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="draft")
    expected_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PartsPurchaseItem(Base):
    __tablename__ = "parts_purchase_items"
    __table_args__ = (Index("ix_ppi_po", "po_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    po_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_purchase_orders.id", ondelete="CASCADE", name="fk_ppi_po"), nullable=False
    )
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_ppi_part"), nullable=False
    )
    qty_ordered: Mapped[float] = mapped_column(Float, nullable=False)
    qty_received: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unit_cost: Mapped[float | None] = mapped_column(Float, nullable=True)


class PartsReturn(Base):
    """Visszáru / garanciaigény a beszállító felé: open → sent → credited |
    replaced | rejected | scrapped. Létrehozáskor a tétel `return` mozgással
    kikerül a készletből."""

    __tablename__ = "parts_returns"
    __table_args__ = (
        CheckConstraint("status IN ('open','sent','credited','replaced','rejected','scrapped')", name="ck_pret_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_pret_part"), nullable=False
    )
    supplier_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("parts_suppliers.id", ondelete="SET NULL", name="fk_pret_supplier"), nullable=True
    )
    warehouse_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("parts_warehouses.id", ondelete="SET NULL", name="fk_pret_wh"), nullable=True
    )
    location: Mapped[str | None] = mapped_column(String(16), nullable=True)
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    serial_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="open")
    outcome_note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PartsKit(Base):
    """Szerviz-szett: több cikk egy tételként (pl. éves karbantartó készlet)."""

    __tablename__ = "parts_kits"
    __table_args__ = (UniqueConstraint("sku", name="uq_parts_kits_sku"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    sku: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class PartsKitItem(Base):
    __tablename__ = "parts_kit_items"
    __table_args__ = (UniqueConstraint("kit_id", "part_id", name="uq_pki_kit_part"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    kit_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_kits.id", ondelete="CASCADE", name="fk_pki_kit"), nullable=False
    )
    part_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts.id", ondelete="CASCADE", name="fk_pki_part"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)


class PartsStocktake(Base):
    """Leltár-munkamenet: vak számolás (a számoló nem látja a nyilvántartást),
    hatókör (all | A | B | C ABC-osztály), beküldés → jóváhagyás okkódokkal.
    rows: [{part_id, location, sku, name, unit, expected, counted|None, reason|None}]."""

    __tablename__ = "parts_stocktakes"
    __table_args__ = (
        CheckConstraint("status IN ('open','submitted','approved','cancelled')", name="ck_pst_status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("parts_warehouses.id", ondelete="CASCADE", name="fk_pst_wh"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    blind: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="all")
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="open")
    threshold_pct: Mapped[float] = mapped_column(Float, nullable=False, default=10.0)
    rows: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VendingSalesDay(Base):
    """Kávégép napi fogyás-összesítő (az ügynök a rendelésnaplóból küldi):
    rendelések, sikeres italok, fizetési módok, halmozott számláló."""

    __tablename__ = "vending_sales_days"
    __table_args__ = (UniqueConstraint("machine_id", "day", name="uq_vsd_machine_day"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vsd_machine"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    orders: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    drinks_ok: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pay: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    counter_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class VendingSalesProduct(Base):
    """Kávégép napi fogyás italonként (gép × nap × ital id)."""

    __tablename__ = "vending_sales_products"
    __table_args__ = (
        UniqueConstraint("machine_id", "day", "product_id", name="uq_vsp_machine_day_product"),
        Index("ix_vsp_machine_day", "machine_id", "day"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vsp_machine"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    product_id: Mapped[int] = mapped_column(Integer, nullable=False)
    name_key: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class VendingAsset(Base):
    """A gépen lévő médiafájlok másolata (gyári reklámképek, termékikonok,
    képernyővédő): az ügynök tölti fel binárisan, az admin listázza / ZIP-ben
    letölti. Gépenként + fajtánként + névre egyedi (felülírás)."""

    __tablename__ = "vending_assets"
    __table_args__ = (
        UniqueConstraint("machine_id", "kind", "name", name="uq_vending_asset"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vasset_machine"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # making | screensaver | product_image | other
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, default="application/octet-stream")
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=lambda: datetime.now(UTC)
    )


class VendingRecipeEdit(Base):
    """Távoli recept-/ármódosítás egy gép egy italára (vagy „restore” = az
    eredeti Product/Recipe fájl visszaállítása). Az admin hozza létre, az ügynök
    a gépen a fájlba írja (előtte az eredetit menti) és visszajelez."""

    __tablename__ = "vending_recipe_edits"
    __table_args__ = (
        Index("ix_vending_recipe_edits_machine", "machine_id", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vredit_machine"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False, default="set")  # set | restore
    product_id: Mapped[int] = mapped_column(Integer, nullable=False, default=0)  # Jetinno productId (restore: 0)
    product_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    recipe_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    steps: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [{canister, water_ml, coffee_g}]
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")  # pending|applied|failed
    error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VendingError(Base):
    """Gép által jelentett hiba (Exception-napló / kezelői napló figyelmeztetés),
    üzenet szerint összevonva: ujjlenyomat + darabszám + első/utolsó előfordulás.
    Új ujjlenyomat → Telegram-értesítés (vending.error esemény)."""

    __tablename__ = "vending_errors"
    __table_args__ = (
        UniqueConstraint("machine_id", "fingerprint", name="uq_vending_error_fp"),
        Index("ix_vending_errors_machine", "machine_id", "resolved_at", "last_seen"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_verr_machine"),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)  # exception | operation
    message: Mapped[str] = mapped_column(String(512), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class VendingFile(Base):
    """A gép által feltöltött szöveges fájlok: ital-/recept-katalógus (adagok),
    rendelés-napló minták — gépenként és fajtánként a legutóbbi néhány marad."""

    __tablename__ = "vending_files"
    __table_args__ = (
        Index("ix_vending_files_machine", "machine_id", "kind", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vfile_machine"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # catalog | order_sample | file
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class VendingTelemetry(Base):
    """Telemetria-napló: a gépek beküldött jelentései időrendben (trendhez,
    hibakereséshez — a friss állapot a gép-soron van)."""

    __tablename__ = "vending_telemetry"
    __table_args__ = (
        Index("ix_vending_telemetry_machine", "machine_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("vending_machines.id", ondelete="CASCADE", name="fk_vtel_machine"),
        nullable=False,
    )
    data: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class PaymentOrder(Base):
    """QR-fizetéses rendelés (kávégép, Saferpay Payment Page folyamat):
    a gép-oldali kiadás-engedély erre a sorra épül majd. Életút:
    created → paid | failed | expired | cancelled."""

    __tablename__ = "payment_orders"
    __table_args__ = (
        Index("ix_payment_orders_status", "status", "created_at"),
        Index("ix_payment_orders_machine", "machine_code", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    order_no: Mapped[str] = mapped_column(String(32), nullable=False)  # QR-2026-0001
    machine_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("assets.id", ondelete="SET NULL", name="fk_payorder_asset"),
        nullable=True,
    )
    product_name: Mapped[str] = mapped_column(String(256), nullable=False)
    amount_huf: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="created")
    token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    redirect_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_means: Mapped[str | None] = mapped_column(String(64), nullable=True)  # pl. VISA
    error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="SET NULL", name="fk_payorder_user"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GlsParcel(Base):
    """Feladott csomag (történeti okból gls_parcels a tábla, de minden futár
    ide kerül): címzett, utánvét, csomagszám és a címke-PDF."""

    __tablename__ = "gls_parcels"
    __table_args__ = (Index("ix_gls_parcels_created", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    # gls | mpl | foxpost | dpd
    carrier: Mapped[str] = mapped_column(String(16), nullable=False, default="gls")
    # a futár belső azonosítója (törléshez/követéshez, ha nem a csomagszám)
    carrier_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("product_orders.id", ondelete="SET NULL", name="fk_gls_order"),
        nullable=True,
    )
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL", name="fk_gls_partner"),
        nullable=True,
    )
    recipient_name: Mapped[str] = mapped_column(String(256), nullable=False)
    recipient_zip: Mapped[str] = mapped_column(String(16), nullable=False)
    recipient_city: Mapped[str] = mapped_column(String(128), nullable=False)
    recipient_street: Mapped[str] = mapped_column(String(256), nullable=False)
    recipient_house: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recipient_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recipient_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    content: Mapped[str | None] = mapped_column(String(256), nullable=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    cod_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    cod_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # XS (Exchange) szolgáltatás: a futár kézbesítéskor csere-csomagot hoz el
    exchange_service: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    parcel_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # A MyGLS belső ParcelId-ja — a still-nem-átadott címke törléséhez kell.
    gls_parcel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    label_pdf: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Normalizált státusz: created (létrehozva) | handed_over (átadva
    # futárnak) | in_transit (szállítás alatt) | delivered (kiszállítva) |
    # returned (visszáru)
    status_key: Mapped[str] = mapped_column(String(24), nullable=False, default="created")
    last_status: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_status_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Teljes esemény-idővonal a GLS-től: [{date, description, depot, code}]
    status_history: Mapped[list | None] = mapped_column(JSON, nullable=True)
    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_gls_user"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PrintJob(Base):
    """Címkenyomtatási sor a Godex nyomtatóhoz. A felhő-backend nem éri el az
    üzleti hálózat nyomtatóját, ezért a nyomtatandó EZPL itt várakozik, amíg a
    helyi nyomtató-ügynök (agent/print_agent.ps1) le nem kéri és raw módban ki
    nem küldi a nyomtató 9100-as portjára."""

    __tablename__ = "print_jobs"
    __table_args__ = (Index("ix_print_jobs_status", "status", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="qr_label")
    # Emberi megnevezés a listákhoz, pl. "QR-címke ×3 (K-0012…)"
    label: Mapped[str | None] = mapped_column(String(256), nullable=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)  # EZPL szöveg
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )  # pending | done | error
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_print_jobs_user"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    printed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PrintSettings(Base):
    """A nyomtató-ügynök beállításai — egyetlen sor (id=1): a helyi ügynök
    hitelesítő kulcsa és az utolsó jelentkezésének ideje (online-jelzéshez)."""

    __tablename__ = "print_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    agent_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_last_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A futó ügynök jelentett verziója (X-Agent-Version) — ebből látszik,
    # hogy az önfrissítés tényleg megtörtént-e (v3 pehelysúlyú mód).
    agent_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Partner(Base):
    """Partner cég, akihez eszközök helyezhetők ki."""

    __tablename__ = "partners"
    __table_args__ = (
        Index("ix_partners_name", "name"),
        Index("uq_partners_code", "partner_code", unique=True),
        Index("uq_partners_portal_token", "portal_token", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    # Rövid, ember-olvasható ügyfél-azonosító (PT-0001) — automatikusan generált.
    partner_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)  # név / fantázianév
    # Hivatalos cégnév (számlázáshoz) — ha üres, a name-et használjuk.
    company_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Melyik SAJÁT cégünk szerződött vele / számláz neki: xp (X-Presso Coffee
    # Kft.) | pc (Premium Caffe Kft.) | None (nincs megadva).
    invoicing_company: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Partner-szintű szerződés — ha be van állítva, FELÜLÍRJA a gépeken lévő
    # feltételeket. Adag-alapú minimum + minimum alatti adagár (Ft, nettó):
    contract_min_portions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contract_below_min_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # VAGY kg-alapú minimum átvétel + minimum alatti ár (Ft/kg, nettó) — ha ez
    # be van állítva, az adag-alapú minimum helyett ez érvényesül:
    contract_min_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    contract_below_min_price_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Minimum-mentes (türelmi) időszak vége — pl. új partner első 3 hónapja.
    contract_no_min_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Elszámolás-gyakoriság tükre (1/2/4 hét) az aktív szerződésből.
    contract_settlement_weeks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contract_phone_settlement: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    contract_visit_weeks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Az aktív szerződés sávos adagár-tükre (tiered modul).
    contract_price_tiers: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Az aktív szerződés fizetési módja/határideje (elszámolás-alapértelmezés).
    contract_payment_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    contract_payment_terms_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Az aktív szerződés "nincs minimum" kapcsolójának tükre: igaz esetén a
    # partner pontosan a lefőzöttet fizeti (a gép-szintű minimumok sem élnek).
    contract_no_minimum: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 185. kör: az aktív szerződés SLA-tükre (reakció / megoldás óra)
    contract_sla_response_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contract_sla_resolve_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Felelős képviselő (üzletkötő) — az ő dolga a partner igényeinek kezelése;
    # az automatizálások "képviselő" címzettje hozzá (távollétekor a
    # helyetteséhez) irányít.
    agent_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_partners_agent"),
        nullable=True,
    )
    consumption_alert_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # 178. kör: fogyás-riasztás utolsó küldése
    # Ha igaz: a minimum el nem érésekor NEM különbözetet számlázunk, hanem a
    # gép(ek) fix havi bérleti díja lép életbe; minimum felett bérleti díj sincs.
    contract_rent_if_below_min: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    # vevő (customer) | szállító (supplier) | mindkettő (both)
    partner_type: Mapped[str] = mapped_column(String(16), nullable=False, default="customer")
    tax_number: Mapped[str | None] = mapped_column(String(32), nullable=True)  # adószám
    eu_tax_number: Mapped[str | None] = mapped_column(String(32), nullable=True)  # közösségi adószám
    # 203. kör: ÁFA-csoport tagja — a csoportazonosító szám (17xxxxxx-5-xx); a számlán a tag
    # saját adószáma (tax_number) ÉS a csoportazonosító is szerepel
    group_tax_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reg_number: Mapped[str | None] = mapped_column(String(64), nullable=True)  # cégjegyzékszám
    contact_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Több cím vesszővel/pontosvesszővel elválasztva — minden számla és
    # értesítés az összes címre megy (partner_emails helper bontja).
    contact_email: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Időkapu: mikor lehet a partnerhez érkezni (pl. „8–10 h”) — a feladat-ütemezésből menthető (700ab5b2)
    visit_window: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    website: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Összerakott (legacy) címek — a strukturált részekből számolódnak, ha azok
    # ki vannak töltve; a régi, egysoros adatot is megőrzik.
    address: Mapped[str | None] = mapped_column(String(512), nullable=True)  # székhely
    billing_address: Mapped[str | None] = mapped_column(String(512), nullable=True)  # számlázási cím
    # Strukturált székhely
    address_zip: Mapped[str | None] = mapped_column(String(16), nullable=True)
    address_city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    address_street: Mapped[str | None] = mapped_column(String(256), nullable=True)
    address_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Strukturált számlázási cím
    billing_zip: Mapped[str | None] = mapped_column(String(16), nullable=True)
    billing_city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    billing_street: Mapped[str | None] = mapped_column(String(256), nullable=True)
    billing_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Geokódolt székhely-koordináta (Nominatim/OSM) — az útvonaltervezés
    # használja; cím-mentéskor a háttérben frissül.
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 120. kör (x-presso jegy): az utolsó geokódolási kísérlet ideje és hibája
    # (not_found | error) — a térkép „nincs a térképen” listája ebből mondja meg,
    # hogy még nem futott, vagy nem találta a címet.
    geocode_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    geocode_error: Mapped[str | None] = mapped_column(String(32), nullable=True)
    bank_account: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_terms_days: Mapped[int | None] = mapped_column(Integer, nullable=True)  # fizetési határidő (nap)
    # Partner-portál: kitalálhatatlan token a csak-olvasható nyilvános nézethez.
    portal_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Asset(Base):
    """Készleten lévő / kihelyezett eszköz (gép) egyedi vonalkóddal.

    status: in_stock (raktáron) | deployed (kihelyezve) | maintenance
            (szervizen) | retired (selejtezve). Kihelyezéskor partner_id +
            deployed_at töltődik, visszavételkor nullázódik.
    """

    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("barcode", name="uq_assets_barcode"),
        Index("uq_assets_qr_token", "qr_token", unique=True),
        CheckConstraint(
            "status IN ('in_stock','deployed','maintenance','retired','handed_over')",
            name="ck_assets_status",
        ),
        Index("ix_assets_status", "status"),
        Index("ix_assets_partner", "partner_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    barcode: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)  # Típus (megnevezés)
    category: Mapped[str | None] = mapped_column(String(128), nullable=True)  # legacy
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)  # legacy
    manufacturer: Mapped[str | None] = mapped_column(String(128), nullable=True)  # gyártó
    article_number: Mapped[str | None] = mapped_column(String(64), nullable=True)  # cikkszám
    serial_number: Mapped[str | None] = mapped_column(String(128), nullable=True)  # gyárt. szám
    location_type: Mapped[str | None] = mapped_column(String(64), nullable=True)  # hely típus
    counter: Mapped[int | None] = mapped_column(Integer, nullable=True)  # számláló (összeg)
    # Több számlálós gépek: hány számláló van a gépen + az egyes állások.
    # A `counter` mindig az ÖSSZEG — a régi (norma, karbantartás, elszámolás)
    # logika változatlanul erre épül.
    counter_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    counters: Mapped[list | None] = mapped_column(JSON, nullable=True)  # [állás1, állás2…]
    # Szabadszavas számláló-nevek (pl. "eszpresszó", "cappuccino") — None elem
    # vagy hiányzó lista esetén a sorszám jelenik meg.
    counter_names: Mapped[list | None] = mapped_column(JSON, nullable=True)
    norm: Mapped[float | None] = mapped_column(Float, nullable=True)  # norma
    # Számlálónkénti norma (g kávé/adag) több számlálós gépnél — 0 = az adott
    # számláló terméke (pl. forró csoki) NEM használ kávét; a kg-
    # keresztellenőrzés ezzel súlyozza a lefőzött adagokat.
    norms: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Melyik terméket (kávét) főzi a gép — a gép-soros elszámolás ez alapján
    # árazza az adagokat. None: a partner egyetlen készlet-terméke érvényes.
    default_product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    # Szerződéses adagár SZÁMLÁLÓNKÉNT (nettó Ft/adag) — None elem = az adott
    # számlálóra a termék-/partnerár érvényes. Az elszámolás a számlálónkénti
    # különbségeket ezekkel súlyozza; gépcserénél öröklődik.
    counter_prices: Mapped[list | None] = mapped_column(JSON, nullable=True)
    tangible: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # tárgyi eszköz
    # Az ügyfél SAJÁT gépe (mi csak szervizeljük) — nem "kihelyezett" saját eszköz.
    customer_owned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Általunk BÉRELT gép: üzletileg tárgyi eszközként viselkedik (kihelyezhető,
    # szerződhető), de a címkékre nem kerül tulajdonos-felirat.
    rented: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # Gépcsere után a leszerelt gép ZÁRÓ állásai + a partner — a következő
    # elszámolás ebből számlázza a cseréig lefőzött adagokat, majd törli.
    # {"partner_id": str, "counters": [int] | None, "counter": int, "at": iso}
    swap_pending: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Számláló-nullázás időpontja: az ennél régebbi elszámolás nem alapvonal —
    # a következő elszámolás a nullázott állásokhoz képest számol.
    counters_reset_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Szerződéses feltételek (nettó árak, az elszámolás automatikusan számolja):
    contract_min_portions: Mapped[int | None] = mapped_column(Integer, nullable=True)  # min. adag/hó
    contract_below_min_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # Ft/adag a különbözetre
    rent_fee: Mapped[float | None] = mapped_column(Float, nullable=True)  # bérleti díj Ft/hó (nettó)
    # Karbantartási díj (nettó Ft/alkalom) — a külsős karbantartási munkalapot
    # ez tölti elő; ott átírható, kedvezmény-pipával elengedhető.
    maintenance_fee: Mapped[float | None] = mapped_column(Float, nullable=True)
    # QR-címke: kitalálhatatlan token a nyilvános támogatási oldalhoz.
    qr_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="in_stock")
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    deployed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AssetMovement(Base):
    """Eszköz mozgástörténet (append-only): létrehozás, kihelyezés, visszavétel,
    állapotváltás. Auditra és a kihelyezési előzményekhez."""

    __tablename__ = "asset_movements"
    __table_args__ = (Index("ix_asset_movements_asset", "asset_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(24), nullable=False)  # created|deploy|return|status
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    detail: Mapped[str | None] = mapped_column(String(512), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AssetProtocol(Base):
    """Gép-kihelyezési / visszavételi / csere JEGYZŐKÖNYV (121. kör, x-presso
    jegy f8e12fda): a mozgás pillanatképe (felek, gép, számlálók, helyszín),
    helyszíni készítésnél a partner mobilos aláírása névvel és időbélyeggel.
    A szerződés mellékleteként kezelendő; A4 PDF-ként letölthető, a partnernek
    e-mailben küldhető."""

    __tablename__ = "asset_protocols"
    __table_args__ = (
        UniqueConstraint("serial", name="uq_asset_protocols_serial"),
        Index("ix_asset_protocols_partner", "partner_id", "created_at"),
        Index("ix_asset_protocols_asset", "asset_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    serial: Mapped[str] = mapped_column(String(24), nullable=False)  # KH-2026-0001 | VV- | CS-
    kind: Mapped[str] = mapped_column(String(8), nullable=False)  # deploy | return | swap
    asset_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("assets.id", ondelete="CASCADE"), nullable=False)
    replacement_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    partner_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    partner_address: Mapped[str | None] = mapped_column(String(512), nullable=True)
    partner_tax_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    partner_contact: Mapped[str | None] = mapped_column(String(256), nullable=True)
    location: Mapped[str | None] = mapped_column(String(512), nullable=True)
    counters: Mapped[list | None] = mapped_column(JSON, nullable=True)
    counter_names: Mapped[list | None] = mapped_column(JSON, nullable=True)
    replacement_counters: Mapped[list | None] = mapped_column(JSON, nullable=True)
    replacement_counter_names: Mapped[list | None] = mapped_column(JSON, nullable=True)
    asset_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    replacement_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    on_site: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    signer_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)  # PNG data URL
    employee_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 152. kör (x-presso 56276b1d): az átadás módja — personal (személyesen) |
    # courier (futárszolgálattal); a futár neve / csomagszám szabad szöveg
    delivery_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    delivery_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    emailed_to: Mapped[str | None] = mapped_column(String(320), nullable=True)


class PermissionSettings(Base):
    """Szerepkör → engedélyezett funkciók mátrix — egyetlen sor (id=1).
    A matrix JSON: {role: [feature, ...]}. Az admin mindig mindent lát/tehet
    (nem szerepel a mátrixban); a hiányzó szerepkörök a beépített
    alapértelmezést kapják (deps.DEFAULT_MATRIX)."""

    __tablename__ = "permission_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    matrix: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Művelet-szintű finomítás: {role: {feature: ["view","create","edit","delete"]}}
    # — hiányzó bejegyzés = a funkción belül minden művelet engedett (RBAC v2)
    actions: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 147. kör: kétlépcsős belépés módja — off | linked | required (login_2fa szolgáltatás)
    login_2fa_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="off", server_default="off")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Role(Base):
    """Szerepkör (RBAC v2): a beépített öt (is_system) mellett az admin
    sajátokat is létrehozhat (pl. „auditor”), és azoknak is szerepkörönként
    állítja a funkció- és művelet-jogokat. ``level``: 0 = dolgozói szint,
    1 = vezetői (manager-egyenértékű a kassza/raktár szabályoknál),
    2 = admin (csak a beépített admin)."""

    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("key", name="uq_roles_key"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BillingoSettings(Base):
    """Számlázó integráció — egyetlen sor (id=1). A provider dönti el, melyik
    szolgáltató megy: 'billingo' (v3 API-kulcs) vagy 'szamlazz' (Számla Agent
    kulcs). Minden kulcs Fernet-titkosítva; test_mode=True esetén díjbekérő
    (proforma) készül, éles módban számla (NAV-jelentett!)."""

    __tablename__ = "billingo_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Szolgáltató: billingo | szamlazz — közös kapcsoló, fiókonkénti kulcsokkal.
    provider: Mapped[str] = mapped_column(String(16), nullable=False, default="billingo")
    # 1. fiók — X-Presso Coffee Kft. (xp)
    api_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    block_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # számlatömb
    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    szamlazz_agent_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    szamlazz_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)  # számlaszám-előtag
    # 2. fiók — Premium Caffe Kft. (pc); a partner szerződött cége dönti el,
    # melyik fiókkal állítjuk ki a számlát.
    pc_api_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    pc_block_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pc_test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pc_szamlazz_agent_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    pc_szamlazz_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CashbookSettings(Base):
    """CashBook könyvelési feladás — egyetlen sor (id=1). A Bearer API-kulcs
    Fernet-titkosítva; test_mode=True esetén a sandbox (cashbook.io) kapja az
    adatokat, élesben a cashbook.hu. A szállító (számlakibocsájtó) adatai a
    kimenő OSA-XML supplierInfo blokkjába kerülnek."""

    __tablename__ = "cashbook_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    api_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    test_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supplier_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    supplier_tax_number: Mapped[str | None] = mapped_column(String(32), nullable=True)  # 12345678-2-42
    supplier_zip: Mapped[str | None] = mapped_column(String(16), nullable=True)
    supplier_city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    supplier_street: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Kifizetés-helyek főkönyvi számai a kiegyenlítés-blokkhoz.
    ledger_cash: Mapped[str] = mapped_column(String(50), nullable=False, default="381")
    ledger_bank: Mapped[str] = mapped_column(String(50), nullable=False, default="384")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ProductPriceLog(Base):
    """Termék-árváltozások naplója: mikor mennyi volt az eladási (adag-) és a
    beszerzési ár — visszakereshető, évek alatt statisztika lesz belőle."""

    __tablename__ = "product_price_logs"
    __table_args__ = (Index("ix_price_logs_product", "product_id", "changed_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="CASCADE", name="fk_pricelog_product"),
        nullable=False,
    )
    price_per_portion: Mapped[float | None] = mapped_column(Float, nullable=True)
    purchase_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class Product(Base):
    """Bizományba kihelyezhető fogyóeszköz (pl. kávé). kg-ban töltjük fel a
    partner külső raktárába; a gramm/adag alapján számoljuk az adagszámot és
    az elszámoláskor adag × ár/adag alapon számlázunk."""

    __tablename__ = "products"
    __table_args__ = (Index("ix_products_name", "name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    # Cikkszám (pl. 3 jegyű kód) — minden termék-keresőben szűrhető rá.
    code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Csoportosítás (pl. Kávék, Kávégépek, Alkatrészek, Kellékek) — szabad
    # szöveg, a felület a meglévő értékekből ajánl.
    category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="kg")  # feltöltés egysége
    grams_per_portion: Mapped[int] = mapped_column(Integer, nullable=False, default=7)  # 1 adag = X g
    price_per_portion: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)  # Ft/adag (nettó)
    vat_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=27)  # ÁFA %
    # Bizományos termék (kávé): fogyás alapján számoljuk el. Minden más
    # termék ELADÁS — átadáskor/kiszállításkor azonnal fizetendő.
    is_consignment: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Riasztási küszöb (kg): ha egy partnernél ennyi vagy kevesebb van, jelzünk.
    low_stock_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 177. kör: eltarthatóság napban — bevételezéskor ebből jön az alapértelmezett lejárat
    shelf_life_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Utolsó beszerzési ár (Ft/kg, nettó) — bevételezéskor frissül, az űrlapot előtölti.
    purchase_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PartnerStock(Base):
    """A partner külső raktárában lévő aktuális (könyv szerinti) készlet egy
    termékből, a termék egységében (pl. kg). Feltöltéskor nő, elszámoláskor a
    fizikai leltárra állítjuk (a különbség a fogyás)."""

    __tablename__ = "partner_stock"
    __table_args__ = (
        UniqueConstraint("partner_id", "product_id", name="uq_partner_stock"),
        Index("ix_partner_stock_partner", "partner_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)  # egységben (kg)
    # Partnerenkénti riasztási küszöb (kg) — ha None, a termék globális
    # low_stock_threshold-ja érvényes.
    min_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PartnerPrice(Base):
    """Partner-specifikus ár-felülírás egy termékre (Ft/adag, nettó).
    Ha nincs sor, a termék alapára érvényes."""

    __tablename__ = "partner_prices"
    __table_args__ = (
        UniqueConstraint("partner_id", "product_id", name="uq_partner_price"),
        Index("ix_partner_prices_partner", "partner_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    price_per_portion: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StockMovement(Base):
    """Partner-készlet mozgástörténet (append-only): feltöltés (+) és elszámolás
    szerinti fogyás (−). Auditra és a készletváltozások követésére."""

    __tablename__ = "stock_movements"
    __table_args__ = (Index("ix_stock_movements_partner", "partner_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)  # replenish | settlement
    quantity_delta: Mapped[float] = mapped_column(Float, nullable=False)  # + feltöltés, − fogyás
    # Beszerzési ár a bevételezéskor (Ft/kg, nettó) — csak replenish sorokon.
    unit_cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    settlement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("settlements.id", ondelete="SET NULL"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Settlement(Base):
    """Egy partner (ügyfél) elszámolása: a fogyás kiszámlázása. Rögzíti az
    elszámoló nevét (bejelentkezett user), a fizetési módot és a Billingó-számla
    állapotát. A tételek a settlement_lines-ban."""

    __tablename__ = "settlements"
    __table_args__ = (
        CheckConstraint(
            "payment_method IN ('cash','card','transfer','cod')", name="ck_settlement_payment"
        ),
        Index("ix_settlements_partner", "partner_id", "created_at"),
        Index("ix_settlements_user", "settled_by_user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="RESTRICT"), nullable=False
    )
    settled_by_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    settled_by_name: Mapped[str] = mapped_column(String(256), nullable=False)  # pillanatkép
    # Számlázó cég pillanatképe (a partner szerződött cége rögzítéskor): xp|pc.
    invoicing_company: Mapped[str | None] = mapped_column(String(8), nullable=True)
    payment_method: Mapped[str] = mapped_column(String(16), nullable=False)  # cash|card|transfer
    # ÁFA és számla nélküli elszámolás: a megadott (nettó) ár a fizetendő,
    # Billingó-számla nem készül hozzá.
    no_vat: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Alkalmazott késedelmi felár (%) — None/0 = nem volt felár.
    late_fee_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_net: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total_gross: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    invoiced: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    billingo_document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    billingo_status: Mapped[str | None] = mapped_column(String(16), nullable=True)  # created|error|none
    # A számlázóban kapott bizonylatszám (pl. XPSZLA/000011) — a bizonylatokra
    # kerül, ezzel vételezik be az árut (83ef525b).
    billingo_document_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Kerekítési különbözet a bruttó végösszegen (készpénz/utánvét: 5 Ft-ra,
    # egyébként egész Ft-ra) — a bizonylaton külön sorként látszik (09637c9b).
    rounding_adjust: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 171. kör: a számla sztornózása a számlázóban — a sztornó bizonylat
    # azonosítója/sorszáma, az eredeti sorszám, az indok, mikor és ki.
    # Sztornó után invoiced=False (újra kiszámlázható), billingo_status="storno".
    storno_document_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storno_document_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storno_original_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storno_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    storno_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    storno_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # Kintlévőség: none (nincs számlázva) | paid | outstanding
    payment_status: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # fizetési határidő
    # Eseti fizetési határidő-felülírás (nap) — átutalásnál a képviselő adja
    # meg; None = a szerződés/partner/8 nap erősorrend érvényes.
    due_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A partner képernyős aláírása a bizonylaton (PNG data URL)
    partner_signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Az aláíráshoz KÖTELEZŐEN begépelt név (ki írta alá a partnernél).
    signer_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    receipt_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Számla címzettjei ERRE az elszámolásra (vesszővel) — a partner e-mailje helyett (b08956c7)
    invoice_emails: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # CashBook könyvelési feladás állapota: a beküldéskor kapott hash + mikor.
    # status: sent (számla feladva) | paid_sent (kiegyenlítéssel újraküldve) | error
    cashbook_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cashbook_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    cashbook_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Tartozás-görgetés: a partner nyitott egyenlege az elszámolás ELŐTT
    # (pillanatkép) + a helyszínen ténylegesen fizetett összeg (bruttó Ft).
    # paid_amount=None → "nem rögzített" = a saját bruttója rendezettnek számít
    # (a régi elszámolások nem keletkeztetnek visszamenőleg tartozást).
    debt_before: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 128. kör: hányadik emlékeztető-lépcső ment már ki erre a lejárt tételre
    reminder_stage: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SettlementMachine(Base):
    """Gép-soros elszámolási adat (a régi Xpresso-munkafolyamat tükre): egy gép
    előző/új számlálója, a levont szerviz-adagok és a kedvezmény pillanatképe.
    A számlázott adagok a gép termékének (default_product) során összegződnek."""

    __tablename__ = "settlement_machines"
    __table_args__ = (
        Index("ix_settlement_machines_settlement", "settlement_id"),
        Index("ix_settlement_machines_asset", "asset_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    settlement_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("settlements.id", ondelete="CASCADE"), nullable=False
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    barcode: Mapped[str] = mapped_column(String(64), nullable=False)  # pillanatkép
    asset_name: Mapped[str] = mapped_column(String(256), nullable=False)  # pillanatkép
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    product_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    prev_counter: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_counter: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Szerviz közben lefőzött, NEM számlázandó adagok (összevont mező).
    service_portions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discount_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    portions_billed: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    price_per_portion: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    amount_net: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Számlálónkénti bontás pillanatképe (több számlálós gép, "mintha külön
    # gépek lennének"): [{prev, new, portions, price, amount}, …] — a bizonylat
    # és az előzmény ebből mutatja soronként az elszámolást.
    counters_detail: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SettlementLine(Base):
    """Elszámolási tétel: egy termék fogyása és kiszámlázott értéke (adag alapon)."""

    __tablename__ = "settlement_lines"
    __table_args__ = (Index("ix_settlement_lines_settlement", "settlement_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    settlement_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("settlements.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="SET NULL"), nullable=True
    )
    product_name: Mapped[str] = mapped_column(String(256), nullable=False)  # pillanatkép
    previous_qty: Mapped[float] = mapped_column(Float, nullable=False)  # könyv szerinti (kg)
    physical_qty: Mapped[float] = mapped_column(Float, nullable=False)  # fizikai leltár (kg)
    consumed_qty: Mapped[float] = mapped_column(Float, nullable=False)  # fogyás (kg)
    portions: Mapped[float] = mapped_column(Float, nullable=False)  # adag
    # A gép számlálója szerinti adagszám az időszakban — ha meg van adva,
    # a számlázás EZ alapján megy, a kg-leltár pedig keresztellenőrzés.
    counter_portions: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_per_portion: Mapped[float] = mapped_column(Float, nullable=False)  # pillanatkép Ft/adag
    vat_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=27)
    amount_net: Mapped[float] = mapped_column(Float, nullable=False)  # portions * price


class ServiceTicket(Base):
    """Szerviz-hibajegy vagy karbantartási munka egy géphez (vagy általános).

    kind: repair (hibajavítás) | maintenance (karbantartás)
    status: open → in_progress → done (vagy cancelled)
    A gép- és partnernév pillanatképként is tárolódik, hogy törlés után is
    olvasható maradjon a jegy. counter_at_service: a gép számláló-állása a
    munka elvégzésekor — a karbantartás-esedékesség ebből számolódik.
    """

    __tablename__ = "service_tickets"
    __table_args__ = (
        CheckConstraint("kind IN ('repair','maintenance')", name="ck_service_kind"),
        CheckConstraint(
            "status IN ('open','in_progress','done','cancelled')", name="ck_service_status"
        ),
        CheckConstraint("priority IN ('low','normal','high')", name="ck_service_priority"),
        Index("ix_service_status", "status", "created_at"),
        Index("ix_service_asset", "asset_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_no: Mapped[str] = mapped_column(String(16), nullable=False)  # SZ-0001
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="repair")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    priority: Mapped[str] = mapped_column(String(8), nullable=False, default="normal")
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    asset_label: Mapped[str | None] = mapped_column(String(256), nullable=True)  # pillanatkép
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    partner_label: Mapped[str | None] = mapped_column(String(256), nullable=True)  # pillanatkép
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    assigned_to_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    counter_at_service: Mapped[int | None] = mapped_column(Integer, nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Szerviz-költség: felhasznált alkatrészek [{name, qty, unit_price}] + munkadíj (nettó).
    parts: Mapped[list | None] = mapped_column(JSON, nullable=True)
    labor_fee: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # 185. kör: SLA-határidők (létrehozáskor számolva), első reakció, kiküldött jelzések
    sla_response_due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sla_resolve_due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_response_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sla_flags: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TicketAttachment(Base):
    """Szervizjegyhez csatolt kép (ügyfél-bejelentésből vagy belső feltöltésből).
    A kép bináris adata a DB-ben él (kis darabszám, egyszerű mentés/backup)."""

    __tablename__ = "ticket_attachments"
    __table_args__ = (Index("ix_ticket_attachments_ticket", "ticket_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("service_tickets.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SupportSettings(Base):
    """Ügyfél-támogatás beállításai — egyetlen sor (id=1). A tudásbázis szabad
    szöveg (markdown), ebből válaszol az AI chat a nyilvános QR-oldalon."""

    __tablename__ = "support_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    knowledge_base: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Új gép rögzítésekor az AI automatikusan generál hibakód-szekciót a
    # tudásbázisba, ha a gyártó+típus még nem szerepel benne.
    auto_kb: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ProductOrder(Base):
    """A partner termékrendelése a nyilvános QR-oldalról. Az üzletkötő az
    Elszámolás oldalon látja, és a következő látogatáskor teljesíti."""

    __tablename__ = "product_orders"
    __table_args__ = (
        CheckConstraint("status IN ('open','done','cancelled')", name="ck_order_status"),
        Index("ix_orders_status", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    order_no: Mapped[str] = mapped_column(String(16), nullable=False)  # R-0001
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    partner_label: Mapped[str | None] = mapped_column(String(256), nullable=True)  # pillanatkép
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    items: Mapped[list] = mapped_column(JSON, nullable=False)  # [{name, quantity, unit}]
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KnowledgeEntry(Base):
    """Kézzel rögzített, bevált megoldás egy géptípushoz (házi tudás, ami
    nincs benne a kézikönyvekben). A QR-oldali AI chat a tudásbázis-szöveg
    mellett ezekből is válaszol — a machine_label alapján a gépre szűrve."""

    __tablename__ = "knowledge_entries"
    __table_args__ = (Index("ix_knowledge_machine", "machine_label"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    machine_label: Mapped[str] = mapped_column(String(256), nullable=False)  # pl. "Jura XJ6"
    title: Mapped[str] = mapped_column(String(256), nullable=False)  # pl. "E8 gyakori oka nálunk"
    content: Mapped[str] = mapped_column(Text, nullable=False)  # a bevált megoldás
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")  # manual|ai
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EmailTemplate(Base):
    """Újrafelhasználható e-mail sablon ({{helyettesítőkkel}}) — az
    automatizálások „e-mail küldése" akciója használja."""

    __tablename__ = "email_templates"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    subject: Mapped[str] = mapped_column(String(256), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AutomationRule(Base):
    """Flow-szerű automatizálás: trigger (esemény) + feltételek + akciók.

    conditions: [{"field": "...", "op": "eq|ne|gte|lte|contains", "value": ...}]
      — mind teljesüljön (ÉS kapcsolat).
    actions: [{"type": "send_email", "template_id": "...", "to": "partner|recipients|cím1,cím2"},
              {"type": "add_partner_note", "text": "... {{valtozo}} ..."},
              {"type": "create_task", "title": "...", "description": "...", "employee": "név?"}]
    """

    __tablename__ = "automation_rules"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    trigger: Mapped[str] = mapped_column(String(64), nullable=False)  # pl. settlement.created
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    conditions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    actions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class NotificationSettings(Base):
    """Értesítések — egyetlen sor (id=1). Napi összefoglaló e-mail (esedékes
    elszámolások, kifogyó készletek, nyitott rendelések, anomáliák), heti
    automatikus mentés-küldés, és aláírás utáni automatikus bizonylat-email."""

    __tablename__ = "notification_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    daily_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    recipients: Mapped[str | None] = mapped_column(Text, nullable=True)  # e-mailek vesszővel
    send_hour: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    weekly_backup: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_receipt: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # WhatsApp (Meta Cloud API) — belső kommunikációra és dolgozói push-ra.
    wa_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    wa_token_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    wa_phone_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wa_recipients: Mapped[str | None] = mapped_column(Text, nullable=True)  # telefonszámok vesszővel
    # Telegram (Bot API) — csoport/csevegés-azonosítókra küldött push.
    tg_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tg_token_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    tg_chat_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # chat_id-k vesszővel
    # Mely eseményekről menjen beépített Telegram-értesítés (esemény-kulcsok
    # vesszővel, pl. "order.created,stock.low"); None/üres = egyikről sem.
    tg_events: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A getUpdates folytatási pontja (a dolgozói összekapcsoló-figyelőhöz).
    tg_update_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Naptár-frissítés (következő évi munkarend) utolsó AI-próbája (ÉÉÉÉ-HH).
    cal_last_check: Mapped[str | None] = mapped_column(String(7), nullable=True)
    # Havi Mt.-változás-ellenőrzés: utolsó futás hónapja + utolsó eredmény.
    mt_last_check: Mapped[str | None] = mapped_column(String(7), nullable=True)
    mt_last_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Utolsó sikeres küldések (duplikátum-védelem újraindításkor)
    last_daily_sent: Mapped[str | None] = mapped_column(String(10), nullable=True)  # ÉÉÉÉ-HH-NN
    last_backup_sent: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # 128. kör: heti vezetői összefoglaló (e-mail + Telegram-csoport) a hét adott napján
    weekly_digest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    weekly_day: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")  # 0 = hétfő
    last_weekly_sent: Mapped[str | None] = mapped_column(String(10), nullable=True)
    last_expiry_notice: Mapped[str | None] = mapped_column(String(10), nullable=True)  # 177. kör: lejáró tételek napi jelzése
    daily_telegram: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")  # 179. kör: reggeli brief a Telegram-csoportba
    # 128. kör: számla-emlékeztető lépcső lejárt tételekre (napok vesszővel, pl. "3,7,14")
    reminders_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    reminder_days: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_reminder_run: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # 153. kör: el nem végzett feladatok automatikus átütemezése a következő munkanapra
    task_carry_over: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    last_carry_over: Mapped[str | None] = mapped_column(String(10), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AssetPhoto(Base):
    """Fotó egy gépről (kihelyezéskor / szervizkor / állapotrögzítéshez)."""

    __tablename__ = "asset_photos"
    __table_args__ = (Index("ix_asset_photos_asset", "asset_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("assets.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(256), nullable=False)
    mime: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuditEvent(Base):
    """Append-only audit trail. Sensitive-data reveals, publishes, exports,
    and every mutation of employee PII are recorded here (GDPR accountability)."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_created", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. employee.reveal
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )


class DeliveryNote(Base):
    """Digitális szállítólevél: áru kiszállítása egy partnerhez ELSZÁMOLÁS
    NÉLKÜL — bármelyik képviselő viheti bármelyik partnernek. A tételek a
    partner KÖVETKEZŐ elszámolásán töltődnek be és kerülnek kiszámlázásra
    (a bizonylaton/számlán SZL-hivatkozással). status: open → settled;
    cancelled = visszavont (nem számlázódik)."""

    __tablename__ = "delivery_notes"
    __table_args__ = (
        UniqueConstraint("serial", name="uq_delivery_notes_serial"),
        CheckConstraint(
            "status IN ('open','settled','cancelled')", name="ck_delivery_notes_status"
        ),
        Index("ix_delivery_notes_partner", "partner_id", "status"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    serial: Mapped[str] = mapped_column(String(20), nullable=False)  # SZL-2026-0001
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("partners.id", ondelete="CASCADE", name="fk_delivery_notes_partner"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    # Melyik saját raktárból (autóból) ment ki az áru — a készlet levonódott.
    source_warehouse_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("warehouses.id", ondelete="SET NULL", name="fk_delivery_notes_wh"),
        nullable=True,
    )
    settlement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("settlements.id", ondelete="SET NULL", name="fk_delivery_notes_settlement"),
        nullable=True,
    )
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_delivery_notes_user"),
        nullable=True,
    )
    created_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DeliveryNoteLine(Base):
    """Szállítólevél-tétel: termék + mennyiség + rögzített nettó egységár
    (elszámoláskor ezzel számlázódik)."""

    __tablename__ = "delivery_note_lines"
    __table_args__ = (Index("ix_delivery_note_lines_note", "delivery_note_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    delivery_note_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("delivery_notes.id", ondelete="CASCADE", name="fk_dn_lines_note"),
        nullable=False,
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="SET NULL", name="fk_dn_lines_product"),
        nullable=True,
    )
    product_name: Mapped[str] = mapped_column(String(256), nullable=False)  # pillanatkép
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="db")
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)  # Ft/egység, nettó
    vat_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=27)


class PartnerContract(Base):
    """Partner-szerződés — a partnertől KÜLÖN kezelt feltétel-készlet,
    érvényességi idővel. Egy partnernek több szerződése lehet (történet +
    jövőbeli); az elszámolás mindig az adott napon érvényeset alkalmazza.
    A partneren lévő contract_* mezők a mindenkor aktív szerződés tükrei
    (apply_active_contract szinkronizálja) — a számítási kód ezekre épül."""

    __tablename__ = "partner_contracts"
    __table_args__ = (
        Index("ix_partner_contracts_partner", "partner_id", "valid_from"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("partners.id", ondelete="CASCADE", name="fk_partner_contracts_partner"),
        nullable=False,
    )
    valid_from: Mapped[date] = mapped_column(Date, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(Date, nullable=True)  # None = határozatlan
    # Feltételek (a korábbi partner-mezők megfelelői):
    min_portions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    below_min_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # Ft/adag
    min_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    below_min_price_kg: Mapped[float | None] = mapped_column(Float, nullable=True)  # Ft/kg
    rent_if_below_min: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Elszámolás gyakorisága hetekben (1/2/4) — alapértelmezés 4 hetente,
    # azonos napokon; az esedékesség-lista ebből ütemez.
    settlement_weeks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=4, server_default="4"
    )
    # Szerződéses fizetési mód (cash/card/transfer/cod) és határidő — az
    # elszámolásnál ez az alapértelmezés, ott csak felülírni lehet.
    payment_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payment_terms_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Nincs minimum-elvárás: a partner mindig pontosan a lefőzöttet fizeti
    # (korlátlan türelmi időszak — a gép-szintű minimumokat is kikapcsolja).
    no_minimum: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Automata számlázás: a (diktált) számláló-állásokból mentett elszámolás
    # után a számla emberi kattintás nélkül, azonnal kiállítódik.
    auto_billing: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # FIX BÉRLETI DÍJAS konstrukció (1b2a4153/8e843400): a partner forgalomtól
    # függetlenül fix havi díjat fizet gépenként (Asset.rent_fee). A megadott
    # napon az elszámolás ÉS a számla emberi beavatkozás nélkül készül el.
    fixed_rental: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    billing_day: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1–28
    # 124. kör (x-presso jegy 72cfa180): a fix bérleti díj a SZERZŐDÉSÉ, nem a
    # gépé — gépcserénél nem változik. Nettó Ft/hó, ez kerül a számlára. Ha
    # nincs megadva, a régi gépenkénti Asset.rent_fee összege él tovább.
    rent_fee: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 126. kör: az automata elszámolás ciklusa és időpontja — monthly (billing_day) |
    # weekly | biweekly | four_weekly (billing_weekday: 0=hétfő … 6=vasárnap);
    # billing_time "ÓÓ:PP" helyi (Budapest) idő, amikor a számla elkészül.
    billing_cycle: Mapped[str] = mapped_column(String(16), nullable=False, default="monthly", server_default="monthly")
    billing_weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)
    billing_time: Mapped[str | None] = mapped_column(String(5), nullable=True)
    # Automata elszámolás a ciklus szerint (True) — vagy kézi: ekkor az esedékes
    # kézi elszámolásra kerül rá a szerződés fix díja (126. kör, user-kérés).
    auto_settlement: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    # Azonos adószámú partnerek (üzemelési címek) gépei EGY számlára — a
    # tétel-megjegyzésben a címmel; False = címenként (partnerenként) külön.
    rental_merge_company: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    rental_last_billed: Mapped[date | None] = mapped_column(Date, nullable=True)
    # 172. kör: mikor jött létre a szerződés — az automata számlázás első
    # futása a létrehozás UTÁNI első számlázási nap (a hónapban már elmúlt
    # nap nem számláz visszamenőleg). Régi sorokon None → a valid_from számít.
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=lambda: datetime.now(UTC)
    )
    # Telefonos elszámolás: a partnert NEM kell útvonalba tervezni — az
    # állásokat telefonon/QR-en diktálja. Ha visit_weeks is be van állítva,
    # ritkább (pl. karbantartó) látogatás mégis ütemeződik.
    phone_settlement: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    visit_weeks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Sávos adagárazás (tiered modul): [{"qty_from","qty_to","price"}] — az
    # elszámolt adagszám sávja adja a gép adagárát; qty_to None = felső határ
    # nélkül. Üres/None = nincs sávos ár (a szokásos ár-feloldás él).
    price_tiers: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # Számlára kerülő norma (adag/kg): ha be van állítva, a számla
    # megjegyzésében megjelenik az átadott kávéból lefőzhető adagok száma
    # (ezzel a normával számolva), és az átadott kávé 0 Ft-os tételként a
    # számlára kerül. SEMMILYEN más számítás nem használja.
    invoice_norma: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 144. kör (94970648): egyedi számla-referencia (pl. Strabag belső kód) — a számla
    # megjegyzés-rovatába kerül; a szerződés ablakban szerkeszthető
    invoice_reference: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # 144. kör (d5d54ecf): a számlán az adagáras kávésorok EGY tételben —
    # „Kávéfőző gép bérleti díj”, 1 hónap; a belső elszámolás változatlan
    invoice_monthly_rent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # 185. kör: vállalt reakció- és megoldási idő a szervizjegyekre (óra, munkanapokon)
    sla_response_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sla_resolve_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Alapértelmezett kávéfajta, amivel a partnert ellátjuk — az elszámolás
    # átadott-kávé sora ezt ajánlja fel, de a képviselő mást is adhat.
    default_product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="SET NULL", name="fk_partner_contracts_product"),
        nullable=True,
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_partner_contracts_user"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Warehouse(Base):
    """Saját raktár: telephely (site) vagy üzletkötői autó (van). Az áruút:
    beszerzés → telephely → autó → partner külső raktára (feltöltés)."""

    __tablename__ = "warehouses"
    __table_args__ = (
        CheckConstraint("kind IN ('site','van')", name="ck_warehouses_kind"),
        Index("ix_warehouses_name", "name"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="site")
    # Autó raktárnál: melyik felhasználó (üzletkötő) autója.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Kik láthatják a sajátjukon kívül (user id-k) — admin/manager mindent lát (2b3aba3d)
    allowed_user_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 161. kör: simple = csak készlet | located = tárhelyezett (sor/állás/szint/fakk)
    layout: Mapped[str] = mapped_column(String(8), nullable=False, default="simple", server_default="simple")
    # A sorok jelölése: letters (A, B, …) vagy numbers (1, 2, …)
    row_scheme: Mapped[str] = mapped_column(String(8), nullable=False, default="letters", server_default="letters")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WarehouseLocation(Base):
    """Tárhely egy tárhelyezett raktárban (161. kör): sor → állás (két regál-láb
    közti rész) → szint (alulról 1) → fakk (0 = nincs rekesz). A kód a
    koordinátákból generált (A-03-2-1); a készlet az id-hez kötődik, ezért
    átrendezéskor a koordináták szabadon átírhatók."""

    __tablename__ = "warehouse_locations"
    __table_args__ = (
        UniqueConstraint("warehouse_id", "row_code", "bay", "level", "slot", name="uq_warehouse_locations_pos"),
        UniqueConstraint("warehouse_id", "code", name="uq_warehouse_locations_code"),
        Index("ix_warehouse_locations_wh", "warehouse_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False
    )
    row_code: Mapped[str] = mapped_column(String(4), nullable=False)
    bay: Mapped[int] = mapped_column(Integer, nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    slot: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    code: Mapped[str] = mapped_column(String(24), nullable=False)
    label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WarehouseLot(Base):
    """Tétel (sarzs) lejárattal (177. kör): bevételezéskor keletkezik; a
    kiadások FIFO-ban (legkorábbi lejárat) fogyasztják a `trim_lots`
    egyeztetéssel. Tanácsadó réteg — a készlet mestere a warehouse_stock."""

    __tablename__ = "warehouse_lots"
    __table_args__ = (
        Index("ix_warehouse_lots_wh_product", "warehouse_id", "product_id"),
        Index("ix_warehouse_lots_expires", "expires_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False)
    product_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False)
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("warehouse_locations.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0")
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WarehouseLabelTemplate(Base):
    """Mentett tárhely-címke minta (174. kör): papír, címkeméret, mezők,
    csoport-felirat — a `warehouse_labels.LabelConfig` JSON-ja, névvel."""

    __tablename__ = "warehouse_label_templates"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    config: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WarehouseStockLocation(Base):
    """Készlet-bontás tárhelyenként (161. kör). A termék raktári ÖSSZESE a
    warehouse_stock sorban marad; itt az van, hogy abból mennyi melyik
    tárhelyen — ami nincs itt, az „nem tárhelyezett”."""

    __tablename__ = "warehouse_stock_locations"
    __table_args__ = (
        UniqueConstraint("warehouse_id", "product_id", "location_id", name="uq_warehouse_stock_locations"),
        Index("ix_warehouse_stock_locations_wh", "warehouse_id", "product_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouse_locations.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WarehouseStock(Base):
    """Aktuális készlet egy raktárban, termékenként (a termék egységében)."""

    __tablename__ = "warehouse_stock"
    __table_args__ = (
        UniqueConstraint("warehouse_id", "product_id", name="uq_warehouse_stock"),
        Index("ix_warehouse_stock_wh", "warehouse_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Riasztási/újrarendelési küszöb ebben a raktárban (egységben).
    min_quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Stocktake(Base):
    """Leltár-ív (stocktake modul): egy raktár teljes készletének megszámolása.
    Nyitáskor pillanatkép készül a raktár termékeiről (stocktake_lines),
    záráskor a számolt értékek leltár-korrekciós (adjust) mozgással állnak be."""

    __tablename__ = "stocktakes"
    __table_args__ = (Index("ix_stocktakes_wh", "warehouse_id", "opened_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE", name="fk_stocktakes_wh"),
        nullable=False,
    )
    warehouse_name: Mapped[str] = mapped_column(String(128), nullable=False)  # pillanatkép
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default="open"
    )  # open | closed
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    opened_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    closed_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StocktakeLine(Base):
    """Egy leltár-ív sora: a nyitáskori könyv szerinti készlet (system_qty)
    és a megszámolt érték (counted_qty, üres = még nem számolták)."""

    __tablename__ = "stocktake_lines"
    __table_args__ = (Index("ix_stocktake_lines_st", "stocktake_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    stocktake_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("stocktakes.id", ondelete="CASCADE", name="fk_stlines_st"),
        nullable=False,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE", name="fk_stlines_product"),
        nullable=False,
    )
    product_name: Mapped[str] = mapped_column(String(256), nullable=False)
    unit: Mapped[str] = mapped_column(String(16), nullable=False, default="db")
    system_qty: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    counted_qty: Mapped[float | None] = mapped_column(Float, nullable=True)


class WarehouseMovement(Base):
    """Raktári készletmozgás (append-only). action: receive (bevét) |
    transfer_out / transfer_in (áthelyezés) | issue (kiadás partnernek,
    feltöltéskor) | adjust (leltár-korrekció)."""

    __tablename__ = "warehouse_movements"
    __table_args__ = (Index("ix_warehouse_movements_wh", "warehouse_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity_delta: Mapped[float] = mapped_column(Float, nullable=False)  # + be, − ki
    # Bevételezési egységár (Ft/egység, nettó) — receive sorokon.
    unit_cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Kapcsolódó entitás: áthelyezésnél a másik raktár, kiadásnál a partner,
    # bevételezésnél a beszerzési rendelés azonosítója.
    ref_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # 161. kör: tárhely (bevét/berakás/áthelyezés), áthelyezésnél a cél-tárhely
    location_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    ref_location_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StockRequest(Base):
    """Áru-igénylés a központi raktárból (7bd7dbd8): a dolgozó a saját
    (autó-)raktárába kér terméket; a vezető a vezérlőpulton hagyja jóvá —
    ekkor függő raktár-átadás jön létre, amit a dolgozó elfogadhat."""

    __tablename__ = "stock_requests"
    __table_args__ = (Index("ix_stock_requests_status", "status", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE", name="fk_streq_user"), nullable=False
    )
    warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE", name="fk_streq_wh"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE", name="fk_streq_product"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )  # pending | approved | declined
    requester_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    decided_by_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    transfer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WarehouseTransfer(Base):
    """Függő raktár-átadás (telephely↔autó): a mozgást a FOGADÓ félnek jóvá
    kell hagynia. Indításkor a forrásról lekerül a mennyiség (úton van), a
    cél-raktárra csak elfogadáskor könyvelődik; elutasításkor/visszavonáskor
    visszakerül a forrásra. Autóra menő átadást csak az autóhoz rendelt
    üzletkötő fogadhat el; autóról telephelyre menőt a raktáros — a küldő a
    sajátját sosem hagyhatja jóvá."""

    __tablename__ = "warehouse_transfers"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','accepted','rejected','cancelled')",
            name="ck_wh_transfers_status",
        ),
        Index("ix_wh_transfers_status", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    from_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False
    )
    to_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("products.id", ondelete="CASCADE"), nullable=False
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_wh_transfers_creator"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_wh_transfers_decider"),
        nullable=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    decision_note: Mapped[str | None] = mapped_column(String(512), nullable=True)


class PurchaseOrder(Base):
    """Beszerzési rendelés egy szállítótól (Partner, partner_type supplier/both)
    egy cél-raktárba. Státusz: draft → ordered → received; cancelled."""

    __tablename__ = "purchase_orders"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft','ordered','received','cancelled')",
            name="ck_purchase_orders_status",
        ),
        Index("uq_purchase_orders_no", "order_no", unique=True),
        Index("ix_purchase_orders_status", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    order_no: Mapped[str] = mapped_column(String(16), nullable=False)  # PO-0001
    supplier_partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL"), nullable=True
    )
    warehouse_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("warehouses.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    expected_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PurchaseOrderLine(Base):
    """Beszerzési rendelés tétele. received_qty a részteljesítést követi."""

    __tablename__ = "purchase_order_lines"
    __table_args__ = (Index("ix_purchase_order_lines_po", "purchase_order_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    purchase_order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("purchase_orders.id", ondelete="CASCADE", name="fk_po_lines_po"),
        nullable=False,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="CASCADE", name="fk_po_lines_product"),
        nullable=False,
    )
    quantity: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost: Mapped[float | None] = mapped_column(Float, nullable=True)  # Ft/egység, nettó
    received_qty: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)


class QuoteMachineType(Base):
    """Ajánlatkérő gép-katalógus: a publikus árajánlat-oldalon választható
    géptípusok leírással ("mit tud") és célcsoporttal ("kiknek a legjobb")."""

    __tablename__ = "quote_machine_types"
    __table_args__ = (Index("ix_quote_machine_types_active", "active", "sort_order"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)  # mit tud
    ideal_for: Mapped[str | None] = mapped_column(Text, nullable=True)  # kiknek ajánljuk
    # Gép-fotó a publikus oldalra (PNG/JPEG/WebP, max 2 MB):
    image_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    image_mime: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class QuoteRequest(Base):
    """Publikus árajánlat-kérés → szerződés → aláírás → partner.

    A vevő a nyilvános űrlapon adja meg a cégadatait és a kívánt gépet;
    mi töltjük ki az adagárat és a dátumokat, ebből készül a szerződés
    szövege; az aláíró-linket (sign_token) emailben küldjük. Aláírás után
    automatikusan létrejön a Partner + PartnerContract (partner_id).
    status: new → sent → signed; cancelled."""

    __tablename__ = "quote_requests"
    __table_args__ = (
        UniqueConstraint("serial", name="uq_quote_requests_serial"),
        Index("uq_quote_requests_sign_token", "sign_token", unique=True),
        CheckConstraint(
            "status IN ('new','sent','signed','cancelled')",
            name="ck_quote_requests_status",
        ),
        Index("ix_quote_requests_status", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    serial: Mapped[str] = mapped_column(String(20), nullable=False)  # AJ-2026-0001
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new")
    # A vevő által megadott adatok (a későbbi Partner minden kötelező mezője):
    company_name: Mapped[str] = mapped_column(String(256), nullable=False)
    contact_name: Mapped[str] = mapped_column(String(256), nullable=False)
    contact_email: Mapped[str] = mapped_column(String(320), nullable=False)
    contact_phone: Mapped[str] = mapped_column(String(32), nullable=False)
    tax_number: Mapped[str] = mapped_column(String(32), nullable=False)
    address_zip: Mapped[str] = mapped_column(String(16), nullable=False)
    address_city: Mapped[str] = mapped_column(String(128), nullable=False)
    address_street: Mapped[str] = mapped_column(String(256), nullable=False)
    address_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    billing_zip: Mapped[str | None] = mapped_column(String(16), nullable=True)
    billing_city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    billing_street: Mapped[str | None] = mapped_column(String(256), nullable=True)
    billing_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    bank_account: Mapped[str | None] = mapped_column(String(64), nullable=True)
    machine_type_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("quote_machine_types.id", ondelete="SET NULL", name="fk_quotes_mtype"),
        nullable=True,
    )
    machine_type_name: Mapped[str | None] = mapped_column(String(256), nullable=True)  # pillanatkép
    message: Mapped[str | None] = mapped_column(Text, nullable=True)  # vevő üzenete
    # Általunk kitöltött ajánlati/szerződéses feltételek (nettó árak):
    price_per_portion: Mapped[float | None] = mapped_column(Float, nullable=True)  # adagár Ft
    min_portions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    below_min_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    rent_if_below_min: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    valid_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    valid_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Melyik üzletkötőhöz tartozik az ügylet (admin rendeli hozzá):
    agent_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_quotes_agent"),
        nullable=True,
    )
    # Szerződés + aláírás:
    contract_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    sign_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)  # PNG data URL
    signed_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    signed_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    partner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="SET NULL", name="fk_quotes_partner"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class QuoteSettings(Base):
    """Szerződés-sablon az ajánlatkérés-folyamathoz — egyetlen sor (id=1).
    contract_template: {{változós}} szöveg; None = beépített alapértelmezés."""

    __tablename__ = "quote_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    contract_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MailCampaign(Base):
    """Levélküldés-napló (158. kör): egy küldés (egy címre vagy minden partnernek)
    címzettszámmal, elküldött/bukott darabszámmal és a bukott címekkel."""

    __tablename__ = "mail_campaigns"
    __table_args__ = (Index("ix_mail_campaigns_created", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)  # single | partners
    to_address: Mapped[str | None] = mapped_column(String(320), nullable=True)
    recipient_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sent_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed: Mapped[list | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")  # running | done
    # 159. kör: formázott (HTML) levél és csatolmány-nevek
    is_html: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attachment_names: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PriceIndexation(Base):
    """Áremelés / indexálás (184. kör): partner-kör + mérték + hatály; a sorok a
    régi→új árak pillanatképe (alkalmazás és visszavonás ebből dolgozik)."""

    __tablename__ = "price_indexations"
    __table_args__ = (Index("ix_price_indexations_status", "status", "effective_from"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    round_to: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    targets: Mapped[list | None] = mapped_column(JSON, nullable=True)
    partner_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)  # None = minden aktív partner
    # scheduled | applied | reverted | cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="scheduled")
    rows: Mapped[list | None] = mapped_column(JSON, nullable=True)
    notice_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notice_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WebhookEndpoint(Base):
    """Kimenő webhook (187. kör): URL + titok (HMAC-SHA256), feliratkozott
    események (üres = minden), számlálók; 20 egymás utáni hiba után kikapcsol."""

    __tablename__ = "webhook_endpoints"

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(String(512), nullable=False)
    secret: Mapped[str] = mapped_column(String(128), nullable=False)
    events: Mapped[list | None] = mapped_column(JSON, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    delivered: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ApiKey(Base):
    """Olvasó API-kulcs (187. kör): X-Api-Key fejléc, csak GET; a kulcs SHA-256
    lenyomata tárolódik, a nyers kulcs egyszer látszik létrehozáskor."""

    __tablename__ = "api_keys"
    __table_args__ = (Index("uq_api_keys_hash", "key_hash", unique=True),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    prefix: Mapped[str] = mapped_column(String(12), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    created_by_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentExpense(Base):
    """Képviselői költség — a helyszíni munkával járó kiadás (üzemanyag,
    parkolás, kellék), amely az üzletkötő-elszámolásban a kasszájából
    (készpénzes bevételéből) levonódik."""

    __tablename__ = "agent_expenses"
    __table_args__ = (
        Index("ix_agent_expenses_user", "user_id", "expense_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE", name="fk_agent_expenses_user"),
        nullable=False,
    )
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount_gross: Mapped[float] = mapped_column(Float, nullable=False)  # Ft, bruttó
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Kassza-tétel típusa: expense (dolgozói költség, -), deposit (manager
    # betett a kasszába, +), withdrawal (manager kivett, -).
    entry_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="expense", server_default="expense"
    )
    supplier: Mapped[str | None] = mapped_column(String(256), nullable=True)  # beszállító
    receipt_no: Mapped[str | None] = mapped_column(String(64), nullable=True)  # bizonylatszám
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL", name="fk_agent_expenses_creator"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CalendarOverride(Base):
    """Évenkénti munkarend-átcsoportosítás (áthelyezett pihenőnapok +
    ledolgozó szombatok) — a holidays.py beégetett tábláját egészíti ki.
    Évente az AI tölti fel automatikusan (source='ai'), az admin a
    Beállításokban ellenőrzi/javítja (source='manual')."""

    __tablename__ = "calendar_overrides"
    __table_args__ = (UniqueConstraint("year", name="uq_calendar_overrides_year"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    rest_days: Mapped[list] = mapped_column(JSON, nullable=False, default=list)  # ["ÉÉÉÉ-HH-NN"]
    worked_saturdays: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")  # ai | manual
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkRulesSettings(Base):
    """Céges munkaidő-szabályok (egyetlen sor, id=1) — a törvényi minimum
    fölé SZIGORÍTHAT (spec 11.3). A törvényi értékek a labor_rules.py-ban
    élnek, itt csak a cég saját döntései vannak."""

    __tablename__ = "work_rules_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # Szünet: `break_per_hours` None → a törvényi lépcsők (6 ó: 20 p, 9 ó: +25 p);
    # különben minden teljes `break_per_hours` órára `break_minutes` perc.
    break_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    break_per_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Fizetett szünet: nem vonódik le a nyilvántartott időből.
    break_paid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    # Vasárnapi pótlék alapértelmezése (a dolgozó felülírhatja). Könyvelő
    # (2026-11-02): minden normál munkarendű dolgozónak jár → alapból BE.
    sunday_bonus_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    # A havi PDF telephelyenként csoportosítva készüljön-e.
    group_by_site: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    # 160. kör: céges alapértelmezett munkaidő (havi béres dolgozónál minden munkanapra,
    # ha a kartonon nincs rögzített idő) és kötelező aláírás a kioszkon
    default_work_start: Mapped[time | None] = mapped_column(Time, nullable=True)
    default_work_end: Mapped[time | None] = mapped_column(Time, nullable=True)
    kiosk_signature: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # 191. kör: helyadat a blokkolásnál — off | optional | required; tűrés méterben;
    # telefonos blokkolás (Beosztásom oldal, helyadattal); saját telephelyek
    # [{name, address, lat, lng}] — a partnerek címét a térkép-modul már ismeri
    clock_location: Mapped[str] = mapped_column(String(16), nullable=False, default="off", server_default="off")
    clock_radius_m: Mapped[int] = mapped_column(Integer, nullable=False, default=300, server_default="300")
    phone_clock: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    clock_sites: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # 194. kör: Telegram műszak-emlékeztető a dolgozónak a beosztás szerinti kezdés/vége
    # előtt N perccel (kioszkos be-/kijelentkezés); a szövegek testreszabhatók
    shift_reminders: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    shift_reminder_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=5, server_default="5")
    shift_reminder_start_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    shift_reminder_end_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Távollét-kódok: {"annual": {"code": "SZ", "paid": true, "hours": true}, …}
    absence_codes: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # 139. kör: jogcím-kódok a bérprogram CSV-hez {"worked_hours": "MUNKAORA", …}
    paycodes: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# ── 197. kör: Telemetria → Autók (iTrack flottakövetés) ─────────────────────

class FleetSettings(Base):
    """iTrack-kapcsolat (egyetlen sor, id=1): HTTP Basic belépés titkosítva,
    lekérdezési gyakoriság, munkaidőn kívüli mozgás riasztása."""

    __tablename__ = "fleet_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    password_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    poll_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=5, server_default="5")
    offhours_alert: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    work_start: Mapped[time | None] = mapped_column(Time, nullable=True)
    work_end: Mapped[time | None] = mapped_column(Time, nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_daily_sync: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # 198. kör: sebesség-túllépés riasztás (km/h küszöb; None = nincs)
    speed_alert: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    speed_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class FleetVehicle(Base):
    """Követett jármű (iTrack „target”) + saját adatok: rendszám, dolgozó, utolsó pozíció."""

    __tablename__ = "fleet_vehicles"
    __table_args__ = (Index("uq_fleet_vehicles_itrack", "itrack_id", unique=True),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    itrack_id: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(256), nullable=True)
    plate: Mapped[str | None] = mapped_column(String(32), nullable=True)
    employee_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_speed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_engine_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_moved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 198. kör: az eszköz mérőcsatornái (iTrack measurechannels) — felfedezéskor mentve [{channel,name,type}]
    channels: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class FleetRoute(Base):
    """Egy út (iTrack route): honnan–hová, km, időtartam, magán/céges, sofőr."""

    __tablename__ = "fleet_routes"
    __table_args__ = (
        Index("uq_fleet_routes_vehicle_start", "vehicle_id", "start_at", unique=True),
        Index("ix_fleet_routes_vehicle_day", "vehicle_id", "day"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    vehicle_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("fleet_vehicles.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    start_place: Mapped[str | None] = mapped_column(String(256), nullable=True)
    stop_place: Mapped[str | None] = mapped_column(String(256), nullable=True)
    start_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    start_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop_lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_km: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    duration_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    private: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    driver_name: Mapped[str | None] = mapped_column(String(128), nullable=True)


class FleetDay(Base):
    """Napi összesítő járművenként: km-óra, magán/céges km, útdíj, utak száma."""

    __tablename__ = "fleet_days"
    __table_args__ = (Index("uq_fleet_days_vehicle_day", "vehicle_id", "day", unique=True),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    vehicle_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("fleet_vehicles.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    from_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    to_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    private_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    corporate_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    toll_gross: Mapped[float | None] = mapped_column(Float, nullable=True)
    toll_net: Mapped[float | None] = mapped_column(Float, nullable=True)
    trips: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    route_km: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FleetSample(Base):
    """198. kör: pozíció-minta (sebesség-napló) — minden új iTrack-jelből egy sor; 90 nap."""

    __tablename__ = "fleet_samples"
    __table_args__ = (Index("uq_fleet_samples_vehicle_at", "vehicle_id", "at", unique=True),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("fleet_vehicles.id", ondelete="CASCADE"), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    speed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    engine_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

