"use client";

/** Jelenlét: időszaki bejegyzések, kézi felvétel/javítás, bérexport letöltés. */

import { useCallback, useEffect, useState } from "react";
import AppShell from "@/components/AppShell";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { useUI } from "@/lib/ui";
import { osmLink } from "@/lib/geo";
import type { ClockGeo, EmployeeOut, EntryOut } from "@/lib/types";

function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function monthBounds(): { from: string; to: string } {
  const now = new Date();
  return {
    from: isoDate(new Date(now.getFullYear(), now.getMonth(), 1)),
    to: isoDate(new Date(now.getFullYear(), now.getMonth() + 1, 0)),
  };
}

function mondayOf(d: Date): Date {
  const copy = new Date(d);
  copy.setDate(copy.getDate() - ((copy.getDay() + 6) % 7));
  copy.setHours(0, 0, 0, 0);
  return copy;
}

function addDays(d: Date, n: number): Date {
  const copy = new Date(d);
  copy.setDate(copy.getDate() + n);
  return copy;
}

/** 192. kör: helyi (böngésző szerinti) dátum + óra:perc ↔ ISO (UTC) — a kézi
 * rögzítés és a javítás a vezető helyi idejében történik. */
function localParts(iso: string): { date: string; time: string } {
  const d = new Date(iso);
  return { date: isoDate(d), time: `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}` };
}
function toIso(date: string, time: string): string {
  return new Date(`${date}T${time}:00`).toISOString();
}

