"use client";

/** Dolgozói önkiszolgálás (mobilra optimalizálva):
 * saját publikált beosztás, munkaidő-állapot, távollét-kérelem.
 * 191. kör: ha a cég engedélyezi, be-/kiblokkolás telefonról — a helyadat a bejegyzéshez kerül. */

import { useCallback, useEffect, useState } from "react";
import AppShell from "@/components/AppShell";
import { api, errorMessage } from "@/lib/api";
import { getPosition } from "@/lib/geo";
import { useT } from "@/lib/i18n";
import type { EntryOut, ShiftOut, TimeOffOut } from "@/lib/types";

const TYPES = ["annual", "sick", "unpaid", "other", "late_arrival", "early_leave"] as const;
const PARTIAL = ["late_arrival", "early_leave"];

function hhmm(t: string): string {
  return t.slice(0, 5);
}

/** 195. kör: saját heti timecard (csak olvasás) — hét hétfőtől. */
function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function mondayOf(d: Date): Date {
  const c = new Date(d);
  c.setDate(c.getDate() - ((c.getDay() + 6) % 7));
  c.setHours(0, 0, 0, 0);
  return c;
}
function addDays(d: Date, n: number): Date {
  const c = new Date(d);
  c.setDate(c.getDate() + n);
  return c;
}

