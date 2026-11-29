"use client";

/** Bejelentkezett keret: függőleges, témakör szerint csoportosított oldalsáv
 *  + szerepkör-függő navigáció. Mobilon kihúzható (hamburger). */

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import AssistantChat from "@/components/AssistantChat";
import BrandLogo from "@/components/BrandLogo";
import BugReporter from "@/components/BugReporter";
import MySignatureDialog from "@/components/MySignatureDialog";
import OperatorRequests from "@/components/OperatorRequests";
import { api, errorMessage } from "@/lib/api";
import { LanguageSwitcher, useT } from "@/lib/i18n";
import { requestFlush, useOffline } from "@/lib/offline";
import { usePerms } from "@/lib/perms";
import type { AuthUser } from "@/lib/types";
import {
  ArrowLeftRight, BookMarked, BookOpen, BookText, Boxes, Briefcase, Bug, CalendarCheck, Car, CalendarDays, CalendarOff, CalendarRange, ClipboardList, Clock, Coffee, Cog, GraduationCap, Hammer, Handshake, History, Inbox, LayoutDashboard, ListChecks, ListTodo, MailQuestion, Package, PackageCheck, PieChart, RadioTower, Receipt, RefreshCw, ScrollText, Settings, ShoppingCart, Smartphone, Tags, Timer, TrendingUp, Truck, Users, Wallet, Warehouse, Wrench, Zap,
  Image as ImageIcon, Mail, Map as MapIcon, type LucideIcon,
} from "lucide-react";

interface NavItem {
  href: string;
  key: string;
  perm: string | "admin-only";
  icon: LucideIcon;
  // kapcsolható modul kulcsa — kikapcsolt modulnál a menüpont eltűnik
  module?: string;
  // 196. kör: alcsoport a szekción belül (pl. Telemetria → Gépek / Autók) — az
  // azonos `sub` kulcsú, egymás után álló tételek fölé egy alcím kerül
  sub?: string;
}

interface NavGroup {
  labelKey: string;
  items: NavItem[];
}