export default function JelenletPage() {
  const [view, setView] = useState<"list" | "timecard" | "punches" | "calendar">("list");
  // 203. kör (hibajegy 90cf3643): naptár-nézet szűrői — dolgozó / telephely (csoport) / mindenki
  const [calEmp, setCalEmp] = useState<string>("");
  const [calSite, setCalSite] = useState<string>("");
  // Blokkolás-napló: melyik nap eseményeit mutatjuk (alapból ma)
  const [punchDay, setPunchDay] = useState<string>(() => isoDate(new Date()));
  const [{ from, to }, setRange] = useState(monthBounds());
  const [weekStart, setWeekStart] = useState<Date>(() => mondayOf(new Date()));
  const [entries, setEntries] = useState<EntryOut[]>([]);
  const [employees, setEmployees] = useState<EmployeeOut[]>([]);
  const [showForm, setShowForm] = useState(false);
  // 192. kör: meglévő bejegyzés javítása / nyitott lezárása (naplózott PATCH)
  const [editEntry, setEditEntry] = useState<EntryOut | null>(null);
  const [editForm, setEditForm] = useState({ date: "", in_time: "", out_date: "", out_time: "", break_minutes: 0, note: "" });
  const [editError, setEditError] = useState<string | null>(null);
  // Heti timecard: a kezdésre/végzésre kattintva beírható mező, Enter ment (PATCH, naplózva), Esc elvet
  const [inline, setInline] = useState<{ id: string; field: "in" | "out"; value: string } | null>(null);
  // 2e9c7b96: távollét közvetlen rögzítése (azonnal jóváhagyott)
  const [leaveForm, setLeaveForm] = useState<{ employee_id: string; type: string; start_date: string; end_date: string; reason: string } | null>(null);
  const [leaveError, setLeaveError] = useState<string | null>(null);
  const [form, setForm] = useState({ employee_id: "", date: "", in_time: "08:00", out_time: "16:30", break_minutes: 30, note: "" });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // havi munkaidő-nyilvántartás PDF (117. kör): hónap + telephelyenkénti bontás
  const [tsMonth, setTsMonth] = useState<string>(() => new Date().toISOString().slice(0, 7));
  const [tsSplit, setTsSplit] = useState<"none" | "per_site">("none");
  const { t, lang } = useT();
  const { toast } = useUI();

  const fmt = (dt: string) =>
    new Date(dt).toLocaleString(lang === "hu" ? "hu-HU" : "en-GB", {
      dateStyle: "short",
      timeStyle: "short",
    });
  const fmtTime = (dt: string) =>
    new Date(dt).toLocaleTimeString(lang === "hu" ? "hu-HU" : "en-GB", {
      hour: "2-digit",
      minute: "2-digit",
    });

  // Az aktív nézet időszaka: lista = választott tartomány; timecard = a hét;
  // blokkolás-napló = egyetlen nap.
  const effFrom = view === "list" || view === "calendar" ? from : view === "punches" ? punchDay : isoDate(weekStart);
  const effTo = view === "list" || view === "calendar" ? to : view === "punches" ? punchDay : isoDate(addDays(weekStart, 6));

  const load = useCallback(() => {
    api
      .get<EntryOut[]>(`/api/time-entries?date_from=${effFrom}&date_to=${effTo}`)
      .then(setEntries)
      .catch(() => {});
  }, [effFrom, effTo]);

  useEffect(() => {
    api.get<EmployeeOut[]>("/api/employees").then(setEmployees).catch(() => {});
  }, []);
  useEffect(load, [load]);

  const weekDays = Array.from({ length: 7 }, (_, i) => addDays(weekStart, i));

  /** 191. kör: a blokkolás helyadata — legközelebbi ismert hely + távolság, térkép-link, tűrésen kívül piros. */
  const geoCell = (g: ClockGeo | null | undefined) => {
    if (!g) return <span className="text-slate-300">—</span>;
    const label = g.site ?? t("att.placeUnknown");
    const dist = g.dist_m != null ? ` · ${g.dist_m >= 1000 ? `${(g.dist_m / 1000).toFixed(1)} km` : `${g.dist_m} m`}` : "";
    return (
      <a href={osmLink(g.lat, g.lng)} target="_blank" rel="noreferrer" title={`${g.lat}, ${g.lng}${g.acc != null ? ` (±${g.acc} m)` : ""}`}
        className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs ${g.far ? "bg-red-100 font-semibold text-red-700" : "bg-indigo-50 text-indigo-800 hover:bg-indigo-100"}`}>
        📍 {label}{dist}{g.far ? ` · ${t("att.farFromSite")}` : ""}{g.src === "phone" ? " · 📱" : ""}
      </a>
    );
  };

  /** Timecard rács: dolgozó × nap → bejegyzések (helyi nap szerint). */
  const entriesByCell = new Map<string, EntryOut[]>();
  for (const entry of entries) {
    const day = isoDate(new Date(entry.clock_in));
    const key = `${entry.employee_id}|${day}`;
    entriesByCell.set(key, [...(entriesByCell.get(key) ?? []), entry]);
  }
  const dayMinutes = (empId: string, day: string) =>
    (entriesByCell.get(`${empId}|${day}`) ?? []).reduce(
      (sum, e) => sum + (e.worked_minutes ?? 0),
      0
    );

  async function submitLeave(e: React.FormEvent) {
    e.preventDefault();
    if (!leaveForm || !leaveForm.employee_id) return;
    setBusy(true);
    setLeaveError(null);
    try {
      await api.post("/api/time-off", {
        employee_id: leaveForm.employee_id, type: leaveForm.type,
        start_date: leaveForm.start_date, end_date: leaveForm.end_date,
        reason: leaveForm.reason || null, auto_approve: true,
      });
      const emp = employees.find((x) => x.id === leaveForm.employee_id);
      toast(t("att.leaveSaved", { name: emp ? `${emp.last_name} ${emp.first_name}` : "", from: leaveForm.start_date, to: leaveForm.end_date }), "success");
      setLeaveForm(null);
    } catch (err) {
      setLeaveError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/api/time-entries", {
        employee_id: form.employee_id,
        clock_in: toIso(form.date, form.in_time),
        clock_out: toIso(form.date, form.out_time),
        break_minutes: form.break_minutes,
        note: form.note || null,
      });
      setShowForm(false);
      load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function openEdit(entry: EntryOut) {
    const i = localParts(entry.clock_in);
    const o = entry.clock_out ? localParts(entry.clock_out) : { date: i.date, time: "" };
    setEditForm({ date: i.date, in_time: i.time, out_date: o.date, out_time: o.time, break_minutes: entry.break_minutes, note: entry.note ?? "" });
    setEditError(null);
    setEditEntry(entry);
  }

  async function submitEdit(e: React.FormEvent) {
    e.preventDefault();
    if (!editEntry) return;
    setBusy(true);
    setEditError(null);
    try {
      // nem módosított mező → az eredeti (másodperc-pontos) időbélyeg megy vissza,
      // különben a perc-kerekítés hamis átfedést okozna az azonos perces bejegyzéssel
      const origIn = localParts(editEntry.clock_in);
      const origOut = editEntry.clock_out ? localParts(editEntry.clock_out) : null;
      const inUnchanged = editForm.date === origIn.date && editForm.in_time === origIn.time;
      const outUnchanged = !!origOut && (editForm.out_date || editForm.date) === origOut.date && editForm.out_time === origOut.time;
      await api.patch(`/api/time-entries/${editEntry.id}`, {
        clock_in: inUnchanged ? editEntry.clock_in : toIso(editForm.date, editForm.in_time),
        clock_out: !editForm.out_time ? null : outUnchanged ? editEntry.clock_out : toIso(editForm.out_date || editForm.date, editForm.out_time),
        break_minutes: editForm.break_minutes,
        note: editForm.note || null,
      });
      toast(t("common.saved"), "success");
      setEditEntry(null);
      load();
    } catch (err) {
      setEditError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function startInline(entry: EntryOut, field: "in" | "out") {
    const value = field === "in" ? localParts(entry.clock_in).time : entry.clock_out ? localParts(entry.clock_out).time : "";
    setInline({ id: entry.id, field, value });
  }

  async function saveInline(entry: EntryOut) {
    if (!inline || inline.id !== entry.id || !inline.value) return;
    let iso: string;
    if (inline.field === "in") {
      iso = toIso(localParts(entry.clock_in).date, inline.value);
    } else {
      const base = entry.clock_out ? localParts(entry.clock_out).date : localParts(entry.clock_in).date;
      iso = toIso(base, inline.value);
      // nyitott bejegyzés éjszakai műszakkal: a kezdés előtti óra = másnap
      if (!entry.clock_out && new Date(iso).getTime() <= new Date(entry.clock_in).getTime()) {
        const next = new Date(`${base}T00:00:00`);
        next.setDate(next.getDate() + 1);
        iso = toIso(isoDate(next), inline.value);
      }
    }
    setBusy(true);
    try {
      await api.patch(`/api/time-entries/${entry.id}`, inline.field === "in" ? { clock_in: iso } : { clock_out: iso });
      toast(t("common.saved"), "success");
      setInline(null);
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  /** Timecard-cella egy időpontja: kattintásra mező, Enter ment, Esc/blur elvet. */
  const inlineTime = (entry: EntryOut, field: "in" | "out") => {
    if (inline && inline.id === entry.id && inline.field === field) {
      return (
        <input
          type="time"
          autoFocus
          value={inline.value}
          disabled={busy}
          onChange={(e) => setInline({ ...inline, value: e.target.value })}
          onKeyDown={(e) => {
            if (e.key === "Enter") { e.preventDefault(); void saveInline(entry); }
            if (e.key === "Escape") setInline(null);
          }}
          onBlur={() => { if (!busy) setInline(null); }}
          className="w-[4.8rem] rounded border border-indigo-400 bg-white px-1 py-0 text-xs text-slate-900 outline-none"
        />
      );
    }
    const open = field === "out" && !entry.clock_out;
    return (
      <button
        type="button"
        title={t("att.inlineHint")}
        onClick={() => startInline(entry, field)}
        className={`rounded px-0.5 hover:bg-indigo-50 hover:text-indigo-700 ${open ? "font-medium text-emerald-600" : ""}`}
      >
        {field === "in" ? fmtTime(entry.clock_in) : entry.clock_out ? fmtTime(entry.clock_out) : t("att.open")}
      </button>
    );
  };

  async function exportPayroll(format: "csv" | "xlsx") {
    try {
      await downloadFile(
        `/api/payroll/export?period_start=${effFrom}&period_end=${effTo}&format=${format}`,
        `berexport_${effFrom}_${effTo}.${format}`
      );
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Bérprogram CSV jogcímkódokkal (139. kör)
  const [pcEncoding, setPcEncoding] = useState<"utf8" | "cp1250">("utf8");
  async function exportPaycodes() {
    const [y, m] = tsMonth.split("-");
    if (!y || !m) return;
    try {
      await downloadFile(
        `/api/payroll/paycodes.csv?year=${y}&month=${Number(m)}&encoding=${pcEncoding}`,
        `jogcim_export_${tsMonth}.csv`
      );
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function exportTimesheet() {
    const [y, m] = tsMonth.split("-");
    if (!y || !m) return;
    try {
      await downloadFile(
        `/api/payroll/timesheet.pdf?year=${y}&month=${Number(m)}&split=${tsSplit}`,
        `munkaido_nyilvantartas_${tsMonth}.${tsSplit === "per_site" ? "zip" : "pdf"}`
      );
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  const totalHours = entries.reduce((sum, e) => sum + (e.worked_minutes ?? 0), 0) / 60;

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold">{t("att.title")}</h1>
        <div className="flex overflow-hidden rounded-lg border border-slate-300 text-sm">
          {(["list", "calendar", "timecard", "punches"] as const).map((mode) => (
            <button
              key={mode}
              onClick={() => setView(mode)}
              className={`px-3 py-1.5 ${
                view === mode ? "bg-indigo-600 text-white" : "bg-white text-slate-600 hover:bg-slate-100"
              }`}
            >
              {mode === "list" ? t("att.viewList") : mode === "calendar" ? t("att.viewCalendar") : mode === "timecard" ? t("att.viewTimecard") : t("att.viewPunches")}
            </button>
          ))}
        </div>
        {view === "list" || view === "calendar" ? (
          <>
            <input type="date" value={from} onChange={(e) => setRange({ from: e.target.value, to })} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm" />
            <span className="text-slate-400">→</span>
            <input type="date" value={to} onChange={(e) => setRange({ from, to: e.target.value })} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm" />
            {view === "calendar" && (
              <>
                <button type="button" onClick={() => { const m = mondayOf(new Date()); setRange({ from: isoDate(m), to: isoDate(addDays(m, 6)) }); }} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs hover:bg-slate-100">{t("att.calThisWeek")}</button>
                <button type="button" onClick={() => setRange(monthBounds())} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs hover:bg-slate-100">{t("att.calThisMonth")}</button>
                <select value={calEmp} onChange={(e) => setCalEmp(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
                  <option value="">{t("att.calEveryone")}</option>
                  {employees.filter((e) => e.status === "active").map((e) => <option key={e.id} value={e.id}>{e.last_name} {e.first_name}</option>)}
                </select>
                {Array.from(new Set(employees.map((e) => e.site).filter((s): s is string => !!s))).length > 0 && (
                  <select value={calSite} onChange={(e) => setCalSite(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
                    <option value="">{t("att.calAllSites")}</option>
                    {Array.from(new Set(employees.map((e) => e.site).filter((s): s is string => !!s))).sort().map((s) => <option key={s} value={s}>{s}</option>)}
                  </select>
                )}
              </>
            )}
          </>
        ) : view === "punches" ? (
          <div className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white">
            <button onClick={() => setPunchDay(isoDate(addDays(new Date(punchDay), -1)))} className="px-3 py-1.5 hover:bg-slate-100">←</button>
            <input type="date" value={punchDay} onChange={(e) => setPunchDay(e.target.value)} className="border-0 bg-transparent px-1 py-1.5 text-sm font-medium" />
            <button onClick={() => setPunchDay(isoDate(addDays(new Date(punchDay), 1)))} className="px-3 py-1.5 hover:bg-slate-100">→</button>
          </div>
        ) : (
          <div className="flex items-center gap-1 rounded-lg border border-slate-300 bg-white">
            <button onClick={() => setWeekStart(addDays(weekStart, -7))} className="px-3 py-1.5 hover:bg-slate-100">←</button>
            <span className="px-2 text-sm font-medium">
              {isoDate(weekStart)} – {isoDate(addDays(weekStart, 6))}
            </span>
            <button onClick={() => setWeekStart(addDays(weekStart, 7))} className="px-3 py-1.5 hover:bg-slate-100">→</button>
          </div>
        )}
        <div className="ml-auto flex gap-2">
          <button onClick={() => setLeaveForm({ employee_id: "", type: "sick", start_date: isoDate(new Date()), end_date: isoDate(new Date()), reason: "" })} className="rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-2 text-sm text-emerald-800 hover:bg-emerald-100">
            {t("att.leaveRecord")}
          </button>
          <button onClick={() => setShowForm(true)} className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100">
            {t("att.manualEntry")}
          </button>
          <button onClick={() => exportPayroll("csv")} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700">
            {t("att.exportCsv")}
          </button>
          <button onClick={() => exportPayroll("xlsx")} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700">
            {t("att.exportXlsx")}
          </button>
        </div>
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm">
        <span className="font-medium">{t("att.timesheetTitle")}</span>
        <input type="month" value={tsMonth} onChange={(e) => setTsMonth(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" />
        <select value={tsSplit} onChange={(e) => setTsSplit(e.target.value as "none" | "per_site")} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
          <option value="none">{t("att.timesheetOneFile")}</option>
          <option value="per_site">{t("att.timesheetPerSite")}</option>
        </select>
        <button onClick={exportTimesheet} className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-sm font-medium text-indigo-800 hover:bg-indigo-100">
          {t("att.timesheetPdf")}
        </button>
        <select value={pcEncoding} onChange={(e) => setPcEncoding(e.target.value as "utf8" | "cp1250")} className="ml-2 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" title={t("att.paycodesEncoding")}>
          <option value="utf8">UTF-8</option>
          <option value="cp1250">CP1250 (Windows)</option>
        </select>
        <button onClick={() => void exportPaycodes()} className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-sm text-indigo-800 hover:bg-indigo-100" title={t("att.paycodesHint")}>
          🧾 {t("att.exportPaycodes")}
        </button>
        <span className="text-xs text-slate-500">{t("att.timesheetHint")}</span>
      </div>

      <p className="mb-3 text-sm text-slate-500">
        {t("att.totalWorked")}{" "}
        <span className="font-semibold">{t("att.totalHours", { hours: totalHours.toFixed(1) })}</span>
      </p>

      {view === "punches" && (
        <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                <th className="px-4 py-2">{t("att.punchTime")}</th>
                <th className="px-4 py-2">{t("att.employee")}</th>
                <th className="px-4 py-2">{t("att.punchEvent")}</th>
                <th className="px-4 py-2">{t("att.punchSource")}</th>
                <th className="px-4 py-2">{t("att.punchPlace")}</th>
                <th className="px-4 py-2">{t("att.note")}</th>
              </tr>
            </thead>
            <tbody>
              {entries
                .flatMap((e) => {
                  const events: { time: string; type: "in" | "out"; entry: EntryOut }[] = [
                    { time: e.clock_in, type: "in", entry: e },
                  ];
                  if (e.clock_out) events.push({ time: e.clock_out, type: "out", entry: e });
                  return events;
                })
                .sort((a, b) => (a.time < b.time ? 1 : -1))
                .map((ev, i) => (
                  <tr key={`${ev.entry.id}-${ev.type}-${i}`} className="border-b border-slate-100 last:border-0">
                    <td className="px-4 py-2 font-mono font-semibold tabular-nums">{fmtTime(ev.time)}</td>
                    <td className="px-4 py-2 font-medium">{ev.entry.employee_name ?? "—"}</td>
                    <td className="px-4 py-2">
                      {ev.type === "in" ? (
                        <span className="rounded bg-emerald-100 px-2 py-0.5 text-xs font-semibold text-emerald-800">▶ {t("att.punchIn")}</span>
                      ) : (
                        <span className="rounded bg-rose-100 px-2 py-0.5 text-xs font-semibold text-rose-700">■ {t("att.punchOut")}</span>
                      )}
                      {ev.type === "in" && !ev.entry.clock_out && (
                        <span className="ml-2 rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700">🟢 {t("att.punchStillIn")}</span>
                      )}
                    </td>
                    <td className="px-4 py-2">
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-600">
                        {t(`att.sources.${ev.entry.source}`) !== `att.sources.${ev.entry.source}` ? t(`att.sources.${ev.entry.source}`) : ev.entry.source}
                      </span>
                    </td>
                    <td className="px-4 py-2">{geoCell(ev.type === "in" ? ev.entry.in_geo : ev.entry.out_geo)}</td>
                    <td className="px-4 py-2 text-xs text-slate-500">{ev.entry.note ?? "—"}</td>
                  </tr>
                ))}
              {entries.length === 0 && (
                <tr><td colSpan={6} className="px-4 py-10 text-center text-slate-400">{t("att.punchEmpty")}</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {view === "calendar" && (() => {
        // Naptár-rács: dolgozó × nap az időszakra (max. 92 nap), óra/nap; hétvége szürke;
        // utolsó oszlop a személyenkénti összes, alsó sor a naponkénti összes.
        const start = new Date(from);
        const end = new Date(to);
        const nDays = Math.max(0, Math.min(92, Math.round((end.getTime() - start.getTime()) / 86400000) + 1));
        const days = Array.from({ length: nDays }, (_, i) => addDays(start, i));
        const rows = employees
          .filter((e) => e.status === "active" || entries.some((x) => x.employee_id === e.id))
          .filter((e) => !calEmp || e.id === calEmp)
          .filter((e) => !calSite || e.site === calSite);
        const fmtH = (min: number) => (min > 0 ? (min / 60).toFixed(1).replace(".", ",") : "");
        const cellTitle = (empId: string, day: string) =>
          (entriesByCell.get(`${empId}|${day}`) ?? [])
            .map((e) => `${new Date(e.clock_in).toTimeString().slice(0, 5)}–${e.clock_out ? new Date(e.clock_out).toTimeString().slice(0, 5) : "…"}${e.break_minutes ? ` (szünet ${e.break_minutes} p)` : ""}`)
            .join("\n");
        const grand = rows.reduce((s, emp) => s + days.reduce((a, d) => a + dayMinutes(emp.id, isoDate(d)), 0), 0);
        return (
          <div className="space-y-2">
            <p className="text-sm text-slate-600">
              {t("att.calSummary", { n: rows.length, days: nDays, hours: (grand / 60).toFixed(1) })}
              {nDays === 92 && <span className="ml-2 text-xs text-amber-700">{t("att.calCapped")}</span>}
              <span className="ml-2 text-xs text-slate-400">{t("att.calEditHint")}</span>
            </p>
            <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
              <table className="text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                    <th className="sticky left-0 z-10 w-44 bg-white px-3 py-2">{t("att.employee")}</th>
                    {days.map((d, i) => {
                      const we = d.getDay() === 0 || d.getDay() === 6;
                      return (
                        <th key={i} className={`px-1.5 py-2 text-center font-normal ${we ? "bg-slate-50 text-slate-400" : ""}`}>
                          <div className="text-[10px]">{t(`sched.days.${(d.getDay() + 6) % 7}`).slice(0, 2)}</div>
                          <div className={we ? "" : "font-semibold text-slate-700"}>{d.getDate()}</div>
                        </th>
                      );
                    })}
                    <th className="px-3 py-2 text-right">{t("att.calTotal")}</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((emp) => {
                    const total = days.reduce((a, d) => a + dayMinutes(emp.id, isoDate(d)), 0);
                    return (
                      <tr key={emp.id} className="border-b border-slate-100">
                        <td className="sticky left-0 z-10 bg-white px-3 py-1.5 font-medium">
                          {emp.last_name} {emp.first_name}
                          {emp.site && <span className="ml-1 text-xs font-normal text-slate-400">· {emp.site}</span>}
                        </td>
                        {days.map((d, i) => {
                          const iso = isoDate(d);
                          const min = dayMinutes(emp.id, iso);
                          const we = d.getDay() === 0 || d.getDay() === 6;
                          const cellEntries = entriesByCell.get(`${emp.id}|${iso}`) ?? [];
                          const openOnly = cellEntries.some((e) => !e.clock_out);
                          return (
                            <td key={i} title={cellTitle(emp.id, iso) || undefined}
                              className={`px-1 py-1.5 text-center ${min > 0 || cellEntries.length > 0 ? (openOnly ? "bg-amber-50 font-medium text-amber-800" : "bg-emerald-50 font-medium text-emerald-800") : we ? "bg-slate-50 text-slate-300" : "text-slate-300"}`}>
                              {cellEntries.length === 0 ? (
                                "·"
                              ) : cellEntries.length === 1 ? (
                                // 203/b: a napi órára kattintva szerkeszthető a be-/kilépés (nyitva felejtett blokkolás javítása)
                                <button type="button" onClick={() => openEdit(cellEntries[0])} title={`${cellTitle(emp.id, iso)}
${t("att.calEditHint")}`}
                                  className="rounded px-1 hover:bg-white/70 hover:underline">
                                  {openOnly ? `${fmtH(min) || "?"}⚠` : fmtH(min)}
                                </button>
                              ) : (
                                <span className="inline-flex flex-wrap justify-center gap-0.5">
                                  {cellEntries.map((e) => (
                                    <button key={e.id} type="button" onClick={() => openEdit(e)} title={t("att.calEditHint")}
                                      className="rounded border border-emerald-200 bg-white/70 px-1 text-[11px] hover:underline">
                                      {e.clock_out ? fmtH(e.worked_minutes ?? 0) || "0" : "⚠"}
                                    </button>
                                  ))}
                                </span>
                              )}
                            </td>
                          );
                        })}
                        <td className="px-3 py-1.5 text-right font-semibold">{(total / 60).toFixed(1)} h</td>
                      </tr>
                    );
                  })}
                  {rows.length === 0 && (
                    <tr><td colSpan={days.length + 2} className="px-3 py-6 text-center text-slate-400">{t("att.calNoRows")}</td></tr>
                  )}
                </tbody>
                {rows.length > 1 && (
                  <tfoot>
                    <tr className="border-t border-slate-200 bg-slate-50 text-xs">
                      <td className="sticky left-0 z-10 bg-slate-50 px-3 py-1.5 font-semibold">{t("att.calDayTotal")}</td>
                      {days.map((d, i) => {
                        const m = rows.reduce((a, emp) => a + dayMinutes(emp.id, isoDate(d)), 0);
                        return <td key={i} className="px-1 py-1.5 text-center text-slate-600">{fmtH(m)}</td>;
                      })}
                      <td className="px-3 py-1.5 text-right font-semibold">{(grand / 60).toFixed(1)} h</td>
                    </tr>
                  </tfoot>
                )}
              </table>
            </div>
          </div>
        );
      })()}

      {view === "timecard" && (
        <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                <th className="w-44 px-3 py-2">{t("att.employee")}</th>
                {weekDays.map((d, i) => (
                  <th key={i} className="px-2 py-2 text-center">
                    {t(`sched.days.${i}`)}
                    <div className="font-normal normal-case text-slate-400">{isoDate(d).slice(5)}</div>
                  </th>
                ))}
                <th className="px-3 py-2 text-right">{t("att.weekTotal")}</th>
              </tr>
            </thead>
            <tbody>
              {employees
                .filter((e) => e.status === "active")
                .map((emp) => {
                  const weekTotal = weekDays.reduce(
                    (sum, d) => sum + dayMinutes(emp.id, isoDate(d)),
                    0
                  );
                  return (
                    <tr key={emp.id} className="border-b border-slate-100 last:border-0">
                      <td className="px-3 py-2 font-medium">
                        {emp.last_name} {emp.first_name}
                        <div className="font-mono text-xs font-normal text-indigo-600">
                          {emp.employee_code ?? ""}
                        </div>
                      </td>
                      {weekDays.map((d) => {
                        const day = isoDate(d);
                        const cellEntries = entriesByCell.get(`${emp.id}|${day}`) ?? [];
                        const minutes = dayMinutes(emp.id, day);
                        return (
                          <td key={day} className="border-l border-slate-100 px-1 py-1 text-center align-top">
                            {cellEntries.length === 0 ? (
                              <span className="text-slate-300">{t("att.noEntries")}</span>
                            ) : (
                              <>
                                {cellEntries.map((entry) => (
                                  <div key={entry.id} className="whitespace-nowrap text-xs text-slate-600">
                                    {inlineTime(entry, "in")}–{inlineTime(entry, "out")}
                                  </div>
                                ))}
                                {minutes > 0 && (
                                  <div className="mt-0.5 text-xs font-semibold text-slate-800">
                                    {t("att.dayTotal", { hours: (minutes / 60).toFixed(1) })}
                                  </div>
                                )}
                              </>
                            )}
                          </td>
                        );
                      })}
                      <td className="px-3 py-2 text-right font-semibold">
                        {(weekTotal / 60).toFixed(1)} h
                      </td>
                    </tr>
                  );
                })}
              {employees.filter((e) => e.status === "active").length === 0 && (
                <tr>
                  <td colSpan={9} className="px-4 py-10 text-center text-slate-400">{t("att.empty")}</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {view === "list" && (
      <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
              <th className="px-4 py-3">{t("att.employee")}</th>
              <th className="px-4 py-3">{t("att.clockIn")}</th>
              <th className="px-4 py-3">{t("att.clockOut")}</th>
              <th className="px-4 py-3">{t("att.break")}</th>
              <th className="px-4 py-3">{t("att.worked")}</th>
              <th className="px-4 py-3">{t("att.source")}</th>
              <th className="px-4 py-3">{t("att.note")}</th>
              <th className="px-4 py-3"></th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => (
              <tr key={entry.id} className="border-b border-slate-100 last:border-0">
                <td className="px-4 py-3 font-medium">{entry.employee_name ?? "—"}</td>
                <td className="px-4 py-3">{fmt(entry.clock_in)}{entry.in_geo && <span className="ml-1" title={entry.in_geo.site ?? ""}>{entry.in_geo.far ? "🔴" : "📍"}</span>}</td>
                <td className="px-4 py-3">
                  {entry.clock_out ? fmt(entry.clock_out) : <span className="text-emerald-600">{t("att.open")}</span>}
                </td>
                <td className="px-4 py-3">{entry.break_minutes} p</td>
                <td className="px-4 py-3 font-medium">
                  {entry.worked_minutes !== null ? `${(entry.worked_minutes / 60).toFixed(1)} h` : "—"}
                </td>
                <td className="px-4 py-3">
                  <span className={`rounded px-2 py-0.5 text-xs ${entry.source === "self" ? "bg-sky-100 text-sky-800" : "bg-slate-100 text-slate-600"}`}>
                    {entry.source === "self" ? t("att.self") : t("att.manual")}
                  </span>
                </td>
                <td className="px-4 py-3 text-slate-500">{entry.note ?? "—"}</td>
                <td className="px-2 py-3 text-right">
                  <button type="button" onClick={() => openEdit(entry)} title={t("att.edit")} className={`rounded-lg px-2 py-1 text-xs ${entry.clock_out ? "text-slate-500 hover:bg-slate-100" : "bg-amber-100 font-medium text-amber-800 hover:bg-amber-200"}`}>
                    {entry.clock_out ? "✎" : `✎ ${t("att.closeOpen")}`}
                  </button>
                </td>
              </tr>
            ))}
            {entries.length === 0 && (
              <tr>
                <td colSpan={8} className="px-4 py-10 text-center text-slate-400">{t("att.empty")}</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      )}

      {/* 2e9c7b96: távollét (szabadnap / betegszabadság) közvetlen rögzítése — előre és utólag, napra vagy időszakra */}
      {leaveForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={submitLeave} className="relative max-h-[90vh] w-full max-w-md space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setLeaveForm(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">🏖 {t("att.leaveTitle")}</h2>
            <p className="text-xs text-slate-500">{t("att.leaveHint")}</p>
            <label className="block text-sm">
              {t("att.employee")}
              <select required value={leaveForm.employee_id} onChange={(e) => setLeaveForm({ ...leaveForm, employee_id: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2">
                <option value="">{t("leave.choose")}</option>
                {employees.filter((e) => e.status === "active").map((emp) => (
                  <option key={emp.id} value={emp.id}>{emp.last_name} {emp.first_name}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              {t("att.leaveType")}
              <select value={leaveForm.type} onChange={(e) => setLeaveForm({ ...leaveForm, type: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2">
                {(["sick", "annual", "unpaid", "other"] as const).map((k) => (
                  <option key={k} value={k}>{t(`leave.types.${k}`)}</option>
                ))}
              </select>
            </label>
            <div className="grid grid-cols-2 gap-3">
              <label className="block text-sm">
                {t("att.leaveFrom")}
                <input required type="date" value={leaveForm.start_date} onChange={(e) => setLeaveForm({ ...leaveForm, start_date: e.target.value, end_date: leaveForm.end_date < e.target.value ? e.target.value : leaveForm.end_date })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
              <label className="block text-sm">
                {t("att.leaveTo")}
                <input required type="date" min={leaveForm.start_date} value={leaveForm.end_date} onChange={(e) => setLeaveForm({ ...leaveForm, end_date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
            </div>
            <label className="block text-sm">
              {t("att.leaveReason")}
              <input value={leaveForm.reason} onChange={(e) => setLeaveForm({ ...leaveForm, reason: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {leaveError && <p className="text-sm text-red-600">{leaveError}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setLeaveForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50">{t("common.save")}</button>
            </div>
          </form>
        </div>
      )}

      {showForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={submit} className="relative max-h-[90vh] w-full max-w-md space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setShowForm(false)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("att.manualTitle")}</h2>
            <p className="text-xs text-slate-500">{t("att.manualHint")}</p>
            <label className="block text-sm">
              {t("att.employee")}
              <select required value={form.employee_id} onChange={(e) => setForm({ ...form, employee_id: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2">
                <option value="">{t("leave.choose")}</option>
                {employees.filter((e) => e.status === "active").map((emp) => (
                  <option key={emp.id} value={emp.id}>{emp.last_name} {emp.first_name}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              {t("att.day")}
              <input required type="date" value={form.date} onChange={(e) => setForm({ ...form, date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <label className="block text-sm">
                {t("att.in")}
                <input required type="time" value={form.in_time} onChange={(e) => setForm({ ...form, in_time: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
              </label>
              <label className="block text-sm">
                {t("att.out")}
                <input required type="time" value={form.out_time} onChange={(e) => setForm({ ...form, out_time: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
              </label>
              <label className="block text-sm">
                {t("att.breakMin")}
                <input type="number" min={0} max={240} value={form.break_minutes} onChange={(e) => setForm({ ...form, break_minutes: Number(e.target.value) })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
              </label>
            </div>
            <label className="block text-sm">
              {t("att.note")}
              <input value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setShowForm(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("common.save")}</button>
            </div>
          </form>
        </div>
      )}
      {editEntry && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={submitEdit} className="relative max-h-[90vh] w-full max-w-md space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            <button type="button" onClick={() => setEditEntry(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("att.editTitle")}</h2>
            <p className="text-sm font-medium">{editEntry.employee_name ?? "—"}</p>
            <p className="text-xs text-slate-500">{t("att.editHint")}</p>
            <div className="grid grid-cols-2 gap-3">
              <label className="block text-sm">
                {t("att.day")}
                <input required type="date" value={editForm.date} onChange={(e) => setEditForm({ ...editForm, date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
              </label>
              <label className="block text-sm">
                {t("att.in")}
                <input required type="time" value={editForm.in_time} onChange={(e) => setEditForm({ ...editForm, in_time: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
              </label>
              <label className="block text-sm">
                {t("att.outDay")}
                <input type="date" value={editForm.out_date} onChange={(e) => setEditForm({ ...editForm, out_date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
              </label>
              <label className="block text-sm">
                {t("att.out")}
                <input type="time" value={editForm.out_time} onChange={(e) => setEditForm({ ...editForm, out_time: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
                <span className="mt-0.5 block text-[11px] text-slate-500">{t("att.outEmptyHint")}</span>
              </label>
            </div>
            <label className="block text-sm">
              {t("att.breakMin")}
              <input type="number" min={0} max={240} value={editForm.break_minutes} onChange={(e) => setEditForm({ ...editForm, break_minutes: Number(e.target.value) })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-2" />
            </label>
            <label className="block text-sm">
              {t("att.note")}
              <input value={editForm.note} onChange={(e) => setEditForm({ ...editForm, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {editError && <p className="text-sm text-red-600">{editError}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setEditEntry(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("common.save")}</button>
            </div>
          </form>
        </div>
      )}
    </AppShell>
  );
}