export default function BeosztasomPage() {
  const [shifts, setShifts] = useState<ShiftOut[]>([]);
  const [openEntry, setOpenEntry] = useState<EntryOut | null>(null);
  // 191. kör: telefonos blokkolás engedélye + helyadat-mód a céges beállításból
  const [clockRules, setClockRules] = useState<{ phone_clock: boolean; location_mode: "off" | "optional" | "required"; radius_m: number } | null>(null);
  const [clockBusy, setClockBusy] = useState<"locating" | "sending" | null>(null);
  const [clockMsg, setClockMsg] = useState<{ kind: "ok" | "warn" | "err"; text: string } | null>(null);
  const [timeOff, setTimeOff] = useState<TimeOffOut[]>([]);
  // 195. kör: saját timecard — a hét kezdete + a hét bejegyzései (csak olvasás)
  const [tcWeek, setTcWeek] = useState<Date>(() => mondayOf(new Date()));
  const [tcEntries, setTcEntries] = useState<EntryOut[]>([]);
  const [profile, setProfile] = useState<{ name: string; employee_code: string | null } | null>(null);
  const [showRequest, setShowRequest] = useState(false);
  const [form, setForm] = useState({ type: "annual", start_date: "", end_date: "", reason: "", at_time: "", minutes: "" });
  const [error, setError] = useState<string | null>(null);
  const [noEmployee, setNoEmployee] = useState(false);
  const [busy, setBusy] = useState(false);
  const { t, lang } = useT();

  const dayLabel = (isoDate: string) => {
    const d = new Date(`${isoDate}T00:00:00`);
    const names = [0, 1, 2, 3, 4, 5, 6].map((i) => t(`mySched.dayNames.${i}`));
    return `${isoDate} (${names[(d.getDay() + 6) % 7]})`;
  };

  const load = useCallback(() => {
    api
      .get<ShiftOut[]>("/api/me/schedule")
      .then(setShifts)
      .catch((err) => {
        if (err?.code === "employee.none_for_user") setNoEmployee(true);
      });
    api
      .get<{ open: EntryOut | null; phone_clock?: boolean; location_mode?: "off" | "optional" | "required"; radius_m?: number }>("/api/me/clock")
      .then((r) => {
        setOpenEntry(r.open);
        setClockRules({ phone_clock: !!r.phone_clock, location_mode: r.location_mode ?? "off", radius_m: r.radius_m ?? 300 });
      })
      .catch(() => {});
    api.get<TimeOffOut[]>("/api/me/time-off").then(setTimeOff).catch(() => {});
    api
      .get<{ name: string; employee_code: string | null }>("/api/me/profile")
      .then(setProfile)
      .catch(() => {});
  }, []);

  useEffect(load, [load]);

  useEffect(() => {
    const from = isoDate(tcWeek);
    const to = isoDate(addDays(tcWeek, 6));
    api.get<EntryOut[]>(`/api/me/time-entries?date_from=${from}&date_to=${to}`).then(setTcEntries).catch(() => setTcEntries([]));
  }, [tcWeek, openEntry]);

  const tcDays = Array.from({ length: 7 }, (_, i) => addDays(tcWeek, i));
  const tcByDay = tcEntries.reduce<Record<string, EntryOut[]>>((acc, e) => {
    (acc[isoDate(new Date(e.clock_in))] ??= []).push(e);
    return acc;
  }, {});
  const tcTotal = tcEntries.reduce((s, e) => s + (e.worked_minutes ?? 0), 0);
  const hm = (iso: string) => new Date(iso).toLocaleTimeString(lang === "hu" ? "hu-HU" : "en-GB", { hour: "2-digit", minute: "2-digit" });

  /** 191. kör: be-/kiblokkolás telefonról (vált) — helyadattal, ha a cég kéri. */
  async function phoneClock() {
    if (!clockRules?.phone_clock || clockBusy) return;
    setClockMsg(null);
    try {
      let geo = null;
      if (clockRules.location_mode !== "off") {
        setClockBusy("locating");
        geo = await getPosition();
        if (clockRules.location_mode === "required" && !geo) {
          setClockMsg({ kind: "err", text: t("mySched.locationRequired") });
          return;
        }
      }
      setClockBusy("sending");
      const r = await api.post<{ action: "in" | "out"; worked_minutes: number | null; geo: { site: string | null; dist_m: number | null; far: boolean | null } | null }>("/api/me/clock", { geo });
      const base = r.action === "in" ? t("mySched.clockedNowIn") : t("mySched.clockedNowOut");
      const place = r.geo?.site
        ? " · " + (r.geo.far ? t("mySched.farFromSite", { dist: r.geo.dist_m ?? "?" }) : t("mySched.nearSite", { site: r.geo.site, dist: r.geo.dist_m ?? "?" }))
        : "";
      setClockMsg({ kind: r.geo?.far ? "warn" : "ok", text: base + place });
      load();
    } catch (err) {
      setClockMsg({ kind: "err", text: errorMessage(err) });
    } finally {
      setClockBusy(null);
    }
  }

  async function requestTimeOff(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/me/time-off", { ...form, reason: form.reason || null, end_date: PARTIAL.includes(form.type) ? form.start_date : form.end_date, at_time: PARTIAL.includes(form.type) ? form.at_time : null, minutes: PARTIAL.includes(form.type) && form.minutes ? Number(form.minutes) : null });
      setShowRequest(false);
      setForm({ type: "annual", start_date: "", end_date: "", reason: "", at_time: "", minutes: "" });
      load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const byDate = shifts.reduce<Record<string, ShiftOut[]>>((acc, s) => {
    (acc[s.work_date] ??= []).push(s);
    return acc;
  }, {});

  if (noEmployee) {
    return (
      <AppShell>
        <p className="rounded-2xl border border-amber-200 bg-amber-50 p-6 text-amber-800">
          {t("mySched.noEmployeeCard")}
        </p>
      </AppShell>
    );
  }

  return (
    <AppShell>
      <div className="mx-auto max-w-lg space-y-6">
        {profile?.employee_code && (
          <p className="text-center text-sm text-slate-500">
            {t("mySched.codeInfo")}{" "}
            <span className="font-mono text-base font-bold text-indigo-700">
              {profile.employee_code}
            </span>
          </p>
        )}

        {/* Munkaidő — csak állapot; blokkolni a terminálon lehet */}
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h2 className="mb-2 font-semibold">{t("mySched.workTime")}</h2>
          {openEntry ? (
            <p className="text-sm">
              <span className="font-medium text-emerald-700">{t("mySched.clockedIn")}</span>{" "}
              <span className="text-slate-500">
                {t("mySched.since", {
                  time: new Date(openEntry.clock_in).toLocaleTimeString(
                    lang === "hu" ? "hu-HU" : "en-GB",
                    { hour: "2-digit", minute: "2-digit" }
                  ),
                })}
              </span>
            </p>
          ) : (
            <p className="text-sm text-slate-500">{t("mySched.notClockedIn")}</p>
          )}
          {clockRules?.phone_clock ? (
            <div className="mt-3 space-y-2">
              <button
                type="button"
                onClick={() => void phoneClock()}
                disabled={!!clockBusy}
                className={`w-full rounded-xl py-3 text-base font-semibold text-white disabled:opacity-60 ${openEntry ? "bg-rose-600 hover:bg-rose-700" : "bg-emerald-600 hover:bg-emerald-700"}`}
              >
                {clockBusy === "locating" ? t("mySched.locating") : clockBusy === "sending" ? t("common.saving") : openEntry ? t("mySched.clockNowOut") : t("mySched.clockNowIn")}
              </button>
              {clockMsg && (
                <p className={`rounded-lg px-3 py-2 text-sm ${clockMsg.kind === "ok" ? "bg-emerald-50 text-emerald-800" : clockMsg.kind === "warn" ? "bg-amber-50 text-amber-800" : "bg-red-50 text-red-700"}`}>{clockMsg.text}</p>
              )}
              <p className="text-xs text-slate-400">{t("mySched.phoneHint")}</p>
              {clockRules.location_mode !== "off" && <p className="text-[11px] leading-snug text-slate-400">{t("mySched.geoNotice")}</p>}
            </div>
          ) : (
            <p className="mt-2 text-xs text-slate-400">{t("mySched.terminalHint")}</p>
          )}
        </section>

        {/* 195. kör: saját heti timecard — csak olvasás, módosítani a vezető tud a Jelenlét oldalon */}
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="mb-2 flex items-center justify-between">
            <h2 className="font-semibold">{t("mySched.timecardTitle")}</h2>
            <div className="flex items-center gap-1 text-sm">
              <button type="button" onClick={() => setTcWeek(addDays(tcWeek, -7))} className="rounded-lg px-2 py-1 hover:bg-slate-100" aria-label="Előző hét">←</button>
              <span className="font-mono text-xs text-slate-500">{isoDate(tcWeek)} – {isoDate(addDays(tcWeek, 6))}</span>
              <button type="button" onClick={() => setTcWeek(addDays(tcWeek, 7))} className="rounded-lg px-2 py-1 hover:bg-slate-100" aria-label="Következő hét">→</button>
            </div>
          </div>
          <ul className="divide-y divide-slate-100 text-sm">
            {tcDays.map((d, i) => {
              const key = isoDate(d);
              const items = tcByDay[key] ?? [];
              const mins = items.reduce((s, e) => s + (e.worked_minutes ?? 0), 0);
              const weekend = i >= 5;
              return (
                <li key={key} className={`flex items-center justify-between py-1.5 ${weekend ? "text-slate-400" : ""}`}>
                  <span className="w-24 shrink-0">{t(`mySched.dayNames.${i}`)} <span className="text-xs text-slate-400">{key.slice(5)}</span></span>
                  <span className="flex-1 text-center text-xs">
                    {items.length === 0 ? <span className="text-slate-300">—</span> : items.map((e) => (
                      <span key={e.id} className="mr-2 whitespace-nowrap">{hm(e.clock_in)}–{e.clock_out ? hm(e.clock_out) : <span className="font-medium text-emerald-600">{t("mySched.tcOpen")}</span>}</span>
                    ))}
                  </span>
                  <span className="w-14 shrink-0 text-right font-semibold">{mins > 0 ? `${(mins / 60).toFixed(1)} h` : ""}</span>
                </li>
              );
            })}
          </ul>
          <div className="mt-2 flex items-center justify-between border-t border-slate-200 pt-2 text-sm">
            <span className="text-xs text-slate-400">{t("mySched.tcReadOnly")}</span>
            <span className="font-semibold">{t("mySched.tcWeekTotal", { hours: (tcTotal / 60).toFixed(1) })}</span>
          </div>
        </section>

        {/* Beosztás */}
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h2 className="mb-3 font-semibold">{t("mySched.scheduleTitle")}</h2>
          {Object.keys(byDate).length === 0 ? (
            <p className="text-sm text-slate-400">{t("mySched.noSchedule")}</p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {Object.entries(byDate).map(([day, dayShifts]) => (
                <li key={day} className="flex items-baseline justify-between py-2">
                  <span className="text-sm font-medium">{dayLabel(day)}</span>
                  <span className="text-sm text-slate-600">
                    {dayShifts
                      .map(
                        (s) =>
                          `${hhmm(s.start_time)}–${hhmm(s.end_time)}${s.location ? ` · ${s.location}` : ""}${s.role_label ? ` · ${s.role_label}` : ""}`
                      )
                      .join(", ")}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        {/* Távollét */}
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="font-semibold">{t("mySched.timeOffTitle")}</h2>
            <button
              onClick={() => setShowRequest(true)}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700"
            >
              {t("mySched.request")}
            </button>
          </div>
          {timeOff.length === 0 ? (
            <p className="text-sm text-slate-400">{t("mySched.noRequests")}</p>
          ) : (
            <ul className="divide-y divide-slate-100 text-sm">
              {timeOff.map((item) => (
                <li key={item.id} className="flex items-center justify-between py-2">
                  <span>
                    {t(`leave.types.${item.type}`)} · {item.at_time ? <>{item.start_date} · 🕒 {item.at_time}{item.minutes ? ` (${item.minutes} p)` : ""}</> : <>{item.start_date} → {item.end_date}</>}
                  </span>
                  <span
                    className={`rounded px-2 py-0.5 text-xs font-medium ${
                      item.status === "approved"
                        ? "bg-emerald-100 text-emerald-800"
                        : item.status === "rejected"
                          ? "bg-red-100 text-red-700"
                          : "bg-amber-100 text-amber-800"
                    }`}
                  >
                    {t(`leave.statuses.${item.status}`)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {showRequest && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={requestTimeOff} className="relative max-h-[90vh] w-full max-w-sm space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setShowRequest(false)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("mySched.requestTitle")}</h2>
            <label className="block text-sm">
              {t("leave.type")}
              <select value={form.type} onChange={(e) => setForm({ ...form, type: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2">
                {TYPES.map((type) => (
                  <option key={type} value={type}>{t(`leave.types.${type}`)}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              {t("leave.from")}
              <input required type="date" value={form.start_date} onChange={(e) => setForm({ ...form, start_date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {!PARTIAL.includes(form.type) && (
            <label className="block text-sm">
              {t("leave.to")}
              <input required type="date" value={form.end_date} onChange={(e) => setForm({ ...form, end_date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            )}
            {(form.type === "late_arrival" || form.type === "early_leave") && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className="block text-sm">
                  {t("leave.atTime")}
                  <input required type="time" value={form.at_time} onChange={(e) => setForm({ ...form, at_time: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                  <span className="mt-0.5 block text-xs text-slate-500">{form.type === "late_arrival" ? t("leave.atTimeArrive") : t("leave.atTimeLeave")}</span>
                </label>
                <label className="block text-sm">
                  {t("leave.minutes")}
                  <input type="number" min={1} max={720} value={form.minutes} onChange={(e) => setForm({ ...form, minutes: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                </label>
              </div>
            )}
            <label className="block text-sm">
              {t("leave.reason")}
              <input value={form.reason} onChange={(e) => setForm({ ...form, reason: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setShowRequest(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("common.send")}</button>
            </div>
          </form>
        </div>
      )}
    </AppShell>
  );
}
