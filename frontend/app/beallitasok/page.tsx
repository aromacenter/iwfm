"use client";

/** Beállítások (admin): email-fiók az értesítésekhez + skillek + AI integráció. */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import AppShell from "@/components/AppShell";
import PermissionMatrix from "@/components/PermissionMatrix";
import Login2faCard from "@/components/Login2faCard";
import IntegrationsCard from "@/components/IntegrationsCard";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { useUI } from "@/lib/ui";

interface EmailSettings {
  enabled: boolean;
  host: string | null;
  port: number;
  username: string | null;
  has_password: boolean;
  from_address: string | null;
  use_tls: boolean;
}

interface Skill {
  id: number;
  name: string;
}

interface AISettings {
  active_provider: "none" | "anthropic" | "gemini";
  has_anthropic_key: boolean;
  anthropic_model: string;
  has_gemini_key: boolean;
  gemini_model: string;
  assign_prompt: string;
  assign_prompt_is_custom: boolean;
  default_assign_prompt: string;
}

interface WorksheetSettings {
  company_name: string | null;
  company_address: string | null;
  footer_text: string | null;
  customer_footer_text: string | null;
  intake_footer_text: string | null;
  customer_footer_default: string;
  intake_footer_default: string;
  invoice_payment_note: string | null;
  invoice_payment_note_default: string;
  survey_fee: number | null;
  survey_fee_default: number;
  labor_cost_per_hour?: number | null;
  sla_response_hours?: number | null;
  sla_resolve_hours?: number | null;
  pickup_phone: string | null;
  label_phone: string | null;
  label_size?: "51x25" | "70x40";
  accent_color: string;
  show_materials: boolean;
  show_hours: boolean;
  show_client_signature: boolean;
  show_comments: boolean;
  photo_policy: "none" | "service" | "all";
  photo_min: number;
  has_logo: boolean;
  has_signature?: boolean;
  has_stamp?: boolean;
  signer_name?: string | null;
  signer_title?: string | null;
}

const inputCls = "mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm";

const SETTINGS_TABS = [
  ["worksheet", "🧾"],
  ["printer", "🖨️"],
  ["billing", "💳"],
  ["cashbook", "📚"],
  ["saferpay", "📲"],
  ["gls", "📦"],
  ["mpl", "📮"],
  ["foxpost", "🦊"],
  ["dpd", "🚛"],
  ["email", "✉️"],
  ["notifications", "🔔"],
  ["ai", "✨"],
  ["support", "💬"],
  ["skills", "🎓"],
  ["workrules", "⚖️"],
  ["permissions", "🔐"],
  ["license", "🎫"],
  ["integrations", "🔌"],
  ["data", "🗄️"],
] as const;

// beállítás-fül → kapcsolható modul (kikapcsolva a fül eltűnik)
// Egy fülhöz több modul is tartozhat ("|" elválasztóval) — bármelyik elég.
const TAB_MODULE: Record<string, string> = {
  billing: "billing|szamlazz",
  cashbook: "cashbook",
  saferpay: "saferpay",
  gls: "gls",
  mpl: "mpl",
  foxpost: "foxpost",
  dpd: "dpd",
  printer: "labels",
  ai: "ai",
  support: "support",
  skills: "employees",
  workrules: "attendance|payroll",
  worksheet: "tasks|intake|service",
  integrations: "integrations",
};

// A fülek logikai csoportjai — a menü csoport-kártyákban jelenik meg;
// a modul-szűrés után üresen maradó csoport el sem látszik.
const TAB_GROUPS: { labelKey: string; tabs: string[] }[] = [
  { labelKey: "company", tabs: ["worksheet", "printer"] },
  { labelKey: "couriers", tabs: ["gls", "mpl", "foxpost", "dpd"] },
  { labelKey: "finance", tabs: ["billing", "cashbook", "saferpay"] },
  { labelKey: "comms", tabs: ["email", "notifications"] },
  { labelKey: "customer", tabs: ["support", "ai"] },
  { labelKey: "team", tabs: ["skills", "workrules", "permissions"] },
  { labelKey: "system", tabs: ["license", "integrations", "data"] },
];

// futár-beállítás űrlapok: mező-lista futáronként (secret = write-only)
const COURIER_FORMS: { key: string; fields: { name: string; secret?: boolean }[] }[] = [
  { key: "mpl", fields: [
    { name: "client_id" }, { name: "client_secret", secret: true },
    { name: "accounting_code" }, { name: "agreement" }, { name: "basic_service" },
  ]},
  { key: "foxpost", fields: [
    { name: "username" }, { name: "password", secret: true },
    { name: "api_key", secret: true },
  ]},
  { key: "dpd", fields: [
    { name: "username" }, { name: "password", secret: true },
    { name: "api_key", secret: true },
  ]},
];

interface PlanCard {
  code: string;
  name?: string;
  max_users: number | null;
  max_employees: number | null;
  price_monthly?: number | null;
  price_yearly?: number | null;
}

interface LicenseInfo {
  plan: string;
  modules: string[] | null;
  plans: Record<string, { max_users: number | null; max_employees: number | null }>;
  plan_list?: PlanCard[];
  requested_plan?: string | null;
  requested_cycle?: string | null;
  is_trial?: boolean;
  max_users: number | null;
  max_employees: number | null;
  state: "ok" | "grace" | "expired";
  days_left: number | null;
  grace_days_left: number | null;
  usage: { users: number; employees: number };
  valid_until: string | null;
  customer_name: string | null;
  grace_days: number;
}

interface EmailTpl {
  id: string;
  name: string;
  subject: string;
  body: string;
}

/** Ismert Anthropic modellek a legördülőhöz — egyéni név továbbra is megadható. */
const ANTHROPIC_MODELS: { id: string; label: string; tagKey?: string }[] = [
  { id: "claude-opus-4-8", label: "Claude Opus 4.8", tagKey: "settings.modelTagDefault" },
  { id: "claude-opus-5", label: "Claude Opus 5", tagKey: "settings.modelTagSmart" },
  { id: "claude-sonnet-5", label: "Claude Sonnet 5", tagKey: "settings.modelTagFast" },
  { id: "claude-haiku-4-5-20251001", label: "Claude Haiku 4.5", tagKey: "settings.modelTagCheapest" },
];