const NAV_GROUPS: NavGroup[] = [
  {
    labelKey: "nav.groups.overview",
    items: [
      { href: "/naptar", key: "nav.calendar", perm: "always", icon: CalendarDays, module: "calendar" },
      { href: "/vezerlopult", key: "nav.dashboard", perm: "dashboard", icon: LayoutDashboard },
    ],
  },
  {
    labelKey: "nav.groups.operations",
    items: [
      { href: "/feladatok", key: "nav.tasks", perm: "tasks", icon: ListTodo, module: "tasks" },
      { href: "/szerviz", key: "nav.service", perm: "service", icon: Wrench, module: "service" },
      { href: "/atvetel", key: "nav.intake", perm: "intake", icon: Inbox, module: "intake" },
      { href: "/atadas", key: "nav.handover", perm: "invoicing", icon: Handshake, module: "handover" },
      { href: "/szerelo-atadas", key: "nav.serviceHandover", perm: "pickup", icon: PackageCheck, module: "pickup" },
      { href: "/gepcserek", key: "nav.swaps", perm: "machines", icon: RefreshCw, module: "machines" },
      { href: "/sajat-raktar", key: "nav.myWarehouse", perm: "always", icon: Truck, module: "warehouse" },
      { href: "/sajat-alkatreszek", key: "nav.myParts", perm: "always", icon: Cog, module: "parts" },
      { href: "/szerszamok", key: "nav.tools", perm: "always", icon: Hammer, module: "tools" },
      { href: "/tudasbazis", key: "nav.kb", perm: "knowledge", icon: BookOpen, module: "support" },
      { href: "/kezikonyv", key: "nav.manual", perm: "always", icon: BookText },
      { href: "/roadmap", key: "nav.roadmap", perm: "always", icon: MapIcon },
      { href: "/beosztas", key: "nav.schedule", perm: "schedule", icon: CalendarRange, module: "schedule" },
      { href: "/jelenlet", key: "nav.attendance", perm: "attendance", icon: Clock, module: "attendance" },
      { href: "/tavollet", key: "nav.timeOff", perm: "timeoff", icon: CalendarOff, module: "timeoff" },
    ],
  },
  {
    // X-Learning (142. kör): külön felület — saját „Oktatás” szekció; a saját
    // karton mindenkinek, a kezelés a learning joggal
    labelKey: "nav.groups.learning",
    items: [
      { href: "/learning", key: "nav.learning", perm: "always", icon: GraduationCap, module: "learning" },
      { href: "/learning/admin", key: "nav.learningAdmin", perm: "learning", icon: BookMarked, module: "learning" },
    ],
  },
  {
    labelKey: "nav.groups.masterData",
    items: [
      { href: "/dolgozok", key: "nav.employees", perm: "employees", icon: Users, module: "employees" },
      { href: "/partnerek", key: "nav.partners", perm: "partners", icon: Handshake, module: "partners" },
      { href: "/szerzodesek", key: "nav.contracts", perm: "partners", icon: ScrollText, module: "contracts" },
      { href: "/ajanlatkeresek", key: "nav.quotes", perm: "partners", icon: MailQuestion, module: "quotes" },
      { href: "/levelek", key: "nav.mailing", perm: "admin-only", icon: Mail, module: "mailing" },
      { href: "/aremeles", key: "nav.priceIndexation", perm: "admin-only", icon: Tags, module: "price_indexation" },
      { href: "/gepek", key: "nav.inventory", perm: "machines", icon: Coffee, module: "machines" },
      { href: "/termekek", key: "nav.products", perm: "products", icon: Package, module: "products" },
      { href: "/raktar", key: "nav.warehouse", perm: "settlements", icon: Warehouse, module: "warehouse" },
      { href: "/leltar", key: "nav.stocktake", perm: "settlements", icon: ClipboardList, module: "stocktake" },
    ],
  },
  {
    labelKey: "nav.groups.billing",
    items: [
      { href: "/elszamolas", key: "nav.settlement", perm: "settlements", icon: Receipt, module: "settlements" },
      { href: "/csomagok", key: "nav.gls", perm: "settlements", icon: Boxes, module: "gls" },
      { href: "/uzletkoto", key: "nav.agentReport", perm: "agent_report", icon: Briefcase, module: "agent_report" },
      { href: "/kassza", key: "nav.cashbox", perm: "always", icon: Wallet, module: "cashbox" },
      { href: "/statisztika", key: "nav.stats", perm: "agent_report", icon: TrendingUp, module: "stats" },
      { href: "/munkaido", key: "nav.worktime", perm: "agent_report", icon: Timer, module: "worktime" },
    ],
  },
  {
    labelKey: "nav.groups.parts",
    items: [
      { href: "/alkatreszek", key: "nav.parts", perm: "parts", icon: Cog, module: "parts" },
      { href: "/alkatreszek/beszerzes", key: "nav.partsProc", perm: "parts", icon: ShoppingCart, module: "parts" },
      { href: "/alkatreszek/riportok", key: "nav.partsReports", perm: "parts", icon: PieChart, module: "parts" },
    ],
  },
  {
    // 196. kör: „Telemetria” szekció alcsoportokkal — most Gépek (a korábbi
    // Vending-tartalom), később Autók stb. ugyanide, saját `sub` kulccsal
    labelKey: "nav.groups.telemetry",
    items: [
      { href: "/kave-fizetes", key: "nav.saferpay", perm: "invoicing", icon: Smartphone, module: "saferpay", sub: "nav.sub.machines" },
      { href: "/vending-telemetria", key: "nav.vendingTelemetry", perm: "invoicing", icon: RadioTower, module: "saferpay", sub: "nav.sub.machines" },
      { href: "/vending-promocio", key: "nav.vendingPromo", perm: "invoicing", icon: ImageIcon, module: "saferpay", sub: "nav.sub.machines" },
      // 197. kör: Autók — iTrack flottakövetés
      { href: "/autok", key: "nav.fleet", perm: "fleet", icon: Car, module: "fleet", sub: "nav.sub.vehicles" },
    ],
  },
  {
    labelKey: "nav.groups.system",
    items: [
      { href: "/import-export", key: "nav.importExport", perm: "import_export", icon: ArrowLeftRight, module: "import_export" },
      { href: "/automatizalasok", key: "nav.automation", perm: "admin-only", icon: Zap, module: "automation" },
      { href: "/hibak", key: "nav.bugs", perm: "admin-only", icon: Bug, module: "bugreport" },
      { href: "/naplo", key: "nav.audit", perm: "admin-only", icon: History, module: "audit" },
      { href: "/beallitasok", key: "nav.settings", perm: "admin-only", icon: Settings },
    ],
  },
  {
    labelKey: "nav.groups.personal",
    items: [
      { href: "/beosztasom", key: "nav.mySchedule", perm: "my_schedule", icon: CalendarCheck, module: "schedule" },
      { href: "/feladataim", key: "nav.myTasks", perm: "my_tasks", icon: ListChecks, module: "tasks" },
    ],
  },
];

