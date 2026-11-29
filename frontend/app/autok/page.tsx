"use client";

/** Telemetria → Autók (197. kör): iTrack flottakövetés — járművek állapota és élő
 * térkép, napi utak + nyomvonal + km-óra + magán/céges km + útdíj, jelenlét-egyezés,
 * havi összesítő és útnyilvántartás-CSV, beállítások (admin). */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell from "@/components/AppShell";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { useUI } from "@/lib/ui";
import type { EmployeeOut } from "@/lib/types";
import type * as Leaflet from "leaflet";
import "leaflet/dist/leaflet.css";

type Status = "moving" | "stopped" | "stale" | "offline" | "unknown";

interface Vehicle {
  id: string; itrack_id: number; name: string; description: string | null; plate: string | null;
  employee_id: string | null; employee_name: string | null; active: boolean; note: string | null;
  status: Status; last_time: string | null; last_lat: number | null; last_lng: number | null;
  last_speed: number | null; last_engine_on: boolean | null; last_valid: boolean | null; last_moved_at: string | null;
  today_km: number | null; today_trips: number; today_max_speed?: number | null; channels?: { channel: number; name: string; type: string }[];
}
interface SpeedResp { limit: number | null; samples: { at: string; speed: number; lat: number | null; lng: number | null; engine_on: boolean | null }[]; stats: { count: number; max: number | null; avg_moving: number | null; moving_samples: number; over_count: number; over_minutes: number | null; interval_min: number | null } }
interface ChannelsResp { channels: { channel: number; name: string; type: string }[]; source: string }
interface ChannelValues { name: string; type: string | null; values: { at: string; value: number }[]; stats: { count: number; min: number | null; max: number | null; last: number | null; first: number | null } }
interface ExtrasResp { borders: { at: string | null; from: string | null; to: string | null }[]; doors: { at: string | null; type: string | null; value: unknown }[]; errors: string[] }
interface RouteOut {
  id: string; day: string; start_at: string; end_at: string | null; start_place: string | null; stop_place: string | null;
  start_lat: number | null; start_lng: number | null; stop_lat: number | null; stop_lng: number | null;
  distance_km: number; duration_s: number; private: boolean; driver_name: string | null;
}
interface DayOut {
  day: string; from_km: number | null; to_km: number | null; km: number | null; route_km: number; private_km: number | null;
  corporate_km: number | null; toll_gross: number | null; toll_net: number | null; trips: number; synced_at: string | null; routes: RouteOut[];
}
interface DaysResp { vehicle: { id: string; name: string; plate: string | null }; days: DayOut[]; total_km: number; total_private_km: number; total_corporate_km: number; total_toll_gross: number; total_trips: number }
interface TrackResp { source: "live" | "cache"; points: [number, number, string][] }
interface AttendanceResp { employee: { id: string; name: string } | null; events: { kind: "in" | "out"; at: string; clock_geo: { lat: number; lng: number; site?: string | null } | null; vehicle: { lat: number; lng: number; time: string } | null; distance_m: number | null }[] }
interface SummaryRow { id: string; name: string; plate: string | null; employee_name: string | null; active: boolean; km: number; route_km: number; private_km: number; corporate_km: number; private_pct: number | null; toll_gross: number; toll_net: number; trips: number; days: number; first_km: number | null; last_km: number | null }
interface SummaryResp { month: string; vehicles: SummaryRow[]; total: { km: number; private_km: number; corporate_km: number; toll_gross: number; trips: number } }
interface FleetSettings { enabled: boolean; username: string | null; has_password: boolean; poll_minutes: number; offhours_alert: boolean; work_start: string | null; work_end: string | null; last_sync_at: string | null; last_daily_sync: string | null; last_error: string | null; speed_alert?: boolean; speed_limit?: number | null }

const STATUS_COLOR: Record<Status, string> = { moving: "#16a34a", stopped: "#2563eb", stale: "#d97706", offline: "#dc2626", unknown: "#94a3b8" };
const STATUS_BADGE: Record<Status, string> = {
  moving: "bg-emerald-100 text-emerald-800", stopped: "bg-sky-100 text-sky-800", stale: "bg-amber-100 text-amber-800",
  offline: "bg-red-100 text-red-700", unknown: "bg-slate-100 text-slate-600",
};