export default function BeallitasokPage() {
  const { t } = useT();
  const { confirm, prompt, toast } = useUI();

  // --- Fülek: a beállítások logikus alcsoportokban ---
  const [tab, setTabState] = useState<(typeof SETTINGS_TABS)[number][0]>(() => {
    if (typeof window !== "undefined") {
      const fromUrl = new URLSearchParams(window.location.search).get("tab");
      if (fromUrl && SETTINGS_TABS.some(([k]) => k === fromUrl)) {
        return fromUrl as (typeof SETTINGS_TABS)[number][0];
      }
      const saved = sessionStorage.getItem("iwfm-settings-tab");
      if (saved && SETTINGS_TABS.some(([k]) => k === saved)) {
        return saved as (typeof SETTINGS_TABS)[number][0];
      }
    }
    return "worksheet";
  });
  const setTab = (k: (typeof SETTINGS_TABS)[number][0]) => {
    setTabState(k);
    try { sessionStorage.setItem("iwfm-settings-tab", k); } catch {}
  };
  const cardCls = (own: string, base: string) =>
    `${tab === own ? "" : "hidden "}${base}`;

  // --- Munkaidő-szabályok (117. kör): céges réteg a törvény fölött ---
  type AbsenceCfg = { code: string; paid: boolean; hours: boolean };
  const [wr, setWr] = useState({
    break_minutes: "" as string,
    break_per_hours: "" as string,
    break_paid: false,
    sunday_bonus_default: false,
    group_by_site: true,
    default_work_start: "",
    default_work_end: "",
    kiosk_signature: false,
    // 191. kör: helyadat a blokkolásnál
    clock_location: "off" as "off" | "optional" | "required",
    clock_radius_m: "300",
    phone_clock: false,
    clock_sites: [] as { name: string; address: string; lat: string; lng: string }[],
    // 194. kör: Telegram műszak-emlékeztető
    shift_reminders: false,
    shift_reminder_minutes: "5",
    shift_reminder_start_text: "",
    shift_reminder_end_text: "",
    absence_codes: {} as Record<string, AbsenceCfg>,
    paycodes: {} as Record<string, string>,
  });
  const [wrLaw, setWrLaw] = useState<{ law: Record<string, unknown>; law_versions: string[]; law_override_count: number } | null>(null);
  const [wrBusy, setWrBusy] = useState(false);
  const [paycodeDefs, setPaycodeDefs] = useState<{ key: string; code: string; name: string; unit: string }[]>([]);
  const loadWorkRules = useCallback(() => {
    api
      .get<{
        break_minutes: number | null; break_per_hours: number | null; break_paid: boolean;
        sunday_bonus_default: boolean; group_by_site: boolean; absence_codes: Record<string, AbsenceCfg>;
        default_work_start: string | null; default_work_end: string | null; kiosk_signature: boolean;
        clock_location?: "off" | "optional" | "required"; clock_radius_m?: number; phone_clock?: boolean;
        clock_sites?: { name: string; address: string; lat: number | null; lng: number | null }[];
        shift_reminders?: boolean; shift_reminder_minutes?: number; shift_reminder_start_text?: string | null; shift_reminder_end_text?: string | null;
        shift_reminder_defaults?: { start: string; end: string };
        paycodes: Record<string, string>; paycodes_defs: { key: string; code: string; name: string; unit: string }[];
        law: Record<string, unknown>; law_versions: string[]; law_override_count: number;
      }>("/api/settings/work-rules")
      .then((r) => {
        setWr({
          break_minutes: r.break_minutes == null ? "" : String(r.break_minutes),
          break_per_hours: r.break_per_hours == null ? "" : String(r.break_per_hours),
          break_paid: r.break_paid,
          sunday_bonus_default: r.sunday_bonus_default,
          group_by_site: r.group_by_site,
          default_work_start: r.default_work_start ?? "",
          default_work_end: r.default_work_end ?? "",
          kiosk_signature: r.kiosk_signature ?? false,
          clock_location: r.clock_location ?? "off",
          clock_radius_m: String(r.clock_radius_m ?? 300),
          phone_clock: r.phone_clock ?? false,
          clock_sites: (r.clock_sites ?? []).map((s) => ({ name: s.name ?? "", address: s.address ?? "", lat: s.lat == null ? "" : String(s.lat), lng: s.lng == null ? "" : String(s.lng) })),
          shift_reminders: r.shift_reminders ?? false,
          shift_reminder_minutes: String(r.shift_reminder_minutes ?? 5),
          shift_reminder_start_text: r.shift_reminder_start_text ?? "",
          shift_reminder_end_text: r.shift_reminder_end_text ?? "",
          absence_codes: r.absence_codes,
          paycodes: r.paycodes ?? {},
        });
        setPaycodeDefs(r.paycodes_defs ?? []);
        setWrLaw({ law: r.law, law_versions: r.law_versions, law_override_count: r.law_override_count });
      })
      .catch(() => {});
  }, []);
  useEffect(() => { loadWorkRules(); }, [loadWorkRules]);
  async function saveWorkRules(e: React.FormEvent) {
    e.preventDefault();
    setWrBusy(true);
    try {
      await api.put("/api/settings/work-rules", {
        break_minutes: wr.break_minutes === "" ? null : Number(wr.break_minutes),
        break_per_hours: wr.break_per_hours === "" ? null : Number(wr.break_per_hours),
        break_paid: wr.break_paid,
        sunday_bonus_default: wr.sunday_bonus_default,
        group_by_site: wr.group_by_site,
        default_work_start: wr.default_work_start ? `${wr.default_work_start}:00` : null,
        default_work_end: wr.default_work_end ? `${wr.default_work_end}:00` : null,
        kiosk_signature: wr.kiosk_signature,
        clock_location: wr.clock_location,
        clock_radius_m: Number(wr.clock_radius_m) || 300,
        phone_clock: wr.phone_clock,
        clock_sites: wr.clock_sites.map((s) => ({ name: s.name, address: s.address, lat: s.lat.trim() ? Number(s.lat.replace(",", ".")) : null, lng: s.lng.trim() ? Number(s.lng.replace(",", ".")) : null })),
        shift_reminders: wr.shift_reminders,
        shift_reminder_minutes: Number(wr.shift_reminder_minutes) || 5,
        shift_reminder_start_text: wr.shift_reminder_start_text || null,
        shift_reminder_end_text: wr.shift_reminder_end_text || null,
        absence_codes: wr.absence_codes,
        paycodes: wr.paycodes,
      });
      toast(t("common.saved"), "success");
      loadWorkRules();
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setWrBusy(false);
    }
  }
  const setAbs = (key: string, patch: Partial<AbsenceCfg>) =>
    setWr((w) => ({ ...w, absence_codes: { ...w.absence_codes, [key]: { ...w.absence_codes[key], ...patch } } }));

  // --- Címkenyomtató (Godex) — a helyi nyomtató-ügynök állapota és kulcsa ---
  interface PrintQueue {
    jobs: { id: string; label: string | null; status: string; error: string | null }[];
    agent_configured: boolean;
    agent_online: boolean;
    agent_last_seen: string | null;
  }
  const [printQueue, setPrintQueue] = useState<PrintQueue | null>(null);
  const [printKey, setPrintKey] = useState<string | null>(null);
  const [printBusy, setPrintBusy] = useState(false);

  const loadPrintQueue = useCallback(async () => {
    try {
      setPrintQueue(await api.get<PrintQueue>("/api/print-jobs"));
    } catch {
      /* nincs jogosultság vagy hálózati hiba — a kártya üresen marad */
    }
  }, []);
  useEffect(() => { loadPrintQueue(); }, [loadPrintQueue]);

  // --- GLS (MyGLS) beállítások ---
  interface GlsForm {
    username: string; password: string; client_number: string;
    test_mode: boolean; printer_type: string;
    sender_name: string; sender_zip: string; sender_city: string;
    sender_street: string; sender_house: string; sender_phone: string; sender_email: string;
  }
  const EMPTY_GLS: GlsForm = {
    username: "", password: "", client_number: "", test_mode: true, printer_type: "A4_2x2",
    sender_name: "", sender_zip: "", sender_city: "", sender_street: "",
    sender_house: "", sender_phone: "", sender_email: "",
  };
  const [gls, setGls] = useState<GlsForm>(EMPTY_GLS);
  const [glsHasPw, setGlsHasPw] = useState(false);
  const [glsBusy, setGlsBusy] = useState(false);
  const [glsMsg, setGlsMsg] = useState<string | null>(null);

  useEffect(() => {
    api.get<GlsForm & { has_password: boolean }>("/api/settings/gls")
      .then((s) => {
        setGls({
          username: s.username ?? "", password: "", client_number: s.client_number ?? "",
          test_mode: s.test_mode, printer_type: s.printer_type,
          sender_name: s.sender_name ?? "", sender_zip: s.sender_zip ?? "",
          sender_city: s.sender_city ?? "", sender_street: s.sender_street ?? "",
          sender_house: s.sender_house ?? "", sender_phone: s.sender_phone ?? "",
          sender_email: s.sender_email ?? "",
        });
        setGlsHasPw(s.has_password);
      })
      .catch(() => {});
  }, []);

  async function saveGls(e: React.FormEvent) {
    e.preventDefault();
    setGlsBusy(true);
    setGlsMsg(null);
    try {
      const res = await api.put<{ has_password: boolean }>("/api/settings/gls", {
        ...gls, password: gls.password || null,
      });
      setGlsHasPw(res.has_password);
      setGls((g) => ({ ...g, password: "" }));
      setGlsMsg(t("common.saved"));
    } catch (err) {
      setGlsMsg(errorMessage(err));
    } finally {
      setGlsBusy(false);
    }
  }

  // --- Saferpay (kávégépes QR-fizetés) ---
  interface SaferpayForm {
    customer_id: string; terminal_id: string; api_username: string;
    api_password: string; test_mode: boolean;
  }
  const [sp, setSp] = useState<SaferpayForm>({
    customer_id: "", terminal_id: "", api_username: "", api_password: "", test_mode: true,
  });
  const [spHasPw, setSpHasPw] = useState(false);
  const [spBusy, setSpBusy] = useState(false);
  const [spMsg, setSpMsg] = useState<string | null>(null);

  useEffect(() => {
    api.get<Omit<SaferpayForm, "api_password"> & { has_password: boolean }>("/api/settings/saferpay")
      .then((s) => {
        setSp({
          customer_id: s.customer_id ?? "", terminal_id: s.terminal_id ?? "",
          api_username: s.api_username ?? "", api_password: "", test_mode: s.test_mode,
        });
        setSpHasPw(s.has_password);
      })
      .catch(() => {});
  }, []);

  async function saveSaferpay(e: React.FormEvent) {
    e.preventDefault();
    setSpBusy(true);
    setSpMsg(null);
    try {
      const res = await api.put<{ has_password: boolean }>("/api/settings/saferpay", {
        ...sp, api_password: sp.api_password || null,
      });
      setSpHasPw(res.has_password);
      setSp((s) => ({ ...s, api_password: "" }));
      setSpMsg(t("common.saved"));
    } catch (err) {
      setSpMsg(errorMessage(err));
    } finally {
      setSpBusy(false);
    }
  }

  // --- Licenc (csak olvasható — a sávot az üzemeltető állítja) ---
  const [lic, setLic] = useState<LicenseInfo | null>(null);
  // Modul-kapcsolók ezen a példányon (140. kör)
  interface ModulesInfo { catalog: string[]; requires: Record<string, string[]>; licensed: string[] | null; hidden: string[]; effective: string[] | null; profile: string | null; profiles: Record<string, string[]> }
  const [mods, setMods] = useState<ModulesInfo | null>(null);
  const loadMods = useCallback(() => {
    api.get<ModulesInfo>("/api/settings/modules").then(setMods).catch(() => setMods(null));
  }, []);
  useEffect(() => { loadMods(); }, [loadMods]);
  async function toggleModule(key: string, hide: boolean) {
    if (!mods) return;
    const hidden = hide ? [...mods.hidden, key] : mods.hidden.filter((m) => m !== key);
    try {
      setMods(await api.put<ModulesInfo>("/api/settings/modules", { hidden }));
      toast(t("license.modulesSaved"), "success");
      window.setTimeout(() => window.location.reload(), 600);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }
  async function applyProfile(profile: string) {
    if (!profile) return;
    try {
      setMods(await api.post<ModulesInfo>("/api/settings/industry-profile", { profile }));
      toast(t("license.modulesSaved"), "success");
      window.setTimeout(() => window.location.reload(), 600);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }
  useEffect(() => {
    api.get<LicenseInfo>("/api/settings/license")
      .then(setLic)
      .catch(() => {});
  }, []);

  const [cycle, setCycle] = useState<"monthly" | "yearly">("monthly");
  async function requestPlan(plan: string | null) {
    try {
      const l = await api.post<LicenseInfo>("/api/settings/license/request", { plan, cycle });
      setLic(l);
      toast(plan ? t("license.requestSent") : t("license.requestCancelled"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // --- Futárok (MPL/FoxPost/DPD) ---
  const [courier, setCourier] = useState<Record<string, Record<string, string>>>({});
  const [courierHas, setCourierHas] = useState<Record<string, Record<string, boolean>>>({});
  const [courierTest, setCourierTest] = useState<Record<string, boolean>>({});
  const [courierBusy, setCourierBusy] = useState<string | null>(null);
  useEffect(() => {
    COURIER_FORMS.forEach(({ key }) => {
      api.get<Record<string, unknown>>(`/api/settings/courier/${key}`)
        .then((cfg) => {
          const values: Record<string, string> = {};
          const has: Record<string, boolean> = {};
          Object.entries(cfg).forEach(([k, v]) => {
            if (k.startsWith("has_")) has[k.slice(4)] = Boolean(v);
            else if (k === "test_mode") setCourierTest((t0) => ({ ...t0, [key]: Boolean(v) }));
            else values[k] = (v as string) ?? "";
          });
          setCourier((c) => ({ ...c, [key]: values }));
          setCourierHas((h) => ({ ...h, [key]: has }));
        })
        .catch(() => {});
    });
  }, []);

  async function saveCourier(e: React.FormEvent, key: string) {
    e.preventDefault();
    setCourierBusy(key);
    try {
      await api.put(`/api/settings/courier/${key}`, {
        ...(courier[key] ?? {}),
        test_mode: courierTest[key] ?? false,
      });
      // a titkos mezők kiürítése + has-jelzők frissítése
      const cfg = await api.get<Record<string, unknown>>(`/api/settings/courier/${key}`);
      const has: Record<string, boolean> = {};
      Object.entries(cfg).forEach(([k, v]) => {
        if (k.startsWith("has_")) has[k.slice(4)] = Boolean(v);
      });
      setCourierHas((h) => ({ ...h, [key]: has }));
      setCourier((c) => ({
        ...c,
        [key]: Object.fromEntries(
          Object.entries(c[key] ?? {}).map(([k, v]) => [
            k, COURIER_FORMS.find((f) => f.key === key)?.fields.find((fl) => fl.name === k)?.secret ? "" : v,
          ]),
        ),
      }));
      toast(t("common.saved"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setCourierBusy(null);
    }
  }

  async function testGls() {
    // Előbb elmentjük, amit a mezőkben látsz (különben a régi adatokat
    // tesztelnénk), aztán jön a kapcsolat-próba — címke nem készül.
    setGlsBusy(true);
    setGlsMsg(null);
    try {
      const res = await api.put<{ has_password: boolean }>("/api/settings/gls", {
        ...gls, password: gls.password || null,
      });
      setGlsHasPw(res.has_password);
      setGls((g) => ({ ...g, password: "" }));
      const out = await api.post<{ ok: boolean; test_mode: boolean }>(
        "/api/settings/gls/test", {},
      );
      setGlsMsg(t(out.test_mode ? "settings.glsTestOkTest" : "settings.glsTestOkProd"));
    } catch (err) {
      setGlsMsg(errorMessage(err));
    } finally {
      setGlsBusy(false);
    }
  }

  async function genPrintKey() {
    if (!(await confirm(t("settings.printerKeyConfirm")))) return;
    setPrintBusy(true);
    try {
      const res = await api.post<{ key: string }>("/api/print-jobs/agent-key", {});
      setPrintKey(res.key);
      await loadPrintQueue();
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setPrintBusy(false);
    }
  }

  // --- E-mail sablonok (automatizálásokhoz) ---
  const [templates, setTemplates] = useState<EmailTpl[]>([]);
  const [tplForm, setTplForm] = useState<{ id: string; name: string; subject: string; body: string } | null>(null);
  const [tplBusy, setTplBusy] = useState(false);
  const [tplMsg, setTplMsg] = useState<string | null>(null);

  const loadTemplates = () => {
    api.get<EmailTpl[]>("/api/automation/templates").then(setTemplates).catch(() => {});
  };
  useEffect(loadTemplates, []);

  async function saveTemplate(e: React.FormEvent) {
    e.preventDefault();
    if (!tplForm) return;
    setTplBusy(true);
    setTplMsg(null);
    try {
      const body = { name: tplForm.name, subject: tplForm.subject, body: tplForm.body };
      if (tplForm.id) await api.patch(`/api/automation/templates/${tplForm.id}`, body);
      else await api.post("/api/automation/templates", body);
      setTplForm(null);
      loadTemplates();
    } catch (err) {
      setTplMsg(errorMessage(err));
    } finally {
      setTplBusy(false);
    }
  }

  async function deleteTemplate(tpl: EmailTpl) {
    if (!(await confirm(t("settings.tplDeleteConfirm", { name: tpl.name })))) return;
    try {
      await api.delete(`/api/automation/templates/${tpl.id}`);
      loadTemplates();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // --- AI sablon-generálás: leírásból tölti ki a név/tárgy/szöveg mezőket ---
  const [tplAiDesc, setTplAiDesc] = useState("");
  const [tplAiTrigger, setTplAiTrigger] = useState("");
  const [tplAiBusy, setTplAiBusy] = useState(false);
  const [autoTriggers, setAutoTriggers] = useState<Record<string, string[]>>({});
  useEffect(() => {
    api.get<{ triggers: Record<string, string[]> }>("/api/automation/triggers")
      .then((d) => setAutoTriggers(d.triggers || {}))
      .catch(() => {});
  }, []);

  async function generateTemplateAi() {
    if (!tplForm || tplAiDesc.trim().length < 3) return;
    setTplAiBusy(true);
    setTplMsg(null);
    try {
      const res = await api.post<{ name: string; subject: string; body: string }>(
        "/api/automation/templates/generate",
        { description: tplAiDesc.trim(), trigger: tplAiTrigger || null },
      );
      setTplForm((f) => (f ? { ...f, name: f.name || res.name, subject: res.subject, body: res.body } : f));
    } catch (err) {
      setTplMsg(errorMessage(err));
    } finally {
      setTplAiBusy(false);
    }
  }

  // --- Email ---
  const [email, setEmail] = useState({
    enabled: false,
    host: "",
    port: 587,
    username: "",
    password: "",
    from_address: "",
    use_tls: true,
  });
  const [hasPassword, setHasPassword] = useState(false);
  const [emailMsg, setEmailMsg] = useState<string | null>(null);
  const [testTo, setTestTo] = useState("");
  const [busy, setBusy] = useState(false);

  // --- Skillek ---
  const [skills, setSkills] = useState<Skill[]>([]);
  const [newSkill, setNewSkill] = useState("");
  const [skillMsg, setSkillMsg] = useState<string | null>(null);

  // --- AI ---
  const [ai, setAi] = useState({
    active_provider: "none" as "none" | "anthropic" | "gemini",
    anthropic_key: "",
    anthropic_model: "claude-opus-4-8",
    gemini_key: "",
    gemini_model: "gemini-3.5-flash",
  });
  const [aiHasKeys, setAiHasKeys] = useState({ anthropic: false, gemini: false });
  const [aiMsg, setAiMsg] = useState<string | null>(null);
  const [aiBusy, setAiBusy] = useState(false);
  // Anthropic modell: legördülő az ismert modellekkel; egyéni név is megadható
  const [anthroCustom, setAnthroCustom] = useState(false);
  const anthroKnown = ANTHROPIC_MODELS.some((m) => m.id === ai.anthropic_model);
  const [assignPrompt, setAssignPrompt] = useState("");
  const [promptIsCustom, setPromptIsCustom] = useState(false);
  const [defaultPrompt, setDefaultPrompt] = useState("");

  // --- Jogosultságok (szerepkör × funkció mátrix) ---

  // --- Számlázó (Billingó / Számlázz.hu) ---
  const [billingo, setBillingo] = useState({
    enabled: false, provider: "billingo", api_key: "", block_id: "", test_mode: true,
    szamlazz_agent_key: "", szamlazz_prefix: "",
    pc_api_key: "", pc_block_id: "", pc_test_mode: true,
    pc_szamlazz_agent_key: "", pc_szamlazz_prefix: "",
  });
  const [billingoHasKey, setBillingoHasKey] = useState(false);
  const [billingoPcHasKey, setBillingoPcHasKey] = useState(false);
  const [szamlazzHasKey, setSzamlazzHasKey] = useState(false);
  const [szamlazzPcHasKey, setSzamlazzPcHasKey] = useState(false);

  // --- CashBook könyvelési feladás ---
  const [cashbook, setCashbook] = useState({
    enabled: false, api_key: "", test_mode: true,
    supplier_name: "", supplier_tax_number: "",
    supplier_zip: "", supplier_city: "", supplier_street: "",
    ledger_cash: "381", ledger_bank: "384",
  });
  const [cashbookHasKey, setCashbookHasKey] = useState(false);
  const [cashbookMsg, setCashbookMsg] = useState<string | null>(null);
  const [cashbookBusy, setCashbookBusy] = useState(false);
  const [wipeCounts, setWipeCounts] = useState<Record<string, number> | null>(null);
  const [wipeBusy, setWipeBusy] = useState(false);
  const [billingoMsg, setBillingoMsg] = useState<string | null>(null);
  const [billingoBusy, setBillingoBusy] = useState(false);
  const [knowledgeBase, setKnowledgeBase] = useState("");
  const [autoKb, setAutoKb] = useState(true);
  const [kbBusy, setKbBusy] = useState(false);

  // --- Munkalap-PDF testreszabás ---
  const [ws, setWs] = useState({
    company_name: "",
    company_address: "",
    footer_text: "",
    customer_footer_text: "",
    intake_footer_text: "",
    survey_fee: "",
    labor_cost_per_hour: "",
    sla_response_hours: "",
    sla_resolve_hours: "",
    pickup_phone: "",
    label_phone: "",
    label_size: "70x40" as "51x25" | "70x40",
    invoice_payment_note: "",
    accent_color: "#1e40af",
    show_materials: true,
    show_hours: true,
    show_client_signature: true,
    show_comments: true,
    photo_policy: "none" as "none" | "service" | "all",
    photo_min: 1,
    signer_name: "",
    signer_title: "",
  });
  // 145. kör: árajánlat-PDF aláírás + bélyegző képe
  const [wsHasSignature, setWsHasSignature] = useState(false);
  const [wsSignature, setWsSignature] = useState<string | null>(null);
  const [wsRemoveSignature, setWsRemoveSignature] = useState(false);
  const [wsHasStamp, setWsHasStamp] = useState(false);
  const [wsStamp, setWsStamp] = useState<string | null>(null);
  const [wsRemoveStamp, setWsRemoveStamp] = useState(false);
  const [wsDefaults, setWsDefaults] = useState({ customer: "", intake: "", invoiceNote: "" });
  const [wsSurveyDefault, setWsSurveyDefault] = useState(5000);
  const [wsHasLogo, setWsHasLogo] = useState(false);
  const [wsLogo, setWsLogo] = useState<string | null>(null); // újonnan feltöltött data URL
  const [wsRemoveLogo, setWsRemoveLogo] = useState(false);
  const [wsLogoVer, setWsLogoVer] = useState(0); // cache-bust a logó-előnézethez
  const [wsMsg, setWsMsg] = useState<string | null>(null);
  const [wsBusy, setWsBusy] = useState(false);

  const load = useCallback(() => {
    api
      .get<EmailSettings>("/api/settings/email")
      .then((s) => {
        setEmail({
          enabled: s.enabled,
          host: s.host ?? "",
          port: s.port,
          username: s.username ?? "",
          password: "",
          from_address: s.from_address ?? "",
          use_tls: s.use_tls,
        });
        setHasPassword(s.has_password);
      })
      .catch(() => {});
    api.get<Skill[]>("/api/settings/skills").then(setSkills).catch(() => {});
    api
      .get<AISettings>("/api/settings/ai")
      .then((s) => {
        setAi((prev) => ({
          ...prev,
          active_provider: s.active_provider,
          anthropic_model: s.anthropic_model,
          gemini_model: s.gemini_model,
          anthropic_key: "",
          gemini_key: "",
        }));
        setAiHasKeys({ anthropic: s.has_anthropic_key, gemini: s.has_gemini_key });
        setAssignPrompt(s.assign_prompt);
        setPromptIsCustom(s.assign_prompt_is_custom);
        setDefaultPrompt(s.default_assign_prompt);
      })
      .catch(() => {});
    api
      .get<{
        enabled: boolean; provider: string; has_api_key: boolean; block_id: number | null; test_mode: boolean;
        has_szamlazz_key: boolean; szamlazz_prefix: string | null;
        pc_has_api_key: boolean; pc_block_id: number | null; pc_test_mode: boolean;
        pc_has_szamlazz_key: boolean; pc_szamlazz_prefix: string | null;
      }>(
        "/api/settings/billingo",
      )
      .then((s) => {
        setBillingo({
          enabled: s.enabled,
          provider: s.provider || "billingo",
          api_key: "",
          block_id: s.block_id != null ? String(s.block_id) : "",
          test_mode: s.test_mode,
          szamlazz_agent_key: "",
          szamlazz_prefix: s.szamlazz_prefix ?? "",
          pc_api_key: "",
          pc_block_id: s.pc_block_id != null ? String(s.pc_block_id) : "",
          pc_test_mode: s.pc_test_mode,
          pc_szamlazz_agent_key: "",
          pc_szamlazz_prefix: s.pc_szamlazz_prefix ?? "",
        });
        setBillingoHasKey(s.has_api_key);
        setBillingoPcHasKey(s.pc_has_api_key);
        setSzamlazzHasKey(s.has_szamlazz_key);
        setSzamlazzPcHasKey(s.pc_has_szamlazz_key);
      })
      .catch(() => {});
    api
      .get<{
        enabled: boolean; has_api_key: boolean; test_mode: boolean;
        supplier_name: string | null; supplier_tax_number: string | null;
        supplier_zip: string | null; supplier_city: string | null;
        supplier_street: string | null; ledger_cash: string; ledger_bank: string;
      }>("/api/settings/cashbook")
      .then((s) => {
        setCashbook({
          enabled: s.enabled,
          api_key: "",
          test_mode: s.test_mode,
          supplier_name: s.supplier_name ?? "",
          supplier_tax_number: s.supplier_tax_number ?? "",
          supplier_zip: s.supplier_zip ?? "",
          supplier_city: s.supplier_city ?? "",
          supplier_street: s.supplier_street ?? "",
          ledger_cash: s.ledger_cash,
          ledger_bank: s.ledger_bank,
        });
        setCashbookHasKey(s.has_api_key);
      })
      .catch(() => {}); // modul kikapcsolva → a fül sem látszik
    api
      .get<{ knowledge_base: string | null; auto_kb: boolean }>("/api/settings/support")
      .then((s) => {
        setKnowledgeBase(s.knowledge_base ?? "");
        setAutoKb(s.auto_kb);
      })
      .catch(() => {});
    api.get<Record<string, number>>("/api/admin/wipe/counts").then(setWipeCounts).catch(() => {});
    api
      .get<WorksheetSettings>("/api/settings/worksheet")
      .then((s) => {
        setWs({
          company_name: s.company_name ?? "",
          company_address: s.company_address ?? "",
          footer_text: s.footer_text ?? "",
          customer_footer_text: s.customer_footer_text ?? "",
          intake_footer_text: s.intake_footer_text ?? "",
          survey_fee: s.survey_fee != null ? String(s.survey_fee) : "",
          labor_cost_per_hour: s.labor_cost_per_hour != null ? String(s.labor_cost_per_hour) : "",
          sla_response_hours: s.sla_response_hours != null ? String(s.sla_response_hours) : "",
          sla_resolve_hours: s.sla_resolve_hours != null ? String(s.sla_resolve_hours) : "",
          pickup_phone: s.pickup_phone ?? "",
          label_phone: s.label_phone ?? "",
          label_size: s.label_size ?? "70x40",
          invoice_payment_note: s.invoice_payment_note ?? "",
          accent_color: s.accent_color,
          show_materials: s.show_materials,
          show_hours: s.show_hours,
          show_client_signature: s.show_client_signature,
          show_comments: s.show_comments,
          photo_policy: s.photo_policy ?? "none",
          photo_min: s.photo_min ?? 1,
          signer_name: s.signer_name ?? "",
          signer_title: s.signer_title ?? "",
        });
        setWsHasSignature(!!s.has_signature);
        setWsSignature(null);
        setWsRemoveSignature(false);
        setWsHasStamp(!!s.has_stamp);
        setWsStamp(null);
        setWsRemoveStamp(false);
        setWsDefaults({ customer: s.customer_footer_default, intake: s.intake_footer_default, invoiceNote: s.invoice_payment_note_default });
        setWsSurveyDefault(s.survey_fee_default);
        setWsHasLogo(s.has_logo);
        setWsLogo(null);
        setWsRemoveLogo(false);
        setWsLogoVer((v) => v + 1);
      })
      .catch(() => {});
  }, []);
  useEffect(load, [load]);

  async function saveEmail(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setEmailMsg(null);
    try {
      await api.put("/api/settings/email", {
        ...email,
        host: email.host || null,
        username: email.username || null,
        password: email.password || null,
        from_address: email.from_address || null,
      });
      setEmailMsg(t("common.saved"));
      setEmail((s) => ({ ...s, password: "" }));
      load();
    } catch (err) {
      setEmailMsg(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function sendTest() {
    if (!testTo) return;
    setBusy(true);
    setEmailMsg(null);
    try {
      await api.post("/api/settings/email/test", { to: testTo });
      setEmailMsg(t("settings.testSent", { to: testTo }));
    } catch (err) {
      setEmailMsg(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function addSkill(e: React.FormEvent) {
    e.preventDefault();
    if (!newSkill.trim()) return;
    setSkillMsg(null);
    try {
      await api.post("/api/settings/skills", { name: newSkill.trim() });
      setNewSkill("");
      load();
    } catch (err) {
      setSkillMsg(errorMessage(err));
    }
  }

  async function removeSkill(skill: Skill) {
    if (!(await confirm(t("settings.deleteSkillConfirm", { name: skill.name })))) return;
    try {
      await api.delete(`/api/settings/skills/${skill.id}`);
      load();
    } catch (err) {
      setSkillMsg(errorMessage(err));
    }
  }

  async function saveAi() {
    setAiBusy(true);
    setAiMsg(null);
    try {
      await api.put("/api/settings/ai", {
        active_provider: ai.active_provider,
        anthropic_key: ai.anthropic_key || null,
        anthropic_model: ai.anthropic_model,
        gemini_key: ai.gemini_key || null,
        gemini_model: ai.gemini_model,
        assign_prompt: assignPrompt || null,
      });
      setAiMsg(t("common.saved"));
      load();
    } catch (err) {
      setAiMsg(errorMessage(err));
    } finally {
      setAiBusy(false);
    }
  }

  async function testAi(provider: "anthropic" | "gemini") {
    setAiBusy(true);
    setAiMsg(null);
    try {
      const res = await api.post<{ reply: string }>("/api/settings/ai/test", { provider });
      setAiMsg(
        t("settings.aiReplied", {
          provider: provider === "anthropic" ? "Claude" : "Gemini",
          reply: res.reply.trim(),
        })
      );
    } catch (err) {
      setAiMsg(errorMessage(err));
    } finally {
      setAiBusy(false);
    }
  }


  async function saveKnowledgeBase(e: React.FormEvent) {
    e.preventDefault();
    setKbBusy(true);
    try {
      await api.put("/api/settings/support", { knowledge_base: knowledgeBase || null, auto_kb: autoKb });
      toast(t("settings.kbSaved"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setKbBusy(false);
    }
  }

  async function saveCashbook(e: React.FormEvent) {
    e.preventDefault();
    setCashbookBusy(true);
    setCashbookMsg(null);
    try {
      await api.put("/api/settings/cashbook", {
        enabled: cashbook.enabled,
        api_key: cashbook.api_key || null,
        test_mode: cashbook.test_mode,
        supplier_name: cashbook.supplier_name || null,
        supplier_tax_number: cashbook.supplier_tax_number || null,
        supplier_zip: cashbook.supplier_zip || null,
        supplier_city: cashbook.supplier_city || null,
        supplier_street: cashbook.supplier_street || null,
        ledger_cash: cashbook.ledger_cash || "381",
        ledger_bank: cashbook.ledger_bank || "384",
      });
      setCashbookMsg(t("common.saved"));
      setCashbook((s) => ({ ...s, api_key: "" }));
      if (cashbook.api_key && cashbook.api_key.trim() !== "-") setCashbookHasKey(true);
      if (cashbook.api_key.trim() === "-") setCashbookHasKey(false);
    } catch (err) {
      setCashbookMsg(errorMessage(err));
    } finally {
      setCashbookBusy(false);
    }
  }

  async function testCashbook() {
    setCashbookBusy(true);
    setCashbookMsg(null);
    try {
      const res = await api.post<{ ok: boolean; response: string }>(
        "/api/settings/cashbook/test", {},
      );
      setCashbookMsg(`✅ ${t("settings.cashbookTestOk")} ${res.response}`);
    } catch (err) {
      setCashbookMsg(errorMessage(err));
    } finally {
      setCashbookBusy(false);
    }
  }

  async function saveBillingo(e: React.FormEvent) {
    e.preventDefault();
    setBillingoBusy(true);
    setBillingoMsg(null);
    try {
      await api.put("/api/settings/billingo", {
        enabled: billingo.enabled,
        provider: billingo.provider,
        api_key: billingo.api_key || null,
        block_id: billingo.block_id ? Number(billingo.block_id) : null,
        test_mode: billingo.test_mode,
        szamlazz_agent_key: billingo.szamlazz_agent_key || null,
        szamlazz_prefix: billingo.szamlazz_prefix || null,
        pc_api_key: billingo.pc_api_key || null,
        pc_block_id: billingo.pc_block_id ? Number(billingo.pc_block_id) : null,
        pc_test_mode: billingo.pc_test_mode,
        pc_szamlazz_agent_key: billingo.pc_szamlazz_agent_key || null,
        pc_szamlazz_prefix: billingo.pc_szamlazz_prefix || null,
      });
      setBillingoMsg(t("common.saved"));
      setBillingo((s) => ({ ...s, api_key: "", pc_api_key: "", szamlazz_agent_key: "", pc_szamlazz_agent_key: "" }));
      load();
    } catch (err) {
      setBillingoMsg(errorMessage(err));
    } finally {
      setBillingoBusy(false);
    }
  }

  const [notif, setNotif] = useState({
    daily_enabled: false, daily_telegram: false, recipients: "", send_hour: "6",
    weekly_backup: false, auto_receipt: false, task_carry_over: true,
    weekly_digest: false, weekly_day: "0", reminders_enabled: false, reminder_days: "3,7,14",
    wa_enabled: false, wa_phone_id: "", wa_recipients: "", wa_token: "", wa_token_set: false,
    tg_enabled: false, tg_chat_ids: "", tg_token: "", tg_token_set: false,
    tg_events: [] as string[],
  });
  const [notifMsg, setNotifMsg] = useState<string | null>(null);
  const [notifBusy, setNotifBusy] = useState(false);

  useEffect(() => {
    api
      .get<{
        daily_enabled: boolean; recipients: string | null; send_hour: number;
        weekly_backup: boolean; auto_receipt: boolean; task_carry_over?: boolean;
        weekly_digest?: boolean; weekly_day?: number; reminders_enabled?: boolean; reminder_days?: string | null; daily_telegram?: boolean;
        wa_enabled: boolean; wa_phone_id: string | null; wa_recipients: string | null; wa_token_set: boolean;
        tg_enabled: boolean; tg_chat_ids: string | null; tg_token_set: boolean;
        tg_events: string[];
      }>("/api/settings/notifications")
      .then((s) => setNotif({
        daily_enabled: s.daily_enabled,
        recipients: s.recipients ?? "",
        send_hour: String(s.send_hour),
        weekly_backup: s.weekly_backup,
        auto_receipt: s.auto_receipt,
        task_carry_over: s.task_carry_over ?? true,
        daily_telegram: s.daily_telegram ?? false,
        weekly_digest: s.weekly_digest ?? false, weekly_day: String(s.weekly_day ?? 0),
        reminders_enabled: s.reminders_enabled ?? false, reminder_days: s.reminder_days ?? "3,7,14",
        wa_enabled: s.wa_enabled, wa_phone_id: s.wa_phone_id ?? "",
        wa_recipients: s.wa_recipients ?? "", wa_token: "", wa_token_set: s.wa_token_set,
        tg_enabled: s.tg_enabled, tg_chat_ids: s.tg_chat_ids ?? "",
        tg_token: "", tg_token_set: s.tg_token_set,
        tg_events: s.tg_events ?? [],
      }))
      .catch(() => {});
  }, []);

  async function saveNotifications(e: React.FormEvent) {
    e.preventDefault();
    setNotifBusy(true);
    setNotifMsg(null);
    try {
      await api.put("/api/settings/notifications", {
        daily_enabled: notif.daily_enabled,
        recipients: notif.recipients || null,
        send_hour: Number(notif.send_hour) || 6,
        weekly_backup: notif.weekly_backup,
        auto_receipt: notif.auto_receipt,
        task_carry_over: notif.task_carry_over,
        weekly_digest: notif.weekly_digest,
        daily_telegram: notif.daily_telegram,
        weekly_day: Number(notif.weekly_day) || 0,
        reminders_enabled: notif.reminders_enabled,
        reminder_days: notif.reminder_days || null,
        wa_enabled: notif.wa_enabled,
        wa_phone_id: notif.wa_phone_id || null,
        wa_recipients: notif.wa_recipients || null,
        wa_token: notif.wa_token || null,
        tg_enabled: notif.tg_enabled,
        tg_chat_ids: notif.tg_chat_ids || null,
        tg_token: notif.tg_token || null,
        tg_events: notif.tg_events,
      });
      setNotif((n) => ({
        ...n,
        wa_token: "", wa_token_set: n.wa_token_set || !!(n.wa_token && n.wa_token !== "-"),
        tg_token: "", tg_token_set: n.tg_token_set || !!(n.tg_token && n.tg_token !== "-"),
      }));
      setNotifMsg(t("common.saved"));
    } catch (err) {
      setNotifMsg(errorMessage(err));
    } finally {
      setNotifBusy(false);
    }
  }

  async function testWhatsApp() {
    setNotifBusy(true);
    setNotifMsg(null);
    try {
      const res = await api.post<{ to: string }>("/api/settings/notifications/whatsapp-test", {});
      setNotifMsg(t("notif.waTestSent", { to: res.to }));
    } catch (err) {
      setNotifMsg(errorMessage(err));
    } finally {
      setNotifBusy(false);
    }
  }

  async function testTelegram() {
    setNotifBusy(true);
    setNotifMsg(null);
    try {
      const res = await api.post<{ chat_id: string }>("/api/settings/notifications/telegram-test", {});
      setNotifMsg(t("notif.tgTestSent", { to: res.chat_id }));
    } catch (err) {
      setNotifMsg(errorMessage(err));
    } finally {
      setNotifBusy(false);
    }
  }

  async function testDigest() {
    setNotifBusy(true);
    setNotifMsg(null);
    try {
      const res = await api.post<{ sent: number }>("/api/settings/notifications/test");
      setNotifMsg(t("notif.testSent", { count: res.sent }));
    } catch (err) {
      setNotifMsg(errorMessage(err));
    } finally {
      setNotifBusy(false);
    }
  }

  // Munkarend (ünnep-áthelyezések) + Mt.-figyelés
  const thisYear = new Date().getFullYear();
  const [calYear, setCalYear] = useState(thisYear + 1);
  const [cal, setCal] = useState<{
    holidays: string[]; builtin_rest_days: string[]; builtin_worked_saturdays: string[];
    rest_days: string[]; worked_saturdays: string[]; source: string | null;
    mt_last_check: string | null; mt_last_result: string | null;
  } | null>(null);
  const [calRest, setCalRest] = useState("");
  const [calSat, setCalSat] = useState("");
  const [calBusy, setCalBusy] = useState(false);
  const [calMsg, setCalMsg] = useState<string | null>(null);

  const loadCal = useCallback(() => {
    api.get<typeof cal & object>(`/api/settings/calendar/${calYear}`).then((c) => {
      setCal(c as never);
      setCalRest(((c as never as { rest_days: string[] }).rest_days ?? []).join(", "));
      setCalSat(((c as never as { worked_saturdays: string[] }).worked_saturdays ?? []).join(", "));
    }).catch(() => {});
  }, [calYear]);
  useEffect(loadCal, [loadCal]);

  async function saveCal() {
    setCalBusy(true);
    setCalMsg(null);
    try {
      await api.put(`/api/settings/calendar/${calYear}`, {
        rest_days: calRest.split(",").map((x) => x.trim()).filter(Boolean),
        worked_saturdays: calSat.split(",").map((x) => x.trim()).filter(Boolean),
      });
      setCalMsg(t("common.saved"));
      loadCal();
    } catch (err) {
      setCalMsg(errorMessage(err));
    } finally {
      setCalBusy(false);
    }
  }

  async function refreshCalAi() {
    setCalBusy(true);
    setCalMsg(null);
    try {
      const res = await api.post<{ added: boolean }>("/api/settings/calendar/refresh", {});
      setCalMsg(res.added ? t("cal.aiAdded") : t("cal.aiNothing"));
      loadCal();
    } catch (err) {
      setCalMsg(errorMessage(err));
    } finally {
      setCalBusy(false);
    }
  }

  async function runMtCheck() {
    setCalBusy(true);
    setCalMsg(null);
    try {
      const res = await api.post<{ result: string | null }>("/api/settings/mt-check", {});
      setCalMsg(res.result ?? t("common.saved"));
      loadCal();
    } catch (err) {
      setCalMsg(errorMessage(err));
    } finally {
      setCalBusy(false);
    }
  }

  const [backupBusy, setBackupBusy] = useState(false);

  async function downloadBackup() {
    setBackupBusy(true);
    try {
      const stamp = new Date().toISOString().slice(0, 10);
      await downloadFile("/api/admin/backup", `iwfm-mentes-${stamp}.json.gz`);
      toast(t("backup.done"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBackupBusy(false);
    }
  }

  const [syncBusy, setSyncBusy] = useState(false);

  interface SyncStatus {
    running: boolean;
    progress: string;
    report: Record<string, Record<string, unknown>> | null;
    error: string | null;
  }

  function renderSyncReport(report: Record<string, Record<string, unknown>>, dryRun: boolean) {
    const parts: string[] = [];
    for (const [company, rep] of Object.entries(report)) {
      const label = company === "pc" ? "Premium Caffe" : "X-Presso";
      if (rep.skipped) {
        parts.push(`${label}: ${rep.skipped}`);
      } else {
        const updated = (rep.updated ?? rep.would_update ?? 0) as number;
        parts.push(
          `${label}: ${rep.billingo_partners} vevő a Billingóban, ${rep.matched} párosítva, ${updated} ${dryRun ? "frissülne" : "frissítve"}`,
        );
        const samples = (rep.samples as string[]) ?? [];
        if (samples.length) parts.push("· " + samples.join("\n· "));
      }
    }
    return parts.join("\n");
  }

  // A szinkron háttérben fut (80+ Billingó-hívás) — indítás után pollozzuk.
  async function billingoPartnerSync(dryRun: boolean) {
    if (!dryRun && !(await confirm(t("settings.billingoSyncConfirm")))) return;
    setSyncBusy(true);
    setBillingoMsg(t("settings.billingoSyncStarted"));
    try {
      await api.post("/api/admin/billingo-sync", { dry_run: dryRun });
      for (let i = 0; i < 120; i++) {
        await new Promise((r) => setTimeout(r, 2500));
        const st = await api.get<SyncStatus>("/api/admin/billingo-sync");
        if (st.running) {
          setBillingoMsg(`${t("settings.billingoSyncRunning")} ${st.progress}`);
          continue;
        }
        if (st.error) setBillingoMsg(`${t("settings.billingoSyncFailed")} ${st.error}`);
        else if (st.report) setBillingoMsg(renderSyncReport(st.report, dryRun));
        break;
      }
    } catch (err) {
      setBillingoMsg(errorMessage(err));
    } finally {
      setSyncBusy(false);
    }
  }

  async function wipe(entity: "assets" | "products" | "partners") {
    const count = wipeCounts?.[entity] ?? 0;
    const extra = entity === "partners"
      ? "\n" + t("danger.partnersWarning", { settlements: wipeCounts?.settlements ?? 0 })
      : "";
    if (!(await confirm(t("danger.confirm", { count }) + extra))) return;
    const word = await prompt(t("danger.typeWord"));
    if (word === null) return;
    if (word.trim().toUpperCase() !== "TORLES") {
      toast(t("danger.wrongWord"), "error");
      return;
    }
    setWipeBusy(true);
    try {
      const res = await api.post<{ deleted: number }>("/api/admin/wipe", {
        entity,
        confirm: "TORLES",
      });
      toast(t("danger.done", { count: res.deleted }), "success");
      api.get<Record<string, number>>("/api/admin/wipe/counts").then(setWipeCounts).catch(() => {});
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setWipeBusy(false);
    }
  }

  async function testBillingo(company?: "pc") {
    setBillingoBusy(true);
    setBillingoMsg(null);
    try {
      const res = await api.post<{ ok: boolean; blocks: { id: number; name: string }[] }>(
        `/api/settings/billingo/test${company ? `?company=${company}` : ""}`,
      );
      setBillingoMsg(
        (company === "pc" ? "Premium Caffe: " : "X-Presso: ") +
        t("settings.billingoTestOk", {
          blocks: res.blocks.map((b) => `${b.name} (#${b.id})`).join(", ") || "—",
        }),
      );
    } catch (err) {
      setBillingoMsg(errorMessage(err));
    } finally {
      setBillingoBusy(false);
    }
  }

  function onImageFile(e: React.ChangeEvent<HTMLInputElement>, set: (v: string) => void, clearRemove: () => void) {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      set(reader.result as string);
      clearRemove();
    };
    reader.readAsDataURL(file);
  }

  function onLogoFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      setWsLogo(reader.result as string);
      setWsRemoveLogo(false);
    };
    reader.readAsDataURL(file);
  }

  async function saveWorksheet(e: React.FormEvent) {
    e.preventDefault();
    setWsBusy(true);
    setWsMsg(null);
    try {
      await api.put("/api/settings/worksheet", {
        company_name: ws.company_name || null,
        company_address: ws.company_address || null,
        footer_text: ws.footer_text || null,
        customer_footer_text: ws.customer_footer_text || null,
        intake_footer_text: ws.intake_footer_text || null,
        survey_fee: ws.survey_fee ? Number(ws.survey_fee) : null,
        labor_cost_per_hour: ws.labor_cost_per_hour ? Number(ws.labor_cost_per_hour) : null,
        sla_response_hours: ws.sla_response_hours ? Number(ws.sla_response_hours) : null,
        sla_resolve_hours: ws.sla_resolve_hours ? Number(ws.sla_resolve_hours) : null,
        pickup_phone: ws.pickup_phone || null,
        label_phone: ws.label_phone || null,
        label_size: ws.label_size,
        invoice_payment_note: ws.invoice_payment_note || null,
        accent_color: ws.accent_color,
        show_materials: ws.show_materials,
        show_hours: ws.show_hours,
        show_client_signature: ws.show_client_signature,
        show_comments: ws.show_comments,
        photo_policy: ws.photo_policy,
        photo_min: ws.photo_min,
        logo: wsLogo,
        remove_logo: wsRemoveLogo,
        signer_name: ws.signer_name || null,
        signer_title: ws.signer_title || null,
        signature: wsSignature,
        remove_signature: wsRemoveSignature,
        stamp: wsStamp,
        remove_stamp: wsRemoveStamp,
      });
      setWsMsg(t("common.saved"));
      load();
    } catch (err) {
      setWsMsg(errorMessage(err));
    } finally {
      setWsBusy(false);
    }
  }

  const wsToggles = [
    ["show_materials", "wsShowMaterials"],
    ["show_hours", "wsShowHours"],
    ["show_client_signature", "wsShowClientSig"],
    ["show_comments", "wsShowComments"],
  ] as const;

  return (
    <AppShell>
      <h1 className="mb-4 text-xl font-bold">{t("settings.title")}</h1>

      {/* Alfülek: a beállítások logikus csoportokban */}
      <div className="mb-6 flex flex-wrap items-stretch gap-2">
        {TAB_GROUPS.map((group) => {
          const visible = group.tabs
            .map((k) => SETTINGS_TABS.find(([key]) => key === k))
            .filter((entry): entry is (typeof SETTINGS_TABS)[number] => {
              if (!entry) return false;
              const k = entry[0];
              return (
                !TAB_MODULE[k] ||
                !lic ||
                lic.modules === null ||
                TAB_MODULE[k].split("|").some((m) => lic.modules!.includes(m))
              );
            });
          if (visible.length === 0) return null;
          const groupActive = visible.some(([k]) => k === tab);
          return (
            <div
              key={group.labelKey}
              className={`flex flex-col gap-1 rounded-2xl border px-2 pb-1.5 pt-1.5 transition-colors ${
                groupActive
                  ? "border-indigo-300 bg-indigo-50 shadow-sm"
                  : "border-slate-200 bg-white"
              }`}
            >
              <span className={`px-1.5 text-[10px] font-bold uppercase tracking-[0.16em] ${
                groupActive ? "text-indigo-500" : "text-slate-400"
              }`}>
                {t(`settings.tabGroups.${group.labelKey}`)}
              </span>
              <div className="flex flex-wrap gap-1">
                {visible.map(([k, icon]) => (
                  <button
                    key={k}
                    onClick={() => setTab(k)}
                    className={`rounded-xl px-2.5 py-1 text-sm font-medium transition-all ${
                      tab === k
                        ? "bg-indigo-600 text-white shadow"
                        : "text-slate-600 hover:bg-slate-100"
                    }`}
                  >
                    {icon} {t(`settings.tabs.${k}`)}
                  </button>
                ))}
              </div>
            </div>
          );
        })}
      </div>

      {/* Kétlépcsős belépés: jelszó + Telegram-kód (147. kör) */}
      <div className={cardCls("permissions", "mb-4 max-w-3xl rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
        <Login2faCard />
      </div>

      {/* Jogosultságok — szerepkörök × funkciók × műveletek (RBAC v2) */}
      <div className={cardCls("permissions", "mb-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
        <PermissionMatrix />
      </div>

      <div className="flex max-w-3xl flex-col gap-4">
        {/* Munkalap-PDF testreszabás */}
        <form
          onSubmit={saveWorksheet}
          className={cardCls("worksheet", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("settings.wsTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.wsHint")}</p>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block text-sm">
              {t("settings.wsCompanyName")}
              <input value={ws.company_name} onChange={(e) => setWs({ ...ws, company_name: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.wsCompanyAddress")}
              <input value={ws.company_address} onChange={(e) => setWs({ ...ws, company_address: e.target.value })} className={inputCls} />
            </label>
          </div>
          <label className="block text-sm">
            {t("settings.wsFooter")}
            <input value={ws.footer_text} onChange={(e) => setWs({ ...ws, footer_text: e.target.value })} className={inputCls} />
          </label>
          <label className="block text-sm">
            {t("settings.wsCustomerFooter")}
            <textarea
              value={ws.customer_footer_text}
              onChange={(e) => setWs({ ...ws, customer_footer_text: e.target.value })}
              rows={4}
              placeholder={wsDefaults.customer}
              className={inputCls}
            />
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsCustomerFooterHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsIntakeFooter")}
            <textarea
              value={ws.intake_footer_text}
              onChange={(e) => setWs({ ...ws, intake_footer_text: e.target.value })}
              rows={3}
              placeholder={wsDefaults.intake}
              className={inputCls}
            />
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsIntakeFooterHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsSurveyFee")}
            <input
              type="number" min={0} step="1"
              value={ws.survey_fee}
              onChange={(e) => setWs({ ...ws, survey_fee: e.target.value })}
              placeholder={String(wsSurveyDefault)}
              className="ml-2 w-32 rounded-lg border border-slate-300 px-2 py-1 text-right text-sm"
            /> Ft
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsSurveyFeeHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsLaborCost")}
            <input
              type="number" min={0} step="1"
              value={ws.labor_cost_per_hour}
              onChange={(e) => setWs({ ...ws, labor_cost_per_hour: e.target.value })}
              placeholder="0"
              className="ml-2 w-32 rounded-lg border border-slate-300 px-2 py-1 text-right text-sm"
            /> Ft/óra
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsLaborCostHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsSla")}
            <input type="number" min={1} max={720} value={ws.sla_response_hours} onChange={(e) => setWs({ ...ws, sla_response_hours: e.target.value })} placeholder="24" className="ml-2 w-20 rounded-lg border border-slate-300 px-2 py-1 text-right text-sm" /> {t("settings.wsSlaResp")}
            <input type="number" min={1} max={2000} value={ws.sla_resolve_hours} onChange={(e) => setWs({ ...ws, sla_resolve_hours: e.target.value })} placeholder="72" className="ml-2 w-20 rounded-lg border border-slate-300 px-2 py-1 text-right text-sm" /> {t("settings.wsSlaRes")}
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsSlaHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsPickupPhone")}
            <input value={ws.pickup_phone} onChange={(e) => setWs({ ...ws, pickup_phone: e.target.value })} placeholder="+36 70 123 4567" className={inputCls} />
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsPickupPhoneHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsLabelPhone")}
            <input value={ws.label_phone} onChange={(e) => setWs({ ...ws, label_phone: e.target.value })} placeholder="+36 1 700 4042" className={inputCls} />
            <label className="mt-2 block text-sm">
              {t("settings.labelSize")}
              <select value={ws.label_size} onChange={(e) => setWs({ ...ws, label_size: e.target.value as "51x25" | "70x40" })} className={inputCls}>
                <option value="70x40">{t("settings.labelSize70")}</option>
                <option value="51x25">{t("settings.labelSize51")}</option>
              </select>
              <span className="mt-0.5 block text-xs text-slate-500">{t("settings.labelSizeHint")}</span>
            </label>
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsLabelPhoneHint")}</span>
          </label>
          <label className="block text-sm">
            {t("settings.wsInvoiceNote")}
            <textarea
              value={ws.invoice_payment_note}
              onChange={(e) => setWs({ ...ws, invoice_payment_note: e.target.value })}
              rows={3}
              placeholder={wsDefaults.invoiceNote}
              className={inputCls}
            />
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.wsInvoiceNoteHint")}</span>
          </label>
          <div className="flex items-center gap-3">
            <span className="text-sm">{t("settings.wsAccent")}</span>
            <input type="color" value={ws.accent_color} onChange={(e) => setWs({ ...ws, accent_color: e.target.value })} className="h-8 w-12 rounded border border-slate-300" />
            <span className="font-mono text-xs text-slate-500">{ws.accent_color}</span>
          </div>
          <div className="space-y-1">
            <span className="block text-sm">{t("settings.wsLogo")}</span>
            <div className="flex items-center gap-3">
              {wsLogo ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={wsLogo} alt="logo" className="h-12 w-auto rounded border border-slate-200" />
              ) : wsHasLogo && !wsRemoveLogo ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={`/api/settings/worksheet/logo?v=${wsLogoVer}`} alt="logo" className="h-12 w-auto rounded border border-slate-200" />
              ) : (
                <span className="text-xs text-slate-400">{t("settings.wsNoLogo")}</span>
              )}
              <input type="file" accept="image/png,image/jpeg" onChange={onLogoFile} className="text-xs" />
              {(wsHasLogo || wsLogo) && !wsRemoveLogo && (
                <button type="button" onClick={() => { setWsLogo(null); setWsRemoveLogo(true); }} className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100">
                  {t("settings.wsRemoveLogo")}
                </button>
              )}
            </div>
          </div>
          {/* 145. kör: hivatalos árajánlat-PDF — aláíró, aláírás-kép, bélyegző */}
          <div className="rounded-xl border border-indigo-200 bg-indigo-50 p-3">
            <p className="text-sm font-medium text-indigo-900">📄 {t("settings.wsQuoteTitle")}</p>
            <p className="mb-2 text-xs text-indigo-800">{t("settings.wsQuoteHint")}</p>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="block text-sm">
                {t("settings.wsSignerName")}
                <input value={ws.signer_name} maxLength={128} onChange={(e) => setWs({ ...ws, signer_name: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("settings.wsSignerTitle")}
                <input value={ws.signer_title} maxLength={128} placeholder="ügyvezető" onChange={(e) => setWs({ ...ws, signer_title: e.target.value })} className={inputCls} />
              </label>
            </div>
            {([
              ["signature", t("settings.wsSignature"), wsSignature, wsHasSignature, wsRemoveSignature, setWsSignature, setWsRemoveSignature],
              ["stamp", t("settings.wsStamp"), wsStamp, wsHasStamp, wsRemoveStamp, setWsStamp, setWsRemoveStamp],
            ] as const).map(([key, label, img, has, removed, setImg, setRemoved]) => (
              <div key={key} className="mt-2 space-y-1">
                <span className="block text-sm">{label}</span>
                <div className="flex flex-wrap items-center gap-3">
                  {img ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={img} alt={key} className="h-12 w-auto rounded border border-slate-200 bg-white" />
                  ) : has && !removed ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={`/api/settings/worksheet/${key}?v=${wsLogoVer}`} alt={key} className="h-12 w-auto rounded border border-slate-200 bg-white" />
                  ) : (
                    <span className="text-xs text-slate-400">{t("settings.wsNoImage")}</span>
                  )}
                  <input type="file" accept="image/png,image/jpeg" onChange={(e) => onImageFile(e, setImg, () => setRemoved(false))} className="text-xs" />
                  {(has || img) && !removed && (
                    <button type="button" onClick={() => { setImg(null); setRemoved(true); }} className="rounded border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100">
                      {t("settings.wsRemoveImage")}
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            {wsToggles.map(([key, lbl]) => (
              <label key={key} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={ws[key]} onChange={(e) => setWs({ ...ws, [key]: e.target.checked })} className="h-4 w-4" />
                {t(`settings.${lbl}`)}
              </label>
            ))}
          </div>
          {/* Fotó-kötelezettség a feladat lezárásához (131. kör) */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
            <div className="flex flex-wrap items-end gap-3">
              <label className="text-sm">
                <span className="block text-xs font-medium text-slate-600">📷 {t("settings.wsPhotoPolicy")}</span>
                <select
                  value={ws.photo_policy}
                  onChange={(e) => setWs({ ...ws, photo_policy: e.target.value as "none" | "service" | "all" })}
                  className="mt-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
                >
                  <option value="none">{t("settings.wsPhotoPolicyNone")}</option>
                  <option value="service">{t("settings.wsPhotoPolicyService")}</option>
                  <option value="all">{t("settings.wsPhotoPolicyAll")}</option>
                </select>
              </label>
              {ws.photo_policy !== "none" && (
                <label className="text-sm">
                  <span className="block text-xs font-medium text-slate-600">{t("settings.wsPhotoMin")}</span>
                  <input
                    type="number"
                    min={1}
                    max={8}
                    value={ws.photo_min}
                    onChange={(e) => setWs({ ...ws, photo_min: Math.min(8, Math.max(1, Number(e.target.value) || 1)) })}
                    className="mt-1 w-20 rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </label>
              )}
            </div>
            <p className="mt-2 text-xs text-slate-500">{t("settings.wsPhotoPolicyHint")}</p>
          </div>
          {wsMsg && <p className="text-sm text-slate-600">{wsMsg}</p>}
          <button disabled={wsBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
            {wsBusy ? t("common.saving") : t("common.save")}
          </button>
        </form>

        {/* Címkenyomtató (Godex) — helyi nyomtató-ügynök */}
        <div className={cardCls("printer", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold">{t("settings.printerTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.printerHint")}</p>
          {printQueue && (
            <p className="text-sm">
              {printQueue.agent_online ? (
                <span className="font-medium text-emerald-600">● {t("settings.printerOnline")}</span>
              ) : printQueue.agent_configured ? (
                <span className="font-medium text-amber-600">● {t("settings.printerOffline")}</span>
              ) : (
                <span className="font-medium text-slate-500">● {t("settings.printerNotConfigured")}</span>
              )}
              {printQueue.agent_last_seen && (
                <span className="ml-2 text-xs text-slate-400">
                  {t("settings.printerLastSeen", {
                    date: printQueue.agent_last_seen.replace("T", " ").slice(0, 16),
                  })}
                </span>
              )}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={genPrintKey}
              disabled={printBusy}
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              🔑 {t("settings.printerGenKey")}
            </button>
            <button
              type="button"
              onClick={loadPrintQueue}
              className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100"
            >
              🔄 {t("settings.printerRefresh")}
            </button>
          </div>
          {printKey && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm">
              <p className="mb-1 font-medium text-emerald-800">{t("settings.printerKeyOnce")}</p>
              <code className="block select-all break-all rounded bg-white px-2 py-1 text-xs">{printKey}</code>
            </div>
          )}
          {printQueue && printQueue.jobs.length > 0 && (
            <div className="space-y-1 text-sm">
              <p className="text-xs font-semibold uppercase text-slate-400">{t("settings.printerJobs")}</p>
              {printQueue.jobs.slice(0, 8).map((j) => (
                <p key={j.id} className="flex flex-wrap items-center gap-2">
                  <span>{j.status === "done" ? "✅" : j.status === "error" ? "❌" : "⏳"}</span>
                  <span>{j.label}</span>
                  {j.error && <span className="text-xs text-rose-600">{j.error}</span>}
                </p>
              ))}
            </div>
          )}
          <p className="whitespace-pre-line text-xs text-slate-500">{t("settings.printerSetupHint")}</p>
          <Link href="/beallitasok/gepcimke" className="inline-block rounded-lg border border-indigo-300 bg-indigo-50 px-4 py-2 text-sm font-medium text-indigo-700 hover:bg-indigo-100">
            🏷 {t("settings.labelEditorLink")}
          </Link>
        </div>

        {/* Saferpay — kávégépes QR-fizetés */}
        <form
          onSubmit={saveSaferpay}
          className={cardCls("saferpay", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">📲 {t("settings.saferpayTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.saferpayHint")}</p>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block text-sm">
              CustomerId
              <input value={sp.customer_id} onChange={(e) => setSp({ ...sp, customer_id: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              TerminalId
              <input value={sp.terminal_id} onChange={(e) => setSp({ ...sp, terminal_id: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.saferpayUser")}
              <input value={sp.api_username} onChange={(e) => setSp({ ...sp, api_username: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.saferpayPassword")} {spHasPw && <span className="text-emerald-600">✓</span>}
              <input
                type="password"
                value={sp.api_password}
                onChange={(e) => setSp({ ...sp, api_password: e.target.value })}
                placeholder={spHasPw ? "••••••••" : ""}
                className={inputCls}
              />
            </label>
            <label className="flex items-center gap-2 text-sm sm:col-span-2">
              <input type="checkbox" checked={sp.test_mode} onChange={(e) => setSp({ ...sp, test_mode: e.target.checked })} className="h-4 w-4" />
              {t("settings.saferpayTestMode")}
            </label>
          </div>
          {spMsg && <p className="text-sm text-slate-600">{spMsg}</p>}
          <button disabled={spBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
            {spBusy ? t("common.saving") : t("common.save")}
          </button>
        </form>

        {/* GLS (MyGLS) csomagfeladás */}
        <form
          onSubmit={saveGls}
          className={cardCls("gls", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("settings.glsTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.glsHint")}</p>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block text-sm">
              {t("settings.glsUsername")}
              <input value={gls.username} onChange={(e) => setGls({ ...gls, username: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.glsPassword")} {glsHasPw && <span className="text-emerald-600">✓</span>}
              <input
                type="password"
                value={gls.password}
                onChange={(e) => setGls({ ...gls, password: e.target.value })}
                placeholder={glsHasPw ? "••••••••" : ""}
                className={inputCls}
              />
            </label>
            <label className="block text-sm">
              {t("settings.glsClientNumber")}
              <input value={gls.client_number} onChange={(e) => setGls({ ...gls, client_number: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.glsPrinterType")}
              <select
                value={gls.printer_type}
                onChange={(e) => setGls({ ...gls, printer_type: e.target.value })}
                className={inputCls}
              >
                <option value="A4_2x2">A4 (2×2 címke)</option>
                <option value="A4_4x1">A4 (4×1 címke)</option>
                <option value="Thermo">Thermo (címkenyomtató)</option>
              </select>
            </label>
            <label className="flex items-center gap-2 text-sm sm:col-span-2">
              <input type="checkbox" checked={gls.test_mode} onChange={(e) => setGls({ ...gls, test_mode: e.target.checked })} className="h-4 w-4" />
              {t("settings.glsTestMode")}
            </label>
          </div>
          <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
            <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("settings.glsSender")}</legend>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm sm:col-span-2">
                {t("settings.glsSenderName")}
                <input value={gls.sender_name} onChange={(e) => setGls({ ...gls, sender_name: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("gls.zip")}
                <input value={gls.sender_zip} onChange={(e) => setGls({ ...gls, sender_zip: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("gls.city")}
                <input value={gls.sender_city} onChange={(e) => setGls({ ...gls, sender_city: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("gls.street")}
                <input value={gls.sender_street} onChange={(e) => setGls({ ...gls, sender_street: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("gls.house")}
                <input value={gls.sender_house} onChange={(e) => setGls({ ...gls, sender_house: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("gls.phone")}
                <input value={gls.sender_phone} onChange={(e) => setGls({ ...gls, sender_phone: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("gls.email")}
                <input value={gls.sender_email} onChange={(e) => setGls({ ...gls, sender_email: e.target.value })} className={inputCls} />
              </label>
            </div>
          </fieldset>
          {glsMsg && <p className="text-sm text-slate-600">{glsMsg}</p>}
          <div className="flex flex-wrap gap-2">
            <button disabled={glsBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              {glsBusy ? t("common.saving") : t("common.save")}
            </button>
            <button
              type="button"
              onClick={testGls}
              disabled={glsBusy}
              className="rounded-lg border border-slate-300 px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              🔌 {t("settings.glsTest")}
            </button>
          </div>
        </form>

        {/* Futárok: MPL / FoxPost / DPD */}
        {COURIER_FORMS.map(({ key, fields }) => (
          <form
            key={key}
            onSubmit={(e) => saveCourier(e, key)}
            className={cardCls(key, "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
          >
            <h2 className="font-semibold">{t(`settings.courier.${key}.title`)}</h2>
            <p className="text-xs text-slate-500">{t(`settings.courier.${key}.hint`)}</p>
            <div className="grid gap-3 sm:grid-cols-2">
              {fields.map((f) => (
                <label key={f.name} className="block text-sm">
                  {t(`settings.courier.fields.${f.name}`)}{" "}
                  {f.secret && courierHas[key]?.[f.name] && <span className="text-emerald-600">✓</span>}
                  <input
                    type={f.secret ? "password" : "text"}
                    value={courier[key]?.[f.name] ?? ""}
                    placeholder={f.secret && courierHas[key]?.[f.name] ? "••••••••" : ""}
                    onChange={(e) => setCourier((c) => ({ ...c, [key]: { ...(c[key] ?? {}), [f.name]: e.target.value } }))}
                    className={inputCls}
                  />
                </label>
              ))}
            </div>
            <label className="flex items-center gap-2 text-sm font-medium">
              <input type="checkbox" checked={courierTest[key] ?? false} onChange={(e) => setCourierTest((t0) => ({ ...t0, [key]: e.target.checked }))} className="h-4 w-4" />
              {t("settings.courier.testMode")}
            </label>
            <button disabled={courierBusy === key} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              {courierBusy === key ? t("common.saving") : t("common.save")}
            </button>
          </form>
        ))}

        {/* Licenc — csak olvasható: a csomagot az üzemeltető kezeli */}
        <div className={cardCls("license", "space-y-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold">{t("license.title")}</h2>
          <p className="text-xs text-slate-500">{t("license.readonlyHint")}</p>
          {/* Modul-kapcsolók + iparág-profil (140. kör) */}
          {mods && (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-medium">🧩 {t("license.modulesTitle")}</span>
                <label className="text-xs text-slate-600">
                  {t("license.profile")}:
                  <select value={mods.profile ?? ""} onChange={(e) => void applyProfile(e.target.value)} className="ml-1 rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs">
                    <option value="">—</option>
                    {Object.keys(mods.profiles).map((k) => <option key={k} value={k}>{t(`onboard.profiles.${k}.name`)}</option>)}
                  </select>
                </label>
              </div>
              <p className="mb-2 text-xs text-slate-500">{t("license.modulesHint")}</p>
              <div className="flex flex-wrap gap-1.5">
                {mods.catalog.filter((m) => mods.licensed === null || mods.licensed.includes(m)).map((m) => {
                  const hidden = mods.hidden.includes(m);
                  const effective = mods.effective === null || mods.effective.includes(m);
                  return (
                    <button
                      type="button"
                      key={m}
                      onClick={() => void toggleModule(m, !hidden)}
                      title={hidden && effective ? t("license.moduleRequired") : ""}
                      className={`rounded-full border px-2.5 py-0.5 text-xs ${hidden ? (effective ? "border-amber-300 bg-amber-50 text-amber-800" : "border-slate-300 bg-white text-slate-400 line-through") : "border-emerald-300 bg-emerald-50 text-emerald-800"}`}
                    >
                      {t(`modules.${m}`) === `modules.${m}` ? m : t(`modules.${m}`)}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          {lic && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div className="rounded-xl border border-slate-200 p-3 text-center">
                <div className="font-mono text-lg font-semibold">{lic.usage.users}{lic.max_users != null ? ` / ${lic.max_users}` : ""}</div>
                <div className="text-xs text-slate-500">{t("license.users")}</div>
              </div>
              <div className="rounded-xl border border-slate-200 p-3 text-center">
                <div className="font-mono text-lg font-semibold">{lic.usage.employees}{lic.max_employees != null ? ` / ${lic.max_employees}` : ""}</div>
                <div className="text-xs text-slate-500">{t("license.employees")}</div>
              </div>
              <div className="rounded-xl border border-slate-200 p-3 text-center">
                <div className="text-lg font-semibold">
                  {lic.plan_list?.find((p) => p.code === lic.plan)?.name ??
                    lic.plan.toUpperCase()}
                </div>
                <div className="text-xs text-slate-500">{t("license.plan")}</div>
              </div>
              <div className="rounded-xl border border-slate-200 p-3 text-center">
                <div className={`font-mono text-lg font-semibold ${lic.state === "ok" ? "text-emerald-600" : lic.state === "grace" ? "text-amber-600" : "text-rose-600"}`}>
                  {t(`license.state.${lic.state}`)}
                </div>
                <div className="text-xs text-slate-500">{lic.valid_until ? t("license.validUntil", { date: lic.valid_until }) : t("license.unlimited")}</div>
              </div>
            </div>
          )}
          {lic?.is_trial && (
            <p className="rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-sm text-indigo-800">
              🧪 {t("license.trialNote", { days: lic.days_left ?? 0 })}
            </p>
          )}
          {/* Elérhető csomagok — váltás-kérés az üzemeltetőnek */}
          {lic && (
            <div>
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">{t("license.plansTitle")}</p>
                <div className="flex rounded-full border border-slate-200 p-0.5 text-xs">
                  {(["monthly", "yearly"] as const).map((c) => (
                    <button
                      key={c}
                      type="button"
                      onClick={() => setCycle(c)}
                      className={`rounded-full px-3 py-1 font-medium ${cycle === c ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"}`}
                    >
                      {t(`license.cycle.${c}`)}
                    </button>
                  ))}
                </div>
              </div>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {(() => {
                  const list: PlanCard[] =
                    lic.plan_list && lic.plan_list.length > 0
                      ? lic.plan_list
                      : (["s", "m", "l", "xl"] as const).map((c) => ({
                          code: c,
                          ...(lic.plans?.[c] ?? { max_users: null, max_employees: null }),
                        }));
                  if (!list.some((p) => p.code === lic.plan)) {
                    list.unshift({
                      code: lic.plan,
                      max_users: lic.max_users,
                      max_employees: lic.max_employees,
                    });
                  }
                  return list.map((p) => {
                    const current = lic.plan === p.code;
                    return (
                      <div
                        key={p.code}
                        className={`flex flex-col gap-1 rounded-xl border p-3 text-center ${
                          current ? "border-indigo-400 bg-indigo-50 ring-1 ring-indigo-200" : "border-slate-200"
                        }`}
                      >
                        <div className="text-sm font-bold">{p.name ?? p.code.toUpperCase()}</div>
                        <div className="text-xs text-slate-500">
                          {p.max_users != null
                            ? `${p.max_users} ${t("license.usersShort")} / ${p.max_employees} ${t("license.employeesShort")}`
                            : t("license.unlimited")}
                        </div>
                        {cycle === "monthly" && p.price_monthly != null && (
                          <div className="font-mono text-sm font-semibold">
                            {Number(p.price_monthly).toLocaleString("hu-HU")} Ft
                            <span className="text-[10px] font-normal text-slate-400">/hó bruttó</span>
                          </div>
                        )}
                        {cycle === "yearly" && (p.price_yearly != null || p.price_monthly != null) && (
                          <div className="font-mono text-sm font-semibold">
                            {Number(p.price_yearly ?? Number(p.price_monthly) * 12).toLocaleString("hu-HU")} Ft
                            <span className="text-[10px] font-normal text-slate-400">/év bruttó</span>
                          </div>
                        )}
                        {current ? (
                          <span className="mt-1 rounded-full bg-indigo-600 px-2 py-0.5 text-[11px] font-semibold text-white">
                            {t("license.currentPlan")}
                          </span>
                        ) : lic.requested_plan === p.code ? (
                          <button
                            onClick={() => requestPlan(null)}
                            className="mt-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-semibold text-amber-800 hover:bg-amber-200"
                            title={t("license.requestCancel")}
                          >
                            ⏳ {t("license.requestedBadge")}
                          </button>
                        ) : (
                          <button
                            onClick={() => requestPlan(p.code)}
                            className="mt-1 rounded-full border border-indigo-300 px-2 py-0.5 text-[11px] font-semibold text-indigo-600 hover:bg-indigo-50"
                          >
                            {t("license.requestPlan")}
                          </button>
                        )}
                      </div>
                    );
                  });
                })()}
              </div>
            </div>
          )}
          {lic?.requested_plan && (
            <p className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
              {t("license.requestPending", {
                name:
                  lic.plan_list?.find((p) => p.code === lic.requested_plan)?.name ??
                  lic.requested_plan.toUpperCase(),
              })}
            </p>
          )}
          <p className="text-xs text-slate-500">{t("license.paymentNote")}</p>
        </div>

        {/* Billingó számlázó */}
        <form
          onSubmit={saveBillingo}
          className={cardCls("billing", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("settings.billingoTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.billingoHint")}</p>
          <label className="flex items-center gap-2 text-sm font-medium">
            <input
              type="checkbox"
              checked={billingo.enabled}
              onChange={(e) => setBillingo({ ...billingo, enabled: e.target.checked })}
              className="h-4 w-4"
            />
            {t("settings.billingoEnabled")}
          </label>
          <label className="block max-w-xs text-sm">
            {t("settings.invoiceProvider")}
            {/* Csak a licencben bekapcsolt szolgáltatók választhatók —
                a Billingó (billing) és a Számlázz.hu (szamlazz) külön modul. */}
            <select
              value={billingo.provider}
              onChange={(e) => setBillingo({ ...billingo, provider: e.target.value })}
              className={`${inputCls} bg-white`}
            >
              {(!lic || lic.modules === null || lic.modules.includes("billing")) && (
                <option value="billingo">Billingó</option>
              )}
              {(!lic || lic.modules === null || lic.modules.includes("szamlazz")) && (
                <option value="szamlazz">Számlázz.hu</option>
              )}
            </select>
          </label>
          <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
            <legend className="px-1 text-xs font-semibold uppercase text-slate-400">X-Presso Coffee Kft.</legend>
            {billingo.provider === "billingo" ? (
              <>
                <label className="block text-sm">
                  {t("settings.billingoApiKey")} {billingoHasKey && <span className="text-emerald-600">✓</span>}
                  <input
                    type="password"
                    value={billingo.api_key}
                    onChange={(e) => setBillingo({ ...billingo, api_key: e.target.value })}
                    placeholder={billingoHasKey ? "••••••••" : ""}
                    className={inputCls}
                  />
                </label>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("settings.billingoBlock")}
                    <input
                      type="number"
                      min={1}
                      value={billingo.block_id}
                      onChange={(e) => setBillingo({ ...billingo, block_id: e.target.value })}
                      className={inputCls}
                    />
                  </label>
                  <label className="flex items-center gap-2 text-sm sm:mt-6">
                    <input
                      type="checkbox"
                      checked={billingo.test_mode}
                      onChange={(e) => setBillingo({ ...billingo, test_mode: e.target.checked })}
                      className="h-4 w-4"
                    />
                    {t("settings.billingoTestMode")}
                  </label>
                </div>
              </>
            ) : (
              <>
                <label className="block text-sm">
                  {t("settings.szamlazzAgentKey")} {szamlazzHasKey && <span className="text-emerald-600">✓</span>}
                  <input
                    type="password"
                    value={billingo.szamlazz_agent_key}
                    onChange={(e) => setBillingo({ ...billingo, szamlazz_agent_key: e.target.value })}
                    placeholder={szamlazzHasKey ? "••••••••" : ""}
                    className={inputCls}
                  />
                </label>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("settings.szamlazzPrefix")}
                    <input
                      value={billingo.szamlazz_prefix}
                      onChange={(e) => setBillingo({ ...billingo, szamlazz_prefix: e.target.value })}
                      placeholder="XP"
                      className={inputCls}
                    />
                  </label>
                  <label className="flex items-center gap-2 text-sm sm:mt-6">
                    <input
                      type="checkbox"
                      checked={billingo.test_mode}
                      onChange={(e) => setBillingo({ ...billingo, test_mode: e.target.checked })}
                      className="h-4 w-4"
                    />
                    {t("settings.billingoTestMode")}
                  </label>
                </div>
              </>
            )}
          </fieldset>
          <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
            <legend className="px-1 text-xs font-semibold uppercase text-slate-400">Premium Caffe Kft.</legend>
            {billingo.provider === "billingo" ? (
              <>
                <label className="block text-sm">
                  {t("settings.billingoApiKey")} {billingoPcHasKey && <span className="text-emerald-600">✓</span>}
                  <input
                    type="password"
                    value={billingo.pc_api_key}
                    onChange={(e) => setBillingo({ ...billingo, pc_api_key: e.target.value })}
                    placeholder={billingoPcHasKey ? "••••••••" : ""}
                    className={inputCls}
                  />
                </label>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("settings.billingoBlock")}
                    <input
                      type="number"
                      min={1}
                      value={billingo.pc_block_id}
                      onChange={(e) => setBillingo({ ...billingo, pc_block_id: e.target.value })}
                      className={inputCls}
                    />
                  </label>
                  <label className="flex items-center gap-2 text-sm sm:mt-6">
                    <input
                      type="checkbox"
                      checked={billingo.pc_test_mode}
                      onChange={(e) => setBillingo({ ...billingo, pc_test_mode: e.target.checked })}
                      className="h-4 w-4"
                    />
                    {t("settings.billingoTestMode")}
                  </label>
                </div>
              </>
            ) : (
              <>
                <label className="block text-sm">
                  {t("settings.szamlazzAgentKey")} {szamlazzPcHasKey && <span className="text-emerald-600">✓</span>}
                  <input
                    type="password"
                    value={billingo.pc_szamlazz_agent_key}
                    onChange={(e) => setBillingo({ ...billingo, pc_szamlazz_agent_key: e.target.value })}
                    placeholder={szamlazzPcHasKey ? "••••••••" : ""}
                    className={inputCls}
                  />
                </label>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("settings.szamlazzPrefix")}
                    <input
                      value={billingo.pc_szamlazz_prefix}
                      onChange={(e) => setBillingo({ ...billingo, pc_szamlazz_prefix: e.target.value })}
                      placeholder="PC"
                      className={inputCls}
                    />
                  </label>
                  <label className="flex items-center gap-2 text-sm sm:mt-6">
                    <input
                      type="checkbox"
                      checked={billingo.pc_test_mode}
                      onChange={(e) => setBillingo({ ...billingo, pc_test_mode: e.target.checked })}
                      className="h-4 w-4"
                    />
                    {t("settings.billingoTestMode")}
                  </label>
                </div>
              </>
            )}
          </fieldset>
          {billingo.provider === "szamlazz" && (
            <p className="text-xs text-slate-500">{t("settings.szamlazzHint")}</p>
          )}
          <p className="text-xs text-slate-500">{t("settings.billingoCompanyHint")}</p>
          {(!billingo.test_mode || !billingo.pc_test_mode) && (
            <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">
              {t("settings.billingoLiveWarning")}
            </p>
          )}
          {billingoMsg && <p className="whitespace-pre-wrap text-sm text-slate-600">{billingoMsg}</p>}
          <div className="flex gap-2">
            <button disabled={billingoBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              {billingoBusy ? t("common.saving") : t("common.save")}
            </button>
            <button type="button" onClick={() => testBillingo()} disabled={billingoBusy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">
              {t("settings.billingoTest")} (X-Presso)
            </button>
            <button type="button" onClick={() => testBillingo("pc")} disabled={billingoBusy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">
              {t("settings.billingoTest")} (Premium)
            </button>
            {billingo.provider === "billingo" && (
              <>
                <button type="button" onClick={() => billingoPartnerSync(true)} disabled={syncBusy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">
                  {syncBusy ? t("common.loading") : t("settings.billingoSyncDry")}
                </button>
                <button type="button" onClick={() => billingoPartnerSync(false)} disabled={syncBusy} className="rounded-lg border border-emerald-300 bg-emerald-50 px-4 py-2 text-sm font-medium text-emerald-800 hover:bg-emerald-100 disabled:opacity-50">
                  {t("settings.billingoSyncApply")}
                </button>
              </>
            )}
          </div>
        </form>

        {/* CashBook könyvelési feladás */}
        <form
          onSubmit={saveCashbook}
          className={cardCls("cashbook", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">📚 {t("settings.cashbookTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.cashbookHint")}</p>
          <label className="flex items-center gap-2 text-sm font-medium">
            <input
              type="checkbox"
              checked={cashbook.enabled}
              onChange={(e) => setCashbook({ ...cashbook, enabled: e.target.checked })}
              className="h-4 w-4"
            />
            {t("settings.cashbookEnabled")}
          </label>
          <label className="block text-sm">
            {t("settings.cashbookApiKey")} {cashbookHasKey && <span className="text-emerald-600">✓</span>}
            <input
              type="password"
              value={cashbook.api_key}
              onChange={(e) => setCashbook({ ...cashbook, api_key: e.target.value })}
              placeholder={cashbookHasKey ? "••••••••" : ""}
              className={inputCls}
            />
            <span className="mt-0.5 block text-xs text-slate-400">{t("settings.cashbookKeyHint")}</span>
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={cashbook.test_mode}
              onChange={(e) => setCashbook({ ...cashbook, test_mode: e.target.checked })}
              className="h-4 w-4"
            />
            {t("settings.cashbookTestMode")}
          </label>
          <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
            <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("settings.cashbookSupplier")}</legend>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm">
                {t("settings.cashbookSupplierName")}
                <input value={cashbook.supplier_name} onChange={(e) => setCashbook({ ...cashbook, supplier_name: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("settings.cashbookSupplierTax")}
                <input value={cashbook.supplier_tax_number} onChange={(e) => setCashbook({ ...cashbook, supplier_tax_number: e.target.value })} placeholder="12345678-2-42" className={inputCls} />
              </label>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <label className="block text-sm">
                {t("settings.cashbookZip")}
                <input value={cashbook.supplier_zip} onChange={(e) => setCashbook({ ...cashbook, supplier_zip: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("settings.cashbookCity")}
                <input value={cashbook.supplier_city} onChange={(e) => setCashbook({ ...cashbook, supplier_city: e.target.value })} className={inputCls} />
              </label>
              <label className="block text-sm">
                {t("settings.cashbookStreet")}
                <input value={cashbook.supplier_street} onChange={(e) => setCashbook({ ...cashbook, supplier_street: e.target.value })} className={inputCls} />
              </label>
            </div>
          </fieldset>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block text-sm">
              {t("settings.cashbookLedgerCash")}
              <input value={cashbook.ledger_cash} onChange={(e) => setCashbook({ ...cashbook, ledger_cash: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.cashbookLedgerBank")}
              <input value={cashbook.ledger_bank} onChange={(e) => setCashbook({ ...cashbook, ledger_bank: e.target.value })} className={inputCls} />
            </label>
          </div>
          {cashbookMsg && <p className="whitespace-pre-wrap text-sm text-slate-600">{cashbookMsg}</p>}
          <div className="flex gap-2">
            <button disabled={cashbookBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              {cashbookBusy ? t("common.saving") : t("common.save")}
            </button>
            <button type="button" onClick={testCashbook} disabled={cashbookBusy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">
              {t("settings.cashbookTest")}
            </button>
          </div>
        </form>

        {/* Ügyfél-támogatás tudásbázis (QR-oldal AI chat) */}
        <form
          onSubmit={saveKnowledgeBase}
          className={cardCls("support", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("settings.kbTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.kbHint")}</p>
          <label className="flex items-center gap-2 text-sm font-medium">
            <input
              type="checkbox"
              checked={autoKb}
              onChange={(e) => setAutoKb(e.target.checked)}
              className="h-4 w-4"
            />
            {t("settings.kbAuto")}
          </label>
          <p className="text-xs text-slate-500">{t("settings.kbAutoHint")}</p>
          <textarea
            value={knowledgeBase}
            onChange={(e) => setKnowledgeBase(e.target.value)}
            rows={10}
            placeholder={t("settings.kbPlaceholder")}
            className={`${inputCls} font-mono text-xs`}
          />
          <button disabled={kbBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
            {kbBusy ? t("common.saving") : t("common.save")}
          </button>
        </form>

        {/* Munkaidő-szabályok (117. kör) */}
        <form
          onSubmit={saveWorkRules}
          className={cardCls("workrules", "space-y-4 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("settings.wrTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.wrHint")}</p>

          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
            <div className="mb-1 font-semibold text-slate-700">{t("settings.wrLawTitle")}</div>
            {wrLaw ? (
              <>
                <div>
                  {t("settings.wrLawValid", { date: String(wrLaw.law.valid_from ?? "") })}
                  {wrLaw.law_override_count > 0 && <span className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-amber-800">{t("settings.wrLawOverride", { n: wrLaw.law_override_count })}</span>}
                </div>
                <div className="mt-1 grid grid-cols-2 gap-x-4 gap-y-0.5 sm:grid-cols-3">
                  <span>{t("settings.wrLawBreak")}: 6 ó → 20 p, 9 ó → +25 p</span>
                  <span>{t("settings.wrLawSunday")}: {String(wrLaw.law.sunday_pct)}%</span>
                  <span>{t("settings.wrLawHoliday")}: {String(wrLaw.law.holiday_pct)}%</span>
                  <span>{t("settings.wrLawOvertime")}: {String(wrLaw.law.overtime_pct)}% / {String(wrLaw.law.overtime_restday_pct)}%</span>
                  <span>{t("settings.wrLawShift")}: {String(wrLaw.law.shift_pct)}% · {t("settings.wrLawNight")}: {String(wrLaw.law.night_pct)}%</span>
                  <span>{t("settings.wrLawSick")}: {String(wrLaw.law.sick_leave_days)} {t("settings.wrLawDays")} · {String(wrLaw.law.sick_leave_pct)}%</span>
                </div>
                <div className="mt-1 text-slate-500">{String(wrLaw.law.source ?? "")}</div>
              </>
            ) : (
              <span>…</span>
            )}
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <span className="text-sm font-medium text-slate-700">{t("settings.wrBreak")}</span>
              <div className="mt-1 flex flex-wrap items-center gap-2 text-sm">
                <input type="number" min={0} max={240} value={wr.break_minutes} onChange={(e) => setWr({ ...wr, break_minutes: e.target.value })} placeholder="30" className="w-20 rounded-lg border border-slate-300 px-2 py-1.5" />
                <span>{t("emp.breakRuleMinutes")}</span>
                <input type="number" min={1} max={12} value={wr.break_per_hours} onChange={(e) => setWr({ ...wr, break_per_hours: e.target.value })} placeholder="4" className="w-16 rounded-lg border border-slate-300 px-2 py-1.5" />
                <span>{t("emp.breakRulePerHours")}</span>
              </div>
              <label className="mt-2 flex items-center gap-2 text-sm">
                <input type="checkbox" checked={wr.break_paid} onChange={(e) => setWr({ ...wr, break_paid: e.target.checked })} className="h-4 w-4" />
                {t("settings.wrBreakPaid")}
              </label>
              <span className="mt-1 block text-xs text-slate-500">{t("settings.wrBreakHint")}</span>
            </div>
            <div className="space-y-2">
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={wr.sunday_bonus_default} onChange={(e) => setWr({ ...wr, sunday_bonus_default: e.target.checked })} className="h-4 w-4" />
                {t("settings.wrSundayDefault")}
              </label>
              <span className="block text-xs text-slate-500">{t("settings.wrSundayHint")}</span>
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={wr.group_by_site} onChange={(e) => setWr({ ...wr, group_by_site: e.target.checked })} className="h-4 w-4" />
                {t("settings.wrGroupBySite")}
              </label>
              <div className="pt-2 text-sm">
                <span className="block font-medium">{t("settings.wrDefaultHours")}</span>
                <div className="mt-1 flex items-center gap-2">
                  <input type="time" value={wr.default_work_start} onChange={(e) => setWr({ ...wr, default_work_start: e.target.value })} className="rounded-lg border border-slate-300 px-2 py-1 text-sm" />
                  <span className="text-slate-400">–</span>
                  <input type="time" value={wr.default_work_end} onChange={(e) => setWr({ ...wr, default_work_end: e.target.value })} className="rounded-lg border border-slate-300 px-2 py-1 text-sm" />
                </div>
                <span className="mt-1 block text-xs text-slate-500">{t("settings.wrDefaultHoursHint")}</span>
              </div>
              <label className="flex items-center gap-2 pt-2 text-sm">
                <input type="checkbox" checked={wr.kiosk_signature} onChange={(e) => setWr({ ...wr, kiosk_signature: e.target.checked })} className="h-4 w-4" />
                {t("settings.wrKioskSignature")}
              </label>
              <span className="block text-xs text-slate-500">{t("settings.wrKioskSignatureHint")}</span>
              {(!lic || lic.modules === null || lic.modules.includes("clock_location")) && (
                <div className="mt-3 rounded-xl border border-indigo-100 bg-indigo-50/40 p-3 text-sm">
                  <span className="block font-medium">📍 {t("settings.wrClockGeoTitle")}</span>
                  <span className="block text-xs text-slate-500">{t("settings.wrClockGeoHint")}</span>
                  <div className="mt-2 flex flex-wrap items-center gap-3">
                    <select value={wr.clock_location} onChange={(e) => setWr({ ...wr, clock_location: e.target.value as "off" | "optional" | "required" })} className="rounded-lg border border-slate-300 px-2 py-1 text-sm">
                      {(["off", "optional", "required"] as const).map((m) => <option key={m} value={m}>{t(`settings.wrClockGeoModes.${m}`)}</option>)}
                    </select>
                    <label className="flex items-center gap-1 text-sm">
                      {t("settings.wrClockRadius")}
                      <input type="number" min={50} max={5000} step={50} value={wr.clock_radius_m} onChange={(e) => setWr({ ...wr, clock_radius_m: e.target.value })} className="w-20 rounded-lg border border-slate-300 px-2 py-1 text-sm" /> m
                    </label>
                  </div>
                  <label className="mt-2 flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={wr.phone_clock} onChange={(e) => setWr({ ...wr, phone_clock: e.target.checked })} className="h-4 w-4" />
                    {t("settings.wrPhoneClock")}
                  </label>
                  <span className="block text-xs text-slate-500">{t("settings.wrPhoneClockHint")}</span>
                  <div className="mt-2">
                    <span className="block text-xs font-medium">{t("settings.wrClockSites")}</span>
                    {wr.clock_sites.map((s, i) => (
                      <div key={i} className="mt-1 grid grid-cols-12 gap-1">
                        <input value={s.name} placeholder={t("settings.wrClockSiteName")} onChange={(e) => setWr({ ...wr, clock_sites: wr.clock_sites.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)) })} className="col-span-3 rounded-lg border border-slate-300 px-2 py-1 text-xs" />
                        <input value={s.address} placeholder={t("settings.wrClockSiteAddress")} onChange={(e) => setWr({ ...wr, clock_sites: wr.clock_sites.map((x, j) => (j === i ? { ...x, address: e.target.value } : x)) })} className="col-span-5 rounded-lg border border-slate-300 px-2 py-1 text-xs" />
                        <input value={s.lat} placeholder={t("settings.wrClockSiteLat")} onChange={(e) => setWr({ ...wr, clock_sites: wr.clock_sites.map((x, j) => (j === i ? { ...x, lat: e.target.value } : x)) })} className="col-span-2 rounded-lg border border-slate-300 px-2 py-1 font-mono text-xs" />
                        <input value={s.lng} placeholder={t("settings.wrClockSiteLng")} onChange={(e) => setWr({ ...wr, clock_sites: wr.clock_sites.map((x, j) => (j === i ? { ...x, lng: e.target.value } : x)) })} className="col-span-1 rounded-lg border border-slate-300 px-2 py-1 font-mono text-xs" />
                        <button type="button" aria-label="Törlés" onClick={() => setWr({ ...wr, clock_sites: wr.clock_sites.filter((_, j) => j !== i) })} className="col-span-1 rounded-lg text-slate-400 hover:bg-red-50 hover:text-red-600">✕</button>
                      </div>
                    ))}
                    <button type="button" onClick={() => setWr({ ...wr, clock_sites: [...wr.clock_sites, { name: "", address: "", lat: "", lng: "" }] })} className="mt-1 rounded-lg border border-dashed border-indigo-300 px-2 py-1 text-xs text-indigo-700 hover:bg-indigo-50">+ {t("settings.wrClockSiteAdd")}</button>
                    <span className="mt-1 block text-xs text-slate-500">{t("settings.wrClockSitesHint")}</span>
                  </div>
                  <span className="mt-2 block text-xs text-amber-700">{t("settings.wrClockGeoLegal")}</span>
                </div>
              )}
              <div className="mt-3 rounded-xl border border-sky-100 bg-sky-50/40 p-3 text-sm">
                <label className="flex items-center gap-2 font-medium">
                  <input type="checkbox" checked={wr.shift_reminders} onChange={(e) => setWr({ ...wr, shift_reminders: e.target.checked })} className="h-4 w-4" />
                  ⏰ {t("settings.wrShiftRemTitle")}
                </label>
                <span className="block text-xs text-slate-500">{t("settings.wrShiftRemHint")}</span>
                <label className="mt-2 flex items-center gap-2 text-sm">
                  {t("settings.wrShiftRemMinutes")}
                  <input type="number" min={1} max={120} value={wr.shift_reminder_minutes} onChange={(e) => setWr({ ...wr, shift_reminder_minutes: e.target.value })} className="w-20 rounded-lg border border-slate-300 px-2 py-1 text-sm" />
                </label>
                <label className="mt-2 block text-xs">
                  {t("settings.wrShiftRemStart")}
                  <textarea rows={2} value={wr.shift_reminder_start_text} placeholder={t("settings.wrShiftRemStartDefault")} onChange={(e) => setWr({ ...wr, shift_reminder_start_text: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1 text-xs" />
                </label>
                <label className="mt-2 block text-xs">
                  {t("settings.wrShiftRemEnd")}
                  <textarea rows={2} value={wr.shift_reminder_end_text} placeholder={t("settings.wrShiftRemEndDefault")} onChange={(e) => setWr({ ...wr, shift_reminder_end_text: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1 text-xs" />
                </label>
                <span className="mt-1 block text-[11px] text-slate-500">{t("settings.wrShiftRemVars")}</span>
              </div>
            </div>
          </div>

          <div>
            <span className="text-sm font-medium text-slate-700">{t("settings.wrCodes")}</span>
            <span className="ml-2 text-xs text-slate-500">{t("settings.wrCodesHint")}</span>
            <table className="mt-2 w-full text-sm">
              <thead className="text-left text-xs text-slate-500">
                <tr><th className="py-1">{t("settings.wrCodeType")}</th><th>{t("settings.wrCodeCode")}</th><th>{t("settings.wrCodePaid")}</th><th>{t("settings.wrCodeHours")}</th></tr>
              </thead>
              <tbody>
                {(["annual", "sick", "other", "unpaid"] as const).map((k) => (
                  <tr key={k} className="border-t border-slate-100">
                    <td className="py-1.5">{t(`settings.wrCode_${k}`)}</td>
                    <td><input value={wr.absence_codes[k]?.code ?? ""} onChange={(e) => setAbs(k, { code: e.target.value.toUpperCase().slice(0, 8) })} className="w-20 rounded-lg border border-slate-300 px-2 py-1" /></td>
                    <td><input type="checkbox" checked={wr.absence_codes[k]?.paid ?? false} onChange={(e) => setAbs(k, { paid: e.target.checked })} className="h-4 w-4" /></td>
                    <td><input type="checkbox" checked={wr.absence_codes[k]?.hours ?? false} onChange={(e) => setAbs(k, { hours: e.target.checked })} className="h-4 w-4" /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Bérprogram jogcím-kódok (139. kör) */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
            <p className="text-sm font-medium">🧾 {t("settings.wrPaycodes")}</p>
            <p className="mb-2 text-xs text-slate-500">{t("settings.wrPaycodesHint")}</p>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase text-slate-500">
                    <th className="py-1 pr-2">{t("settings.wrPaycodeName")}</th>
                    <th className="py-1 pr-2">{t("settings.wrPaycodeDefault")}</th>
                    <th className="py-1">{t("settings.wrPaycodeCode")}</th>
                  </tr>
                </thead>
                <tbody>
                  {paycodeDefs.map((d) => (
                    <tr key={d.key} className="border-t border-slate-200">
                      <td className="py-1 pr-2">{d.name} <span className="text-xs text-slate-400">({d.unit})</span></td>
                      <td className="py-1 pr-2 font-mono text-xs text-slate-500">{d.code}</td>
                      <td className="py-1">
                        <input value={wr.paycodes[d.key] ?? ""} placeholder={d.code} onChange={(e) => setWr((w) => ({ ...w, paycodes: { ...w.paycodes, [d.key]: e.target.value.slice(0, 16) } }))} className="w-32 rounded-lg border border-slate-300 px-2 py-1 font-mono" />
                      </td>
                    </tr>
                  ))}
                  {Object.entries(wr.absence_codes).map(([k, cfg]) => (
                    <tr key={`abs_${k}`} className="border-t border-slate-200">
                      <td className="py-1 pr-2">{t("settings.wrPaycodeAbsence", { code: cfg.code })} <span className="text-xs text-slate-400">(nap)</span></td>
                      <td className="py-1 pr-2 font-mono text-xs text-slate-500">{cfg.code}</td>
                      <td className="py-1">
                        <input value={wr.paycodes[`abs_${cfg.code}`] ?? ""} placeholder={cfg.code} onChange={(e) => setWr((w) => ({ ...w, paycodes: { ...w.paycodes, [`abs_${cfg.code}`]: e.target.value.slice(0, 16) } }))} className="w-32 rounded-lg border border-slate-300 px-2 py-1 font-mono" />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <button disabled={wrBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
            {wrBusy ? t("common.saving") : t("common.save")}
          </button>
        </form>

        {/* Email értesítések */}
        <form
          onSubmit={saveEmail}
          className={cardCls("email", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("settings.emailTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.emailHint")}</p>
          <label className="flex items-center gap-2 text-sm font-medium">
            <input
              type="checkbox"
              checked={email.enabled}
              onChange={(e) => setEmail({ ...email, enabled: e.target.checked })}
              className="h-4 w-4"
            />
            {t("settings.emailEnabled")}
          </label>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <label className="col-span-2 block text-sm">
              {t("settings.smtpHost")}
              <input
                value={email.host}
                onChange={(e) => setEmail({ ...email, host: e.target.value })}
                placeholder={t("settings.smtpHostPlaceholder")}
                className={inputCls}
              />
            </label>
            <label className="block text-sm">
              {t("settings.port")}
              <input
                type="number"
                value={email.port}
                onChange={(e) => setEmail({ ...email, port: Number(e.target.value) })}
                className={inputCls}
              />
            </label>
          </div>
          <label className="block text-sm">
            {t("settings.username")}
            <input
              value={email.username}
              onChange={(e) => setEmail({ ...email, username: e.target.value })}
              placeholder={t("settings.usernamePlaceholder")}
              className={inputCls}
            />
          </label>
          <label className="block text-sm">
            {t("settings.passwordLabel")}{" "}
            {hasPassword && <span className="text-slate-400">{t("settings.passwordSaved")}</span>}
            <input
              type="password"
              value={email.password}
              onChange={(e) => setEmail({ ...email, password: e.target.value })}
              placeholder={hasPassword ? "••••••••" : t("settings.passwordPlaceholder")}
              className={inputCls}
            />
          </label>
          <label className="block text-sm">
            {t("settings.fromAddress")}
            <input
              type="email"
              value={email.from_address}
              onChange={(e) => setEmail({ ...email, from_address: e.target.value })}
              placeholder={t("settings.usernamePlaceholder")}
              className={inputCls}
            />
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={email.use_tls}
              onChange={(e) => setEmail({ ...email, use_tls: e.target.checked })}
              className="h-4 w-4"
            />
            {t("settings.tls")}
          </label>
          <p className="text-xs text-slate-400">{t("settings.gmailHint")}</p>
          {emailMsg && (
            <p className={`text-sm ${emailMsg.startsWith("✓") ? "text-emerald-600" : "text-red-600"}`}>
              {emailMsg}
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button
              disabled={busy}
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              {t("common.save")}
            </button>
            <input
              type="email"
              value={testTo}
              onChange={(e) => setTestTo(e.target.value)}
              placeholder={t("settings.testRecipient")}
              className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <button
              type="button"
              onClick={sendTest}
              disabled={busy || !testTo}
              className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50"
            >
              {t("settings.sendTest")}
            </button>
          </div>
        </form>

        {/* E-mail sablonok (automatizálásokhoz) */}
        <div className={cardCls("email", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <div className="flex items-center">
            <h2 className="font-semibold">{t("settings.tplTitle")}</h2>
            <button
              type="button"
              onClick={() => { setTplMsg(null); setTplForm({ id: "", name: "", subject: "", body: "" }); }}
              className="ml-auto rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700"
            >
              {t("settings.tplNew")}
            </button>
          </div>
          <p className="text-xs text-slate-500">{t("settings.tplHint")}</p>
          {templates.length === 0 ? (
            <p className="text-sm text-slate-400">{t("settings.tplEmpty")}</p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {templates.map((tpl) => (
                <li key={tpl.id} className="flex items-center gap-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium">{tpl.name}</div>
                    <div className="truncate text-xs text-slate-400">{tpl.subject}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => { setTplMsg(null); setTplForm({ ...tpl }); }}
                    title={t("common.edit")}
                    className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                  >
                    ✏️
                  </button>
                  <button
                    type="button"
                    onClick={() => deleteTemplate(tpl)}
                    title={t("common.delete")}
                    className="rounded border border-red-200 px-2 py-1 text-sm leading-none text-red-600 hover:bg-red-50"
                  >
                    🗑
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Skillek */}
        <div className={cardCls("skills", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold">{t("settings.skillsTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.skillsHint")}</p>
          <form onSubmit={addSkill} className="flex gap-2">
            <input
              value={newSkill}
              onChange={(e) => setNewSkill(e.target.value)}
              placeholder={t("settings.newSkillPlaceholder")}
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <button className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700">
              {t("settings.addSkill")}
            </button>
          </form>
          {skillMsg && <p className="text-sm text-red-600">{skillMsg}</p>}
          {skills.length === 0 ? (
            <p className="text-sm text-slate-400">{t("settings.noSkills")}</p>
          ) : (
            <ul className="flex flex-wrap gap-2">
              {skills.map((s) => (
                <li
                  key={s.id}
                  className="flex items-center gap-1 rounded-full bg-indigo-50 py-1 pl-3 pr-1 text-sm text-indigo-800"
                >
                  {s.name}
                  <button
                    onClick={() => removeSkill(s)}
                    className="rounded-full px-1.5 text-indigo-400 hover:bg-indigo-100 hover:text-red-600"
                    title={t("common.delete")}
                  >
                    ✕
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* AI integráció */}
        <div className={cardCls("ai", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold">{t("settings.aiTitle")}</h2>
          <p className="text-xs text-slate-500">{t("settings.aiHint")}</p>

          <div className="flex flex-wrap gap-4 text-sm">
            {([
              ["none", t("settings.aiNone")],
              ["anthropic", "Anthropic (Claude)"],
              ["gemini", "Google Gemini"],
            ] as const).map(([value, label]) => (
              <label key={value} className="flex items-center gap-2">
                <input
                  type="radio"
                  name="ai-provider"
                  checked={ai.active_provider === value}
                  onChange={() => setAi({ ...ai, active_provider: value })}
                  className="h-4 w-4"
                />
                <span className={ai.active_provider === value ? "font-medium" : ""}>{label}</span>
              </label>
            ))}
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            {/* Anthropic */}
            <div className="space-y-2 rounded-xl border border-slate-200 p-4">
              <h3 className="text-sm font-semibold">Anthropic Claude</h3>
              <label className="block text-sm">
                {t("settings.apiKey")}{" "}
                {aiHasKeys.anthropic && <span className="text-slate-400">{t("settings.keySaved")}</span>}
                <input
                  type="password"
                  value={ai.anthropic_key}
                  onChange={(e) => setAi({ ...ai, anthropic_key: e.target.value })}
                  placeholder={aiHasKeys.anthropic ? "••••••••" : "sk-ant-…"}
                  className={inputCls}
                />
              </label>
              <label className="block text-sm">
                {t("settings.model")}
                <select
                  value={anthroCustom || !anthroKnown ? "__custom__" : ai.anthropic_model}
                  onChange={(e) => {
                    if (e.target.value === "__custom__") {
                      setAnthroCustom(true);
                    } else {
                      setAnthroCustom(false);
                      setAi({ ...ai, anthropic_model: e.target.value });
                    }
                  }}
                  className={inputCls}
                >
                  {ANTHROPIC_MODELS.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}{m.tagKey ? ` — ${t(m.tagKey)}` : ""}
                    </option>
                  ))}
                  <option value="__custom__">{t("settings.modelCustom")}</option>
                </select>
              </label>
              {(anthroCustom || !anthroKnown) && (
                <input
                  value={ai.anthropic_model}
                  onChange={(e) => setAi({ ...ai, anthropic_model: e.target.value })}
                  placeholder="claude-…"
                  className={inputCls}
                />
              )}
              <button
                type="button"
                onClick={() => testAi("anthropic")}
                disabled={aiBusy || !aiHasKeys.anthropic}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-40"
              >
                {t("settings.testConnection")}
              </button>
              <p className="text-xs text-slate-400">{t("settings.anthropicKeyHint")}</p>
            </div>

            {/* Gemini */}
            <div className="space-y-2 rounded-xl border border-slate-200 p-4">
              <h3 className="text-sm font-semibold">Google Gemini</h3>
              <label className="block text-sm">
                {t("settings.apiKey")}{" "}
                {aiHasKeys.gemini && <span className="text-slate-400">{t("settings.keySaved")}</span>}
                <input
                  type="password"
                  value={ai.gemini_key}
                  onChange={(e) => setAi({ ...ai, gemini_key: e.target.value })}
                  placeholder={aiHasKeys.gemini ? "••••••••" : "AIza…"}
                  className={inputCls}
                />
              </label>
              <label className="block text-sm">
                {t("settings.model")}
                <input
                  value={ai.gemini_model}
                  onChange={(e) => setAi({ ...ai, gemini_model: e.target.value })}
                  className={inputCls}
                />
              </label>
              <button
                type="button"
                onClick={() => testAi("gemini")}
                disabled={aiBusy || !aiHasKeys.gemini}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-40"
              >
                {t("settings.testConnection")}
              </button>
              <p className="text-xs text-slate-400">{t("settings.geminiKeyHint")}</p>
            </div>
          </div>

          {/* Kiosztási prompt — szerkeszthető */}
          <div className="rounded-xl border border-slate-200 p-4">
            <div className="mb-1 flex items-center justify-between">
              <h3 className="text-sm font-semibold">
                {t("settings.promptTitle")}{" "}
                <span
                  className={`ml-1 rounded px-1.5 py-0.5 text-xs font-normal ${
                    promptIsCustom ? "bg-violet-100 text-violet-700" : "bg-slate-100 text-slate-500"
                  }`}
                >
                  {promptIsCustom ? t("settings.promptCustom") : t("settings.promptDefault")}
                </span>
              </h3>
              <button
                type="button"
                onClick={() => setAssignPrompt(defaultPrompt)}
                className="text-xs text-slate-500 hover:text-indigo-600"
              >
                {t("settings.promptReset")}
              </button>
            </div>
            <p className="mb-2 text-xs text-slate-500">{t("settings.promptHint")}</p>
            <textarea
              value={assignPrompt}
              onChange={(e) => setAssignPrompt(e.target.value)}
              rows={8}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
            />
          </div>

          {aiMsg && (
            <p className={`text-sm ${aiMsg.startsWith("✓") ? "text-emerald-600" : "text-red-600"}`}>
              {aiMsg}
            </p>
          )}
          <button
            type="button"
            onClick={saveAi}
            disabled={aiBusy}
            className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            {t("settings.saveAi")}
          </button>
        </div>

        {/* Értesítések (csak admin) */}
        <form
          onSubmit={saveNotifications}
          className={cardCls("notifications", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}
        >
          <h2 className="font-semibold">{t("notif.title")}</h2>
          <p className="text-xs text-slate-500">{t("notif.hint")}</p>
          <label className="block text-sm">
            {t("notif.recipients")}
            <input
              value={notif.recipients}
              onChange={(e) => setNotif({ ...notif, recipients: e.target.value })}
              placeholder="pl. vezeto@ceg.hu, uzletkoto@ceg.hu"
              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
            />
          </label>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={notif.daily_enabled} onChange={(e) => setNotif({ ...notif, daily_enabled: e.target.checked })} className="h-4 w-4" />
              {t("notif.daily")}
            </label>
            <label className="flex items-center gap-2" title={t("notif.dailyTelegramHint")}>
              <input type="checkbox" checked={notif.daily_telegram} onChange={(e) => setNotif({ ...notif, daily_telegram: e.target.checked })} className="h-4 w-4" />
              {t("notif.dailyTelegram")}
            </label>
            <label className="flex items-center gap-2">
              {t("notif.hour")}
              <input type="number" min={0} max={23} value={notif.send_hour} onChange={(e) => setNotif({ ...notif, send_hour: e.target.value })} className="w-16 rounded-lg border border-slate-300 px-2 py-1" />
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={notif.weekly_backup} onChange={(e) => setNotif({ ...notif, weekly_backup: e.target.checked })} className="h-4 w-4" />
              {t("notif.weeklyBackup")}
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={notif.auto_receipt} onChange={(e) => setNotif({ ...notif, auto_receipt: e.target.checked })} className="h-4 w-4" />
              {t("notif.autoReceipt")}
            </label>
            <label className="flex items-center gap-2" title={t("notif.taskCarryOverHint")}>
              <input type="checkbox" checked={notif.task_carry_over} onChange={(e) => setNotif({ ...notif, task_carry_over: e.target.checked })} className="h-4 w-4" />
              ↻ {t("notif.taskCarryOver")}
            </label>
          </div>
          {/* 128. kör: heti vezetői digest + számla-emlékeztető lépcső */}
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={notif.weekly_digest} onChange={(e) => setNotif({ ...notif, weekly_digest: e.target.checked })} className="h-4 w-4" />
              {t("notif.weeklyDigest")}
            </label>
            <label className="flex items-center gap-2">
              {t("notif.weeklyDay")}
              <select value={notif.weekly_day} onChange={(e) => setNotif({ ...notif, weekly_day: e.target.value })} className="rounded-lg border border-slate-300 px-2 py-1">
                {["0", "1", "2", "3", "4", "5", "6"].map((d) => <option key={d} value={d}>{t(`contracts.weekday.${d}`)}</option>)}
              </select>
            </label>
            <span className="block w-full text-xs text-indigo-700">{t("notif.weeklyDigestHint")}</span>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={notif.reminders_enabled} onChange={(e) => setNotif({ ...notif, reminders_enabled: e.target.checked })} className="h-4 w-4" />
              {t("notif.reminders")}
            </label>
            <label className="flex items-center gap-2">
              {t("notif.reminderDays")}
              <input value={notif.reminder_days} onChange={(e) => setNotif({ ...notif, reminder_days: e.target.value })} placeholder="3,7,14" className="w-28 rounded-lg border border-slate-300 px-2 py-1 font-mono text-xs" />
            </label>
            <span className="block w-full text-xs text-indigo-700">{t("notif.remindersHint")}</span>
          </div>
          {notifMsg && <p className="text-sm text-slate-600">{notifMsg}</p>}
          {/* WhatsApp bekötés (Meta Cloud API) — belső kommunikáció + dolgozói push */}
          <fieldset className="rounded-xl border border-emerald-200 bg-emerald-50 p-3">
            <legend className="px-1 text-xs font-semibold uppercase text-emerald-700">💬 {t("notif.waTitle")}</legend>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={notif.wa_enabled} onChange={(e) => setNotif({ ...notif, wa_enabled: e.target.checked })} className="h-4 w-4" />
              {t("notif.waEnabled")}
            </label>
            <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm">
                {t("notif.waToken")} {notif.wa_token_set && <span className="text-xs text-emerald-600">({t("notif.tokenSet")})</span>}
                <input type="password" value={notif.wa_token} onChange={(e) => setNotif({ ...notif, wa_token: e.target.value })} placeholder={notif.wa_token_set ? "••••••••" : "EAAG…"} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs" />
                <span className="mt-0.5 block text-xs text-slate-400">{t("notif.tokenHint")}</span>
              </label>
              <label className="block text-sm">
                {t("notif.waPhoneId")}
                <input value={notif.wa_phone_id} onChange={(e) => setNotif({ ...notif, wa_phone_id: e.target.value })} placeholder="1234567890" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs" />
              </label>
              <label className="block text-sm sm:col-span-2">
                {t("notif.waRecipients")}
                <input value={notif.wa_recipients} onChange={(e) => setNotif({ ...notif, wa_recipients: e.target.value })} placeholder="36301234567, 36209876543" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
            </div>
            <p className="mt-1 text-xs text-emerald-700">{t("notif.waHint")}</p>
          </fieldset>

          {/* Telegram bekötés (Bot API) */}
          <fieldset className="rounded-xl border border-sky-200 bg-sky-50 p-3">
            <legend className="px-1 text-xs font-semibold uppercase text-sky-700">✈️ {t("notif.tgTitle")}</legend>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={notif.tg_enabled} onChange={(e) => setNotif({ ...notif, tg_enabled: e.target.checked })} className="h-4 w-4" />
              {t("notif.tgEnabled")}
            </label>
            <div className="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm">
                {t("notif.tgToken")} {notif.tg_token_set && <span className="text-xs text-sky-600">({t("notif.tokenSet")})</span>}
                <input type="password" value={notif.tg_token} onChange={(e) => setNotif({ ...notif, tg_token: e.target.value })} placeholder={notif.tg_token_set ? "••••••••" : "123456:ABC…"} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs" />
                <span className="mt-0.5 block text-xs text-slate-400">{t("notif.tokenHint")}</span>
              </label>
              <label className="block text-sm">
                {t("notif.tgChats")}
                <input value={notif.tg_chat_ids} onChange={(e) => setNotif({ ...notif, tg_chat_ids: e.target.value })} placeholder="-1001234567890, 123456789" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs" />
              </label>
            </div>
            {/* Mely eseményekről küldjön beépített értesítést a csoportba */}
            <div className="mt-3 rounded-lg border border-sky-200 bg-white p-2.5">
              <div className="mb-1.5 text-xs font-semibold text-sky-800">{t("notif.tgEventsTitle")}</div>
              <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
                {["settlement.created", "settlement.signed", "settlement.paid", "ticket.created", "ticket.done",
                  "ticket.sla_warning", "ticket.sla_breached", "worksheet.rated", "order.created", "partner.created", "partner.consumption_drop", "price.indexation_applied", "counter.reported", "stock.low", "stock.expiring", "vending.error", "timeclock.far", "timeclock.left_open", "fleet.offhours_move", "fleet.speeding",
                  "parts.low", "parts.request", "worksheet.quote_ready"].map((ev) => (
                  <label key={ev} className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={notif.tg_events.includes(ev)}
                      onChange={(e) =>
                        setNotif({
                          ...notif,
                          tg_events: e.target.checked
                            ? [...notif.tg_events, ev]
                            : notif.tg_events.filter((x) => x !== ev),
                        })
                      }
                      className="h-4 w-4"
                    />
                    {t(`auto.triggers.${ev.replace(".", "_")}`)}
                  </label>
                ))}
              </div>
              <p className="mt-1.5 text-xs text-slate-400">{t("notif.tgEventsHint")}</p>
            </div>
            <p className="mt-1 text-xs text-sky-700">{t("notif.tgHint")}</p>
          </fieldset>

          <div className="flex flex-wrap gap-2">
            <button disabled={notifBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              {notifBusy ? t("common.saving") : t("common.save")}
            </button>
            <button type="button" onClick={testDigest} disabled={notifBusy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">
              {t("notif.testBtn")}
            </button>
            <button type="button" onClick={testWhatsApp} disabled={notifBusy} className="rounded-lg border border-emerald-300 px-4 py-2 text-sm text-emerald-700 hover:bg-emerald-50 disabled:opacity-50">
              💬 {t("notif.waTestBtn")}
            </button>
            <button type="button" onClick={testTelegram} disabled={notifBusy} className="rounded-lg border border-sky-300 px-4 py-2 text-sm text-sky-700 hover:bg-sky-50 disabled:opacity-50">
              ✈️ {t("notif.tgTestBtn")}
            </button>
          </div>
        </form>

        {/* Munkarend (ünnep-áthelyezések) + Mt.-figyelés */}
        <div className={cardCls("notifications", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold">📅 {t("cal.title")}</h2>
          <p className="text-xs text-slate-500">{t("cal.hint")}</p>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {[thisYear, thisYear + 1].map((y) => (
              <button
                key={y}
                type="button"
                onClick={() => setCalYear(y)}
                className={`rounded-full px-3 py-1 ${calYear === y ? "bg-indigo-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200"}`}
              >
                {y}
              </button>
            ))}
            {cal?.source && (
              <span className="rounded bg-amber-100 px-2 py-0.5 text-xs text-amber-800">
                {cal.source === "ai" ? t("cal.sourceAi") : t("cal.sourceManual")}
              </span>
            )}
          </div>
          {cal && (cal.builtin_rest_days.length > 0 || cal.builtin_worked_saturdays.length > 0) && (
            <p className="text-xs text-slate-400">
              {t("cal.builtin")}: {[...cal.builtin_rest_days, ...cal.builtin_worked_saturdays].join(", ") || "—"}
            </p>
          )}
          <label className="block text-sm">
            {t("cal.restDays")}
            <input value={calRest} onChange={(e) => setCalRest(e.target.value)} placeholder={`${calYear}-01-02, ${calYear}-12-24`} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs" />
          </label>
          <label className="block text-sm">
            {t("cal.workedSaturdays")}
            <input value={calSat} onChange={(e) => setCalSat(e.target.value)} placeholder={`${calYear}-01-10, ${calYear}-12-12`} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs" />
          </label>
          {cal?.mt_last_result && (
            <p className="rounded-xl bg-slate-50 px-3 py-2 text-xs text-slate-600">
              ⚖️ {t("cal.mtLast", { month: cal.mt_last_check ?? "—" })}: {cal.mt_last_result}
            </p>
          )}
          {calMsg && <p className="text-sm text-slate-600">{calMsg}</p>}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={saveCal} disabled={calBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
              {calBusy ? t("common.saving") : t("common.save")}
            </button>
            <button type="button" onClick={refreshCalAi} disabled={calBusy} className="rounded-lg border border-violet-300 px-4 py-2 text-sm text-violet-700 hover:bg-violet-50 disabled:opacity-50">
              ✨ {t("cal.refreshAi")}
            </button>
            <button type="button" onClick={runMtCheck} disabled={calBusy} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100 disabled:opacity-50">
              ⚖️ {t("cal.runMt")}
            </button>
          </div>
        </div>

        {/* 187. kör: integrációk — webhook, API-kulcs (csak admin) */}
        <div className={cardCls("integrations", "")}>
          <IntegrationsCard />
        </div>

        {/* Adatbázis-mentés (csak admin) */}
        <div className={cardCls("data", "space-y-3 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold">{t("backup.title")}</h2>
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3 text-sm">
            <span className="text-slate-600">🧪 {t("onboard.demoSettingsHint")}</span>
            <button
              type="button"
              onClick={async () => {
                try {
                  const r = await api.delete<{ partners: number; assets: number }>("/api/settings/demo-data");
                  toast(t("onboard.demoRemoved", { partners: r.partners, assets: r.assets }), "success");
                } catch (err) { toast(errorMessage(err), "error"); }
              }}
              className="rounded-lg border border-rose-300 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-50"
            >
              {t("onboard.demoRemove")}
            </button>
          </div>
          <p className="text-xs text-slate-500">{t("backup.hint")}</p>
          <button
            type="button"
            onClick={downloadBackup}
            disabled={backupBusy}
            className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
          >
            {backupBusy ? t("common.loading") : t("backup.download")}
          </button>
        </div>

        {/* Veszélyzóna — teljes törlés entitásonként (csak admin) */}
        <div className={cardCls("data", "space-y-3 rounded-2xl border-2 border-red-200 bg-white p-5 shadow-sm")}>
          <h2 className="font-semibold text-red-700">{t("danger.title")}</h2>
          <p className="text-xs text-slate-500">{t("danger.hint")}</p>
          <div className="flex flex-wrap gap-2">
            {(["assets", "products", "partners"] as const).map((entity) => (
              <button
                key={entity}
                type="button"
                onClick={() => wipe(entity)}
                disabled={wipeBusy}
                className="rounded-lg border border-red-300 bg-red-50 px-4 py-2 text-sm font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
              >
                {t(`danger.${entity}`, { count: wipeCounts?.[entity] ?? "…" })}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* E-mail sablon szerkesztő */}
      {tplForm && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4"
        >
          <form onSubmit={saveTemplate} className="relative my-8 w-full max-w-lg space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setTplForm(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">
              {tplForm.id ? t("settings.tplEdit") : t("settings.tplNew")}
            </h2>

            {/* AI-generálás: leírás + esemény → kitölti az alábbi mezőket */}
            <div className="space-y-2 rounded-xl border border-violet-200 bg-violet-50 p-3">
              <div className="text-sm font-medium text-violet-800">✨ {t("settings.tplAiTitle")}</div>
              <textarea
                rows={2}
                value={tplAiDesc}
                onChange={(e) => setTplAiDesc(e.target.value)}
                placeholder={t("settings.tplAiPlaceholder")}
                className={inputCls}
              />
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={tplAiTrigger}
                  onChange={(e) => setTplAiTrigger(e.target.value)}
                  className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                >
                  <option value="">{t("settings.tplAiAnyTrigger")}</option>
                  {Object.keys(autoTriggers).map((k) => (
                    <option key={k} value={k}>{t(`auto.triggers.${k.replace(/\./g, "_")}`)}</option>
                  ))}
                </select>
                <button
                  type="button"
                  onClick={generateTemplateAi}
                  disabled={tplAiBusy || tplAiDesc.trim().length < 3}
                  className="rounded-lg bg-violet-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-violet-700 disabled:opacity-50"
                >
                  {tplAiBusy ? t("settings.tplAiBusy") : t("settings.tplAiGenerate")}
                </button>
              </div>
              <p className="text-xs text-violet-700/70">{t("settings.tplAiHint")}</p>
            </div>

            <label className="block text-sm">
              {t("settings.tplName")} *
              <input required value={tplForm.name} onChange={(e) => setTplForm({ ...tplForm, name: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.tplSubject")} *
              <input required value={tplForm.subject} onChange={(e) => setTplForm({ ...tplForm, subject: e.target.value })} className={inputCls} />
            </label>
            <label className="block text-sm">
              {t("settings.tplBody")} *
              <textarea required rows={8} value={tplForm.body} onChange={(e) => setTplForm({ ...tplForm, body: e.target.value })} className={inputCls} />
            </label>
            <p className="text-xs text-slate-400">{t("settings.tplVarsHint")}</p>
            {tplMsg && <p className="text-sm text-red-600">{tplMsg}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setTplForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={tplBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{tplBusy ? t("common.saving") : t("common.save")}</button>
            </div>
          </form>
        </div>
      )}
    </AppShell>
  );
}