export default function AppShell({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [pwOpen, setPwOpen] = useState(false);
  // 189. kör: iCal naptár-előfizetés (saját link)
  const [icalOpen, setIcalOpen] = useState(false);
  const [icalUrl, setIcalUrl] = useState<string | null>(null);
  function openIcal() {
    setIcalOpen(true);
    api.get<{ url: string }>("/api/me/ical").then((r) => setIcalUrl(r.url)).catch(() => setIcalUrl(null));
  }
  async function rotateIcal() {
    if (!window.confirm(t("ical.rotateConfirm"))) return;
    try { const r = await api.post<{ url: string }>("/api/me/ical/rotate"); setIcalUrl(r.url); } catch { /* marad a régi */ }
  }
  const [sigOpen, setSigOpen] = useState(false);
  const [pw, setPw] = useState({ current: "", next: "", confirm: "" });
  const [pwBusy, setPwBusy] = useState(false);
  const [pwErr, setPwErr] = useState<string | null>(null);
  const [pwMsg, setPwMsg] = useState<string | null>(null);
  const [theme, setTheme] = useState<"light" | "dark" | "system">("system");
  const pathname = usePathname();
  const router = useRouter();
  const { t } = useT();
  const { online, pending } = useOffline();

  useEffect(() => {
    const stored = localStorage.getItem("iwfm-theme");
    if (stored === "light" || stored === "dark" || stored === "system") setTheme(stored);
  }, []);

  function applyTheme(next: "light" | "dark" | "system") {
    setTheme(next);
    localStorage.setItem("iwfm-theme", next);
    const dark =
      next === "dark" ||
      (next === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.classList.toggle("dark", dark);
  }

  function cycleTheme() {
    applyTheme(theme === "light" ? "dark" : theme === "dark" ? "system" : "light");
  }

  useEffect(() => {
    api
      .get<AuthUser>("/api/auth/me")
      .then(setUser)
      .catch(() => router.replace("/login"))
      .finally(() => setLoading(false));
  }, [router]);
  // 180. kör: az ügyfél vezetője percenként frissíti, hogy üzemeltetői fiók aktív-e
  const watchOperator = !!user && !user.is_operator && (user.role === "admin" || user.role === "manager");
  useEffect(() => {
    if (!watchOperator) return;
    const id = setInterval(() => {
      api.get<AuthUser>("/api/auth/me").then((u) => setUser((cur) => (cur ? { ...cur, operator_active: u.operator_active ?? null } : cur))).catch(() => {});
    }, 60_000);
    return () => clearInterval(id);
  }, [watchOperator]);

  // Licenc-állapot a bannerhez + a modul-kapcsolók a menü szűréséhez
  const [license, setLicense] = useState<{
    state: string;
    grace_days_left: number | null;
    days_left: number | null;
    is_trial?: boolean;
    modules: string[] | null;
  } | null>(null);
  useEffect(() => {
    if (!user) return;
    api
      .get<{ state: string; grace_days_left: number | null; days_left: number | null; is_trial?: boolean; modules: string[] | null }>(
        "/api/settings/license/status",
      )
      .then(setLicense)
      .catch(() => {});
  }, [user]);
  // amíg nincs adat, mindent mutatunk (X-Presso módban nincs villanás)
  const moduleOn = (key?: string) =>
    !key || !license || license.modules === null || license.modules.includes(key);

  // Felhasználónkénti szekció-sorrend (▲▼ a csoportcímeken).
  const [groupOrder, setGroupOrder] = useState<string[]>([]);
  // Összecsukott szekciók (a címre kattintva nyílik/csukódik, mentve)
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  useEffect(() => {
    if (!user) return;
    try {
      const saved = localStorage.getItem(`iwfm-nav-order:${user.id}`);
      if (saved) setGroupOrder(JSON.parse(saved) as string[]);
    } catch {
      /* sérült mentés — marad az alap sorrend */
    }
    try {
      const saved = localStorage.getItem(`iwfm-nav-collapsed:${user.id}`);
      if (saved) setCollapsedGroups(JSON.parse(saved) as Record<string, boolean>);
    } catch {
      /* sérült mentés — minden nyitva marad */
    }
  }, [user]);

  function toggleGroup(labelKey: string) {
    if (!user) return;
    setCollapsedGroups((c) => {
      const next = { ...c, [labelKey]: !c[labelKey] };
      try {
        localStorage.setItem(`iwfm-nav-collapsed:${user.id}`, JSON.stringify(next));
      } catch {
        /* tárhely-hiba nem kritikus */
      }
      return next;
    });
  }

  // A mentett sorrend a LÁTHATÓ szekciókra vonatkozik; az újak a végére kerülnek.
  function sortBySaved(visible: string[]): string[] {
    // a korábbi „Vending” szekció mentett helye a „Telemetria” szekcióé lett (196. kör)
    const saved = groupOrder
      .map((k) => (k === "nav.groups.vending" ? "nav.groups.telemetry" : k))
      .filter((k) => visible.includes(k));
    return [...saved, ...visible.filter((k) => !saved.includes(k))];
  }

  function moveGroup(visibleKeys: string[], labelKey: string, dir: -1 | 1) {
    if (!user) return;
    const current = [...visibleKeys];
    const idx = current.indexOf(labelKey);
    const to = idx + dir;
    if (idx < 0 || to < 0 || to >= current.length) return;
    [current[idx], current[to]] = [current[to], current[idx]];
    setGroupOrder(current);
    try {
      localStorage.setItem(`iwfm-nav-order:${user.id}`, JSON.stringify(current));
    } catch {
      /* tárhely-hiba nem kritikus */
    }
  }

  // Útvonalváltáskor a mobil oldalsáv csukódjon be.
  useEffect(() => setMobileOpen(false), [pathname]);

  // Oldal-szintű jogosultság (RBAC v2): ha valaki olyan oldalra téved, amihez a
  // szerepkörének nincs joga, hibapanelt kap, és a tiltás a naplóba kerül.
  const permState = usePerms();
  // Kikapcsolt modul oldala (116. kör): a menüből eltűnik, a közvetlen linkre
  // érthető panel jön — a backend a routert is 403-mal zárja.
  const disabledModule = useMemo(() => {
    if (!user || !license || license.modules === null) return null;
    const item = NAV_GROUPS.flatMap((g) => g.items).find((i) => i.href !== "/" && pathname.startsWith(i.href));
    if (!item || !item.module) return null;
    return license.modules.includes(item.module) ? null : item.module;
  }, [license, pathname, user]);
  const deniedFeature = useMemo(() => {
    if (!permState.loaded || !user) return null;
    const item = NAV_GROUPS.flatMap((g) => g.items).find((i) => i.href !== "/" && pathname.startsWith(i.href));
    if (!item) return null;
    if (item.perm === "always") return null;
    if (item.perm === "admin-only") return user.role === "admin" ? null : "admin-only";
    return permState.can(item.perm) ? null : item.perm;
  }, [permState, pathname, user]);
  useEffect(() => {
    if (!deniedFeature) return;
    api.post("/api/auth/denied", { path: pathname, feature: deniedFeature === "admin-only" ? "role:admin" : deniedFeature }).catch(() => {});
  }, [deniedFeature, pathname]);

  async function logout() {
    await api.post("/api/auth/logout");
    router.replace("/login");
  }

  function openPassword() {
    setPw({ current: "", next: "", confirm: "" });
    setPwErr(null);
    setPwMsg(null);
    setPwOpen(true);
  }

  async function changePassword(e: React.FormEvent) {
    e.preventDefault();
    setPwErr(null);
    if (pw.next !== pw.confirm) {
      setPwErr(t("account.mismatch"));
      return;
    }
    setPwBusy(true);
    try {
      await api.post("/api/me/password", { current_password: pw.current, new_password: pw.next });
      setPwMsg(t("account.changed"));
      setPw({ current: "", next: "", confirm: "" });
    } catch (err) {
      setPwErr(errorMessage(err));
    } finally {
      setPwBusy(false);
    }
  }

  if (loading) {
    return <div className="p-10 text-slate-500">{t("common.loading")}</div>;
  }
  if (!user) return null;

  const perms = user.permissions ?? [];
  const visibleGroups = NAV_GROUPS.map((g) => ({
    ...g,
    items: g.items.filter(
      (n) =>
        moduleOn(n.module) &&
        (n.perm === "always"
          ? true
          : n.perm === "admin-only" ? user.role === "admin" : perms.includes(n.perm)),
    ),
  })).filter((g) => g.items.length > 0);
  const keys = sortBySaved(visibleGroups.map((g) => g.labelKey));
  const groups = [...visibleGroups].sort(
    (a, b) => keys.indexOf(a.labelKey) - keys.indexOf(b.labelKey),
  );

  const sidebar = (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center px-5">
        <BrandLogo size="md" />
      </div>
      <nav className="flex-1 space-y-6 overflow-y-auto px-3 py-2">
        {groups.map((group, gi) => {
          const collapsed = !!collapsedGroups[group.labelKey];
          const hasActive = group.items.some((item) => pathname.startsWith(item.href));
          return (
            <div key={group.labelKey} className="group/nav">
              <p className="flex items-center justify-between px-3 pb-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400">
                <button
                  onClick={() => toggleGroup(group.labelKey)}
                  title={collapsed ? t("nav.expand") : t("nav.collapse")}
                  className="flex items-center gap-1 uppercase tracking-wide hover:text-slate-600"
                >
                  <span aria-hidden className="w-3 text-[10px] leading-none">{collapsed ? "▸" : "▾"}</span>
                  <span>{t(group.labelKey)}</span>
                  {/* csukott csoportban is látszik, ha ott az aktív oldal */}
                  {collapsed && hasActive && <span aria-hidden className="ml-1 h-1.5 w-1.5 rounded-full bg-indigo-500" />}
                </button>
                <span className="flex gap-0.5 opacity-60 transition-opacity sm:opacity-0 sm:group-hover/nav:opacity-100">
                  {gi > 0 && (
                    <button
                      onClick={() => moveGroup(keys, group.labelKey, -1)}
                      title={t("nav.moveUp")}
                      className="rounded px-1 leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                    >
                      ▲
                    </button>
                  )}
                  {gi < groups.length - 1 && (
                    <button
                      onClick={() => moveGroup(keys, group.labelKey, 1)}
                      title={t("nav.moveDown")}
                      className="rounded px-1 leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700"
                    >
                      ▼
                    </button>
                  )}
                </span>
              </p>
              {!collapsed && (
                <div className="space-y-0.5">
                  {group.items.map((item, idx) => {
                    const active = pathname.startsWith(item.href);
                    const prev = idx > 0 ? group.items[idx - 1] : null;
                    const subHeader = item.sub && (!prev || prev.sub !== item.sub) ? item.sub : null;
                    return (
                      <div key={item.href}>
                        {subHeader && (
                          <div className="mt-1.5 px-3 pb-0.5 text-[10px] font-semibold uppercase tracking-wide text-slate-400">
                            {t(subHeader)}
                          </div>
                        )}
                        <Link
                          href={item.href}
                          className={`flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${item.sub ? "ml-3" : ""} ${
                            active
                              ? "bg-indigo-50 text-indigo-700"
                              : "text-slate-600 hover:bg-slate-100"
                          }`}
                        >
                          <item.icon aria-hidden className={`h-[18px] w-[18px] shrink-0 ${active ? "text-indigo-600" : "text-slate-400"}`} strokeWidth={1.75} />
                          {t(item.key)}
                        </Link>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </nav>
      <div className="space-y-3 border-t border-slate-200 px-5 py-4">
        <div className="flex items-center justify-between gap-2">
          <LanguageSwitcher />
          <button
            onClick={cycleTheme}
            title={`${t("nav.theme")}: ${t(`nav.themes.${theme}`)}`}
            aria-label={t("nav.theme")}
            className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm text-slate-600 hover:bg-slate-100"
          >
            {theme === "light" ? "☀️" : theme === "dark" ? "🌙" : "🖥️"}
          </button>
        </div>
        <div className="text-sm text-slate-500">
          {user.display_name}
          {user.user_code && (
            <span title={t("twofa.myCodeTitle")} className="ml-2 rounded bg-indigo-50 px-1.5 py-0.5 font-mono text-xs text-indigo-700">
              #{user.user_code}
            </span>
          )}
        </div>
        <button
          onClick={openPassword}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-100"
        >
          {t("account.password")}
        </button>
        <button
          onClick={() => setSigOpen(true)}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-100"
        >
          ✍️ {t("mySignature.title")}
        </button>
        <button
          onClick={openIcal}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-100"
        >
          📆 {t("ical.title")}
        </button>
        <button
          onClick={logout}
          className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-100"
        >
          {t("common.logout")}
        </button>
      </div>
    </div>
  );

  return (
    <div className="min-h-screen lg:flex">
      {/* Asztali, fix oldalsáv */}
      <aside className="hidden w-60 shrink-0 border-r border-slate-200 bg-white lg:block">
        <div className="sticky top-0 h-screen">{sidebar}</div>
      </aside>

      {/* Mobil fejléc */}
      <header className="flex h-14 items-center gap-3 border-b border-slate-200 bg-white px-4 lg:hidden">
        <button
          onClick={() => setMobileOpen(true)}
          className="rounded-lg p-2 text-slate-600 hover:bg-slate-100"
          aria-label={t("nav.openMenu")}
        >
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
            <line x1="3" y1="6" x2="21" y2="6" />
            <line x1="3" y1="12" x2="21" y2="12" />
            <line x1="3" y1="18" x2="21" y2="18" />
          </svg>
        </button>
        <BrandLogo size="sm" />
      </header>

      {/* Mobil oldalsáv (slide-over) */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setMobileOpen(false)} />
          <aside className="absolute left-0 top-0 h-full w-64 bg-white shadow-xl">{sidebar}</aside>
        </div>
      )}

      <main className="min-w-0 flex-1">
        {/* 170. kör: üzemeltetői (X-systems) fiókkal belépve piros sáv minden lapon */}
        {user.is_operator && (
          <div className="border-b border-rose-700 bg-rose-600 px-4 py-2 text-center text-sm font-semibold text-white">
            🛠 {t("account.operatorBar")}
          </div>
        )}
        {/* 180. kör: az ügyfél adminja/vezetője is látja, amíg üzemeltetői fiók van bent */}
        {!user.is_operator && user.operator_active && (
          <div className="border-b border-rose-700 bg-rose-600 px-4 py-2 text-center text-sm font-semibold text-white">
            🛠 {t("account.operatorActiveBar", { name: user.operator_active.name, min: user.operator_active.minutes_ago })}
          </div>
        )}
        {/* Hálózat + offline-várólista sáv (130. kör): minden lapon látszik */}
        {(!online || pending > 0) && (
          <div
            className={`flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b px-4 py-2 text-center text-sm font-medium ${
              online ? "border-amber-200 bg-amber-50 text-amber-900" : "border-slate-300 bg-slate-100 text-slate-800"
            }`}
          >
            <span>{online ? "⏳" : "📴"} {online ? t("offline.pendingTotal", { count: pending }) : t("offline.banner")}</span>
            {pending > 0 && (
              <span className="text-xs opacity-80">
                {online ? "" : t("offline.pendingTotalShort", { count: pending })}
              </span>
            )}
            {pending > 0 && online && (
              <button onClick={requestFlush} className="rounded-lg border border-amber-300 bg-white px-2 py-0.5 text-xs hover:bg-amber-100">
                {t("offline.syncNow")}
              </button>
            )}
          </div>
        )}
        {license?.is_trial && license.state === "ok" && (
          <div className="border-b border-indigo-200 bg-indigo-50 px-4 py-2 text-center text-sm font-medium text-indigo-800">
            🧪 {t("license.trialBanner", { days: license.days_left ?? 0 })}{" "}
            <Link href="/beallitasok?tab=license" className="underline">{t("license.choosePlan")}</Link>
          </div>
        )}
        {license?.state === "grace" && (
          <div className="border-b border-amber-300 bg-amber-50 px-4 py-2 text-center text-sm font-medium text-amber-800">
            {license.is_trial
              ? t("license.trialGraceBanner", { days: license.grace_days_left ?? 0 })
              : t("license.graceBanner", { days: license.grace_days_left ?? 0 })}{" "}
            <Link href="/beallitasok?tab=license" className="underline">{t("license.choosePlan")}</Link>
          </div>
        )}
        {license?.state === "expired" && (
          <div className="border-b border-rose-300 bg-rose-50 px-4 py-2 text-center text-sm font-medium text-rose-800">
            {license.is_trial ? t("license.trialExpiredBanner") : t("license.expiredBanner")}{" "}
            <Link href="/beallitasok?tab=license" className="underline">{t("license.choosePlan")}</Link>
          </div>
        )}
        <div className="mx-auto max-w-6xl px-4 py-6">
          {disabledModule ? (
            <div className="rounded-2xl border border-amber-200 bg-white p-8 text-center shadow-sm">
              <p className="text-3xl">🔌</p>
              <h2 className="mt-2 text-lg font-semibold text-amber-800">{t("license.moduleOffTitle")}</h2>
              <p className="mt-1 text-sm text-slate-600">{t("license.moduleOffPage", { module: t(`modules.${disabledModule}`) })}</p>
              <Link href="/vezerlopult" className="mt-4 inline-block rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("license.moduleOffBack")}</Link>
            </div>
          ) : deniedFeature ? (
            <div className="rounded-2xl border border-rose-200 bg-white p-8 text-center shadow-sm">
              <p className="text-3xl">🚫</p>
              <h2 className="mt-2 text-lg font-semibold text-rose-700">{t("perms.deniedTitle")}</h2>
              <p className="mt-1 text-sm text-slate-600">
                {t("perms.deniedPage", { feature: deniedFeature === "admin-only" ? t("perms.levels.admin") : t(`features.${deniedFeature}`), role: permState.roleName ?? permState.role ?? "" })}
              </p>
              <p className="mt-1 text-xs text-slate-400">{t("perms.deniedLogged")}</p>
              <Link href="/naptar" className="mt-4 inline-block rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("perms.backToCalendar")}</Link>
            </div>
          ) : children}
        </div>
      </main>

      {moduleOn("ai") && <AssistantChat />}
      {moduleOn("bugreport") && <BugReporter />}
      {user.role === "admin" && <OperatorRequests />}

      {sigOpen && <MySignatureDialog onClose={() => setSigOpen(false)} />}

      {icalOpen && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4" onClick={() => setIcalOpen(false)}>
          <div className="relative w-full max-w-md space-y-3 rounded-2xl bg-white p-6 shadow-xl" onClick={(e) => e.stopPropagation()}>
            <button type="button" onClick={() => setIcalOpen(false)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">📆 {t("ical.title")}</h2>
            <p className="text-sm text-slate-600">{t("ical.hint")}</p>
            {icalUrl ? (
              <div className="flex items-center gap-2">
                <code className="flex-1 break-all rounded-lg bg-slate-100 px-2 py-1.5 font-mono text-xs">{icalUrl}</code>
                <button type="button" onClick={() => { navigator.clipboard?.writeText(icalUrl).catch(() => {}); }} className="rounded-lg border border-slate-300 px-2 py-1 text-xs">{t("ical.copy")}</button>
              </div>
            ) : (
              <p className="text-sm text-slate-400">…</p>
            )}
            <ol className="list-decimal space-y-1 pl-5 text-xs text-slate-600">
              <li>{t("ical.stepGoogle")}</li>
              <li>{t("ical.stepApple")}</li>
              <li>{t("ical.stepOutlook")}</li>
            </ol>
            <p className="text-xs text-slate-400">{t("ical.privacy")}</p>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={rotateIcal} className="rounded-lg border border-red-300 px-3 py-1.5 text-sm text-red-700">{t("ical.rotate")}</button>
              <button type="button" onClick={() => setIcalOpen(false)} className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-semibold text-white">OK</button>
            </div>
          </div>
        </div>
      )}

      {pwOpen && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4"
        >
          <form onSubmit={changePassword} className="relative w-full max-w-sm space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setPwOpen(false)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("account.password")}</h2>
            <label className="block text-sm">
              {t("account.current")}
              <input
                type="password"
                required
                value={pw.current}
                onChange={(e) => setPw({ ...pw, current: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            <label className="block text-sm">
              {t("account.new")} <span className="text-slate-400">{t("account.newHint")}</span>
              <input
                type="password"
                required
                minLength={10}
                value={pw.next}
                onChange={(e) => setPw({ ...pw, next: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            <label className="block text-sm">
              {t("account.confirm")}
              <input
                type="password"
                required
                minLength={10}
                value={pw.confirm}
                onChange={(e) => setPw({ ...pw, confirm: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            {pwErr && <p className="text-sm text-red-600">{pwErr}</p>}
            {pwMsg && <p className="text-sm text-emerald-600">{pwMsg}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setPwOpen(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">
                {t("common.close")}
              </button>
              <button disabled={pwBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
                {pwBusy ? t("common.saving") : t("common.save")}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