function isoDate(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function addDays(iso: string, n: number): string {
  const d = new Date(`${iso}T00:00:00`);
  d.setDate(d.getDate() + n);
  return isoDate(d);
}
function fmtKm(v: number | null | undefined): string {
  return v == null ? "—" : `${v.toLocaleString("hu-HU", { maximumFractionDigits: 1 })} km`;
}
function fmtFt(v: number | null | undefined): string {
  return v == null ? "—" : `${Math.round(v).toLocaleString("hu-HU")} Ft`;
}
function fmtDur(s: number): string {
  const m = Math.round(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)} ó ${m % 60} p` : `${m} p`;
}

/** 198. kör: egyszerű vonaldiagram (SVG) idő–érték pontokra, opcionális küszöb-vonallal. */
function LineChart({ points, limit, unit, color = "#4f46e5", fmtX }: { points: { x: number; y: number }[]; limit?: number | null; unit?: string; color?: string; fmtX: (ms: number) => string }) {
  const W = 720, H = 160, L = 36, R = 8, T = 8, B = 22;
  if (points.length === 0) return <p className="py-6 text-center text-sm text-slate-400">—</p>;
  const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
  const x0 = Math.min(...xs), x1 = Math.max(...xs) || x0 + 1;
  const yMax = Math.max(...ys, limit ?? 0, 1), yMin = Math.min(...ys, 0);
  const sx = (x: number) => L + ((x - x0) / Math.max(x1 - x0, 1)) * (W - L - R);
  const sy = (y: number) => T + (1 - (y - yMin) / Math.max(yMax - yMin, 1)) * (H - T - B);
  const d = points.map((p, i) => `${i ? "L" : "M"}${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`).join(" ");
  const ticks = [yMin, (yMin + yMax) / 2, yMax];
  const xt = [x0, (x0 + x1) / 2, x1];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-40 w-full" role="img">
      {ticks.map((v) => (<g key={v}><line x1={L} x2={W - R} y1={sy(v)} y2={sy(v)} stroke="#e2e8f0" strokeWidth={1} /><text x={L - 4} y={sy(v) + 3} fontSize={10} textAnchor="end" fill="#94a3b8">{Math.round(v)}{unit ?? ""}</text></g>))}
      {limit != null && <line x1={L} x2={W - R} y1={sy(limit)} y2={sy(limit)} stroke="#dc2626" strokeDasharray="4 3" strokeWidth={1.5} />}
      <path d={d} fill="none" stroke={color} strokeWidth={2} />
      {points.length <= 120 && points.map((p, i) => <circle key={i} cx={sx(p.x)} cy={sy(p.y)} r={2} fill={limit != null && p.y > limit ? "#dc2626" : color} />)}
      {xt.map((v) => <text key={v} x={sx(v)} y={H - 6} fontSize={10} textAnchor="middle" fill="#94a3b8">{fmtX(v)}</text>)}
    </svg>
  );
}

export default function AutokPage() {
  const { t, lang } = useT();
  const { toast } = useUI();
  const loc = lang === "hu" ? "hu-HU" : "en-GB";
  const [tab, setTab] = useState<"vehicles" | "days" | "summary" | "settings">("vehicles");
  const [vehicles, setVehicles] = useState<Vehicle[]>([]);
  const [meta, setMeta] = useState<{ last_sync_at: string | null; last_error: string | null; enabled: boolean }>({ last_sync_at: null, last_error: null, enabled: false });
  const [employees, setEmployees] = useState<EmployeeOut[]>([]);
  const [busy, setBusy] = useState(false);
  const [statusFilter, setStatusFilter] = useState<"all" | Status>("all");
  const [edit, setEdit] = useState<{ v: Vehicle; plate: string; employee_id: string; note: string; active: boolean } | null>(null);
  // napi nézet
  const [selId, setSelId] = useState<string>("");
  const [day, setDay] = useState<string>(() => isoDate(new Date()));
  const [daysData, setDaysData] = useState<DaysResp | null>(null);
  const [track, setTrack] = useState<TrackResp | null>(null);
  const [attendance, setAttendance] = useState<AttendanceResp | null>(null);
  const [dayBusy, setDayBusy] = useState(false);
  // 198. kör: sebesség-napló, mérőcsatornák, extrák
  const [speed, setSpeed] = useState<SpeedResp | null>(null);
  const [channels, setChannels] = useState<ChannelsResp | null>(null);
  const [chanSel, setChanSel] = useState<string>("");
  const [chanVals, setChanVals] = useState<ChannelValues | null>(null);
  const [extras, setExtras] = useState<ExtrasResp | null>(null);
  // havi
  const [month, setMonth] = useState<string>(() => isoDate(new Date()).slice(0, 7));
  const [summary, setSummary] = useState<SummaryResp | null>(null);
  // beállítások
  const [settings, setSettings] = useState<FleetSettings | null>(null);
  const [isAdmin, setIsAdmin] = useState(false);
  const [sForm, setSForm] = useState({ enabled: false, username: "", password: "", poll_minutes: "5", offhours_alert: false, work_start: "06:00", work_end: "20:00", speed_alert: false, speed_limit: "" });

  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const fmtDt = (iso: string | null) => (iso ? new Date(iso).toLocaleString(loc, { dateStyle: "short", timeStyle: "short" }) : "—");
  const fmtTime = (iso: string | null) => (iso ? new Date(iso).toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit" }) : "—");
  const ago = (iso: string | null) => {
    if (!iso) return "—";
    const m = Math.round((nowMs - new Date(iso).getTime()) / 60000);
    if (m < 1) return t("fleet.justNow");
    if (m < 60) return t("fleet.minAgo", { n: m });
    if (m < 60 * 48) return t("fleet.hoursAgo", { n: Math.round(m / 60) });
    return t("fleet.daysAgo", { n: Math.round(m / 1440) });
  };

  const loadVehicles = useCallback(() => {
    api.get<{ vehicles: Vehicle[]; last_sync_at: string | null; last_error: string | null; enabled: boolean }>("/api/fleet/vehicles")
      .then((r) => { setVehicles(r.vehicles); setMeta({ last_sync_at: r.last_sync_at, last_error: r.last_error, enabled: r.enabled }); })
      .catch((e) => toast(errorMessage(e), "error"));
  }, [toast]);

  useEffect(() => {
    loadVehicles();
    api.get<EmployeeOut[]>("/api/employees").then(setEmployees).catch(() => {});
    api.get<FleetSettings>("/api/fleet/settings").then((s) => {
      setIsAdmin(true);
      setSettings(s);
      setSForm({ enabled: s.enabled, username: s.username ?? "", password: "", poll_minutes: String(s.poll_minutes), offhours_alert: s.offhours_alert, work_start: s.work_start ?? "06:00", work_end: s.work_end ?? "20:00", speed_alert: s.speed_alert ?? false, speed_limit: s.speed_limit == null ? "" : String(s.speed_limit) });
    }).catch(() => setIsAdmin(false));
    // ?vehicle=… (Telegram-link): a napi nézetre ugrik
    const q = (() => { try { return new URLSearchParams(window.location.search).get("vehicle"); } catch { return null; } })();
    if (q) setTimeout(() => { setSelId(q); setTab("days"); }, 0);
  }, [loadVehicles]);

  // 60 mp-enként frissül a járműlista (az iTrack-lekérdezés a háttérben megy a beállított percenként)
  useEffect(() => {
    if (tab !== "vehicles") return;
    const id = setInterval(() => { setNowMs(Date.now()); loadVehicles(); }, 60000);
    return () => clearInterval(id);
  }, [tab, loadVehicles]);

  async function syncNow() {
    setBusy(true);
    try {
      const r = await api.post<{ vehicles: number; positions: number; days: number }>("/api/fleet/sync", {});
      toast(t("fleet.synced", { v: r.vehicles, p: r.positions, d: r.days }), "success");
      loadVehicles();
      if (tab === "days") void loadDay(true);
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setBusy(false);
    }
  }

  async function saveEdit() {
    if (!edit) return;
    setBusy(true);
    try {
      await api.patch(`/api/fleet/vehicles/${edit.v.id}`, { plate: edit.plate || null, employee_id: edit.employee_id || null, note: edit.note || null, active: edit.active });
      toast(t("common.saved"), "success");
      setEdit(null);
      loadVehicles();
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setBusy(false);
    }
  }

  const loadDay = useCallback(async (refresh = false) => {
    if (!selId) return;
    setDayBusy(true);
    try {
      const [d, tr, at, sp, ex] = await Promise.all([
        api.get<DaysResp>(`/api/fleet/vehicles/${selId}/days?date_from=${day}&date_to=${day}${refresh ? "&refresh=true" : ""}`),
        api.get<TrackResp>(`/api/fleet/vehicles/${selId}/track?day=${day}`).catch(() => null),
        api.get<AttendanceResp>(`/api/fleet/vehicles/${selId}/attendance?day=${day}`).catch(() => null),
        api.get<SpeedResp>(`/api/fleet/vehicles/${selId}/speed?day=${day}`).catch(() => null),
        api.get<ExtrasResp>(`/api/fleet/vehicles/${selId}/extras?day=${day}`).catch(() => null),
      ]);
      setDaysData(d);
      setTrack(tr);
      setAttendance(at);
      setSpeed(sp);
      setExtras(ex);
      setChanVals(null);
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setDayBusy(false);
    }
  }, [selId, day, toast]);

  useEffect(() => {
    if (tab === "days" && selId) void loadDay(false);
  }, [tab, selId, day, loadDay]);

  useEffect(() => {
    if (tab !== "summary") return;
    api.get<SummaryResp>(`/api/fleet/summary?month=${month}`).then(setSummary).catch((e) => toast(errorMessage(e), "error"));
  }, [tab, month, toast]);

  async function loadChannels(refresh = false) {
    if (!selId) return;
    setDayBusy(true);
    try {
      const r = await api.get<ChannelsResp>(`/api/fleet/vehicles/${selId}/channels${refresh ? "?refresh=true" : ""}`);
      setChannels(r);
      if (r.channels.length === 0) toast(t("fleet.noChannels"), "info");
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setDayBusy(false);
    }
  }

  async function loadChannelValues(ch: string) {
    setChanSel(ch);
    setChanVals(null);
    if (!ch || !selId) return;
    try {
      setChanVals(await api.get<ChannelValues>(`/api/fleet/vehicles/${selId}/channels/${ch}/values?day=${day}`));
    } catch (e) {
      toast(errorMessage(e), "error");
    }
  }

  async function saveSettings() {
    setBusy(true);
    try {
      const s = await api.put<FleetSettings>("/api/fleet/settings", {
        enabled: sForm.enabled, username: sForm.username || null, password: sForm.password || null,
        poll_minutes: Number(sForm.poll_minutes) || 5, offhours_alert: sForm.offhours_alert,
        work_start: sForm.work_start ? `${sForm.work_start}:00` : null, work_end: sForm.work_end ? `${sForm.work_end}:00` : null,
        speed_alert: sForm.speed_alert, speed_limit: sForm.speed_limit ? Number(sForm.speed_limit) : null,
      });
      setSettings(s);
      setSForm((f) => ({ ...f, password: "" }));
      toast(t("common.saved"), "success");
      loadVehicles();
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setBusy(false);
    }
  }

  async function testConnection() {
    setBusy(true);
    try {
      const r = await api.post<{ ok: boolean; targets: number; names: string[] }>("/api/fleet/test", {});
      toast(t("fleet.testOk", { n: r.targets, names: r.names.slice(0, 5).join(", ") }), "success");
    } catch (e) {
      toast(errorMessage(e), "error");
    } finally {
      setBusy(false);
    }
  }

  // ── térkép (Leaflet, dinamikus import — SSR alatt nem futhat) ──
  const mapRef = useRef<Leaflet.Map | null>(null);
  const layerRef = useRef<Leaflet.LayerGroup | null>(null);
  const LRef = useRef<typeof Leaflet | null>(null);
  const divRef = useRef<HTMLDivElement>(null);
  const [mapReady, setMapReady] = useState(false);
  useEffect(() => {
    import("leaflet").then((mod) => { LRef.current = ((mod as { default?: typeof Leaflet }).default ?? mod) as typeof Leaflet; setMapReady(true); }).catch(() => {});
  }, []);

  const filtered = useMemo(() => vehicles.filter((v) => statusFilter === "all" || v.status === statusFilter), [vehicles, statusFilter]);
  const selVehicle = vehicles.find((v) => v.id === selId) ?? null;

  useEffect(() => {
    if (!mapReady || !divRef.current || (tab !== "vehicles" && tab !== "days")) return;
    const L = LRef.current;
    if (!L) return;
    if (!mapRef.current) {
      mapRef.current = L.map(divRef.current).setView([47.3, 19.1], 8);
      const TILE_SOURCES = [
        { url: "https://tile.openstreetmap.de/{z}/{x}/{y}.png", attribution: "© OpenStreetMap contributors" },
        { url: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}", attribution: "© Esri, OpenStreetMap contributors" },
      ];
      let tileIdx = 0;
      let errCount = 0;
      const addTiles = () => {
        const src = TILE_SOURCES[tileIdx];
        const layer = L.tileLayer(src.url, { maxZoom: 19, attribution: src.attribution });
        layer.on("tileerror", () => {
          errCount += 1;
          if (errCount >= 3 && tileIdx + 1 < TILE_SOURCES.length) { tileIdx += 1; errCount = 0; layer.remove(); addTiles(); }
        });
        layer.addTo(mapRef.current as Leaflet.Map);
      };
      addTiles();
      setTimeout(() => mapRef.current?.invalidateSize(), 150);
    }
    setTimeout(() => mapRef.current?.invalidateSize(), 100);
    if (layerRef.current) layerRef.current.remove();
    const map = mapRef.current;
    const layer = L.layerGroup().addTo(map);
    layerRef.current = layer;
    const bounds: [number, number][] = [];
    if (tab === "vehicles") {
      for (const v of filtered) {
        if (v.last_lat == null || v.last_lng == null) continue;
        const m = L.circleMarker([v.last_lat, v.last_lng], { radius: 9, color: "#fff", weight: 2, fillColor: STATUS_COLOR[v.status], fillOpacity: 0.95 });
        m.bindTooltip(`${v.plate ? v.plate + " · " : ""}${v.name}`, { permanent: false, direction: "top" });
        m.bindPopup(`<b>${v.name}</b>${v.plate ? ` (${v.plate})` : ""}<br/>${t(`fleet.status.${v.status}`)} · ${v.last_speed ?? 0} km/h<br/>${fmtDt(v.last_time)}${v.employee_name ? `<br/>👤 ${v.employee_name}` : ""}`);
        m.on("click", () => { setSelId(v.id); });
        m.addTo(layer);
        bounds.push([v.last_lat, v.last_lng]);
      }
    } else if (tab === "days") {
      const pts = (track?.points ?? []).map((p) => [p[0], p[1]] as [number, number]);
      if (pts.length > 1) {
        L.polyline(pts, { color: "#4f46e5", weight: 4, opacity: 0.8 }).addTo(layer);
        bounds.push(...pts);
      }
      for (const r of daysData?.days[0]?.routes ?? []) {
        if (r.start_lat != null && r.start_lng != null) {
          L.circleMarker([r.start_lat, r.start_lng], { radius: 6, color: "#fff", weight: 1.5, fillColor: "#16a34a", fillOpacity: 1 }).bindPopup(`▶ ${fmtTime(r.start_at)} ${r.start_place ?? ""}`).addTo(layer);
          bounds.push([r.start_lat, r.start_lng]);
        }
        if (r.stop_lat != null && r.stop_lng != null) {
          L.circleMarker([r.stop_lat, r.stop_lng], { radius: 6, color: "#fff", weight: 1.5, fillColor: r.private ? "#d97706" : "#dc2626", fillOpacity: 1 }).bindPopup(`■ ${fmtTime(r.end_at)} ${r.stop_place ?? ""} · ${fmtKm(r.distance_km)}`).addTo(layer);
          bounds.push([r.stop_lat, r.stop_lng]);
        }
      }
      for (const ev of attendance?.events ?? []) {
        if (ev.clock_geo?.lat != null) {
          L.circleMarker([ev.clock_geo.lat, ev.clock_geo.lng], { radius: 7, color: "#fff", weight: 1.5, fillColor: "#7c3aed", fillOpacity: 1 }).bindPopup(`⏱ ${ev.kind === "in" ? t("fleet.clockIn") : t("fleet.clockOut")} ${fmtTime(ev.at)}${ev.distance_m != null ? ` · ${ev.distance_m} m` : ""}`).addTo(layer);
        }
      }
    }
    if (bounds.length) map.fitBounds(bounds, { padding: [30, 30], maxZoom: 15 });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapReady, tab, filtered, track, daysData, attendance]);

  const counts = useMemo(() => vehicles.reduce<Record<string, number>>((a, v) => { a[v.status] = (a[v.status] ?? 0) + 1; return a; }, {}), [vehicles]);
  const activeEmployees = employees.filter((e) => e.status === "active");
  const dayOut = daysData?.days[0] ?? null;

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold">🚗 {t("fleet.title")}</h1>
          <p className="text-sm text-slate-500">
            {t("fleet.subtitle")}
            {meta.last_sync_at && <> · {t("fleet.lastSync")}: {fmtDt(meta.last_sync_at)}</>}
            {meta.last_error && <span className="ml-2 rounded bg-red-100 px-1.5 py-0.5 text-xs text-red-700">⚠️ {meta.last_error}</span>}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => void syncNow()} disabled={busy || !meta.enabled} className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">🔄 {t("fleet.syncNow")}</button>
        </div>
      </div>

      {!meta.enabled && (
        <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
          {t("fleet.notEnabled")} {isAdmin && <button type="button" onClick={() => setTab("settings")} className="font-medium underline">{t("fleet.tabs.settings")} →</button>}
        </div>
      )}

      <div className="mb-4 flex flex-wrap gap-1 rounded-xl border border-slate-200 bg-white p-1 text-sm">
        {(isAdmin ? (["vehicles", "days", "summary", "settings"] as const) : (["vehicles", "days", "summary"] as const)).map((k) => (
          <button key={k} type="button" onClick={() => setTab(k)} className={`rounded-lg px-3 py-1.5 font-medium ${tab === k ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"}`}>{t(`fleet.tabs.${k}`)}</button>
        ))}
      </div>

      {(tab === "vehicles" || tab === "days") && (
        <div className="mb-4 overflow-hidden rounded-2xl border border-slate-200 shadow-sm">
          <div ref={divRef} className="h-[360px] w-full bg-slate-100" />
        </div>
      )}

      {tab === "vehicles" && (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
            {(["all", "moving", "stopped", "stale", "offline", "unknown"] as const).map((k) => (
              <button key={k} type="button" onClick={() => setStatusFilter(k)} className={`rounded-full px-2.5 py-1 ${statusFilter === k ? "bg-slate-800 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"}`}>
                {k === "all" ? t("fleet.all") : t(`fleet.status.${k}`)} {k === "all" ? vehicles.length : counts[k] ?? 0}
              </button>
            ))}
          </div>
          {vehicles.length === 0 ? (
            <p className="rounded-2xl border border-slate-200 bg-white p-8 text-center text-slate-400">{t("fleet.noVehicles")}</p>
          ) : (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
              {filtered.map((v) => (
                <div key={v.id} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <div className="font-semibold">{v.plate ? <span className="mr-1 rounded bg-slate-900 px-1.5 py-0.5 font-mono text-xs text-white">{v.plate}</span> : null}{v.name}</div>
                      {v.description && <div className="text-xs text-slate-500">{v.description}</div>}
                    </div>
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_BADGE[v.status]}`}>● {t(`fleet.status.${v.status}`)}</span>
                  </div>
                  <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-1 text-xs text-slate-600">
                    <dt>{t("fleet.speed")}</dt><dd className="font-medium">{v.last_speed ?? "—"} km/h {v.last_engine_on != null && (v.last_engine_on ? "🔑" : "")}</dd>
                    <dt>{t("fleet.lastSignal")}</dt><dd className="font-medium" title={fmtDt(v.last_time)}>{ago(v.last_time)}</dd>
                    <dt>{t("fleet.lastMoved")}</dt><dd className="font-medium">{ago(v.last_moved_at)}</dd>
                    <dt>{t("fleet.todayKm")}</dt><dd className="font-medium">{fmtKm(v.today_km)} · {v.today_trips} {t("fleet.trips")}</dd>
                    <dt>{t("fleet.todayMax")}</dt><dd className="font-medium">{v.today_max_speed != null ? `${v.today_max_speed} km/h` : "—"}</dd>
                    <dt>{t("fleet.employee")}</dt><dd className="font-medium">{v.employee_name ?? "—"}</dd>
                    {v.note && <><dt>{t("fleet.note")}</dt><dd>{v.note}</dd></>}
                  </dl>
                  <div className="mt-3 flex flex-wrap gap-2">
                    <button type="button" onClick={() => { setSelId(v.id); setTab("days"); }} className="rounded-lg bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100">🛣️ {t("fleet.dayRoutes")}</button>
                    {v.last_lat != null && v.last_lng != null && (
                      <a href={`https://www.openstreetmap.org/?mlat=${v.last_lat}&mlon=${v.last_lng}#map=16/${v.last_lat}/${v.last_lng}`} target="_blank" rel="noreferrer" className="rounded-lg bg-slate-100 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-200">📍 {t("fleet.openMap")}</a>
                    )}
                    <button type="button" onClick={() => setEdit({ v, plate: v.plate ?? "", employee_id: v.employee_id ?? "", note: v.note ?? "", active: v.active })} className="rounded-lg bg-slate-100 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-200">✎ {t("fleet.edit")}</button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </>
      )}

      {tab === "days" && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-slate-200 bg-white p-3 text-sm">
            <select value={selId} onChange={(e) => setSelId(e.target.value)} className="rounded-lg border border-slate-300 px-2 py-1.5">
              <option value="">{t("fleet.chooseVehicle")}</option>
              {vehicles.map((v) => <option key={v.id} value={v.id}>{v.plate ? `${v.plate} · ` : ""}{v.name}</option>)}
            </select>
            <div className="flex items-center rounded-lg border border-slate-300">
              <button type="button" onClick={() => setDay(addDays(day, -1))} className="px-2 py-1.5 hover:bg-slate-100">←</button>
              <input type="date" value={day} onChange={(e) => setDay(e.target.value)} className="border-0 bg-transparent px-1 py-1.5" />
              <button type="button" onClick={() => setDay(addDays(day, 1))} className="px-2 py-1.5 hover:bg-slate-100">→</button>
            </div>
            <button type="button" onClick={() => void loadDay(true)} disabled={!selId || dayBusy} className="rounded-lg border border-slate-300 px-3 py-1.5 hover:bg-slate-100 disabled:opacity-50">🔄 {t("fleet.refreshDay")}</button>
            {track && <span className="text-xs text-slate-400">{track.source === "live" ? t("fleet.trackLive") : t("fleet.trackCache")} · {track.points.length} {t("fleet.points")}</span>}
            {dayBusy && <span className="text-xs text-slate-400">{t("common.loading")}</span>}
          </div>
          {selVehicle && dayOut && (
            <>
              <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7">
                {[
                  [t("fleet.kmDay"), fmtKm(dayOut.km ?? dayOut.route_km)],
                  [t("fleet.odometer"), dayOut.from_km != null && dayOut.to_km != null ? `${Math.round(dayOut.from_km).toLocaleString("hu-HU")} → ${Math.round(dayOut.to_km).toLocaleString("hu-HU")}` : "—"],
                  [t("fleet.corporate"), fmtKm(dayOut.corporate_km)],
                  [t("fleet.private"), fmtKm(dayOut.private_km)],
                  [t("fleet.toll"), fmtFt(dayOut.toll_gross)],
                  [t("fleet.trips"), String(dayOut.trips)],
                  [t("fleet.synced"), dayOut.synced_at ? fmtTime(dayOut.synced_at) : "—"],
                ].map(([k, v]) => (
                  <div key={k} className="rounded-xl border border-slate-200 bg-white p-2.5"><div className="text-[11px] uppercase text-slate-400">{k}</div><div className="text-sm font-semibold">{v}</div></div>
                ))}
              </div>
              <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
                <table className="w-full text-sm">
                  <thead><tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                    <th className="px-3 py-2">{t("fleet.start")}</th><th className="px-3 py-2">{t("fleet.from")}</th><th className="px-3 py-2">{t("fleet.to")}</th><th className="px-3 py-2">{t("fleet.arrive")}</th>
                    <th className="px-3 py-2 text-right">km</th><th className="px-3 py-2 text-right">{t("fleet.duration")}</th><th className="px-3 py-2">{t("fleet.kind")}</th><th className="px-3 py-2">{t("fleet.driver")}</th>
                  </tr></thead>
                  <tbody>
                    {dayOut.routes.map((r) => (
                      <tr key={r.id} className="border-b border-slate-100 last:border-0">
                        <td className="px-3 py-2 font-mono">{fmtTime(r.start_at)}</td>
                        <td className="px-3 py-2">{r.start_place ?? "—"}</td>
                        <td className="px-3 py-2">{r.stop_place ?? "—"}</td>
                        <td className="px-3 py-2 font-mono">{fmtTime(r.end_at)}</td>
                        <td className="px-3 py-2 text-right font-medium">{r.distance_km.toFixed(1)}</td>
                        <td className="px-3 py-2 text-right">{fmtDur(r.duration_s)}</td>
                        <td className="px-3 py-2"><span className={`rounded px-1.5 py-0.5 text-xs ${r.private ? "bg-amber-100 text-amber-800" : "bg-emerald-100 text-emerald-800"}`}>{r.private ? t("fleet.private") : t("fleet.corporate")}</span></td>
                        <td className="px-3 py-2">{r.driver_name ?? "—"}</td>
                      </tr>
                    ))}
                    {dayOut.routes.length === 0 && <tr><td colSpan={8} className="px-3 py-8 text-center text-slate-400">{t("fleet.noRoutes")}</td></tr>}
                  </tbody>
                </table>
              </div>
              <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="font-semibold">🏎️ {t("fleet.speedLog")}</h3>
                  {speed && (
                    <div className="flex flex-wrap gap-1.5 text-xs">
                      <span className="rounded bg-slate-100 px-2 py-0.5">{t("fleet.samples")}: {speed.stats.count}{speed.stats.interval_min != null ? ` (~${speed.stats.interval_min} p)` : ""}</span>
                      <span className="rounded bg-slate-100 px-2 py-0.5">max {speed.stats.max ?? "—"} km/h</span>
                      <span className="rounded bg-slate-100 px-2 py-0.5">{t("fleet.avgMoving")} {speed.stats.avg_moving ?? "—"} km/h</span>
                      {speed.limit != null && <span className={`rounded px-2 py-0.5 ${speed.stats.over_count ? "bg-red-100 text-red-700" : "bg-emerald-100 text-emerald-800"}`}>{t("fleet.overLimit", { n: speed.stats.over_count, limit: speed.limit })}{speed.stats.over_minutes ? ` · ~${speed.stats.over_minutes} p` : ""}</span>}
                    </div>
                  )}
                </div>
                <LineChart points={(speed?.samples ?? []).map((s) => ({ x: new Date(s.at).getTime(), y: s.speed }))} limit={speed?.limit ?? null} unit="" fmtX={(ms) => fmtTime(new Date(ms).toISOString())} />
                <p className="text-[11px] text-slate-400">{t("fleet.speedHint")}</p>
              </div>
              <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                  <h3 className="font-semibold">📟 {t("fleet.channels")}</h3>
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <button type="button" onClick={() => void loadChannels(!!(channels || selVehicle?.channels?.length))} disabled={dayBusy} className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs hover:bg-slate-100 disabled:opacity-50">🔍 {t("fleet.discoverChannels")}</button>
                    {(channels?.channels ?? selVehicle?.channels ?? []).length > 0 && (
                      <select value={chanSel} onChange={(e) => void loadChannelValues(e.target.value)} className="rounded-lg border border-slate-300 px-2 py-1 text-sm">
                        <option value="">{t("fleet.chooseChannel")}</option>
                        {(channels?.channels ?? selVehicle?.channels ?? []).map((c) => <option key={c.channel} value={String(c.channel)}>{c.name}{c.type ? ` (${c.type})` : ""}</option>)}
                      </select>
                    )}
                  </div>
                </div>
                {chanVals ? (
                  <>
                    <div className="mb-1 flex flex-wrap gap-1.5 text-xs">
                      <span className="rounded bg-slate-100 px-2 py-0.5">{chanVals.name}</span>
                      <span className="rounded bg-slate-100 px-2 py-0.5">min {chanVals.stats.min ?? "—"}</span><span className="rounded bg-slate-100 px-2 py-0.5">max {chanVals.stats.max ?? "—"}</span>
                      <span className="rounded bg-slate-100 px-2 py-0.5">{t("fleet.first")} {chanVals.stats.first ?? "—"} → {t("fleet.last")} {chanVals.stats.last ?? "—"}</span>
                    </div>
                    <LineChart points={chanVals.values.map((x) => ({ x: new Date(x.at).getTime(), y: x.value }))} color="#0891b2" fmtX={(ms) => fmtTime(new Date(ms).toISOString())} />
                  </>
                ) : (
                  <p className="text-xs text-slate-400">{t("fleet.channelsHint")}</p>
                )}
              </div>
              {extras && (extras.borders.length > 0 || extras.doors.length > 0 || extras.errors.length > 0) && (
                <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm text-sm">
                  <h3 className="mb-2 font-semibold">🧭 {t("fleet.extras")}</h3>
                  {extras.borders.length > 0 && <p>🛂 {t("fleet.borders")}: {extras.borders.map((b, i) => <span key={i} className="mr-2 rounded bg-slate-100 px-1.5 py-0.5 text-xs">{fmtTime(b.at)} {b.from} → {b.to}</span>)}</p>}
                  {extras.doors.length > 0 && <p className="mt-1">🚪 {t("fleet.doors")}: {extras.doors.map((d, i) => <span key={i} className="mr-2 rounded bg-slate-100 px-1.5 py-0.5 text-xs">{fmtTime(d.at)} {d.type ?? ""} {String(d.value ?? "")}</span>)}</p>}
                  {extras.errors.length > 0 && <p className="mt-1 text-xs text-slate-400">{t("fleet.extrasUnavailable")}</p>}
                </div>
              )}
              <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
                <h3 className="mb-2 font-semibold">⏱ {t("fleet.attendanceMatch")}</h3>
                {!attendance?.employee ? (
                  <p className="text-sm text-slate-400">{t("fleet.noEmployee")}</p>
                ) : attendance.events.length === 0 ? (
                  <p className="text-sm text-slate-400">{t("fleet.noClock", { name: attendance.employee.name })}</p>
                ) : (
                  <ul className="divide-y divide-slate-100 text-sm">
                    {attendance.events.map((ev, i) => (
                      <li key={i} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                        <span>{ev.kind === "in" ? "▶" : "■"} {attendance.employee!.name} · {ev.kind === "in" ? t("fleet.clockIn") : t("fleet.clockOut")} {fmtTime(ev.at)}{ev.clock_geo?.site ? ` · 📍 ${ev.clock_geo.site}` : ""}</span>
                        <span>
                          {ev.vehicle ? (
                            ev.distance_m != null ? (
                              <span className={`rounded px-2 py-0.5 text-xs font-medium ${ev.distance_m <= 300 ? "bg-emerald-100 text-emerald-800" : "bg-red-100 text-red-700"}`}>🚗 {ev.distance_m >= 1000 ? `${(ev.distance_m / 1000).toFixed(1)} km` : `${ev.distance_m} m`} {ev.distance_m <= 300 ? t("fleet.matchOk") : t("fleet.matchFar")}</span>
                            ) : <span className="text-xs text-slate-500">🚗 {t("fleet.vehicleAt")} {fmtTime(ev.vehicle.time)} · {t("fleet.noClockGeo")}</span>
                          ) : <span className="text-xs text-slate-400">{t("fleet.noVehiclePos")}</span>}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </>
          )}
          {!selId && <p className="rounded-2xl border border-slate-200 bg-white p-8 text-center text-slate-400">{t("fleet.chooseVehicle")}</p>}
        </div>
      )}

      {tab === "summary" && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-slate-200 bg-white p-3 text-sm">
            <input type="month" value={month} onChange={(e) => setMonth(e.target.value)} className="rounded-lg border border-slate-300 px-2 py-1.5" />
            <button type="button" onClick={() => downloadFile(`/api/fleet/export.csv?month=${month}`, `utnyilvantartas_${month}.csv`).catch((e) => toast(errorMessage(e), "error"))} className="rounded-lg bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-700">⬇ {t("fleet.exportCsv")}</button>
            <span className="text-xs text-slate-400">{t("fleet.exportHint")}</span>
          </div>
          <div className="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
            <table className="w-full text-sm">
              <thead><tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                <th className="px-3 py-2">{t("fleet.vehicle")}</th><th className="px-3 py-2">{t("fleet.employee")}</th><th className="px-3 py-2 text-right">km</th><th className="px-3 py-2 text-right">{t("fleet.corporate")}</th><th className="px-3 py-2 text-right">{t("fleet.private")}</th><th className="px-3 py-2 text-right">%</th><th className="px-3 py-2 text-right">{t("fleet.toll")}</th><th className="px-3 py-2 text-right">{t("fleet.trips")}</th><th className="px-3 py-2 text-right">{t("fleet.activeDays")}</th><th className="px-3 py-2 text-right">{t("fleet.odometer")}</th>
              </tr></thead>
              <tbody>
                {(summary?.vehicles ?? []).map((r) => (
                  <tr key={r.id} className={`border-b border-slate-100 last:border-0 ${r.active ? "" : "text-slate-400"}`}>
                    <td className="px-3 py-2 font-medium">{r.plate ? <span className="mr-1 font-mono text-xs">{r.plate}</span> : null}{r.name}</td>
                    <td className="px-3 py-2">{r.employee_name ?? "—"}</td>
                    <td className="px-3 py-2 text-right font-semibold">{r.km.toFixed(1)}</td>
                    <td className="px-3 py-2 text-right">{r.corporate_km.toFixed(1)}</td>
                    <td className="px-3 py-2 text-right">{r.private_km.toFixed(1)}</td>
                    <td className="px-3 py-2 text-right">{r.private_pct != null ? `${r.private_pct}%` : "—"}</td>
                    <td className="px-3 py-2 text-right">{fmtFt(r.toll_gross)}</td>
                    <td className="px-3 py-2 text-right">{r.trips}</td>
                    <td className="px-3 py-2 text-right">{r.days}</td>
                    <td className="px-3 py-2 text-right font-mono text-xs">{r.first_km != null && r.last_km != null ? `${Math.round(r.first_km).toLocaleString("hu-HU")} → ${Math.round(r.last_km).toLocaleString("hu-HU")}` : "—"}</td>
                  </tr>
                ))}
                {summary && summary.vehicles.length > 0 && (
                  <tr className="bg-slate-50 font-semibold"><td className="px-3 py-2" colSpan={2}>{t("fleet.total")}</td><td className="px-3 py-2 text-right">{summary.total.km.toFixed(1)}</td><td className="px-3 py-2 text-right">{summary.total.corporate_km.toFixed(1)}</td><td className="px-3 py-2 text-right">{summary.total.private_km.toFixed(1)}</td><td></td><td className="px-3 py-2 text-right">{fmtFt(summary.total.toll_gross)}</td><td className="px-3 py-2 text-right">{summary.total.trips}</td><td colSpan={2}></td></tr>
                )}
                {summary && summary.vehicles.length === 0 && <tr><td colSpan={10} className="px-3 py-8 text-center text-slate-400">{t("fleet.noData")}</td></tr>}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "settings" && isAdmin && (
        <div className="max-w-2xl space-y-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
          <h2 className="font-semibold">⚙️ {t("fleet.settingsTitle")}</h2>
          <p className="text-xs text-slate-500">{t("fleet.settingsHint")}</p>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={sForm.enabled} onChange={(e) => setSForm({ ...sForm, enabled: e.target.checked })} className="h-4 w-4" />{t("fleet.enabled")}</label>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block text-sm">{t("fleet.username")}<input value={sForm.username} onChange={(e) => setSForm({ ...sForm, username: e.target.value })} autoComplete="off" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" /></label>
            <label className="block text-sm">{t("fleet.password")}<input type="password" value={sForm.password} onChange={(e) => setSForm({ ...sForm, password: e.target.value })} placeholder={settings?.has_password ? "••••••••" : ""} autoComplete="new-password" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" /><span className="mt-0.5 block text-[11px] text-slate-500">{t("fleet.passwordHint")}</span></label>
            <label className="block text-sm">{t("fleet.pollMinutes")}<input type="number" min={1} max={60} value={sForm.poll_minutes} onChange={(e) => setSForm({ ...sForm, poll_minutes: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" /></label>
          </div>
          <div className="rounded-xl border border-indigo-100 bg-indigo-50/40 p-3 text-sm">
            <label className="flex items-center gap-2 font-medium"><input type="checkbox" checked={sForm.offhours_alert} onChange={(e) => setSForm({ ...sForm, offhours_alert: e.target.checked })} className="h-4 w-4" />🚗 {t("fleet.offhours")}</label>
            <span className="block text-xs text-slate-500">{t("fleet.offhoursHint")}</span>
            <div className="mt-2 flex items-center gap-2 text-sm">
              {t("fleet.workWindow")}
              <input type="time" value={sForm.work_start} onChange={(e) => setSForm({ ...sForm, work_start: e.target.value })} className="rounded-lg border border-slate-300 px-2 py-1" />
              <span>–</span>
              <input type="time" value={sForm.work_end} onChange={(e) => setSForm({ ...sForm, work_end: e.target.value })} className="rounded-lg border border-slate-300 px-2 py-1" />
            </div>
          </div>
          <div className="rounded-xl border border-red-100 bg-red-50/40 p-3 text-sm">
            <label className="flex items-center gap-2 font-medium"><input type="checkbox" checked={sForm.speed_alert} onChange={(e) => setSForm({ ...sForm, speed_alert: e.target.checked })} className="h-4 w-4" />🚨 {t("fleet.speedAlert")}</label>
            <span className="block text-xs text-slate-500">{t("fleet.speedAlertHint")}</span>
            <label className="mt-2 flex items-center gap-2 text-sm">{t("fleet.speedLimit")}<input type="number" min={30} max={250} value={sForm.speed_limit} onChange={(e) => setSForm({ ...sForm, speed_limit: e.target.value })} className="w-24 rounded-lg border border-slate-300 px-2 py-1" /> km/h</label>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" onClick={() => void saveSettings()} disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("common.save")}</button>
            <button type="button" onClick={() => void testConnection()} disabled={busy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">🔌 {t("fleet.test")}</button>
            <button type="button" onClick={() => void syncNow()} disabled={busy || !settings?.enabled} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">🔄 {t("fleet.syncNow")}</button>
          </div>
          {settings && (
            <p className="text-xs text-slate-500">
              {t("fleet.lastSync")}: {fmtDt(settings.last_sync_at)} · {t("fleet.lastDaily")}: {settings.last_daily_sync ?? "—"}
              {settings.last_error && <span className="ml-2 text-red-600">⚠️ {settings.last_error}</span>}
            </p>
          )}
          <p className="text-xs text-amber-700">{t("fleet.legal")}</p>
        </div>
      )}

      {edit && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div className="relative w-full max-w-sm space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            <button type="button" onClick={() => setEdit(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{edit.v.name}</h2>
            <label className="block text-sm">{t("fleet.plate")}<input value={edit.plate} onChange={(e) => setEdit({ ...edit, plate: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono uppercase" /></label>
            <label className="block text-sm">{t("fleet.employee")}
              <select value={edit.employee_id} onChange={(e) => setEdit({ ...edit, employee_id: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2">
                <option value="">—</option>
                {activeEmployees.map((e) => <option key={e.id} value={e.id}>{e.last_name} {e.first_name}</option>)}
              </select>
            </label>
            <label className="block text-sm">{t("fleet.note")}<input value={edit.note} onChange={(e) => setEdit({ ...edit, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" /></label>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={edit.active} onChange={(e) => setEdit({ ...edit, active: e.target.checked })} className="h-4 w-4" />{t("fleet.active")}</label>
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setEdit(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button type="button" onClick={() => void saveEdit()} disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("common.save")}</button>
            </div>
          </div>
        </div>
      )}
    </AppShell>
  );
}
