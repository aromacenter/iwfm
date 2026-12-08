"use client";

/** Elszámolás: partner (külső raktár) kiválasztása → készlet + feltöltés →
 *  fizikai leltár rögzítése → fogyás/összeg számítás → elszámolás mentése →
 *  „Kiszámlázott” gomb (Billingó). Az elszámoló a bejelentkezett user. */

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import AppShell from "@/components/AppShell";
import IconLegend from "@/components/IconLegend";
import PartnerInfo from "@/components/PartnerInfo";
import PartnerPicker from "@/components/PartnerPicker";
import SearchSelect from "@/components/SearchSelect";
import { FLUSH_EVENT, notifyQueueChanged } from "@/lib/offline";
import SignatureCanvas from "@/components/SignatureCanvas";
import { api, printFile, ApiError, downloadFile, errorMessage } from "@/lib/api";
import { describeAudit } from "@/lib/auditText";
import { COMPANIES, COMPANY_CHIP, COMPANY_SHORT } from "@/lib/companies";
import { useT } from "@/lib/i18n";
import { usePerms } from "@/lib/perms";
import { useUI } from "@/lib/ui";

interface Partner {
  id: string;
  name: string;
  partner_code: string | null;
  placed_machine_count?: number; // 0 = ugyfel (csak eladas/javitas)
  tax_number: string | null;
  contact_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  address_city: string | null;
  is_active: boolean;
}

interface Stock {
  product_id: string;
  product_name: string;
  unit: string;
  quantity: number;
  grams_per_portion: number;
  price_per_portion: number;
  base_price_per_portion: number;
  has_price_override: boolean;
  portions_available: number;
  min_quantity: number | null;
  is_consignment: boolean; // false: nem kávé — darabra megy, nem adagra
}

interface Product {
  id: string;
  name: string;
  code: string | null; // cikkszám — a keresők erre is szűrnek
  category: string | null;
  is_active: boolean;
  purchase_price: number | null;
  price_per_portion: number;
  grams_per_portion: number;
  vat_percent: number;
  unit: string;
  is_consignment: boolean;
}

interface Settlement {
  id: string;
  partner_id: string;
  partner_name: string | null;
  settled_by_name: string;
  invoicing_company: "xp" | "pc" | null;
  payment_method: "cash" | "card" | "transfer" | "cod";
  no_vat: boolean;
  total_net: number;
  total_gross: number;
  invoiced: boolean;
  billingo_status: string | null;
  billingo_document_id?: string | null;
  billingo_document_number?: string | null;
  rounding_adjust?: number | null;
  storno_document_number?: string | null; // 171. kör: sztornó
  storno_original_number?: string | null;
  storno_reason?: string | null;
  storno_at?: string | null;
  storno_by_name?: string | null;
  has_signature: boolean;
  receipt_sent_at: string | null;
  debt_before: number | null;
  paid_amount: number | null;
  previous_at: string | null;
  created_at: string;
  cashbook_status: string | null; // sent | paid_sent | error
  cashbook_sent_at: string | null;
  lines?: SettlementLineRow[] | null;
  machines?: SettlementMachineRow[] | null;
  late_fee_pct?: number | null;
  note?: string | null;
  invoice_emails?: string | null;
  payment_status?: string;
  due_date?: string | null;
  paid_at?: string | null;
}

interface SettlementLineRow {
  product_id: string | null;
  product_name: string;
  previous_qty: number;
  physical_qty: number;
  consumed_qty: number;
  portions: number;
  price_per_portion: number;
  vat_percent: number;
  amount_net: number;
  amount_gross: number;
}

interface SettlementMachineRow {
  asset_id: string | null;
  barcode: string;
  asset_name: string;
  product_name?: string | null;
  prev_counter: number;
  new_counter: number;
  service_portions: number;
  discount_pct: number;
  portions_billed: number;
  price_per_portion: number;
  amount_net: number;
  counters_detail?: { prev: number; new: number; portions: number; name?: string | null }[] | null;
}

interface TimelineEvent {
  at: string;
  kind: "audit" | "stock" | "delivery";
  action: string;
  actor: string | null;
  entity_type: string | null;
  entity_id: string | null;
  detail: Record<string, unknown> | null;
  text: string | null;
}

interface PartnerPrice {
  product_id: string;
  product_name: string;
  base_price_per_portion: number;
  price_per_portion: number | null;
}

interface Order {
  id: string;
  order_no: string;
  partner_label: string | null;
  items: { name: string; quantity: number; unit: string }[];
  note: string | null;
  contact_name: string | null;
  contact_phone: string | null;
  created_at: string;
}

interface LowStock {
  partner_id: string;
  partner_name: string;
  product_id: string;
  product_name: string;
  unit: string;
  quantity: number;
  threshold: number;
}

interface DuePartner {
  phone_visit: boolean;
  partner_id: string;
  partner_code: string | null;
  name: string;
  contact_phone: string | null;
  address: string | null;
  city: string | null;
  last_settlement_at: string | null;
  days_since: number | null;
  stock_products: number;
  avg_daily_kg: number | null;
  days_left: number | null;
  suggested_kg: number | null;
  interval_weeks: number;
  next_due: string | null;
  // 133. kör: telemetria a partner kávégépeiről
  tel_machines?: number;
  tel_drinks_since?: number | null;
  tel_daily_drinks?: number | null;
  tel_days_left?: number | null;
  tel_open_errors?: number;
  tel_offline?: boolean;
  due_reasons?: string[];
}

const PAYMENTS = ["cash", "card", "transfer", "cod"] as const;

interface CtxMachine {
  asset_id: string;
  barcode: string;
  name: string;
  counter_count: number;
  counters: number[] | null;
  counter_names: (string | null)[] | null;
  counter_prices: (number | null)[] | null;
  reported_counters: number[] | null; // a partner által bejelentett állások
  reported_at: string | null;
  reported_by: string | null;
  prev_counter: number;
  last_settled_at: string | null;
  default_product_id: string | null;
  product_name: string | null;
  // Gépcserével leszerelt gép függő elszámolása — a záró állások fixek.
  swapped?: boolean;
  swap_final_counters?: number[] | null;
  swap_final_counter?: number | null;
  swap_counter_pending?: boolean;  // 168. kör: a záró állást a szerviz még nem rögzítette
  swap_at?: string | null;
}

interface DebtItem {
  settlement_id: string;
  created_at: string;
  total_gross: number;
  paid_amount: number;
  remaining: number;
  due_date: string | null;
  invoiced: boolean;
}

interface SettlementContext {
  machines: CtxMachine[];
  debt: number;
  debt_items: DebtItem[];
  active_contracts: number;
  last_visit: string | null;
  single_product_id: string | null;
  open_deliveries: number;
  open_deliveries_net: number;
  open_delivery_items: {
    product_name: string; quantity: number; unit_price: number;
    amount_net: number; amount_gross: number; serial: string;
  }[];
  default_payment_method: "cash" | "card" | "transfer" | "cod" | null;
  payment_terms_days: number | null;
  settlement_weeks: number | null;
  contract_product_id: string | null; // a szerződésben rögzített alap-kávé
  contract_product_name: string | null;
  auto_billing: boolean; // a szerződés szerint mentés után azonnal számláz
  invoice_norma?: number | null; // szerződéses „lefőzhető adag a számlán” opció
  minimum_preview?: {
    mode: "portions" | "kg"; days: number; min_portions?: number; due_portions?: number; below_price?: number | null;
    price_is_fallback?: boolean; conditional_rent?: boolean; contracts?: number; min_kg?: number; due_kg?: number; below_price_kg?: number | null;
  } | null;
}

interface MachineInput {
  newCounter: string;
  newCounters: string[];
  service: string;
}

type ExactPreview = {
  total_net: number;
  total_gross: number;
  rounding_adjust: number | null;
  late_fee_pct: number | null;
  debt_before: number;
  payable: number;
  lines: {
    product_name: string;
    portions: number;
    price_per_portion: number;
    vat_percent: number;
    amount_net: number;
    amount_gross: number;
    is_contract: boolean;
  }[];
};

interface MachinePayload {
  asset_id: string;
  new_counter: number;
  new_counters?: number[];
  service_portions: number;
  discount_pct: number;
  product_id?: string | null;
  price_per_portion?: number | null;
}

interface HandoverPayload {
  product_id: string;
  quantity: number;
  unit_cost?: number | null;
  price?: number | null; // eladási egységár nem-bizományos terméknél
}

// Offline-várólista: hálózati hiba esetén ide kerül az elszámolás, és
// újracsatlakozáskor automatikusan beküldjük.
const QUEUE_KEY = "iwfm-pending-settlements";

interface QueuedSettlement {
  partner_id: string;
  partner_name: string;
  payment_method: (typeof PAYMENTS)[number];
  no_vat?: boolean;
  lines: { product_id: string; physical_qty: number; counter_portions?: number | null; price_per_portion?: number | null }[];
  machines?: MachinePayload[];
  handovers?: HandoverPayload[];
  paid_amount?: number | null;
  note: string | null;
  queued_at: string;
}

function readQueue(): QueuedSettlement[] {
  try {
    return JSON.parse(localStorage.getItem(QUEUE_KEY) ?? "[]") as QueuedSettlement[];
  } catch {
    return [];
  }
}

function writeQueue(items: QueuedSettlement[]) {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(items));
  notifyQueueChanged();
}

export default function ElszamolasPage() {
  const { t, lang } = useT();
  const { toast, confirm, prompt } = useUI();
  const router = useRouter();
  const { can, role } = usePerms();
  const canDelete = can("delete");
  const canPrices = can("products");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [partners, setPartners] = useState<Partner[]>([]);
  const [products, setProducts] = useState<Product[]>([]);
  const [partnerId, setPartnerId] = useState("");
  const [stock, setStock] = useState<Stock[]>([]);
  const [physical, setPhysical] = useState<Record<string, string>>({});
  const [counters, setCounters] = useState<Record<string, string>>({});
  const [payment, setPayment] = useState<(typeof PAYMENTS)[number]>("cash");
  const [note, setNote] = useState("");
  // Eseti fizetési határidő (nap) átutalásnál; üres = szerződés/partner/8 nap.
  const [dueDays, setDueDays] = useState("");
  // GLS-feladás az elszámolás mentése után (utánvétnél a fizetendő az utánvét).
  const [shipGls, setShipGls] = useState(false);
  // A számla címzettjei (vesszővel) — a partner e-mailje az alap, partnerenként átírható (b08956c7)
  const [invoiceEmailsEdit, setInvoiceEmailsEdit] = useState<{ partner: string; value: string } | null>(null);
  const [replenishGls, setReplenishGls] = useState(false); // feltöltés után GLS-feladás (b74d5045)
  const invoiceEmailsValue =
    invoiceEmailsEdit && invoiceEmailsEdit.partner === partnerId
      ? invoiceEmailsEdit.value
      : (partners.find((p) => p.id === partnerId)?.contact_email ?? "");
  // Gép-soros elszámolás: kontextus + gépenkénti beviteli mezők
  const [ctx, setCtx] = useState<SettlementContext | null>(null);
  const [machineInputs, setMachineInputs] = useState<Record<string, MachineInput>>({});
  const [machineProducts, setMachineProducts] = useState<Record<string, string>>({});
  // Kézi egységár-átírás (Ft/adag, nettó) — üresen az automatikus ár érvényes;
  // az átírás a mentéskor audit-naplóba kerül.
  const [machinePrices, setMachinePrices] = useState<Record<string, string>>({});
  const [linePrices, setLinePrices] = useState<Record<string, string>>({});
  const [handovers, setHandovers] = useState<Record<string, { qty: string; cost: string; price?: string }>>({});
  // Készlethiány kg-árának felülírása termékenként (üres = beszerzési ár /
  // adagár kg-egyenértéke).
  const [kgPrices, setKgPrices] = useState<Record<string, string>>({});
  const [exact, setExact] = useState<(ExactPreview & { key: string }) | null>(null);
  const [exactState, setExactState] = useState<"idle" | "loading" | "ok" | "error">("idle");
  const [paidAmount, setPaidAmount] = useState("");
  // Készlet-sor nélküli partnernél is elszámolható: kézzel felvett termék-sorok
  const [extraProducts, setExtraProducts] = useState<string[]>([]);
  const [addProductId, setAddProductId] = useState("");
  const [history, setHistory] = useState<Settlement[]>([]);
  const [infoPartner, setInfoPartner] = useState<string | null>(null);
  const [companyFilter, setCompanyFilter] = useState("");
  // 205. kör (ee2f98ae): előzmény-szűrők — képviselő, dátum, partner-név
  const [histAgent, setHistAgent] = useState("");
  const [histFrom, setHistFrom] = useState("");
  const [histTo, setHistTo] = useState("");
  const [histText, setHistText] = useState("");
  const [histAgents, setHistAgents] = useState<{ user_id: string | null; name: string; count: number }[]>([]);
  useEffect(() => {
    api.get<{ user_id: string | null; name: string; count: number }[]>("/api/settlements/agents").then(setHistAgents).catch(() => {});
  }, []);
  // 205. kör (50096b2c): admin meta-javítás a részletes ablakban
  const [metaFix, setMetaFix] = useState<{ payment: string; settler: string; busy: boolean } | null>(null);
  const [replenish, setReplenish] = useState<{ product_id: string; quantity: string; unit_cost: string; source_warehouse_id: string } | null>(null);
  const [showDebt, setShowDebt] = useState(false);
  // Készlet-visszavét a partnertől raktárba/autóba: null = zárva;
  // product_id "" = TELJES készlet (szerződés-lezárás).
  const [stockReturn, setStockReturn] = useState<{ product_id: string; quantity: string; warehouse_id: string } | null>(null);
  const [srcWarehouses, setSrcWarehouses] = useState<{ id: string; name: string; kind: string; user_id: string | null; is_active: boolean }[]>([]);
  const [meId, setMeId] = useState<string | null>(null);
  // Alapértelmezett forrás: a bejelentkezett képviselő SAJÁT autója, ha van;
  // különben az első autó, végül bármelyik raktár.
  const defaultVanId = useCallback(
    () =>
      srcWarehouses.find((w) => w.kind === "van" && w.user_id === meId)?.id ??
      srcWarehouses.find((w) => w.kind === "van")?.id ??
      srcWarehouses[0]?.id ??
      "",
    [srcWarehouses, meId],
  );
  const [due, setDue] = useState<DuePartner[]>([]);
  const [showDue, setShowDue] = useState(true);
  const [lowStock, setLowStock] = useState<LowStock[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  // Feldolgozatlan QR-s számláló-bejelentések (0df8e8ea): a bejelentés
  // önmagában NEM elszámolás — itt vár a képviselőre, kattintásra betöltődik.
  const [pendingReports, setPendingReports] = useState<{
    id: string; partner_id: string | null; partner_name: string | null;
    asset_name: string | null; barcode: string | null; counters: number[] | null;
    total: number | null; stock_kg: number | null; reporter_name: string | null;
    created_at: string;
  }[]>([]);
  const [signing, setSigning] = useState<Settlement | null>(null);
  // 204. kör: kész elszámolás részletei (tételek, gépek, idővonal: ki mit csinált)
  const [detail, setDetail] = useState<{ s: Settlement; events: TimelineEvent[]; loading: boolean } | null>(null);
  async function openDetail(s: Settlement) {
    setDetail({ s, events: [], loading: true });
    try {
      const [full, tl] = await Promise.all([
        api.get<Settlement>(`/api/settlements/${s.id}`),
        api.get<{ events: TimelineEvent[] }>(`/api/settlements/${s.id}/timeline`),
      ]);
      setDetail({ s: { ...s, ...full }, events: tl.events, loading: false });
    } catch (err) {
      toast(errorMessage(err), "error");
      setDetail(null);
    }
  }
  const [signature, setSignature] = useState<string | null>(null);
  const [signEmail, setSignEmail] = useState("");
  const [signName, setSignName] = useState("");  // az aláíró kötelező neve
  const [prices, setPrices] = useState<PartnerPrice[] | null>(null); // null = modal zárva
  const [priceEdits, setPriceEdits] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingOffline, setPendingOffline] = useState(0);

  const fmt = (dt: string) =>
    new Date(dt).toLocaleString(lang === "hu" ? "hu-HU" : "en-GB", { dateStyle: "short", timeStyle: "short" });
  // Mindenhol egész forint (fa818b11): a régi, tizedes végösszegek is kerekítve látszanak
  const ft = (n: number) => `${Math.round(n).toLocaleString(lang === "hu" ? "hu-HU" : "en-GB")} Ft`;

  // UGYFEL (nincs kihelyezett targyi-eszkoz gepunk): elszamolas nincs -
  // csak azonnali ertekesites es kiszallitas (a mentest a backend is vedi).
  const isCustomer = (() => {
    const p = partners.find((x) => x.id === partnerId);
    return (
      !!p
      && (p.placed_machine_count ?? 0) === 0
      && (ctx?.machines.length ?? 0) === 0
      && stock.length === 0
      && history.every((h) => h.partner_id !== partnerId)
    );
  })();

  useEffect(() => {
    api.get<Partner[]>("/api/partners").then(setPartners).catch(() => {});
    api.get<Product[]>("/api/products").then(setProducts).catch(() => {});
    // Más oldalról (pl. Üzletkötő) érkező partner-előválasztás (?partner=)
    const sp = new URLSearchParams(window.location.search);
    const pid = sp.get("partner");
    if (pid) setPartnerId(pid);
    // 183. kör: Telegram-linkről egy konkrét elszámolás (?settlement=) — a partnere + kiemelés
    const sid = sp.get("settlement");
    if (sid) {
      api.get<{ partner_id: string | null }>(`/api/settlements/${sid}`).then((s) => { if (s.partner_id) setPartnerId(s.partner_id); }).catch(() => {});
    }
  }, []);
  const [highlightId] = useState<string | null>(() => (typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("settlement")));
  useEffect(() => {
    if (!highlightId || history.length === 0) return;
    const el = document.getElementById(`settlement-${highlightId}`);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [highlightId, history]);

  const loadStock = useCallback(() => {
    if (!partnerId) { setStock([]); return; }
    api.get<Stock[]>(`/api/partners/${partnerId}/stock`).then((s) => {
      setStock(s);
      setExtraProducts([]);
      setPhysical(Object.fromEntries(s.map((x) => [x.product_id, ""])));
      setCounters(Object.fromEntries(s.map((x) => [x.product_id, ""])));
      setHandovers(Object.fromEntries(s.map((x) => [x.product_id, { qty: "", cost: "" }])));
    }).catch(() => {});
  }, [partnerId]);

  // Késedelmi felár kikapcsolása erre az elszámolásra (9c7f54e5)
  const [lateFeeWaived, setLateFeeWaived] = useState(false);
  // Kedvezményes elszámolás: a KÁVÉ ÁFA és számla nélkül megy (a nettó a
  // fizetendő), a többi termék bruttó marad — és CSAK készpénzben mehet.
  // (A loadCtx előtt kell állnia: a setter-t az is használja.)
  const [discountAll, setDiscountAll] = useState(false);
  // Bizonylat nyomtatása az elszámolás végén: A4 / 50 mm / 80 mm nyugta / nem (11e969d6)
  const [printChoice, setPrintChoice] = useState<{ id: string; label: string; download?: boolean; docId?: string | null; docNo?: string | null } | null>(null);

  const loadCtx = useCallback(() => {
    setDiscountAll(false);
    setLateFeeWaived(false);
    setMachinePrices({});
    setLinePrices({});
    if (!partnerId) { setCtx(null); setMachineInputs({}); setPaidAmount(""); return; }
    api.get<SettlementContext>(`/api/partners/${partnerId}/settlement-context`).then((c) => {
      setCtx(c);
      // A partner által bejelentett állások ELŐTÖLTVE — a képviselő csak
      // átnézi és menti (a mentés automatikusan számláz is).
      setMachineInputs(Object.fromEntries(c.machines.map((m) => [
        m.asset_id,
        {
          newCounter:
            m.swapped && m.swap_final_counter != null
              ? String(m.swap_final_counter)
              : m.counter_count <= 1 && m.reported_counters?.length
                ? String(m.reported_counters.reduce((a, b) => a + b, 0))
                : "",
          newCounters: Array.from({ length: m.counter_count }, (_, i) =>
            m.swapped && m.swap_final_counters?.[i] != null
              ? String(m.swap_final_counters[i])
              : m.counter_count > 1 && m.reported_counters?.[i] != null
                ? String(m.reported_counters[i])
                : "",
          ),
          service: "",
        },
      ])));
      setMachineProducts(Object.fromEntries(c.machines.map((m) => [
        m.asset_id,
        m.default_product_id ?? c.single_product_id ?? "",
      ])));
      setPaidAmount("");
      // Fizetési mód a szerződésből — itt csak felülírni kell, ha eltér.
      if (c.default_payment_method) setPayment(c.default_payment_method);
      else setPayment("cash");
    }).catch(() => setCtx(null));
  }, [partnerId]);

  // Készlet-sorok + kézzel felvett termékek (0 induló készlettel) — leltár
  // nélküli partnernél is elszámolható.
  const stockRows = useMemo<Stock[]>(() => {
    const extras = extraProducts
      .filter((pid) => !stock.some((s) => s.product_id === pid))
      .map((pid) => {
        const p = products.find((x) => x.id === pid);
        if (!p) return null;
        return {
          product_id: p.id,
          product_name: p.name,
          unit: p.unit || "kg",
          quantity: 0,
          grams_per_portion: p.grams_per_portion,
          price_per_portion: p.price_per_portion,
          base_price_per_portion: p.price_per_portion,
          has_price_override: false,
          portions_available: 0,
          min_quantity: null,
        } as Stock;
      })
      .filter(Boolean) as Stock[];
    return [...stock, ...extras];
  }, [stock, extraProducts, products]);

  // A gépek SZERZŐDÖTT kávéja mindig kapjon sort (0 készlettel is) — így az
  // átadott kávé és a fogyás akkor is rögzíthető, ha a partnernél még nincs
  // készlet-sor; a képviselő bármilyen más kávét is felvehet mellé.
  useEffect(() => {
    if (!ctx) return;
    const machinePids = [
      ...ctx.machines.map((m) => m.default_product_id),
      ctx.contract_product_id, // a szerződésben rögzített alap-kávé is
    ].filter(Boolean) as string[];
    setExtraProducts((xs) => {
      const missing = machinePids.filter(
        (pid) => !xs.includes(pid) && !stock.some((s) => s.product_id === pid),
      );
      return missing.length ? [...xs, ...missing] : xs;
    });
  }, [ctx, stock]);

  // A gépek + a szerződés kávéi — a listában "szerződött kávé" jelölést kapnak.
  const contractedIds = useMemo(
    () =>
      new Set(
        [
          ...(ctx?.machines ?? []).map((m) => m.default_product_id),
          ctx?.contract_product_id ?? null,
        ].filter(Boolean) as string[],
      ),
    [ctx],
  );

  const loadHistory = useCallback(() => {
    const params = new URLSearchParams();
    if (partnerId) params.set("partner_id", partnerId);
    if (companyFilter) params.set("company", companyFilter);
    if (histAgent) params.set("settled_by", histAgent);
    if (histFrom) params.set("date_from", histFrom);
    if (histTo) params.set("date_to", histTo);
    const qs = params.toString();
    api.get<Settlement[]>(`/api/settlements${qs ? `?${qs}` : ""}`).then(setHistory).catch(() => {});
  }, [partnerId, companyFilter, histAgent, histFrom, histTo]);

  // Körút-tervező: város-szűrő + megállók kijelölése → Google Maps útvonal.
  const [dueCity, setDueCity] = useState("");
  const [routeSelected, setRouteSelected] = useState<Set<string>>(new Set());

  const dueCities = useMemo(() => {
    const counts = new Map<string, number>();
    for (const d of due) {
      if (d.city) counts.set(d.city, (counts.get(d.city) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [due]);

  const dueFiltered = useMemo(
    () => (dueCity ? due.filter((d) => d.city === dueCity) : due),
    [due, dueCity],
  );

  function toggleRoute(id: string) {
    setRouteSelected((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else if (next.size < 60) next.add(id);
      else toast(t("route.maxStops"), "error");
      return next;
    });
    setWeekPlan(null);
  }

  async function openRoute() {
    const selected = due.filter((d) => routeSelected.has(d.partner_id) && d.address);
    if (!selected.length) return;
    let addresses = selected.map((d) => d.address as string);
    if (selected.length >= 2) {
      // Hatékonyság: a megállók legrövidebb sorrendjét a szerver számolja
      // (offline koordináta-adatból, 10 megállóig egzakt megoldással).
      try {
        const res = await api.post<{
          stops: { partner_id: string; address: string | null; located: boolean }[];
          total_km: number | null;
          original_km: number | null;
          total_min: number | null;
          used_roads: boolean;
        }>("/api/geo/optimize-route", { partner_ids: selected.map((d) => d.partner_id) });
        addresses = res.stops
          .map((s) => s.address)
          .filter((a): a is string => !!a);
        if (res.total_km !== null && res.original_km !== null) {
          const saved = Math.max(Math.round(res.original_km - res.total_km), 0);
          if (res.used_roads && res.total_min !== null) {
            toast(
              t("route.optimizedRoad", {
                km: res.total_km, min: Math.round(res.total_min), saved,
              }),
              "success",
            );
          } else {
            toast(
              saved > 0
                ? t("route.optimizedSaved", { km: res.total_km, saved })
                : t("route.optimized", { km: res.total_km }),
              "success",
            );
          }
        }
      } catch {
        // koordináta-adat híján az eredeti sorrend megy
      }
    }
    window.open(
      `https://www.google.com/maps/dir/${addresses.map(encodeURIComponent).join("/")}`,
      "_blank",
    );
  }

  type WeekPlan = {
    days: {
      stops: { partner_id: string; name: string; address: string | null; located: boolean }[];
      total_km: number | null;
    }[];
    total_km: number | null;
    used_roads: boolean;
  };
  const [weekPlan, setWeekPlan] = useState<WeekPlan | null>(null);
  const [weekDays, setWeekDays] = useState(3);

  async function planWeek() {
    const selected = due.filter((d) => routeSelected.has(d.partner_id) && d.address);
    if (selected.length < 2) return;
    try {
      const res = await api.post<WeekPlan>("/api/geo/plan-week", {
        partner_ids: selected.map((d) => d.partner_id),
        days: weekDays,
      });
      setWeekPlan(res);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  function openDayRoute(day: WeekPlan["days"][number]) {
    const addresses = day.stops.map((s) => s.address).filter((a): a is string => !!a);
    if (!addresses.length) return;
    window.open(
      `https://www.google.com/maps/dir/${addresses.map(encodeURIComponent).join("/")}`,
      "_blank",
    );
  }

  const loadDue = useCallback(() => {
    api.get<DuePartner[]>("/api/settlements/due?days=30").then(setDue).catch(() => {});
    api.get<LowStock[]>("/api/products/low-stock").then(setLowStock).catch(() => {});
    api.get<Order[]>("/api/orders?status=open").then(setOrders).catch(() => {});
    api.get<typeof pendingReports>("/api/settlements/pending-reports").then(setPendingReports).catch(() => {});
    api
      .get<{ id: string; name: string; kind: string; user_id: string | null; is_active: boolean }[]>("/api/warehouses")
      .then((rows) => setSrcWarehouses(rows.filter((w) => w.is_active)))
      .catch(() => {});
    api.get<{ id: string }>("/api/auth/me").then((u) => setMeId(u.id)).catch(() => {});
  }, []);

  async function setOrderStatus(o: Order, status: "done" | "cancelled") {
    try {
      await api.patch(`/api/orders/${o.id}`, { status });
      toast(t(status === "done" ? "orders.markedDone" : "orders.markedCancelled"), "success");
      loadDue();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  useEffect(loadStock, [loadStock]);
  useEffect(loadCtx, [loadCtx]);
  useEffect(loadHistory, [loadHistory]);
  useEffect(loadDue, [loadDue]);

  // Offline-várólista ürítése betöltéskor és újracsatlakozáskor.
  const flushQueue = useCallback(async () => {
    let queue = readQueue();
    setPendingOffline(queue.length);
    if (queue.length === 0) return;
    let sent = 0;
    while (queue.length > 0) {
      const item = queue[0];
      try {
        await api.post("/api/settlements", {
          partner_id: item.partner_id,
          payment_method: item.payment_method,
          no_vat: item.no_vat ?? false,
          lines: item.lines,
          machines: item.machines ?? [],
          handovers: item.handovers ?? [],
          paid_amount: item.paid_amount ?? null,
          note: item.note,
        });
        sent += 1;
        queue = queue.slice(1);
        writeQueue(queue);
      } catch (err) {
        if (err instanceof ApiError) {
          // a szerver elutasította (pl. törölt partner) — eldobjuk, jelezzük
          toast(t("offline.dropped", { name: item.partner_name, reason: errorMessage(err) }), "error");
          queue = queue.slice(1);
          writeQueue(queue);
        } else {
          break; // még mindig nincs hálózat — később újra
        }
      }
    }
    setPendingOffline(queue.length);
    if (sent > 0) {
      toast(t("offline.flushed", { count: sent }), "success");
      loadStock();
      loadHistory();
      loadDue();
    }
  }, [toast, t, loadStock, loadHistory, loadDue]);

  useEffect(() => {
    flushQueue();
    const onOnline = () => flushQueue();
    window.addEventListener("online", onOnline);
    window.addEventListener(FLUSH_EVENT, onOnline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener(FLUSH_EVENT, onOnline);
    };
  }, [flushQueue]);

  // OFFLINE-előszinkron (841171f6): az esedékes partnerek elszámolási
  // kontextusát és készletét a háttérben lekérjük — a service worker
  // eltárolja, így térerő nélkül is kitölthető az elszámolás a helyszínen
  // (a mentés az offline várólistára kerül, és online-ra érve beküldődik).
  const duePrefetched = useRef(false);
  useEffect(() => {
    if (duePrefetched.current || due.length === 0) return;
    duePrefetched.current = true;
    for (const d of due.slice(0, 25)) {
      fetch(`/api/partners/${d.partner_id}/settlement-context`, { credentials: "include" }).catch(() => {});
      fetch(`/api/partners/${d.partner_id}/stock`, { credentials: "include" }).catch(() => {});
    }
  }, [due]);

  // Gép-soros élő előnézet: lefőzött adag (számláló-különbség) − szerviz,
  // kedvezménnyel árazva; termékenként összegződik a leltár-táblához.
  const machinePreview = useMemo(() => {
    const billedByProduct: Record<string, number> = {};
    const amountByProduct: Record<string, number> = {};
    // A LEFŐZÖTT adag (szerviz-adagokkal együtt) — a kg-fogyás
    // keresztellenőrzés alapja, ahogy a mentésnél is.
    const brewedByProduct: Record<string, number> = {};
    if (!ctx) return { rows: [], billedByProduct, amountByProduct, brewedByProduct };
    const rows = ctx.machines.map((m) => {
      const inp = machineInputs[m.asset_id];
      let newCounter: number | null = null;
      if (m.counter_count > 1) {
        const anyFilled = inp?.newCounters.some((v) => v !== "");
        newCounter = anyFilled
          ? inp.newCounters.reduce((a, v) => a + (Number(v) || 0), 0)
          : null;
      } else if (inp && inp.newCounter !== "") {
        newCounter = Number(inp.newCounter);
      }
      const filled = newCounter !== null && Number.isFinite(newCounter);
      const belowPrev = filled && (newCounter as number) < m.prev_counter;
      let brewed = filled ? Math.max((newCounter as number) - m.prev_counter, 0) : 0;
      const service = Number(inp?.service) || 0;
      let billed = Math.max(brewed - service, 0);
      const pid = machineProducts[m.asset_id] || m.default_product_id || ctx.single_product_id;
      const stockRow = pid ? stockRows.find((x) => x.product_id === pid) : undefined;
      const autoPrice = stockRow
        ? stockRow.price_per_portion
        : (pid ? products.find((x) => x.id === pid)?.price_per_portion ?? null : null);
      const manual = machinePrices[m.asset_id] ?? "";
      // Számlálónkénti bontás (több számlálós gép): előző állás → új állás,
      // számlálónkénti szerződéses árral — "mintha külön gépek lennének".
      // 0 Ft-os szerződéses ár = ÖSSZESÍTŐ (kontroll) számláló: a fogyásba
      // nem számít bele, csak ellenőrzésre való.
      // A kitöltetlen számláló tartaléka a gép ELSŐ (nem kontroll) szerződéses
      // ára — a partner erre szerződött, nem a termék alapárára.
      const contractDefault =
        m.counter_prices?.find((p, i) => p != null && p !== 0 && m.counter_prices?.[i] !== 0) ?? null;
      const detail =
        m.counter_count > 1 && inp
          ? inp.newCounters.map((v, i) => {
              const prev = m.counters?.[i] ?? 0;
              const nv = v === "" ? null : Number(v);
              const diff = nv !== null ? Math.max(nv - prev, 0) : 0;
              const control = m.counter_prices?.[i] === 0;
              const rowPrice = control
                ? 0
                : manual !== ""
                  ? Number(manual)
                  : m.counter_prices?.[i] ?? contractDefault ?? autoPrice;
              return {
                prev, nv, diff, control,
                price: rowPrice,
                amount: !control && rowPrice !== null ? diff * rowPrice : 0,
              };
            })
          : null;
      const hasControl = detail?.some((d) => d.control) ?? false;
      if (hasControl && detail) {
        // az összesítő számláló nem fogyás — a lefőzött adag a többi összege
        brewed = filled
          ? detail.filter((d) => !d.control).reduce((a, d) => a + d.diff, 0)
          : 0;
        billed = Math.max(brewed - service, 0);
      }
      const controlDiff = hasControl && detail
        ? detail.filter((d) => d.control).reduce((a, d) => a + d.diff, 0)
        : null;
      const hasCounterPrices =
        m.counter_count > 1 && (m.counter_prices?.some((p) => p != null) ?? false);
      // 199. kör: egy-számlálós gépnél is a gép szerződéses adagára az alap (a szerver
      // ugyanígy számol) — csak annak híján a készlet-sor / termék ára
      let price = manual !== "" ? Number(manual) : (contractDefault ?? autoPrice);
      let amount = 0;
      if (filled) {
        if (manual !== "") amount = billed * Number(manual);
        else if (hasCounterPrices && detail) {
          const sumDetail = detail.reduce((a, d) => a + d.amount, 0);
          amount = brewed > 0 ? sumDetail * (billed / brewed) : 0;
          price = brewed > 0 ? sumDetail / brewed : price;
        } else if (price !== null) {
          amount = billed * price;
        }
      }
      if (filled && pid) {
        billedByProduct[pid] = (billedByProduct[pid] ?? 0) + billed;
        amountByProduct[pid] = (amountByProduct[pid] ?? 0) + amount;
        brewedByProduct[pid] = (brewedByProduct[pid] ?? 0) + brewed;
      }
      // Kontrollos gépnél az "előző számláló" az ÖSSZESÍTŐ állása, nem a
      // számlálók összege (az duplázna a kijelzésen).
      const controlIdx = m.counter_prices?.findIndex((p) => p === 0) ?? -1;
      const displayPrev =
        controlIdx >= 0 ? m.counters?.[controlIdx] ?? m.prev_counter : m.prev_counter;
      return {
        ...m, filled, newCounter, brewed, billed, price, autoPrice, amount,
        belowPrev, detail, controlDiff, contractDefault, displayPrev,
      };
    });
    return { rows, billedByProduct, amountByProduct, brewedByProduct };
  }, [ctx, machineInputs, machineProducts, machinePrices, stockRows, products]);

  const noVat = discountAll;
  useEffect(() => {
    if (discountAll) setPayment("cash");
  }, [discountAll]);

  // A következő kitöltendő számláló-mezőre ugrás (gomb + Enter a mezőkben).
  function jumpToNextCounter(fromEl?: HTMLElement | null) {
    const els = Array.from(
      document.querySelectorAll<HTMLInputElement>("input[data-counter-input]"),
    );
    if (!els.length) return;
    let start = 0;
    if (fromEl) {
      const i = els.indexOf(fromEl as HTMLInputElement);
      start = i >= 0 ? i + 1 : 0;
    }
    const next = els.slice(start).find((el) => el.value === "") ?? els[start] ?? null;
    if (next) {
      next.focus();
      next.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  // Élő fogyás-előnézet a beírt leltár alapján — a gép-sorok által lefedett
  // termékeknél a számlázott adag/összeg a gépekből jön.
  // ÖSSZEVONT kávékészlet: többféle átadott kávé EGY közös készletként —
  // a leltár/fogyás az elsődleges (gép-termék) soron fut, a többi kávé-sor
  // készlete ebbe olvad bele (a mentés könyveli az összevonást).
  const pooled = useMemo(() => {
    const coffee = stockRows.filter((r) => r.is_consignment);
    if (coffee.length <= 1) return { mode: false as const, primary: null as string | null, qty: 0, count: 0 };
    const machinePids = Object.values(machineProducts);
    const primary = coffee.find((r) => machinePids.includes(r.product_id))?.product_id ?? coffee[0].product_id;
    return {
      mode: true as const,
      primary,
      qty: coffee.reduce((a, r) => a + r.quantity, 0),
      count: coffee.length,
    };
  }, [stockRows, machineProducts]);

  const preview = useMemo(() => {
    let net = 0;
    let shortageNet = 0;
    const coffeeIds = stockRows.filter((r) => r.is_consignment).map((r) => r.product_id);
    const rows = stockRows.map((s) => {
      const pooledPrimary = pooled.mode && s.product_id === pooled.primary;
      const pooledHidden = pooled.mode && s.is_consignment && !pooledPrimary;
      const effQuantity = pooledPrimary ? pooled.qty : s.quantity;
      const phys = physical[s.product_id] ?? "";
      const physNum = phys === "" ? null : Number(phys);
      const consumed = physNum === null ? 0 : Math.max(effQuantity - physNum, 0);
      // Pool-soron a gépek BÁRMELY kávéra könyvelt adagjai összegződnek
      const machineBilled = pooledPrimary
        ? (coffeeIds.some((id) => machinePreview.billedByProduct[id] !== undefined)
            ? coffeeIds.reduce((a, id) => a + (machinePreview.billedByProduct[id] ?? 0), 0)
            : undefined)
        : machinePreview.billedByProduct[s.product_id];
      // Ha a gép számlálója meg van adva, a számlázott adag AZ — a kg-fogyás
      // keresztellenőrzés (a hiányt a mentés kg-áron külön sorban számolja).
      const counterStr = counters[s.product_id] ?? "";
      const counterNum = counterStr === "" ? null : Number(counterStr);
      const manual = linePrices[s.product_id] ?? "";
      const unitPrice = manual !== "" ? Number(manual) : s.price_per_portion;
      let portions: number;
      let amount: number;
      if (!s.is_consignment) {
        // NEM kávé: nem leltározzuk — csak a szállítóleveles és a most
        // átadott (azonnal fizetendő) tételek számítanak.
        portions = 0;
        amount = 0;
      } else if (pooledHidden) {
        // összevont kávé-sor: a leltár az elsődleges soron fut
        portions = 0;
        amount = 0;
      } else if (machineBilled !== undefined) {
        portions = machineBilled;
        amount = pooledPrimary
          ? coffeeIds.reduce((a, id) => a + (machinePreview.amountByProduct[id] ?? 0), 0)
          : machinePreview.amountByProduct[s.product_id] ?? 0;
      } else if (counterNum !== null) {
        portions = counterNum;
        amount = portions * unitPrice;
      } else {
        portions = s.grams_per_portion > 0 ? (consumed * 1000) / s.grams_per_portion : 0;
        amount = portions * unitPrice;
      }
      net += amount;
      // Számláló-alapú fogyás kg-ban (a norma szerint) + várt készlet +
      // eltérés a beírt fizikai leltárhoz képest. A LEFŐZÖTT adag számít
      // (szerviz-adagokkal), ahogy a mentés kg-keresztellenőrzése is.
      const crossPortions = pooledHidden
        ? null
        : machineBilled !== undefined
          ? (pooledPrimary
              ? coffeeIds.reduce((a, id) => a + (machinePreview.brewedByProduct[id] ?? 0), 0)
              : machinePreview.brewedByProduct[s.product_id] ?? machineBilled)
          : counterNum;
      const consumedKgByCounter =
        s.is_consignment && crossPortions !== null && crossPortions !== undefined
          ? (crossPortions * s.grams_per_portion) / 1000
          : null;
      const expectedRemaining =
        consumedKgByCounter !== null ? Math.max(effQuantity - consumedKgByCounter, 0) : null;
      const stockDiff =
        expectedRemaining !== null && physNum !== null ? physNum - expectedRemaining : null;
      // Hiány: kg-áron számlázódik (átírható); a mentés ugyanígy számol.
      const shortageKg = stockDiff !== null && stockDiff < -0.049 ? -stockDiff : 0;
      const kgManual = kgPrices[s.product_id] ?? "";
      const prod = products.find((x) => x.id === s.product_id);
      const defaultKgPrice =
        prod?.purchase_price ??
        (s.grams_per_portion > 0 ? (unitPrice * 1000) / s.grams_per_portion : unitPrice);
      const kgPrice = kgManual !== "" ? Number(kgManual) : defaultKgPrice;
      const shortageAmount = shortageKg > 0 ? shortageKg * kgPrice : 0;
      shortageNet += shortageAmount;
      return {
        ...s, consumed, portions, amount,
        filled: !pooledHidden && (physNum !== null || machineBilled !== undefined),
        fromMachines: !pooledHidden && machineBilled !== undefined,
        pooledPrimary, pooledHidden, effQuantity,
        consumedKgByCounter, expectedRemaining, stockDiff,
        shortageKg, shortageAmount, defaultKgPrice,
      };
    });
    // Gép-termék készlet-sor nélkül (ritka): az összegbe így is beszámít
    for (const [pid, amount] of Object.entries(machinePreview.amountByProduct)) {
      if (!stockRows.some((s) => s.product_id === pid)) net += amount;
    }
    return { rows, net, shortageNet };
  }, [stockRows, physical, counters, linePrices, kgPrices, products, machinePreview, pooled]);

  // Átadott NEM-bizományos áruk: azonnal fizetendők — csak a kávé bizomány.
  // A képviselő BRUTTÓ árat lát és ír be; a mentés nettósítja a termék ÁFA-ja
  // szerint (a számla nettó alapon készül).
  const handoverSale = useMemo(() => {
    let net = 0;
    let gross = 0;
    const items: {
      product_id: string; name: string; qty: number; unit: string;
      unitGross: number; unitNet: number; amount: number; amountGross: number;
    }[] = [];
    for (const s of stockRows) {
      const h = handovers[s.product_id];
      if (!h || h.qty === "" || Number(h.qty) <= 0) continue;
      const p = products.find((x) => x.id === s.product_id);
      if (!p || p.is_consignment) continue;
      const vatMul = 1 + (p.vat_percent ?? 27) / 100;
      const unitGross =
        (h.price ?? "") !== "" ? Number(h.price) : Math.round(s.price_per_portion * vatMul);
      const unitNet = unitGross / vatMul;
      const amount = Number(h.qty) * unitNet;
      const amountGross = Number(h.qty) * unitGross;
      net += amount;
      gross += amountGross;
      items.push({
        product_id: s.product_id, name: s.product_name, qty: Number(h.qty),
        unit: s.unit, unitGross, unitNet, amount, amountGross,
      });
    }
    return { net, gross, items };
  }, [stockRows, handovers, products]);

  // Az előző elszámolás óta SZL-en átadott áru bruttója — a fizetendőbe már
  // az űrlapon beleszámít, hogy a képviselő lássa, mennyit kell beszednie.
  const openDeliveryGross = useMemo(
    () =>
      (ctx?.open_delivery_items ?? []).reduce((a, it) => a + (it.amount_gross ?? it.amount_net), 0),
    [ctx],
  );

  // Becsült fizetendő: a kávé nettó × ÁFA (kedvezménynél ÁFA nélkül), az
  // átadott eladási áruk és az SZL-tételek MINDIG bruttón (kedvezmény rájuk
  // nem vonatkozik) — így már az űrlapon a beszedendő összeg látszik.
  const grossEstimate = Math.round(
    (preview.net + preview.shortageNet) * (noVat ? 1 : 1.27)
    + handoverSale.gross + openDeliveryGross,
  );
  const totalPayable = grossEstimate + Math.round(ctx?.debt ?? 0);

  // 201. kör (hibajegy 7b19413a): PONTOS végösszeg a rögzítés előtt — a szerver
  // ugyanazzal a kóddal számol, mint mentéskor (szerződéses tételek, felár,
  // kerekítés, tartozás), csak visszagörgeti. Az űrlap minden változására
  // újraszámol (rövid késleltetéssel), a becslés csak tartalék.
  const previewBuild = partnerId ? buildSettlementPayload() : null;
  const previewKey = previewBuild && !previewBuild.belowPrev && previewBuild.hasContent
    ? JSON.stringify(previewBuild.payload)
    : "";
  useEffect(() => {
    if (!previewKey) {
      setExact(null);
      setExactState("idle");
      return;
    }
    let cancelled = false;
    setExactState("loading");
    const timer = setTimeout(async () => {
      try {
        const res = await api.post<ExactPreview>("/api/settlements/preview", JSON.parse(previewKey));
        if (!cancelled) {
          setExact({ ...res, key: previewKey });
          setExactState("ok");
        }
      } catch {
        if (!cancelled) {
          setExact(null);
          setExactState("error");
        }
      }
    }, 500);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [previewKey]);
  const exactReady = exact != null && exact.key === previewKey && exactState === "ok";
  const exactPayable = exactReady ? Math.round(exact!.payable) : null;

  // Partnerenkénti minimum készlet (riasztási küszöb) beállítása egy termékre.
  async function setStockMin(s: Stock) {
    const answer = await prompt(
      t("cons.minStockPrompt", { product: s.product_name }),
      { type: "number", initial: s.min_quantity != null ? String(s.min_quantity) : "" },
    );
    if (answer === null && s.min_quantity == null) return; // mégse, nem volt beállítva
    try {
      await api.patch(`/api/partners/${partnerId}/stock/min`, {
        product_id: s.product_id,
        min_quantity: answer === null || answer === "" ? null : Number(answer),
      });
      toast(t("cons.minStockSaved"), "success");
      loadStock();
      loadDue();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // ── Kiszállítás (digitális szállítólevél): áru elszámolás nélkül — a
  // következő elszámolás betölti és kiszámlázza.
  const [delivery, setDelivery] = useState<{
    source_warehouse_id: string;
    note: string;
    ship_gls: boolean; // mentés után egyből a GLS-címkéhez visz
    lines: { product_id: string; quantity: string; unit_price: string }[];
  } | null>(null);
  const [deliveryBusy, setDeliveryBusy] = useState(false);
  const [deliveryError, setDeliveryError] = useState<string | null>(null);

  // ── 💰 Azonnali értékesítés: leltártól és géptől független eladás — a
  // tételek azonnal fizetendők (bruttó áron), opcionális azonnali számlával
  // és GLS-feladással. Kávét NEM itt adunk el (az bizományba megy).
  const [instantSale, setInstantSale] = useState<{
    rows: { product_id: string; quantity: string; gross_price: string }[];
    payment: (typeof PAYMENTS)[number];
    invoiceNow: boolean;
    shipGls: boolean;
  } | null>(null);
  const [instantBusy, setInstantBusy] = useState(false);
  const [instantError, setInstantError] = useState<string | null>(null);

  function openInstantSale() {
    setInstantError(null);
    setInstantSale({
      rows: [{ product_id: "", quantity: "", gross_price: "" }],
      payment: "cash",
      invoiceNow: true,
      shipGls: false,
    });
  }

  function instantRowGross(r: { product_id: string; quantity: string; gross_price: string }): number {
    const p = products.find((x) => x.id === r.product_id);
    if (!p || r.quantity === "") return 0;
    const vatMul = 1 + (p.vat_percent ?? 27) / 100;
    const gross = r.gross_price !== "" ? Number(r.gross_price) : Math.round(p.price_per_portion * vatMul);
    return Number(r.quantity) * gross;
  }

  async function saveInstantSale() {
    if (!instantSale || !partnerId) return;
    const rows = instantSale.rows.filter((r) => r.product_id && Number(r.quantity) > 0);
    if (!rows.length) {
      setInstantError(t("instant.needLine"));
      return;
    }
    setInstantBusy(true);
    setInstantError(null);
    try {
      const created = await api.post<Settlement>("/api/settlements", {
        partner_id: partnerId,
        payment_method: instantSale.payment,
        no_vat: false,
        lines: [],
        machines: [],
        handovers: rows.map((r) => {
          const p = products.find((x) => x.id === r.product_id)!;
          const vatMul = 1 + (p.vat_percent ?? 27) / 100;
          const gross = r.gross_price !== "" ? Number(r.gross_price) : Math.round(p.price_per_portion * vatMul);
          return {
            product_id: r.product_id,
            quantity: Number(r.quantity),
            unit_cost: null,
            price: gross / vatMul, // a rendszer nettón könyvel
          };
        }),
        paid_amount: null,
        note: t("instant.noteTag"),
      });
      let invoiced = false;
      if (instantSale.invoiceNow) {
        try {
          await api.post(`/api/settlements/${created.id}/invoice`);
          invoiced = true;
        } catch (err) {
          toast(errorMessage(err), "error");
        }
      }
      toast(t(invoiced ? "instant.doneInvoiced" : "instant.done"), "success");
      const wantGls = instantSale.shipGls;
      setInstantSale(null);
      loadHistory();
      loadStock();
      loadDue();
      if (wantGls) {
        const content = rows
          .map((r) => {
            const p = products.find((x) => x.id === r.product_id);
            return p ? `${p.name} ×${r.quantity}` : "";
          })
          .filter(Boolean)
          .join(", ")
          .slice(0, 200);
        const params = new URLSearchParams({ partner: partnerId, content });
        // Utánvétes azonnali értékesítés: a fizetendő bruttó automatikusan
        // az utánvét összege a címkén (átírható a Csomagok oldalon).
        if (instantSale.payment === "cod") {
          const gross = rows.reduce((a, r) => a + instantRowGross(r), 0);
          if (gross > 0) params.set("cod", String(Math.round(gross)));
        }
        router.push(`/csomagok?${params}`);
      }
    } catch (err) {
      setInstantError(errorMessage(err));
    } finally {
      setInstantBusy(false);
    }
  }

  function openDelivery() {
    setDeliveryError(null);
    setDelivery({
      source_warehouse_id: defaultVanId(),
      note: "",
      ship_gls: false,
      lines: [{ product_id: "", quantity: "", unit_price: "" }],
    });
  }

  async function saveDelivery(e: React.FormEvent) {
    e.preventDefault();
    if (!delivery || !partnerId) return;
    const lines = delivery.lines.filter((l) => l.product_id && Number(l.quantity) > 0);
    if (!lines.length) {
      setDeliveryError(t("delivery.needLine"));
      return;
    }
    setDeliveryBusy(true);
    setDeliveryError(null);
    try {
      const res = await api.post<{ serial: string; total_net: number }>("/api/deliveries", {
        partner_id: partnerId,
        source_warehouse_id: delivery.source_warehouse_id || null,
        note: delivery.note || null,
        lines: lines.map((l) => ({
          product_id: l.product_id,
          quantity: Number(l.quantity),
          unit_price: Number(l.unit_price) || 0,
        })),
      });
      toast(t("delivery.created", { serial: res.serial }), "success");
      const wantGls = delivery.ship_gls;
      setDelivery(null);
      loadCtx();
      // GLS-feladás egy lépésben: ha a modalban be volt pipálva, a csomagok
      // oldal előtöltve nyílik, a címke azonnal generálható.
      if (wantGls) {
        router.push(
          `/csomagok?partner=${partnerId}&content=${encodeURIComponent(res.serial)}`,
        );
      }
    } catch (err) {
      setDeliveryError(errorMessage(err));
    } finally {
      setDeliveryBusy(false);
    }
  }

  async function doReplenish(e: React.FormEvent) {
    e.preventDefault();
    if (!replenish || !partnerId) return;
    setBusy(true);
    setError(null);
    try {
      await api.post(`/api/partners/${partnerId}/stock/replenish`, {
        product_id: replenish.product_id,
        quantity: Number(replenish.quantity),
        unit_cost: replenish.unit_cost === "" ? null : Number(replenish.unit_cost),
        source_warehouse_id: replenish.source_warehouse_id || null,
      });
      setReplenish(null);
      loadStock();
      loadDue(); // a készlet-riasztások frissülnek
      if (replenishGls) {
        // Feltöltés GLS-sel: a Csomagok oldal nyílik előtöltve (b74d5045)
        setReplenishGls(false);
        router.push(`/csomagok?${new URLSearchParams({ partner: partnerId, content: t("cons.glsContentTag") })}`);
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  // A mentés és a pontos előnézet KÖZÖS payloadja — így a kettő nem térhet el.
  function buildSettlementPayload() {
    // Csak a KÁVÉT leltározzuk — a nem kávé termékek nem kerülnek leltár-sorba
    // (azok szállítólevélen vagy azonnali átadásként számolódnak el).
    const lines = stockRows
      .filter((s) => s.is_consignment && (physical[s.product_id] ?? "") !== "")
      .map((s) => ({
        product_id: s.product_id,
        physical_qty: Number(physical[s.product_id]),
        counter_portions:
          (counters[s.product_id] ?? "") === "" ? null : Number(counters[s.product_id]),
        price_per_portion:
          (linePrices[s.product_id] ?? "") === "" ? null : Number(linePrices[s.product_id]),
        kg_price:
          (kgPrices[s.product_id] ?? "") === "" ? null : Number(kgPrices[s.product_id]),
        pooled: pooled.mode && s.product_id === pooled.primary,
      }));
    // Gép-sorok: csak a kitöltött (új számlálós) gépek kerülnek be
    const belowPrev = machinePreview.rows.some((r) => r.belowPrev);
    const machines: MachinePayload[] = machinePreview.rows
      .filter((r) => r.filled)
      .map((r) => ({
        asset_id: r.asset_id,
        new_counter: r.newCounter as number,
        new_counters:
          r.counter_count > 1
            ? machineInputs[r.asset_id].newCounters.map((v) => Number(v) || 0)
            : undefined,
        service_portions: Number(machineInputs[r.asset_id]?.service) || 0,
        discount_pct: 0, // a Kedv. pipa nem árcsökkentés: no_vat-ként érvényesül
        product_id: machineProducts[r.asset_id] || null,
        price_per_portion:
          (machinePrices[r.asset_id] ?? "") === "" ? null : Number(machinePrices[r.asset_id]),
      }));
    const handoverList: HandoverPayload[] = stockRows
      .filter((s) => (handovers[s.product_id]?.qty ?? "") !== "" && Number(handovers[s.product_id].qty) > 0)
      .map((s) => {
        // Nem kávé terméknél a beírt ár BRUTTÓ — a mentés nettósítja.
        const raw = handovers[s.product_id].price ?? "";
        const p = products.find((x) => x.id === s.product_id);
        let price: number | null = raw === "" ? null : Number(raw);
        if (price !== null && p && !p.is_consignment) {
          price = price / (1 + (p.vat_percent ?? 27) / 100);
        }
        return {
          product_id: s.product_id,
          quantity: Number(handovers[s.product_id].qty),
          unit_cost: handovers[s.product_id].cost === "" ? null : Number(handovers[s.product_id].cost),
          price,
        };
      });
    const paid = paidAmount.trim() === "" ? null : Number(paidAmount);
    const payload = {
      partner_id: partnerId,
      payment_method: payment,
      no_vat: noVat,
      lines,
      machines,
      handovers: handoverList,
      paid_amount: paid,
      note: note || null,
      due_days: payment === "transfer" && dueDays !== "" ? Number(dueDays) : null,
      late_fee_waived: lateFeeWaived,
      invoice_emails: invoiceEmailsValue.trim() || null,
    };
    return {
      payload,
      belowPrev,
      hasContent: lines.length > 0 || machines.length > 0 || handoverList.length > 0,
    };
  }

  // 206. kör: véglegesítés előtt ellenőrző ablak — „Minden átadott áru rögzítésre került?”
  // a beírt átadások, gépek/számlálók, leltár és megjegyzés listájával; Igen → mentés, Nem → vissza.
  const [confirmSave, setConfirmSave] = useState<{ handovers: string[]; machines: string[]; stock: string[]; note: string } | null>(null);

  async function createSettlement(confirmed = false) {
    if (!partnerId) return;
    const built = buildSettlementPayload();
    if (built.belowPrev) {
      toast(t("cons.machineBelowPrev"), "error");
      return;
    }
    if (!built.hasContent) return;
    const { payload } = built;
    if (!confirmed) {
      const fmtN = (n: number) => n.toLocaleString("hu-HU", { maximumFractionDigits: 2 });
      const handoversList = payload.handovers.map((h) => {
        const sr = stockRows.find((x) => x.product_id === h.product_id);
        const name = sr?.product_name ?? "?";
        const unit = sr?.unit ?? "";
        const price = h.price != null && sr && !sr.is_consignment ? ` · ${ft(Math.round(h.price * (1 + 0.27)))}/${unit}` : "";
        return `${name} — ${fmtN(h.quantity)} ${unit}${price}`;
      });
      const machinesList = payload.machines.map((m) => {
        const cm = ctx?.machines.find((x) => x.asset_id === m.asset_id);
        return `${cm?.name ?? "?"} (${cm?.barcode ?? ""}): ${cm?.prev_counter ?? "?"} → ${m.new_counter}${m.service_portions ? ` · ${t("cons.confirmService", { n: m.service_portions })}` : ""}`;
      });
      const stockList = payload.lines.map((l) => {
        const sr = stockRows.find((x) => x.product_id === l.product_id);
        return `${sr?.product_name ?? "?"}: ${t("cons.confirmPhysical", { qty: fmtN(l.physical_qty), unit: sr?.unit ?? "kg" })}`;
      });
      setConfirmSave({ handovers: handoversList, machines: machinesList, stock: stockList, note: payload.note ?? "" });
      return;
    }
    setConfirmSave(null);
    const paid = payload.paid_amount;
    setBusy(true);
    try {
      const res = await api.post<Settlement & { debt_before?: number; paid_amount?: number | null }>(
        "/api/settlements", payload,
      );
      toast(t("cons.settlementSaved", { gross: res.total_gross.toLocaleString("hu-HU") }), "success");
      // Automata számlázás (szerződéses kapcsoló): a mentés már ki is számlázta
      if (res.invoiced) {
        toast(t("cons.autoInvoiced", { mode: res.billingo_status ?? "?" }), "success");
      } else if (ctx?.auto_billing && res.billingo_status === "error") {
        toast(t("cons.autoInvoiceFailed"), "error");
      }
      const wantGls = shipGls;
      // Utánvétnél a címkére a ténylegesen beszedendő összeg megy utánvétként.
      const codAmount = payment === "cod" ? (paid ?? exactPayable ?? totalPayable) : 0;
      setNote("");
      setPaidAmount("");
      setDueDays("");
      setShipGls(false);
      setInvoiceEmailsEdit(null);
      loadStock();
      loadCtx();
      loadHistory();
      loadDue();
      if (wantGls) {
        // GLS-feladásnál a Csomagok oldal nyílik előtöltve (aláírás később,
        // az előzményekből is indítható) — utánvétnél az összeggel együtt.
        const params = new URLSearchParams({
          partner: partnerId,
          content: t("cons.glsContentTag"),
        });
        if (codAmount > 0) params.set("cod", String(Math.round(codAmount)));
        router.push(`/csomagok?${params}`);
      } else {
        setSigning(res); // elszámolás után rögtön aláírathatjuk a partnerrel
        setSignature(null);
      }
    } catch (err) {
      if (!(err instanceof ApiError)) {
        // hálózati hiba (offline): várólistára tesszük, később beküldjük
        const queue = readQueue();
        queue.push({
          partner_id: partnerId,
          partner_name: partners.find((p) => p.id === partnerId)?.name ?? "?",
          payment_method: payment,
          no_vat: noVat,
          lines: payload.lines,
          machines: payload.machines,
          handovers: payload.handovers,
          paid_amount: paid,
          note: note || null,
          queued_at: new Date().toISOString(),
        });
        writeQueue(queue);
        setPendingOffline(queue.length);
        setNote("");
        setPaidAmount("");
        setPhysical(Object.fromEntries(stockRows.map((x) => [x.product_id, ""])));
        toast(t("offline.queued"), "info");
      } else {
        toast(errorMessage(err), "error");
      }
    } finally {
      setBusy(false);
    }
  }

  function toggleSelect(id: string) {
    setSelected((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function bulkDelete() {
    if (selected.size === 0) return;
    if (!(await confirm(t("cons.deleteConfirm", { count: selected.size })))) return;
    try {
      const res = await api.post<{ deleted: number; blocked: { name: string; code: string }[] }>(
        "/api/settlements/bulk-delete",
        { ids: [...selected] },
      );
      toast(t("bulk.deleted", { count: res.deleted }), "success");
      if (res.blocked.length > 0) {
        const reasons = res.blocked
          .map((b) => `${b.name}: ${t(`errors.${b.code}`)}`)
          .join("\n");
        toast(t("bulk.blocked", { count: res.blocked.length, reasons }), "error");
      }
      setSelected(new Set());
      loadHistory();
      loadStock(); // a törlés visszaállítja a készletet
      loadDue();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function invoice(s: Settlement) {
    // Megerősítés kötelező — régi elszámolásra kattintva véletlenül ne
    // szülessen díjbekérő/számla.
    const ok = await confirm(
      t("cons.invoiceConfirm", {
        partner: s.partner_name ?? "?",
        gross: Math.round(s.total_gross).toLocaleString("hu-HU"),
        date: fmt(s.created_at),
      }),
    );
    if (!ok) return;
    try {
      const res = await api.post<Settlement>(`/api/settlements/${s.id}/invoice`);
      toast(t("cons.invoiceOk", { mode: res.billingo_status ?? "?" }), "success");
      loadHistory();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function downloadInvoicePdf(s: Settlement) {
    try {
      await downloadFile(`/api/settlements/${s.id}/invoice-pdf`, `szamla-${s.id.slice(0, 8)}.pdf`);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // 171. kör: számla sztornózása kötelező indokkal
  async function stornoInvoice(s: Settlement) {
    const reason = await prompt(t("cons.stornoPrompt", { partner: s.partner_name ?? "?", number: s.billingo_document_number ?? "" }), {
      type: "textarea", placeholder: t("cons.stornoReasonPh"),
    });
    if (!reason || reason.trim().length < 3) {
      if (reason !== null) toast(t("cons.stornoReasonShort"), "error");
      return;
    }
    try {
      const res = await api.post<Settlement>(`/api/settlements/${s.id}/invoice-storno`, { reason: reason.trim() });
      toast(t("cons.stornoDone", { number: res.storno_document_number ?? "" }), "success");
      loadHistory();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function resendInvoiceEmail(s: Settlement) {
    if (!(await confirm(t("cons.invoiceResendConfirm", { partner: s.partner_name ?? "?" })))) return;
    try {
      await api.post(`/api/settlements/${s.id}/invoice-email`, {});
      toast(t("cons.invoiceResent"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // CashBook modul-kapcsoló: csak akkor látszik a 📚 gomb, ha a licenc engedi
  const [cashbookOn, setCashbookOn] = useState(false);
  useEffect(() => {
    api
      .get<{ modules: string[] | null }>("/api/settings/license/status")
      .then((s) => setCashbookOn(s.modules === null || s.modules.includes("cashbook")))
      .catch(() => {});
  }, []);

  async function pushCashbook(s: Settlement) {
    try {
      const res = await api.post<Settlement>(`/api/settlements/${s.id}/cashbook`);
      toast(
        t(res.cashbook_status === "paid_sent" ? "cons.cashbookPaidSent" : "cons.cashbookSent"),
        "success",
      );
      loadHistory();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // A Billingó publikus számla-linkje (3fe1fdcb) — az ügyfélnél is látszik, nyomon követhető
  async function openInvoiceLink(settlementId: string) {
    try {
      const r = await api.get<{ url: string }>(`/api/settlements/${settlementId}/invoice-link`);
      window.open(r.url, "_blank", "noopener");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function downloadReceipt(s: Settlement) {
    // az előzményekből is választható a formátum (A4 letöltés / 50 / 80 mm nyomtatás)
    setPrintChoice({ id: s.id, label: `${s.partner_name ?? ""} · ${ft(s.total_gross)}`, download: true, docId: s.billingo_document_id ?? null, docNo: s.billingo_document_number ?? null });
  }

  async function printReceipt(format: "a4" | "50" | "80") {
    if (!printChoice) return;
    const { id, download } = printChoice;
    setPrintChoice(null);
    try {
      if (format === "a4" && download) {
        await downloadFile(`/api/settlements/${id}/pdf`, `ELSZ-${id.slice(0, 8).toUpperCase()}.pdf`);
      } else {
        await printFile(`/api/settlements/${id}/pdf?format=${format}`);
      }
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function saveSignature() {
    if (!signing || !signature) return;
    if (!signName.trim()) {
      toast(t("cons.signerNameRequired"), "error");
      return;
    }
    setBusy(true);
    try {
      await api.post(`/api/settlements/${signing.id}/signature`, {
        signature,
        signer_name: signName.trim(),
        partner_email: signEmail.trim() || null,
      });
      toast(t("cons.signatureSaved"), "success");
      const signedId = signing.id;
      const signedLabel = `${signing.partner_name} · ${ft(signing.total_gross)}`;
      setSigning(null);
      setSignature(null);
      setSignName("");
      setSignEmail("");
      loadHistory();
      // utolsó lépés: kinyomtatjuk-e a bizonylatot (A4 / 50 / 80 mm)? — a
      // Billingó-bizonylat is innen tölthető le (83ef525b)
      const fresh = history.find((h) => h.id === signedId);
      setPrintChoice({ id: signedId, label: signedLabel, docId: fresh?.billingo_document_id ?? signing.billingo_document_id ?? null, docNo: fresh?.billingo_document_number ?? null });
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function openPrices() {
    if (!partnerId) return;
    try {
      const rows = await api.get<PartnerPrice[]>(`/api/partners/${partnerId}/prices`);
      setPrices(rows);
      setPriceEdits(
        Object.fromEntries(rows.map((r) => [r.product_id, r.price_per_portion?.toString() ?? ""])),
      );
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function savePrices() {
    if (!prices || !partnerId) return;
    setBusy(true);
    try {
      for (const row of prices) {
        const raw = (priceEdits[row.product_id] ?? "").trim();
        const hadOverride = row.price_per_portion !== null;
        if (raw === "") {
          if (hadOverride) await api.delete(`/api/partners/${partnerId}/prices/${row.product_id}`);
        } else {
          const value = Number(raw);
          if (!Number.isFinite(value) || value < 0) continue;
          if (!hadOverride || value !== row.price_per_portion) {
            await api.put(`/api/partners/${partnerId}/prices/${row.product_id}`, {
              price_per_portion: value,
            });
          }
        }
      }
      toast(t("prices.saved"), "success");
      setPrices(null);
      loadStock(); // az érvényes árak frissülnek
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function emailReceipt(s: Settlement) {
    const partnerEmail = partners.find((p) => p.id === s.partner_id)?.contact_email ?? "";
    const to = await prompt(t("cons.emailPrompt"), { type: "email", initial: partnerEmail });
    if (to === null) return;
    try {
      await api.post(`/api/settlements/${s.id}/receipt-email`, { to: to.trim() });
      toast(t("cons.emailSent"), "success");
      loadHistory();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  const activeProducts = products.filter((p) => p.is_active);

  // Kézzel felvett termék-sor eltávolítása (a beírt értékeivel együtt).
  function removeExtraProduct(pid: string) {
    setExtraProducts((xs) => xs.filter((x) => x !== pid));
    setPhysical((p) => ({ ...p, [pid]: "" }));
    setCounters((c) => ({ ...c, [pid]: "" }));
    setHandovers((h) => ({ ...h, [pid]: { qty: "", cost: "" } }));
  }

  // Valódi készlet-sor törlése a partner raktárából (a mennyiség kivezetésével).
  async function deleteStockRow(s: Stock) {
    if (!(await confirm(t("cons.stockRowDeleteConfirm", {
      product: s.product_name, qty: s.quantity, unit: s.unit,
    })))) return;
    try {
      await api.delete(`/api/partners/${partnerId}/stock/${s.product_id}`);
      toast(t("cons.stockRowDeleted"), "success");
      loadStock();
      loadDue();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Készlet-visszavét a partnertől a képviselő raktárába/autójába:
  // product_id "" = a TELJES készlet (szerződés-lezárás), különben egy termék.
  async function doStockReturn() {
    if (!stockReturn || !stockReturn.warehouse_id) return;
    const isAll = stockReturn.product_id === "";
    if (isAll) {
      const whName = srcWarehouses.find((w) => w.id === stockReturn.warehouse_id)?.name ?? "?";
      if (!(await confirm(t("cons.returnAllConfirm", { warehouse: whName })))) return;
    }
    setBusy(true);
    try {
      const res = await api.post<{ returned: { product_name: string; quantity: number; unit: string }[]; warehouse_name: string }>(
        `/api/partners/${partnerId}/stock/return`,
        isAll
          ? { target_warehouse_id: stockReturn.warehouse_id, all: true }
          : {
              target_warehouse_id: stockReturn.warehouse_id,
              items: [{ product_id: stockReturn.product_id, quantity: Number(stockReturn.quantity) }],
            }
      );
      toast(
        t("cons.returnDone", {
          items: res.returned.map((r) => `${r.product_name}: ${r.quantity} ${r.unit}`).join(", "),
          warehouse: res.warehouse_name,
        }),
        "success"
      );
      setStockReturn(null);
      loadStock();
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  function openStockReturn(productId: string, qty?: number) {
    setStockReturn({
      product_id: productId,
      quantity: qty != null ? String(qty) : "",
      warehouse_id: defaultVanId(),
    });
  }

  // Partner kiválasztásakor az elszámolás-munkaterület azonnal fókuszba kerül:
  // a lista-panelek (riasztás/rendelés/esedékes) eltűnnek, a nézet felugrik.
  useEffect(() => {
    if (partnerId) window.scrollTo({ top: 0, behavior: "smooth" });
  }, [partnerId]);

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold">{t("cons.settlementTitle")}</h1>
        {pendingOffline > 0 && (
          <button
            onClick={flushQueue}
            title={t("offline.retryHint")}
            className="rounded-full bg-amber-100 px-3 py-1 text-xs font-medium text-amber-800 hover:bg-amber-200"
          >
            {t("offline.pending", { count: pendingOffline })}
          </button>
        )}
        <PartnerPicker
          partners={partners}
          value={partnerId}
          onChange={setPartnerId}
          className="w-80 max-w-full"
        />
        {partnerId && !isCustomer && (
          <button
            onClick={() => { setError(null); setReplenish({ product_id: activeProducts[0]?.id ?? "", quantity: "", unit_cost: activeProducts[0]?.purchase_price?.toString() ?? "", source_warehouse_id: defaultVanId() }); }}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100"
          >
            {t("cons.replenish")}
          </button>
        )}
        {partnerId && (
          <button
            onClick={openDelivery}
            className="rounded-lg border border-sky-300 bg-sky-50 px-4 py-2 text-sm font-medium text-sky-700 hover:bg-sky-100"
          >
            🚚 {t("delivery.new")}
          </button>
        )}
        {partnerId && (
          <button
            onClick={openInstantSale}
            className="rounded-lg border border-amber-300 bg-amber-50 px-4 py-2 text-sm font-medium text-amber-800 hover:bg-amber-100"
          >
            💰 {t("instant.btn")}
          </button>
        )}
        {partnerId && !isCustomer && stock.length > 0 && (
          <button
            onClick={() => openStockReturn("")}
            title={t("cons.returnBtnHint")}
            className="rounded-lg border border-amber-300 bg-white px-4 py-2 text-sm text-amber-700 hover:bg-amber-50"
          >
            ↩ {t("cons.returnBtn")}
          </button>
        )}
        {partnerId && canPrices && (
          <button
            onClick={openPrices}
            className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100"
          >
            {t("prices.button")}
          </button>
        )}
      </div>

      {partnerId && isCustomer && (
        <div className="mb-6 rounded-2xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
          <p className="font-semibold">👤 {t("cons.customerBanner")}</p>
          <p className="mt-1 text-xs">{t("cons.customerBannerHint")}</p>
        </div>
      )}

      {/* Feldolgozatlan számláló-bejelentések (0df8e8ea): amíg itt látszik,
          NINCS elszámolás belőle — kattintásra betöltődik a partner, a
          bejelentett állásokkal előtöltve, és a mentés dolgozza fel. */}
      {!partnerId && pendingReports.length > 0 && (
        <div className="mb-6 rounded-2xl border border-sky-300 bg-sky-50 p-4 shadow-sm">
          <p className="mb-1 font-semibold text-sky-900">📥 {t("creport.title", { count: pendingReports.length })}</p>
          <p className="mb-2 text-xs text-sky-800">{t("creport.hint")}</p>
          <div className="space-y-1.5">
            {pendingReports.map((r) => (
              <div key={r.id} className="flex flex-wrap items-center gap-2 rounded-xl bg-white px-3 py-2 text-sm">
                <span className="text-xs text-slate-400">{fmt(r.created_at)}</span>
                <span className="font-medium">{r.partner_name ?? "?"}</span>
                <span className="text-slate-500">
                  {r.asset_name ?? ""} {r.barcode ? `(${r.barcode})` : ""} · {t("creport.counter")}: {r.total?.toLocaleString("hu-HU") ?? "?"}
                  {r.counters && r.counters.length > 1 ? ` (${r.counters.join(" + ")})` : ""}
                  {r.stock_kg != null ? ` · ~${r.stock_kg} kg` : ""}
                </span>
                {r.reporter_name && <span className="text-xs text-slate-400">— {r.reporter_name}</span>}
                {r.partner_id && (
                  <button
                    onClick={() => setPartnerId(r.partner_id!)}
                    className="ml-auto rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-700"
                  >
                    ▶ {t("creport.open")}
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {!partnerId && lowStock.length > 0 && (
        <div className="mb-6 rounded-2xl border border-rose-200 bg-rose-50 p-4 shadow-sm">
          <p className="mb-2 font-semibold text-rose-900">{t("lowStock.title", { count: lowStock.length })}</p>
          <div className="flex flex-wrap gap-2">
            {lowStock.map((r) => (
              <button
                key={`${r.partner_id}-${r.product_id}`}
                onClick={() => setPartnerId(r.partner_id)}
                title={t("lowStock.hint", { threshold: r.threshold, unit: r.unit })}
                className="rounded-full border border-rose-300 bg-white px-3 py-1 text-xs text-rose-800 hover:bg-rose-100"
              >
                {r.partner_name} · {r.product_name}: <span className="font-semibold">{r.quantity} {r.unit}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {!partnerId && orders.length > 0 && (
        <div className="mb-6 rounded-2xl border border-emerald-200 bg-emerald-50 shadow-sm">
          <p className="px-4 py-3 font-semibold text-emerald-900">{t("orders.title", { count: orders.length })}</p>
          <div className="overflow-x-auto border-t border-emerald-200">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs uppercase text-emerald-700">
                  <th className="px-4 py-2">{t("orders.orderNo")}</th>
                  <th className="px-4 py-2">{t("cons.partner")}</th>
                  <th className="px-4 py-2">{t("orders.items")}</th>
                  <th className="px-4 py-2">{t("orders.contact")}</th>
                  <th className="px-4 py-2"></th>
                </tr>
              </thead>
              <tbody>
                {orders.map((o) => (
                  <tr key={o.id} className="border-t border-emerald-100 align-top">
                    <td className="px-4 py-2 font-mono text-xs text-emerald-900">
                      {o.order_no}
                      <div className="font-sans text-emerald-700">{fmt(o.created_at)}</div>
                    </td>
                    <td className="px-4 py-2 font-medium text-emerald-950">{o.partner_label ?? "—"}</td>
                    <td className="px-4 py-2 text-emerald-900">
                      {o.items.map((it, i) => (
                        <div key={i}>{it.name}: <span className="font-semibold">{it.quantity} {it.unit}</span></div>
                      ))}
                      {o.note && <div className="text-xs text-emerald-700">„{o.note}”</div>}
                    </td>
                    <td className="px-4 py-2 text-emerald-800">
                      {o.contact_name ?? "—"}
                      {o.contact_phone && <div className="text-xs">{o.contact_phone}</div>}
                    </td>
                    <td className="px-4 py-2 text-right">
                      <div className="flex items-center justify-end gap-1.5">
                        <Link
                          href={`/csomagok?order=${o.id}`}
                          title={t("orders.glsShip")}
                          className="rounded border border-sky-400 px-2 py-1 text-sm leading-none text-sky-700 hover:bg-sky-50"
                        >
                          📦
                        </Link>
                        <button
                          onClick={() => setOrderStatus(o, "done")}
                          title={t("orders.markDone")}
                          className="rounded border border-emerald-400 px-2 py-1 text-sm leading-none hover:bg-emerald-100"
                        >
                          ✅
                        </button>
                        <button
                          onClick={() => setOrderStatus(o, "cancelled")}
                          title={t("orders.cancel")}
                          className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                        >
                          🚫
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {!partnerId && due.length > 0 && (
        <div className="mb-6 rounded-2xl border border-amber-200 bg-amber-50 shadow-sm">
          <button
            onClick={() => setShowDue((v) => !v)}
            className="flex w-full items-center justify-between px-4 py-3 text-left"
          >
            <span className="font-semibold text-amber-900">
              {t("cons.dueTitle", { count: due.length })}
            </span>
            <span className="text-amber-700">{showDue ? "▾" : "▸"}</span>
          </button>
          {showDue && (
            <div className="border-t border-amber-200">
              <div className="flex flex-wrap items-center gap-2 px-4 py-2">
                <select
                  value={dueCity}
                  onChange={(e) => setDueCity(e.target.value)}
                  className="rounded-lg border border-amber-300 bg-white px-2 py-1.5 text-xs"
                >
                  <option value="">{t("route.allCities")}</option>
                  {dueCities.map(([city, count]) => (
                    <option key={city} value={city}>{city} ({count})</option>
                  ))}
                </select>
                {routeSelected.size > 0 && (
                  <>
                    {routeSelected.size <= 10 && (
                      <button
                        onClick={openRoute}
                        className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
                      >
                        🗺 {t("route.open", { count: routeSelected.size })}
                      </button>
                    )}
                    {routeSelected.size >= 2 && (
                      <span className="flex items-center gap-1">
                        <select
                          value={weekDays}
                          onChange={(e) => setWeekDays(Number(e.target.value))}
                          className="rounded-lg border border-amber-300 bg-white px-2 py-1.5 text-xs"
                          title={t("route.weekDays")}
                        >
                          {[2, 3, 4, 5, 6].map((n) => (
                            <option key={n} value={n}>{t("route.weekDaysOpt", { n })}</option>
                          ))}
                        </select>
                        <button
                          onClick={planWeek}
                          className="rounded-lg bg-amber-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-800"
                        >
                          📅 {t("route.weekPlan")}
                        </button>
                      </span>
                    )}
                    <button
                      onClick={() => { setRouteSelected(new Set()); setWeekPlan(null); }}
                      className="rounded-lg border border-amber-300 px-2 py-1.5 text-xs text-amber-800 hover:bg-amber-100"
                    >
                      ✕
                    </button>
                  </>
                )}
                <span className="text-xs text-amber-700">{t("route.hint")}</span>
              </div>
              {weekPlan && (
                <div className="border-t border-amber-200 px-4 py-3">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-sm font-semibold text-amber-900">
                      {t("route.weekPlanTitle", { km: weekPlan.total_km ?? 0 })}
                      {weekPlan.used_roads && (
                        <span className="ml-2 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-medium text-emerald-800">
                          {t("route.roadBased")}
                        </span>
                      )}
                    </span>
                    <button
                      onClick={() => setWeekPlan(null)}
                      className="text-xs text-amber-700 hover:underline"
                    >
                      ✕ {t("common.close")}
                    </button>
                  </div>
                  <div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3">
                    {weekPlan.days.map((day, i) => (
                      <div key={i} className="rounded-xl border border-amber-200 bg-white p-3">
                        <div className="mb-2 flex items-center justify-between">
                          <span className="text-sm font-semibold text-amber-900">
                            {t("route.dayN", { n: i + 1 })}
                          </span>
                          <span className="text-xs text-amber-700">
                            {day.total_km !== null ? `${day.total_km} km` : ""}
                          </span>
                        </div>
                        <ol className="mb-2 list-inside list-decimal space-y-0.5 text-xs text-slate-700">
                          {day.stops.map((s) => (
                            <li key={s.partner_id}>
                              {s.name}
                              {!s.located && (
                                <span className="ml-1 text-amber-600">{t("route.noCoords")}</span>
                              )}
                            </li>
                          ))}
                        </ol>
                        {day.stops.some((s) => s.address) && (
                          <button
                            onClick={() => openDayRoute(day)}
                            className="rounded-lg bg-amber-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-amber-700"
                          >
                            🗺 {t("route.openDay")}
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
              <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase text-amber-700">
                    <th className="px-2 py-2"></th>
                    <th className="px-4 py-2">{t("cons.partner")}</th>
                    <th className="px-4 py-2">{t("cons.dueLast")}</th>
                    <th className="px-4 py-2">{t("cons.dueDays")}</th>
                    <th className="px-4 py-2">{t("route.forecast")}</th>
                    <th className="px-4 py-2"></th>
                  </tr>
                </thead>
                <tbody>
                  {dueFiltered.map((d) => (
                    <tr key={d.partner_id} className="border-t border-amber-100">
                      <td className="px-2 py-2">
                        {d.address && (
                          <input
                            type="checkbox"
                            checked={routeSelected.has(d.partner_id)}
                            onChange={() => toggleRoute(d.partner_id)}
                            title={t("route.addStop")}
                            className="h-4 w-4"
                          />
                        )}
                      </td>
                      <td className="px-4 py-2 font-medium text-amber-950">
                        <button
                          onClick={() => setInfoPartner(d.partner_id)}
                          className="text-left hover:underline"
                        >
                          {d.name}
                        </button>
                        {d.phone_visit && (
                          <span
                            title={t("cons.phoneVisitHint")}
                            className="ml-2 rounded bg-violet-100 px-1.5 py-0.5 text-xs font-semibold text-violet-800"
                          >
                            📞🔧 {t("cons.phoneVisit")}
                          </span>
                        )}
                        {d.partner_code && <span className="ml-2 text-xs text-amber-600">{d.partner_code}</span>}
                        {d.city && <div className="text-xs font-normal text-amber-700">{d.city}</div>}
                        {(d.tel_machines ?? 0) > 0 && (
                          <div className="mt-1 flex flex-wrap gap-1 text-[11px] font-normal">
                            {(d.tel_open_errors ?? 0) > 0 && (
                              <span className="rounded bg-rose-100 px-1.5 py-0.5 font-semibold text-rose-800" title={t("route.telErrorHint")}>
                                ⚠️ {t("route.telError", { count: d.tel_open_errors ?? 0 })}
                              </span>
                            )}
                            {d.tel_offline && (
                              <span className="rounded bg-slate-200 px-1.5 py-0.5 text-slate-700" title={t("route.telOfflineHint")}>📡 {t("route.telOffline")}</span>
                            )}
                            {d.tel_drinks_since != null && (
                              <span className="rounded bg-sky-100 px-1.5 py-0.5 text-sky-800" title={t("route.telDrinksHint")}>
                                ☕ {t("route.telDrinks", { count: d.tel_drinks_since })}
                                {d.tel_daily_drinks != null && d.tel_daily_drinks > 0 && <> · {t("route.telDaily", { count: d.tel_daily_drinks })}</>}
                              </span>
                            )}
                          </div>
                        )}
                      </td>
                      <td className="px-4 py-2 text-amber-800">
                        {d.last_settlement_at ? fmt(d.last_settlement_at) : t("cons.dueNever")}
                      </td>
                      <td className="px-4 py-2 text-amber-800">
                        {d.days_since !== null ? t("cons.dueDaysAgo", { days: d.days_since }) : "—"}
                        <div className="text-xs text-amber-600">
                          {t("cons.dueEveryWeeks", { weeks: d.interval_weeks })}
                          {d.next_due && <> · {new Date(d.next_due).toLocaleDateString(lang === "hu" ? "hu-HU" : "en-GB", { month: "short", day: "numeric", weekday: "short" })}</>}
                        </div>
                      </td>
                      <td className="px-4 py-2 text-amber-800">
                        {d.days_left !== null && d.days_left !== undefined ? (
                          <>
                            <span className={d.days_left <= 7 ? "font-semibold text-rose-800" : ""}>
                              {t("route.daysLeft", { days: d.days_left })}
                            </span>
                            {d.suggested_kg != null && d.suggested_kg > 0 && (
                              <div className="text-xs">{t("route.bring", { kg: d.suggested_kg })}</div>
                            )}
                          </>
                        ) : (
                          <span className="text-xs text-amber-600">{d.stock_products > 0 ? `${d.stock_products} ${t("route.stockShort")}` : "—"}</span>
                        )}
                      </td>
                      <td className="px-4 py-2 text-right">
                        <button
                          onClick={() => setPartnerId(d.partner_id)}
                          className="rounded bg-amber-600 px-3 py-1 text-xs font-medium text-white hover:bg-amber-700"
                        >
                          {t("cons.dueSettle")}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
            </div>
          )}
        </div>
      )}

      {partnerId && ctx && (
        <div className="mb-4 flex flex-wrap items-center gap-x-5 gap-y-1 rounded-2xl border border-slate-200 bg-white px-4 py-2.5 text-sm shadow-sm">
          <span className="text-slate-500">
            {t("cons.lastVisit")}:{" "}
            <span className="font-medium text-slate-700">
              {ctx.last_visit ? fmt(ctx.last_visit) : t("cons.dueNever")}
            </span>
          </span>
          <span className="text-slate-500">
            {t("cons.activeContracts")}:{" "}
            <span className="font-medium text-slate-700">{ctx.active_contracts}</span>
          </span>
          <span className="text-slate-500">
            {t("cons.debt")}:{" "}
            {ctx.debt > 0.5 ? (
              <button
                type="button"
                onClick={() => setShowDebt((v) => !v)}
                title={t("cons.debtDetailHint")}
                className="font-semibold text-rose-600 underline decoration-rose-300 underline-offset-2 hover:text-rose-800"
              >
                {ft(Math.round(ctx.debt))} {showDebt ? "▲" : "▼"}
              </button>
            ) : (
              <span className="font-semibold text-emerald-600">{ft(Math.round(ctx.debt))}</span>
            )}
          </span>
          <button
            type="button"
            onClick={openDelivery}
            className="ml-auto rounded-lg border border-sky-300 px-3 py-1.5 text-xs font-medium text-sky-700 hover:bg-sky-50"
          >
            🚚 {t("delivery.new")}
          </button>
        </div>
      )}

      {/* Tartozás tételesen: melyik elszámolásból, mikor, mennyi maradt */}
      {partnerId && ctx && showDebt && ctx.debt_items.length > 0 && (
        <div className="mb-4 rounded-2xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm shadow-sm">
          <div className="mb-1.5 font-semibold text-rose-800">{t("cons.debtDetailTitle")}</div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left uppercase text-rose-400">
                  <th className="py-1 pr-3">{t("cons.debtDate")}</th>
                  <th className="py-1 pr-3 text-right">{t("cons.totalGross")}</th>
                  <th className="py-1 pr-3 text-right">{t("cons.paid")}</th>
                  <th className="py-1 pr-3 text-right">{t("cons.debtRemaining")}</th>
                  <th className="py-1">{t("cons.debtDue")}</th>
                </tr>
              </thead>
              <tbody>
                {ctx.debt_items.map((d) => (
                  <tr key={d.settlement_id} className="border-t border-rose-100 text-rose-900">
                    <td className="py-1 pr-3">{fmt(d.created_at)}</td>
                    <td className="py-1 pr-3 text-right">{ft(Math.round(d.total_gross))}</td>
                    <td className="py-1 pr-3 text-right">{ft(Math.round(d.paid_amount))}</td>
                    <td className="py-1 pr-3 text-right font-semibold">{ft(Math.round(d.remaining))}</td>
                    <td className="py-1">
                      {d.due_date ?? "—"}
                      {d.due_date && new Date(d.due_date) < new Date() && (
                        <span className="ml-1 rounded bg-rose-200 px-1 py-0.5 text-[10px] font-semibold">
                          {t("cons.debtOverdue")}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Késedelmi felár: 30+ napja lejárt tartozásnál +10% minden tételre
          (ÁSZF) — a képviselő pipával kikapcsolhatja; mindkettő naplózott. */}
      {partnerId && ctx && (() => {
        const cutoff = new Date();
        cutoff.setDate(cutoff.getDate() - 30);
        const overdue = ctx.debt_items.find(
          (d) => new Date(d.due_date ?? d.created_at) <= cutoff,
        );
        if (!overdue) return null;
        return (
          <div className="mb-4 rounded-2xl border border-orange-300 bg-orange-50 px-4 py-3 text-sm text-orange-900 shadow-sm">
            <div className="font-semibold">⚠️ {t("cons.lateFeeBanner")}</div>
            <p className="mt-0.5 text-xs">
              {t("cons.lateFeeDetail", {
                date: fmt(overdue.created_at),
                due: overdue.due_date ?? "—",
                amount: ft(Math.round(overdue.remaining)),
              })}
            </p>
            <label className="mt-2 flex items-start gap-2 text-xs font-medium">
              <input
                type="checkbox"
                checked={lateFeeWaived}
                onChange={(e) => setLateFeeWaived(e.target.checked)}
                className="mt-0.5 h-4 w-4"
              />
              <span>
                {t("cons.lateFeeWaive")}
                <span className="block font-normal text-orange-700">{t("cons.lateFeeWaiveHint")}</span>
              </span>
            </label>
          </div>
        );
      })()}

      {partnerId && ctx && ctx.open_deliveries > 0 && (
        <div className="mb-4 rounded-2xl border border-sky-200 bg-sky-50 px-4 py-3 text-sm text-sky-900">
          🚚 {t("delivery.openBanner", {
            count: ctx.open_deliveries,
            net: Math.round(ctx.open_deliveries_net).toLocaleString("hu-HU"),
          })}
        </div>
      )}

      {partnerId && ctx && ctx.machines.length > 0 && (
        <div className="mb-6 overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
          <div className="flex flex-wrap items-center gap-3 px-4 pt-3">
            <p className="text-sm font-semibold">{t("cons.machinesTitle")}</p>
            {ctx?.machines.some((m) => m.reported_counters?.length) && (
              <p className="mt-1 rounded-lg border border-violet-200 bg-violet-50 px-3 py-1.5 text-xs font-medium text-violet-800">
                📣 {t("cons.reportedBanner", {
                  by: ctx.machines.find((m) => m.reported_by)?.reported_by ?? "?",
                })}
              </p>
            )}
            <button
              type="button"
              onClick={() => jumpToNextCounter()}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700"
            >
              ⏭ {t("cons.nextCounter")}
            </button>
            <label className="ml-auto flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={discountAll}
                onChange={(e) => setDiscountAll(e.target.checked)}
                className="h-4 w-4"
              />
              {t("cons.discountAll")}
            </label>
          </div>
          <p className="px-4 pb-2 text-xs text-slate-400">{t("cons.machinesHint")}</p>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                  <th className="px-4 py-2.5">{t("cons.machineBarcode")}</th>
                  <th className="px-4 py-2.5">{t("cons.machineName")}</th>
                  <th className="px-4 py-2.5">{t("cons.machinePrevAt")}</th>
                  <th className="px-4 py-2.5">{t("cons.machinePrevCounter")}</th>
                  <th className="px-4 py-2.5">{t("cons.machineNewCounter")}</th>
                  <th className="px-4 py-2.5">{t("cons.machineBrewed")}</th>
                  <th className="px-4 py-2.5">{t("cons.machineService")}</th>
                  <th className="px-4 py-2.5 text-right">{t("cons.portionPrice")}</th>
                  <th className="px-4 py-2.5 text-right">{t("cons.amountNet")}</th>
                </tr>
              </thead>
              <tbody>
                {machinePreview.rows.map((m) => (
                  <tr key={m.asset_id} className="border-b border-slate-100 last:border-0">
                    <td className="px-4 py-2.5 font-mono text-xs">{m.barcode}</td>
                    <td className="px-4 py-2.5">
                      <div className="font-medium">
                        {m.name}
                        {m.swapped && (
                          <span
                            title={t("cons.swappedHint")}
                            className="ml-2 rounded bg-amber-100 px-1.5 py-0.5 text-[11px] font-medium text-amber-800"
                          >
                            🔁 {t("cons.swapped")}
                          </span>
                        )}
                        {m.swapped && m.swap_counter_pending && (
                          <span className="ml-1 rounded-full bg-rose-100 px-2 py-0.5 text-[11px] font-semibold text-rose-800" title={t("cons.swapCounterPendingHint")}>
                            ⏳ {t("cons.swapCounterPending")}
                          </span>
                        )}
                      </div>
                      <SearchSelect
                        items={[
                          // a gép csak KÁVÉT (bizományos terméket) főzhet — a
                          // darabra menő egyéb termék (pl. tejszín) nem opció
                          ...stock.filter((s) => s.is_consignment).map((s) => ({
                            id: s.product_id, label: s.product_name,
                            sublabel: contractedIds.has(s.product_id)
                              ? `☕ ${t("cons.contractedCoffee")}`
                              : t("cons.partnerStockGroup"),
                            keywords: products.find((x) => x.id === s.product_id)?.code ?? null,
                          })),
                          ...activeProducts
                            .filter((p) => p.is_consignment && !stock.some((s) => s.product_id === p.id))
                            .map((p) => ({
                              id: p.id, label: p.name,
                              sublabel: contractedIds.has(p.id) ? `☕ ${t("cons.contractedCoffee")}` : p.category,
                              keywords: p.code,
                            })),
                        ]}
                        value={machineProducts[m.asset_id] ?? ""}
                        onChange={(id) =>
                          setMachineProducts({ ...machineProducts, [m.asset_id]: id })
                        }
                        placeholder={t("cons.machineProductChoose")}
                        className="mt-0.5 max-w-52 text-xs"
                      />
                    </td>
                    <td className="px-4 py-2.5 text-xs text-slate-500">
                      {m.last_settled_at ? fmt(m.last_settled_at) : "—"}
                    </td>
                    <td className="px-4 py-2.5 tabular-nums text-slate-600">{m.displayPrev}</td>
                    <td className="px-4 py-2.5">
                      {m.counter_count > 1 ? (
                        <div className="space-y-1">
                          {machineInputs[m.asset_id]?.newCounters.map((v, i) => {
                            const d = m.detail?.[i];
                            return (
                              <div key={i} className="flex items-center gap-2">
                                <span
                                  className="w-32 shrink-0 truncate text-right text-xs tabular-nums text-slate-500"
                                  title={m.counter_names?.[i] ?? undefined}
                                >
                                  {(m.counter_names?.[i]?.trim() || `${i + 1}.`)} · {m.counters?.[i] ?? 0} →
                                </span>
                                <input
                                  type="number" min={0}
                                  data-counter-input={`${m.asset_id}-${i}`}
                                  value={v}
                                  onChange={(e) => {
                                    const inp = machineInputs[m.asset_id];
                                    const next = [...inp.newCounters];
                                    next[i] = e.target.value;
                                    setMachineInputs({ ...machineInputs, [m.asset_id]: { ...inp, newCounters: next } });
                                  }}
                                  onKeyDown={(e) => {
                                    if (e.key === "Enter") { e.preventDefault(); jumpToNextCounter(e.currentTarget); }
                                  }}
                                  placeholder={String(m.counters?.[i] ?? "")}
                                  className="w-20 rounded-lg border border-slate-300 px-2 py-1.5"
                                />
                                <span className="whitespace-nowrap text-xs tabular-nums text-slate-500">
                                  {d && d.nv !== null
                                    ? d.control
                                      ? m.filled && Math.abs(d.diff - m.brewed) < 0.5
                                        ? `${d.diff} · ${t("cons.controlCounter")} ✓`
                                        : `${d.diff} · ${t("cons.controlCounter")} ⚠️ (${m.brewed})`
                                      : d.price !== null
                                        ? `${d.diff} × ${Math.round(d.price * 100) / 100} Ft = ${ft(Math.round(d.amount))}`
                                        : `${d.diff} ${t("cons.portionsShort")}`
                                    : ""}
                                </span>
                              </div>
                            );
                          })}
                        </div>
                      ) : (
                        <input
                          type="number" min={0}
                          data-counter-input={m.asset_id}
                          value={machineInputs[m.asset_id]?.newCounter ?? ""}
                          onChange={(e) =>
                            setMachineInputs({
                              ...machineInputs,
                              [m.asset_id]: { ...machineInputs[m.asset_id], newCounter: e.target.value },
                            })
                          }
                          onKeyDown={(e) => {
                            if (e.key === "Enter") { e.preventDefault(); jumpToNextCounter(e.currentTarget); }
                          }}
                          placeholder={String(m.prev_counter)}
                          className={`w-24 rounded-lg border px-2 py-1.5 ${m.belowPrev ? "border-rose-400 bg-rose-50" : "border-slate-300"}`}
                        />
                      )}
                      {m.belowPrev && (
                        <div className="mt-0.5 text-xs text-rose-600">{t("cons.machineBelowPrev")}</div>
                      )}
                    </td>
                    <td className="px-4 py-2.5 tabular-nums">
                      {m.filled ? m.brewed : <span className="text-slate-300">—</span>}
                    </td>
                    <td className="px-4 py-2.5">
                      <input
                        type="number" min={0}
                        value={machineInputs[m.asset_id]?.service ?? ""}
                        onChange={(e) =>
                          setMachineInputs({
                            ...machineInputs,
                            [m.asset_id]: { ...machineInputs[m.asset_id], service: e.target.value },
                          })
                        }
                        placeholder="0"
                        title={t("cons.machineServiceHint")}
                        className="w-16 rounded-lg border border-slate-300 px-2 py-1.5"
                      />
                    </td>
                    <td className="px-4 py-2.5 text-right tabular-nums text-slate-700">
                      {/* Az adagár NEM módosítható itt — a szerződésben (vagy a
                          partner-áraknál) beállított ár érvényes minden
                          számlálóra. */}
                      <span title={t("cons.fixedPriceHint")}>
                        {m.contractDefault != null
                          ? String(m.contractDefault)
                          : m.autoPrice !== null
                            ? String(m.autoPrice)
                            : "?"}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-right font-medium tabular-nums">
                      {m.filled ? (m.price !== null ? ft(Math.round(m.amount)) : "?") : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {partnerId && !isCustomer && (
        <div className="mb-6 overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-left text-xs uppercase text-slate-500">
                <th className="px-4 py-3">{t("cons.name")}</th>
                <th className="px-4 py-3">{t("prices.unitPrice")}</th>
                <th className="px-4 py-3">{t("cons.bookQty")}</th>
                <th className="px-4 py-3">{t("cons.portionsAvail")}</th>
                <th className="px-4 py-3">{t("cons.counterPortions")}</th>
                <th className="px-4 py-3">{t("cons.consumed")}</th>
                <th className="px-4 py-3">{t("cons.physicalQty")}</th>
                <th className="px-4 py-3">{t("cons.stockDiff")}</th>
                <th className="px-4 py-3">{t("cons.portions")}</th>
                <th className="px-4 py-3">{t("cons.amountNet")}</th>
                <th className="px-4 py-3">{t("cons.handover")}</th>
              </tr>
            </thead>
            <tbody>
              {/* Kávé (adagra) elöl; alatta elkülönítve az egyéb, darabra menő
                  termékek — ezek fogyás × egységár alapon számolódnak el. */}
              {[...preview.rows]
                .sort((a, b) => Number(b.is_consignment) - Number(a.is_consignment))
                .map((s, idx, arr) => (
                <Fragment key={s.product_id}>
                {!s.is_consignment && (idx === 0 || arr[idx - 1].is_consignment) && (
                  <tr className="border-b border-slate-200 bg-slate-50">
                    <td colSpan={11} className="px-4 py-2 text-xs font-semibold uppercase text-slate-500">
                      🧃 {t("cons.otherProducts")}
                    </td>
                  </tr>
                )}
                <tr className="border-b border-slate-100 last:border-0">
                  <td className="px-4 py-3 font-medium">
                    {s.product_name}
                    {s.pooledPrimary && (
                      <span
                        title={t("cons.pooledPrimaryHint", { count: pooled.count })}
                        className="ml-2 rounded bg-violet-100 px-1.5 py-0.5 text-xs font-semibold text-violet-800"
                      >
                        Σ {t("cons.pooledBadge", { count: pooled.count })}
                      </span>
                    )}
                    {s.pooledHidden && (
                      <span
                        title={t("cons.pooledHiddenHint")}
                        className="ml-2 rounded bg-slate-100 px-1.5 py-0.5 text-xs text-slate-500"
                      >
                        ↳ ☕ {t("cons.pooledHidden")}
                      </span>
                    )}
                    {contractedIds.has(s.product_id) && (
                      <span
                        title={t("cons.contractedCoffeeHint")}
                        className="ml-2 rounded bg-indigo-100 px-1.5 py-0.5 text-xs font-semibold text-indigo-800"
                      >
                        ☕ {t("cons.contractedCoffee")}
                      </span>
                    )}
                    <button
                      onClick={() =>
                        extraProducts.includes(s.product_id)
                          ? removeExtraProduct(s.product_id)
                          : deleteStockRow(s)
                      }
                      title={t("common.delete")}
                      className="ml-2 rounded px-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                    >
                      ✕
                    </button>
                  </td>
                  <td className="px-4 py-3 tabular-nums text-slate-700">
                    {/* Fix ár: a szerződéses / partner-ár érvényes, itt nem
                        írható át. */}
                    <span title={t("cons.fixedPriceHint")}>{s.price_per_portion}</span>
                    {s.has_price_override && (
                      <span title={t("prices.overrideHint", { base: ft(s.base_price_per_portion) })} className="ml-1 text-xs text-indigo-600">*</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {s.pooledPrimary ? (
                      <span title={t("cons.pooledPrimaryHint", { count: pooled.count })} className="font-semibold text-violet-800">
                        {Math.round(pooled.qty * 100) / 100} {s.unit}
                      </span>
                    ) : (
                      <>{s.quantity} {s.unit}</>
                    )}
                    {s.quantity > 0 && !extraProducts.includes(s.product_id) && (
                      <button
                        onClick={() => openStockReturn(s.product_id, s.quantity)}
                        title={t("cons.returnRowHint")}
                        className="ml-2 rounded border border-amber-300 px-1.5 py-0.5 text-xs leading-none text-amber-700 hover:bg-amber-50"
                      >
                        ↩
                      </button>
                    )}
                    <button
                      onClick={() => setStockMin(s)}
                      title={t("cons.minStockHint")}
                      className={`ml-2 rounded border px-1.5 py-0.5 text-xs leading-none hover:bg-slate-100 ${s.min_quantity != null ? "border-amber-300 text-amber-700" : "border-slate-300 text-slate-400"}`}
                    >
                      ⚠ {s.min_quantity != null ? `${s.min_quantity} ${s.unit}` : "—"}
                    </button>
                  </td>
                  <td className="px-4 py-3 text-slate-500">{s.is_consignment ? s.portions_available : "—"}</td>
                  <td className="px-4 py-3">
                    {s.pooledHidden ? (
                      <span className="text-slate-300">☕→Σ</span>
                    ) : !s.is_consignment ? (
                      <span className="text-slate-300">—</span>
                    ) : s.fromMachines ? (
                      <span
                        title={t("cons.fromMachinesHint")}
                        className="rounded bg-indigo-50 px-2 py-1 text-xs font-medium text-indigo-700"
                      >
                        ⚙ {s.portions.toFixed(0)}
                      </span>
                    ) : (
                      <input
                        type="number"
                        min={0}
                        step="1"
                        value={counters[s.product_id] ?? ""}
                        onChange={(e) => setCounters({ ...counters, [s.product_id]: e.target.value })}
                        placeholder="—"
                        title={t("cons.counterHint")}
                        className="w-24 rounded-lg border border-slate-300 px-2 py-1.5"
                      />
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {/* FOGYÁS: a számlálók normája szerint kg-ban; számláló
                        nélkül a mért (könyv − fizikai) fogyás. */}
                    {s.consumedKgByCounter !== null && s.consumedKgByCounter !== undefined ? (
                      <span title={t("cons.consumedByCounterHint")} className="font-medium text-slate-700">
                        {s.consumedKgByCounter.toFixed(1)} {s.unit}
                      </span>
                    ) : s.is_consignment && (physical[s.product_id] ?? "") !== "" ? (
                      `${s.consumed.toFixed(1)} ${s.unit}`
                    ) : (
                      "—"
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {s.pooledHidden ? (
                      <span title={t("cons.pooledHiddenHint")} className="text-slate-300">☕→Σ</span>
                    ) : s.is_consignment ? (
                      <>
                        <input
                          type="number"
                          min={0}
                          step="0.01"
                          value={physical[s.product_id] ?? ""}
                          onChange={(e) => setPhysical({ ...physical, [s.product_id]: e.target.value })}
                          placeholder={`${s.quantity} ${s.unit}`}
                          className="w-28 rounded-lg border border-slate-300 px-2 py-1.5"
                        />
                        {s.expectedRemaining !== null && s.expectedRemaining !== undefined && (
                          <div
                            title={t("cons.expectedStockHint")}
                            className="mt-0.5 text-xs text-slate-400"
                          >
                            {t("cons.expectedStock")}: {s.expectedRemaining.toFixed(1)} {s.unit}
                          </div>
                        )}
                      </>
                    ) : (
                      <span title={t("cons.noInventoryHint")} className="text-slate-300">—</span>
                    )}
                  </td>
                  <td className="px-4 py-3">
                    {/* ELTÉRÉS: kék = stimmel, zöld = többlet, piros = hiány */}
                    {s.stockDiff === null || s.stockDiff === undefined ? (
                      "—"
                    ) : Math.abs(s.stockDiff) < 0.05 ? (
                      <span title={t("cons.stockDiffOkHint")} className="rounded bg-sky-100 px-2 py-1 text-xs font-semibold text-sky-800">
                        ✓ {s.stockDiff >= 0 ? "+" : ""}{s.stockDiff.toFixed(2)} kg
                      </span>
                    ) : s.stockDiff > 0 ? (
                      <span title={t("cons.stockDiffPlusHint")} className="rounded bg-emerald-100 px-2 py-1 text-xs font-semibold text-emerald-800">
                        +{s.stockDiff.toFixed(2)} kg
                      </span>
                    ) : (
                      <div className="space-y-1">
                        <span title={t("cons.stockDiffMinusHint")} className="rounded bg-rose-100 px-2 py-1 text-xs font-semibold text-rose-800">
                          −{(s.shortageKg ?? 0).toFixed(2)} kg
                        </span>
                        <div className="flex items-center gap-1 text-xs">
                          <input
                            type="number"
                            min={0}
                            step="1"
                            value={kgPrices[s.product_id] ?? ""}
                            onChange={(e) => setKgPrices({ ...kgPrices, [s.product_id]: e.target.value })}
                            placeholder={String(Math.round(s.defaultKgPrice ?? 0))}
                            title={t("cons.shortageKgPriceHint")}
                            className="w-20 rounded border border-rose-300 px-1.5 py-1"
                          />
                          <span className="text-slate-400">Ft/kg</span>
                          <span className="font-semibold text-rose-700">
                            = {ft(Math.round(s.shortageAmount ?? 0))}
                          </span>
                        </div>
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3">{s.is_consignment && s.filled ? s.portions.toFixed(0) : "—"}</td>
                  <td className="px-4 py-3 font-medium">{s.is_consignment && s.filled ? ft(Math.round(s.amount)) : "—"}</td>
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-1">
                      <input
                        type="number"
                        min={0}
                        step="0.01"
                        data-handover-input={s.product_id}
                        value={handovers[s.product_id]?.qty ?? ""}
                        onChange={(e) =>
                          setHandovers({
                            ...handovers,
                            [s.product_id]: { ...(handovers[s.product_id] ?? { cost: "" }), qty: e.target.value },
                          })
                        }
                        placeholder="0"
                        title={t("cons.handoverHint")}
                        className="w-20 rounded-lg border border-slate-300 px-2 py-1.5"
                      />
                      <span className="text-xs text-slate-400">{s.unit}</span>
                    </div>
                    {/* Nem-bizományos termék: az átadás azonnal fizetendő —
                        egységár (felülírható) + sor-összeg */}
                    {(() => {
                      const p = products.find((x) => x.id === s.product_id);
                      const h = handovers[s.product_id];
                      if (!p || p.is_consignment || !h || h.qty === "" || Number(h.qty) <= 0) return null;
                      const vatMul = 1 + (p.vat_percent ?? 27) / 100;
                      const defGross = Math.round(s.price_per_portion * vatMul);
                      const unitGross = (h.price ?? "") !== "" ? Number(h.price) : defGross;
                      return (
                        <div className="mt-1 flex items-center gap-1 text-xs">
                          <span className="rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-800">💰 {t("cons.handoverPayableGross")}</span>
                          <input
                            type="number"
                            min={0}
                            step="1"
                            value={h.price ?? ""}
                            onChange={(e) =>
                              setHandovers({
                                ...handovers,
                                [s.product_id]: { ...h, price: e.target.value },
                              })
                            }
                            placeholder={String(defGross)}
                            title={t("cons.handoverPriceGrossHint")}
                            className="w-20 rounded border border-amber-300 px-1.5 py-1"
                          />
                          <span className="font-semibold text-amber-900">= {ft(Math.round(Number(h.qty) * unitGross))}</span>
                        </div>
                      );
                    })()}
                  </td>
                </tr>
                </Fragment>
              ))}
              {stockRows.length === 0 && (
                <tr><td colSpan={11} className="px-4 py-6 text-center text-slate-400">{t("cons.noStockAddBelow")}</td></tr>
              )}
            </tbody>
          </table>
          {/* Az előző elszámolás óta szállítólevélen átadott áru — az
              elszámolás automatikusan kiszámlázza, itt csak látszik. */}
          {(ctx?.open_delivery_items?.length ?? 0) > 0 && (
            <div className="border-t border-slate-100 px-4 py-2.5">
              <p className="mb-1 text-xs font-semibold uppercase text-slate-500">
                🚚 {t("cons.deliveredSinceLast")}
              </p>
              <div className="space-y-0.5 text-sm">
                {ctx!.open_delivery_items.map((it, i) => (
                  <p key={i} className="text-slate-600">
                    {it.product_name} — {it.quantity} × {ft(Math.round(it.unit_price))} ={" "}
                    <span className="font-medium">{ft(Math.round(it.amount_net))}</span>
                    <span className="ml-2 text-xs text-slate-400">({it.serial})</span>
                  </p>
                ))}
              </div>
            </div>
          )}

          {/* Termék felvétele a leltárba — készlet-sor nélküli partnernél is */}
          <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 px-4 py-2.5">
            <SearchSelect
              items={activeProducts
                .filter((p) => !stockRows.some((s) => s.product_id === p.id))
                .map((p) => ({
                  id: p.id, label: p.name, sublabel: p.category,
                  badge: p.code || p.unit, keywords: p.code,
                }))}
              value={addProductId}
              onChange={setAddProductId}
              placeholder={t("cons.addProductChoose")}
              className="w-72 text-sm"
            />
            <button
              type="button"
              disabled={!addProductId}
              onClick={() => {
                if (!addProductId) return;
                const pid = addProductId;
                setExtraProducts((xs) => [...xs, pid]);
                setAddProductId("");
                // a kurzor egyből az új sor ÁTADOTT mennyiség-mezőjére ugrik
                setTimeout(() => {
                  document
                    .querySelector<HTMLInputElement>(`input[data-handover-input="${pid}"]`)
                    ?.focus();
                }, 60);
              }}
              className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-40"
            >
              {t("cons.addProduct")}
            </button>
            <span className="text-xs text-slate-400">{t("cons.addProductHint")}</span>
          </div>
          {(stockRows.length > 0 || (ctx?.machines.length ?? 0) > 0) && (
            <div className="space-y-3 border-t border-slate-200 px-4 py-3">
              {/* Összesítő: elszámolás + tartozás = összes fizetendő, fizetve */}
              {handoverSale.items.length > 0 && (
                <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-1 text-sm">
                  <span className="rounded bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800">💰 {t("cons.handoverSaleTitle")}</span>
                  {handoverSale.items.map((it) => (
                    <span key={it.product_id} className="text-amber-800">
                      {it.name}: {it.qty} {it.unit} × {ft(Math.round(it.unitGross))} = <span className="font-semibold">{ft(Math.round(it.amountGross))}</span>
                    </span>
                  ))}
                </div>
              )}
              {openDeliveryGross > 0 && (
                <div className="flex flex-wrap items-center justify-end gap-x-3 text-sm">
                  <span className="rounded bg-sky-100 px-2 py-0.5 text-xs font-medium text-sky-800">🚚 {t("cons.openDeliveriesGross")}</span>
                  <span className="font-semibold text-sky-900">{ft(Math.round(openDeliveryGross))}</span>
                </div>
              )}
              {preview.shortageNet > 0 && (
                <div className="flex flex-wrap items-center justify-end gap-x-3 text-sm">
                  <span
                    title={t("cons.shortageTotalHint")}
                    className="rounded bg-rose-100 px-2 py-0.5 text-xs font-medium text-rose-800"
                  >
                    ⚠ {t("cons.shortageTotal")}
                  </span>
                  <span className="font-semibold text-rose-700">{ft(Math.round(preview.shortageNet))} {t("cons.netSuffix")}</span>
                </div>
              )}
              <div className="flex flex-wrap items-center justify-end gap-x-6 gap-y-1 text-sm">
                <span className="text-slate-500">
                  {t("cons.amountNet")}:{" "}
                  <span className="font-semibold text-slate-800">{ft(Math.round(preview.net + handoverSale.net))}</span>
                </span>
                <span className="text-slate-500">
                  {t("cons.grossEstimate")}:{" "}
                  <span className="font-semibold text-slate-800">{ft(grossEstimate)}</span>
                </span>
                {(ctx?.debt ?? 0) > 0.5 && (
                  <span className="text-slate-500">
                    {t("cons.debt")}:{" "}
                    <span className="font-semibold text-rose-600">{ft(Math.round(ctx!.debt))}</span>
                  </span>
                )}
                <span className="text-slate-600">
                  {exactReady ? t("cons.totalPayableExact") : t("cons.totalPayableEst")}:{" "}
                  <span className={`text-base font-bold ${exactReady ? "text-emerald-700" : "text-indigo-700"}`}>
                    {ft(exactPayable ?? totalPayable)}
                  </span>
                  {exactState === "loading" && (
                    <span className="ml-1 text-xs text-slate-400">{t("cons.exactCalc")}</span>
                  )}
                </span>
                <label className="flex items-center gap-1.5 text-slate-600">
                  {t("cons.paidAmount")}:
                  <input
                    type="number"
                    min={0}
                    value={paidAmount}
                    onChange={(e) => setPaidAmount(e.target.value)}
                    placeholder={t("cons.paidAmountPh")}
                    title={t("cons.paidAmountHint")}
                    className="w-32 rounded-lg border border-slate-300 px-2 py-1.5"
                  />
                  <span className="text-xs text-slate-400">Ft</span>
                </label>
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <select
                  value={payment}
                  onChange={(e) => setPayment(e.target.value as (typeof PAYMENTS)[number])}
                  disabled={discountAll}
                  title={discountAll ? t("cons.noVatCashOnly") : undefined}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:opacity-60"
                >
                  {PAYMENTS.map((m) => (
                    <option key={m} value={m}>{t(`cons.payments.${m}`)}</option>
                  ))}
                </select>
                {payment === "transfer" && (
                  <label
                    className="flex items-center gap-1.5 text-xs text-slate-600"
                    title={t("cons.dueDaysHint")}
                  >
                    {t("cons.dueDaysLabel")}
                    <input
                      type="number"
                      min={1}
                      max={120}
                      value={dueDays}
                      onChange={(e) => setDueDays(e.target.value)}
                      placeholder="8"
                      className="w-16 rounded-lg border border-slate-300 px-2 py-1.5"
                    />
                    <span className="text-slate-400">{t("cons.dueDaysUnit")}</span>
                  </label>
                )}
                {ctx?.auto_billing && (
                  <span
                    title={t("cons.autoBillingHint")}
                    className="rounded bg-violet-100 px-2 py-1 text-xs font-medium text-violet-800"
                  >
                    ⚡ {t("cons.autoBillingBadge")}
                  </span>
                )}
                {(ctx?.auto_billing || (ctx?.invoice_norma ?? null) !== null) && (
                  <label className="flex items-center gap-1.5 text-xs text-slate-700" title={t("cons.invoiceEmailsHint")}>
                    ✉ {t("cons.invoiceEmails")}
                    <input
                      type="text"
                      value={invoiceEmailsValue}
                      onChange={(e) => setInvoiceEmailsEdit({ partner: partnerId, value: e.target.value })}
                      placeholder={t("cons.invoiceEmailsPh")}
                      className="w-64 max-w-full rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                    />
                  </label>
                )}
                <label
                  className="flex items-center gap-1.5 text-xs text-sky-800"
                  title={t("cons.shipGlsHint")}
                >
                  <input
                    type="checkbox"
                    checked={shipGls}
                    onChange={(e) => setShipGls(e.target.checked)}
                    className="h-4 w-4"
                  />
                  📦 {t("cons.shipGls")}
                </label>
                {noVat && (
                  <span className="rounded bg-amber-100 px-2 py-1 text-xs font-medium text-amber-800">
                    {t("cons.noVatBadge")}
                  </span>
                )}
                <input
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder={t("cons.notes")}
                  className="min-w-40 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
                />
                <button
                  onClick={() => void createSettlement()}
                  disabled={
                    busy ||
                    (stockRows.every((s) => physical[s.product_id] === "" || physical[s.product_id] === undefined) &&
                      machinePreview.rows.every((r) => !r.filled))
                  }
                  className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  {busy ? t("common.saving") : t("cons.createSettlement")}
                </button>
              </div>
              {ctx?.minimum_preview && ctx.minimum_preview.mode === "portions" && (() => {
                const mp = ctx.minimum_preview;
                const billedTotal = Object.values(machinePreview.billedByProduct).reduce((a, b) => a + b, 0);
                const shortfall = Math.max((mp.due_portions ?? 0) - billedTotal, 0);
                const est = mp.below_price != null ? Math.round(shortfall * mp.below_price) : null;
                return (
                  <p className={`rounded-lg px-2 py-1 text-xs ${shortfall > 0 ? "bg-amber-50 text-amber-800" : "bg-emerald-50 text-emerald-800"}`}>
                    📏 {t("cons.minPreview", { min: mp.min_portions ?? 0, days: mp.days, due: mp.due_portions ?? 0, billed: Math.round(billedTotal) })}
                    {shortfall > 0
                      ? ` — ${mp.conditional_rent ? t("cons.minPreviewRent") : t("cons.minPreviewShort", { n: Math.round(shortfall), price: mp.below_price ?? "?", amount: est != null ? est.toLocaleString("hu-HU") : "?" })}`
                      : ` — ${t("cons.minPreviewOk")}`}
                    {mp.price_is_fallback && shortfall > 0 ? ` ${t("cons.minPreviewFallback")}` : ""}
                  </p>
                );
              })()}
              {exactReady && (() => {
                const contract = exact!.lines.filter((l) => l.is_contract);
                return (
                  <p className="rounded-lg bg-emerald-50 px-2 py-1 text-xs text-emerald-900">
                    ✅ {t("cons.exactTitle", { gross: ft(Math.round(exact!.total_gross)) })}
                    {contract.length > 0
                      ? ` — ${t("cons.exactLines")}: ${contract.map((l) => `${l.product_name} ${ft(Math.round(l.amount_gross))}`).join(" · ")}`
                      : ` — ${t("cons.exactNoLines")}`}
                    {exact!.late_fee_pct ? ` · ${t("cons.exactLateFee", { pct: exact!.late_fee_pct })}` : ""}
                    {exact!.debt_before > 0.5 ? ` · ${t("cons.debt")}: ${ft(Math.round(exact!.debt_before))}` : ""}
                  </p>
                );
              })()}
              {/* 204. kör: a megjegyzésbe írt kávé-kg nem könyvel semmit — figyelmeztetés, ha az Átadott kávé mező üres */}
              {/\d+([.,]\d+)?\s*kg/i.test(note) && !stockRows.some((sr) => sr.is_consignment && Number(handovers[sr.product_id]?.qty) > 0) && (
                <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm font-medium text-amber-800">⚠ {t("cons.noteKgWarn")}</p>
              )}
              <p className="text-xs text-slate-400">{exactReady ? t("cons.summaryHintExact") : t("cons.summaryHint")}</p>
            </div>
          )}
        </div>
      )}

      <div className="mb-2 flex items-center gap-3">
        <h2 className="font-semibold">{t("cons.history")}</h2>
        <select
          value={companyFilter}
          onChange={(e) => setCompanyFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs"
        >
          <option value="">{t("partners.allCompanies")}</option>
          <option value="xp">{COMPANY_SHORT.xp}</option>
          <option value="pc">{COMPANY_SHORT.pc}</option>
        </select>
        <select value={histAgent} onChange={(e) => setHistAgent(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs" title={t("cons.filterAgent")}>
          <option value="">{t("cons.filterAgentAll")}</option>
          {histAgents.filter((a) => a.user_id).map((a) => <option key={a.user_id!} value={a.user_id!}>{a.name} ({a.count})</option>)}
        </select>
        <input type="date" value={histFrom} onChange={(e) => setHistFrom(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs" title={t("cons.filterFrom")} />
        <span className="text-xs text-slate-400">→</span>
        <input type="date" value={histTo} onChange={(e) => setHistTo(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs" title={t("cons.filterTo")} />
        <input value={histText} onChange={(e) => setHistText(e.target.value)} placeholder={t("cons.filterPartner")} className="w-44 rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs" />
        {(histAgent || histFrom || histTo || histText) && (
          <button type="button" onClick={() => { setHistAgent(""); setHistFrom(""); setHistTo(""); setHistText(""); }} className="text-xs text-indigo-600 hover:underline">{t("cons.filterClear")}</button>
        )}
        {selected.size > 0 && (
          <button
            onClick={bulkDelete}
            className="rounded-lg bg-red-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-red-700"
          >
            {t("bulk.deleteSelected", { count: selected.size })}
          </button>
        )}
      </div>
      <IconLegend
        items={[
          { icon: "📄", label: t("cons.receiptPdf") },
          { icon: "✍", label: t("cons.signBtn") },
          { icon: "✉", label: t("cons.emailBtn") },
          { icon: "✓", label: t("cons.legendDone") },
        ]}
      />
      <div className="rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase text-slate-500">
                {canDelete && (
                <th className="sticky top-0 z-10 w-8 border-b border-slate-200 bg-white px-3 py-3">
                  <input
                    type="checkbox"
                    checked={history.length > 0 && history.every((s) => selected.has(s.id))}
                    onChange={(e) =>
                      setSelected(e.target.checked ? new Set(history.map((s) => s.id)) : new Set())
                    }
                    className="h-4 w-4"
                  />
                </th>
                )}
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("cons.date")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("cons.partner")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("cons.payment")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3 text-right">{t("cons.total")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3"></th>
              </tr>
            </thead>
            <tbody>
              {history.filter((s) => !histText.trim() || (s.partner_name ?? "").toLowerCase().includes(histText.trim().toLowerCase()) || s.settled_by_name.toLowerCase().includes(histText.trim().toLowerCase())).map((s) => (
                <tr key={s.id} id={`settlement-${s.id}`} className={`border-b border-slate-100 last:border-0 ${highlightId === s.id ? "bg-amber-50 ring-2 ring-inset ring-amber-400" : ""}`}>
                  {canDelete && (
                  <td className="px-3 py-3">
                    <input
                      type="checkbox"
                      checked={selected.has(s.id)}
                      onChange={() => toggleSelect(s.id)}
                      className="h-4 w-4"
                    />
                  </td>
                  )}
                  <td className="px-4 py-3 whitespace-nowrap">
                    <button type="button" onClick={() => void openDetail(s)} title={t("cons.detailOpen")} className="font-medium text-indigo-700 hover:underline">
                      🔍 {fmt(s.created_at)}
                    </button>
                    <div className="text-xs text-slate-400">
                      {s.previous_at
                        ? t("cons.prevSettlementAt", { date: fmt(s.previous_at) })
                        : t("cons.prevSettlementFirst")}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <button
                      onClick={() => setInfoPartner(s.partner_id)}
                      className="text-left font-medium text-indigo-700 hover:underline"
                    >
                      {s.partner_name}
                    </button>
                    <div className="flex items-center gap-1.5 text-xs text-slate-400">
                      <span>{s.settled_by_name}</span>
                      {s.invoicing_company && (
                        <span
                          title={COMPANIES[s.invoicing_company]}
                          className={`rounded px-1 py-0.5 text-[10px] font-medium ${COMPANY_CHIP[s.invoicing_company]}`}
                        >
                          {COMPANY_SHORT[s.invoicing_company]}
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3">{t(`cons.payments.${s.payment_method}`)}</td>
                  <td className="px-4 py-3 text-right font-medium">
                    {ft(s.total_gross)}
                    {s.paid_amount !== null &&
                      s.total_gross + (s.debt_before ?? 0) - s.paid_amount > 0.5 && (
                      <div
                        title={t("cons.debtLeftHint")}
                        className="mt-0.5 text-xs font-semibold text-rose-600"
                      >
                        {t("cons.debtLeft", {
                          amount: Math.round(
                            s.total_gross + (s.debt_before ?? 0) - s.paid_amount,
                          ).toLocaleString("hu-HU"),
                        })}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex items-center justify-end gap-1.5">
                      <button
                        onClick={() => downloadReceipt(s)}
                        title={`${t("cons.receiptPdf")} — ${t("cons.printHint")}`}
                        className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                      >
                        📄🖨
                      </button>
                      {s.billingo_document_id && (
                        <button
                          onClick={() => void openInvoiceLink(s.id)}
                          title={t("cons.invoiceLinkHint")}
                          className="rounded border border-emerald-300 px-2 py-1 text-sm leading-none text-emerald-700 hover:bg-emerald-50"
                        >
                          🔗
                        </button>
                      )}
                      {s.has_signature ? (
                        <span title={t("cons.signed")} className="rounded bg-slate-100 px-2 py-1 text-sm leading-none text-slate-600">✍✓</span>
                      ) : (
                        <button
                          onClick={() => { setSigning(s); setSignature(null); }}
                          title={t("cons.signBtn")}
                          className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                        >
                          ✍
                        </button>
                      )}
                      <button
                        onClick={() => emailReceipt(s)}
                        title={s.receipt_sent_at ? t("cons.emailSentAt", { at: fmt(s.receipt_sent_at) }) : t("cons.emailBtn")}
                        className={`rounded border px-2 py-1 text-sm leading-none hover:bg-slate-100 ${s.receipt_sent_at ? "border-emerald-300 text-emerald-700" : "border-slate-300"}`}
                      >
                        ✉{s.receipt_sent_at ? "✓" : ""}
                      </button>
                      {cashbookOn && !s.no_vat && (
                        <button
                          onClick={() => pushCashbook(s)}
                          title={
                            s.cashbook_sent_at
                              ? t("cons.cashbookSentAt", { at: fmt(s.cashbook_sent_at) })
                              : t("cons.cashbookBtn")
                          }
                          className={`rounded border px-2 py-1 text-sm leading-none hover:bg-slate-100 ${
                            s.cashbook_status === "error"
                              ? "border-rose-300 text-rose-700"
                              : s.cashbook_sent_at
                                ? "border-emerald-300 text-emerald-700"
                                : "border-slate-300"
                          }`}
                        >
                          📚{s.cashbook_status === "error" ? "!" : s.cashbook_sent_at ? "✓" : ""}
                        </button>
                      )}
                      {s.no_vat ? (
                        <span className="rounded bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800">
                          {t("cons.noVatBadge")}
                        </span>
                      ) : s.invoiced ? (
                        <>
                          <button
                            onClick={() => downloadInvoicePdf(s)}
                            title={t("cons.invoicePdfBtn")}
                            className="rounded border border-emerald-300 px-2 py-1 text-sm leading-none text-emerald-700 hover:bg-emerald-50"
                          >
                            🧾
                          </button>
                          <button
                            onClick={() => resendInvoiceEmail(s)}
                            title={t("cons.invoiceResendBtn")}
                            className="rounded border border-emerald-300 px-2 py-1 text-sm leading-none text-emerald-700 hover:bg-emerald-50"
                          >
                            🧾✉
                          </button>
                          {role === "admin" && (
                            <button
                              onClick={() => stornoInvoice(s)}
                              title={t("cons.stornoBtn")}
                              className="rounded border border-rose-300 px-2 py-1 text-sm leading-none text-rose-700 hover:bg-rose-50"
                            >
                              🧾✖
                            </button>
                          )}
                          <span className="rounded bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-800" title={s.billingo_document_number ?? undefined}>
                            {t("cons.invoiced")}{s.billingo_document_number ? ` ${s.billingo_document_number}` : s.billingo_status ? ` (${s.billingo_status})` : ""}
                          </span>
                        </>
                      ) : (
                        <>
                          {s.storno_at && (
                            <span
                              className="rounded bg-rose-100 px-2 py-0.5 text-xs font-medium text-rose-800"
                              title={`${s.storno_reason ?? ""} — ${s.storno_by_name ?? ""} ${s.storno_at.slice(0, 16).replace("T", " ")}`}
                            >
                              {t("cons.stornoBadge")}{s.storno_document_number ? ` ${s.storno_document_number}` : ""}
                              {s.storno_original_number ? ` (${s.storno_original_number})` : ""}
                            </span>
                          )}
                          <button
                            onClick={() => invoice(s)}
                            className="rounded bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-700"
                          >
                            {t("cons.invoiceBtn")}
                          </button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {history.length === 0 && (
                <tr><td colSpan={6} className="px-4 py-10 text-center text-slate-400">{t("cons.noSettlements")}</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {prices && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
        >
          <div className="relative max-h-[90vh] w-full max-w-md space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setPrices(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("prices.title")}</h2>
            <p className="text-sm text-slate-500">{t("prices.hint")}</p>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase text-slate-500">
                    <th className="py-2">{t("cons.name")}</th>
                    <th className="py-2">{t("prices.basePrice")}</th>
                    <th className="py-2">{t("prices.partnerPrice")}</th>
                  </tr>
                </thead>
                <tbody>
                  {prices.map((row) => (
                    <tr key={row.product_id} className="border-t border-slate-100">
                      <td className="py-2 pr-2 font-medium">{row.product_name}</td>
                      <td className="py-2 pr-2 text-slate-500">{ft(row.base_price_per_portion)}</td>
                      <td className="py-2">
                        <input
                          type="number"
                          min={0}
                          step="0.01"
                          value={priceEdits[row.product_id] ?? ""}
                          onChange={(e) =>
                            setPriceEdits({ ...priceEdits, [row.product_id]: e.target.value })
                          }
                          placeholder={t("prices.defaultPh")}
                          className="w-28 rounded-lg border border-slate-300 px-2 py-1.5"
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setPrices(null)}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100"
              >
                {t("common.cancel")}
              </button>
              <button
                onClick={savePrices}
                disabled={busy}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {busy ? t("common.saving") : t("common.save")}
              </button>
            </div>
          </div>
        </div>
      )}

      {printChoice && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4">
          <div className="relative w-full max-w-sm space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            <h2 className="text-lg font-semibold">🖨 {t("cons.printTitle")}</h2>
            <p className="text-sm text-slate-600">{printChoice.label}</p>
            <p className="text-xs text-slate-500">{t("cons.printHint")}</p>
            <div className="grid grid-cols-3 gap-2">
              <button onClick={() => void printReceipt("a4")} className="rounded-xl border border-slate-300 px-3 py-3 text-sm font-medium hover:bg-slate-100">📄 A4</button>
              <button onClick={() => void printReceipt("50")} className="rounded-xl border border-slate-300 px-3 py-3 text-sm font-medium hover:bg-slate-100">🧾 50 mm</button>
              <button onClick={() => void printReceipt("80")} className="rounded-xl border border-slate-300 px-3 py-3 text-sm font-medium hover:bg-slate-100">🧾 80 mm</button>
            </div>
            {printChoice.docId && (
              <button
                onClick={() => {
                  const id = printChoice.id;
                  void downloadFile(`/api/settlements/${id}/invoice-pdf`, `szamla-${(printChoice.docNo ?? id.slice(0, 8)).replace(/[^A-Za-z0-9_-]+/g, "_")}.pdf`).catch((err) => toast(errorMessage(err), "error"));
                }}
                className="w-full rounded-xl border border-emerald-300 bg-emerald-50 px-3 py-3 text-sm font-medium text-emerald-800 hover:bg-emerald-100"
              >
                🧾 {t("cons.billingoPdfBtn")}{printChoice.docNo ? ` — ${printChoice.docNo}` : ""}
              </button>
            )}
            <button onClick={() => setPrintChoice(null)} className="w-full rounded-lg border border-slate-200 px-4 py-2 text-sm text-slate-500 hover:bg-slate-100">{t("cons.printNo")}</button>
          </div>
        </div>
      )}

      {confirmSave && (
        <div className="fixed inset-0 z-[70] flex items-start justify-center overflow-y-auto bg-black/50 p-4">
          <div className="my-10 w-full max-w-lg space-y-4 rounded-2xl bg-white p-6 shadow-xl">
            <h2 className="text-lg font-semibold">{t("cons.confirmTitle")}</h2>
            <div className="space-y-3 text-sm">
              <div>
                <div className="text-xs font-semibold uppercase text-slate-400">{t("cons.confirmHandovers")}</div>
                {confirmSave.handovers.length === 0 ? (
                  <p className="mt-1 rounded-lg bg-amber-50 px-3 py-2 font-medium text-amber-800">⚠ {t("cons.confirmNoHandovers")}</p>
                ) : (
                  <ul className="mt-1 list-disc pl-5">{confirmSave.handovers.map((x, i) => <li key={i}>{x}</li>)}</ul>
                )}
              </div>
              {confirmSave.machines.length > 0 && (
                <div>
                  <div className="text-xs font-semibold uppercase text-slate-400">{t("cons.confirmMachines")}</div>
                  <ul className="mt-1 list-disc pl-5">{confirmSave.machines.map((x, i) => <li key={i}>{x}</li>)}</ul>
                </div>
              )}
              {confirmSave.stock.length > 0 && (
                <div>
                  <div className="text-xs font-semibold uppercase text-slate-400">{t("cons.confirmStock")}</div>
                  <ul className="mt-1 list-disc pl-5">{confirmSave.stock.map((x, i) => <li key={i}>{x}</li>)}</ul>
                </div>
              )}
              {confirmSave.note && (
                <div>
                  <div className="text-xs font-semibold uppercase text-slate-400">{t("cons.confirmNote")}</div>
                  <p className="mt-1 whitespace-pre-line">{confirmSave.note}</p>
                </div>
              )}
            </div>
            <div className="flex flex-wrap justify-end gap-2">
              <button type="button" onClick={() => setConfirmSave(null)} className="rounded-lg bg-rose-600 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-700">✕ {t("cons.confirmNo")}</button>
              <button type="button" onClick={() => void createSettlement(true)} disabled={busy} className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700 disabled:opacity-50">✓ {t("cons.confirmYes")}</button>
            </div>
          </div>
        </div>
      )}
      {signing && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div className="relative max-h-[90vh] w-full max-w-md space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            <button type="button" onClick={() => { setSigning(null); setSignature(null); }} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("cons.signTitle")}</h2>
            <p className="text-sm text-slate-600">
              {signing.partner_name} · {ft(signing.total_gross)} · {fmt(signing.created_at)}
            </p>
            <SignatureCanvas label={t("cons.signLabel")} onChange={setSignature} />
            {/* Az aláíráshoz kötelező a begépelt név — így biztos, ki írta alá */}
            <input
              value={signName}
              onChange={(e) => setSignName(e.target.value)}
              placeholder={t("cons.signerName")}
              className={`w-full rounded-lg border px-3 py-2 text-sm ${
                signature && !signName.trim() ? "border-rose-400 bg-rose-50" : "border-slate-300"
              }`}
            />
            {!partners.find((p) => p.id === signing.partner_id)?.contact_email && (
              <label className="block text-sm">
                {t("cons.signEmail")}
                <input
                  type="email"
                  value={signEmail}
                  onChange={(e) => setSignEmail(e.target.value)}
                  placeholder="pl. partner@ceg.hu"
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                />
              </label>
            )}
            <div className="flex flex-wrap justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setPrintChoice({ id: signing.id, label: `${signing.partner_name} · ${ft(signing.total_gross)}` })}
                title={t("cons.printHint")}
                className="mr-auto rounded-lg border border-slate-300 px-3 py-2 text-sm hover:bg-slate-100"
              >
                🖨 {t("cons.printBtn")}
              </button>
              <button
                type="button"
                onClick={() => { setSigning(null); setSignature(null); }}
                className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100"
              >
                {t("common.cancel")}
              </button>
              <button
                onClick={saveSignature}
                disabled={busy || !signature || !signName.trim()}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
              >
                {busy ? t("common.saving") : t("cons.signSave")}
              </button>
            </div>
          </div>
        </div>
      )}

      {delivery && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4"
        >
          <form onSubmit={saveDelivery} className="relative my-8 w-full max-w-lg space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setDelivery(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">🚚 {t("delivery.title")}</h2>
            <p className="text-xs text-slate-500">{t("delivery.hint")}</p>
            {delivery.lines.map((line, i) => (
              <div key={i} className="flex items-center gap-2">
                <SearchSelect
                  items={activeProducts.map((p) => ({
                    id: p.id, label: p.name, sublabel: p.category,
                    badge: p.code || p.unit, keywords: p.code,
                  }))}
                  value={line.product_id}
                  onChange={(id) => {
                    const prod = activeProducts.find((p) => p.id === id);
                    const lines = [...delivery.lines];
                    // Termékváltásnál az ár MINDIG az új termék árára frissül
                    // (a korábbi termék ára nem ragadhat be).
                    lines[i] = {
                      ...line, product_id: id,
                      unit_price: prod ? String(prod.price_per_portion) : "",
                    };
                    setDelivery({ ...delivery, lines });
                  }}
                  placeholder={t("cons.addProductChoose")}
                  className="flex-1"
                />
                <input
                  type="number" min={0.001} step="0.001"
                  placeholder={t("cons.quantity")}
                  value={line.quantity}
                  onChange={(e) => {
                    const lines = [...delivery.lines];
                    lines[i] = { ...line, quantity: e.target.value };
                    setDelivery({ ...delivery, lines });
                  }}
                  className="w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                />
                <input
                  type="number" min={0} step="0.01"
                  placeholder={t("delivery.unitPrice")}
                  title={t("delivery.unitPrice")}
                  value={line.unit_price}
                  onChange={(e) => {
                    const lines = [...delivery.lines];
                    lines[i] = { ...line, unit_price: e.target.value };
                    setDelivery({ ...delivery, lines });
                  }}
                  className="w-28 rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                />
                {delivery.lines.length > 1 && (
                  <button
                    type="button"
                    onClick={() => setDelivery({ ...delivery, lines: delivery.lines.filter((_, j) => j !== i) })}
                    className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                  >
                    ✕
                  </button>
                )}
              </div>
            ))}
            <button
              type="button"
              onClick={() => setDelivery({ ...delivery, lines: [...delivery.lines, { product_id: "", quantity: "", unit_price: "" }] })}
              className="text-sm text-indigo-600 hover:underline"
            >
              + {t("po.addLine")}
            </button>
            {srcWarehouses.length > 0 && (
              <label className="block text-sm">
                {t("cons.sourceWarehouse")}
                <SearchSelect
                  items={srcWarehouses.map((w) => ({
                    id: w.id, label: `${w.kind === "van" ? "🚐" : "🏬"} ${w.name}`,
                  }))}
                  value={delivery.source_warehouse_id}
                  onChange={(id) => setDelivery({ ...delivery, source_warehouse_id: id })}
                  allowEmpty
                  emptyLabel={t("cons.sourceWarehouseNone")}
                  className="mt-1"
                />
              </label>
            )}
            <label className="block text-sm">
              {t("cons.notes")}
              <input value={delivery.note} onChange={(e) => setDelivery({ ...delivery, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {/* GLS előre pipával — nincs utólagos felugró kérdés */}
            <label className="flex items-start gap-2 rounded-xl border border-sky-200 bg-sky-50 p-3 text-sm">
              <input
                type="checkbox"
                checked={delivery.ship_gls}
                onChange={(e) => setDelivery({ ...delivery, ship_gls: e.target.checked })}
                className="mt-0.5 h-4 w-4"
              />
              <span>
                📦 {t("delivery.shipGls")}
                <span className="block text-xs text-sky-800">{t("delivery.shipGlsHint")}</span>
              </span>
            </label>
            {deliveryError && <p className="text-sm text-red-600">{deliveryError}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setDelivery(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={deliveryBusy} className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-700 disabled:opacity-50">{deliveryBusy ? t("common.saving") : t("delivery.save")}</button>
            </div>
          </form>
        </div>
      )}

      {/* 💰 Azonnali értékesítés: bármilyen nem-kávé áru eladása egy lépésben —
          bruttó áron, azonnali számlával és opcionális GLS-feladással. */}
      {instantSale && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4"
        >
          <div className="relative my-8 w-full max-w-lg space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setInstantSale(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">💰 {t("instant.title")}</h2>
            <p className="text-xs text-slate-500">{t("instant.hint")}</p>
            <div className="space-y-2">
              {instantSale.rows.map((r, i) => {
                const p = products.find((x) => x.id === r.product_id);
                const vatMul = p ? 1 + (p.vat_percent ?? 27) / 100 : 1.27;
                return (
                  <div key={i} className="flex items-start gap-1.5">
                    <SearchSelect
                      items={activeProducts
                        .filter((x) => !x.is_consignment)
                        .map((x) => ({
                          id: x.id, label: x.name, sublabel: x.category,
                          badge: x.code || x.unit, keywords: x.code,
                        }))}
                      value={r.product_id}
                      onChange={(id) => {
                        setInstantSale((s) => s && ({
                          ...s,
                          rows: s.rows.map((row, j) => (j === i ? { ...row, product_id: id } : row)),
                        }));
                        // a kurzor egyből a mennyiségre ugrik
                        setTimeout(() => {
                          document
                            .querySelector<HTMLInputElement>(`input[data-instant-qty="${i}"]`)
                            ?.focus();
                        }, 60);
                      }}
                      placeholder={t("cons.addProductChoose")}
                      className="min-w-0 flex-1 text-sm"
                    />
                    <input
                      type="number" min={0} step="1"
                      data-instant-qty={i}
                      value={r.quantity}
                      onChange={(e) =>
                        setInstantSale((s) => s && ({
                          ...s,
                          rows: s.rows.map((row, j) => (j === i ? { ...row, quantity: e.target.value } : row)),
                        }))
                      }
                      placeholder={t("instant.qtyPh")}
                      className="w-16 rounded-lg border border-slate-300 px-2 py-2 text-sm"
                    />
                    <input
                      type="number" min={0} step="1"
                      value={r.gross_price}
                      onChange={(e) =>
                        setInstantSale((s) => s && ({
                          ...s,
                          rows: s.rows.map((row, j) => (j === i ? { ...row, gross_price: e.target.value } : row)),
                        }))
                      }
                      placeholder={p ? String(Math.round(p.price_per_portion * vatMul)) : t("instant.grossPh")}
                      title={t("instant.grossHint")}
                      className="w-24 rounded-lg border border-slate-300 px-2 py-2 text-sm"
                    />
                    <button
                      type="button"
                      onClick={() =>
                        setInstantSale((s) => s && ({ ...s, rows: s.rows.filter((_, j) => j !== i) }))
                      }
                      className="px-1 py-2 text-slate-400 hover:text-rose-600"
                    >
                      ✕
                    </button>
                  </div>
                );
              })}
              <button
                type="button"
                onClick={() =>
                  setInstantSale((s) => s && ({
                    ...s,
                    rows: [...s.rows, { product_id: "", quantity: "", gross_price: "" }],
                  }))
                }
                className="text-sm font-medium text-indigo-600 hover:text-indigo-800"
              >
                + {t("instant.addRow")}
              </button>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-amber-50 px-3 py-2">
              <span className="text-sm font-medium text-amber-900">{t("instant.totalGross")}</span>
              <span className="text-lg font-bold text-amber-900">
                {ft(Math.round(instantSale.rows.reduce((a, r) => a + instantRowGross(r), 0)))}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <select
                value={instantSale.payment}
                onChange={(e) =>
                  setInstantSale((s) => s && ({ ...s, payment: e.target.value as (typeof PAYMENTS)[number] }))
                }
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
              >
                {PAYMENTS.map((m) => (
                  <option key={m} value={m}>{t(`cons.payments.${m}`)}</option>
                ))}
              </select>
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={instantSale.invoiceNow}
                  onChange={(e) => setInstantSale((s) => s && ({ ...s, invoiceNow: e.target.checked }))}
                  className="h-4 w-4"
                />
                🧾 {t("instant.invoiceNow")}
              </label>
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={instantSale.shipGls}
                  onChange={(e) => setInstantSale((s) => s && ({ ...s, shipGls: e.target.checked }))}
                  className="h-4 w-4"
                />
                📦 {t("instant.shipGls")}
              </label>
            </div>
            {instantError && <p className="text-sm text-red-600">{instantError}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setInstantSale(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button
                onClick={() => void saveInstantSale()}
                disabled={instantBusy}
                className="rounded-lg bg-amber-600 px-4 py-2 text-sm font-semibold text-white hover:bg-amber-700 disabled:opacity-50"
              >
                {instantBusy ? t("common.saving") : `💰 ${t("instant.save")}`}
              </button>
            </div>
          </div>
        </div>
      )}

      {replenish && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
        >
          <form onSubmit={doReplenish} className="relative max-h-[90vh] w-full max-w-sm space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setReplenish(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("cons.replenishTitle")}</h2>
            <label className="block text-sm">
              {t("cons.name")}
              <SearchSelect
                required
                items={activeProducts.map((p) => ({
                  id: p.id, label: p.name, sublabel: p.category, badge: p.unit,
                }))}
                value={replenish.product_id}
                onChange={(id) => {
                  const prod = activeProducts.find((p) => p.id === id);
                  setReplenish({
                    ...replenish,
                    product_id: id,
                    unit_cost: prod?.purchase_price?.toString() ?? "",
                  });
                }}
                className="mt-1"
              />
            </label>
            <label className="block text-sm">
              {t("cons.quantity")} ({activeProducts.find((p) => p.id === replenish.product_id)?.unit ?? "kg"})
              <input
                required
                type="number"
                min={0.01}
                step="0.01"
                value={replenish.quantity}
                onChange={(e) => setReplenish({ ...replenish, quantity: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            <label className="block text-sm">
              {t("cons.purchasePrice")}
              <input
                type="number"
                min={0}
                step="0.01"
                value={replenish.unit_cost}
                onChange={(e) => setReplenish({ ...replenish, unit_cost: e.target.value })}
                placeholder={t("cons.purchasePriceHint")}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
              <span className="mt-1 block text-xs text-slate-400">{t("cons.purchasePriceNote")}</span>
            </label>
            {srcWarehouses.length > 0 && (
              <label className="block text-sm">
                {t("cons.sourceWarehouse")}
                <SearchSelect
                  items={srcWarehouses.map((w) => ({
                    id: w.id,
                    label: `${w.kind === "van" ? "🚐" : "🏬"} ${w.name}`,
                  }))}
                  value={replenish.source_warehouse_id}
                  onChange={(id) => setReplenish({ ...replenish, source_warehouse_id: id })}
                  allowEmpty
                  emptyLabel={t("cons.sourceWarehouseNone")}
                  className="mt-1"
                />
                <span className="mt-1 block text-xs text-slate-400">{t("cons.sourceWarehouseNote")}</span>
              </label>
            )}
            <label className="flex items-center gap-1.5 text-sm text-sky-800" title={t("cons.shipGlsHint")}>
              <input type="checkbox" checked={replenishGls} onChange={(e) => setReplenishGls(e.target.checked)} className="h-4 w-4" />
              📦 {t("cons.replenishGls")}
            </label>
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setReplenish(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{busy ? t("common.saving") : t("common.save")}</button>
            </div>
          </form>
        </div>
      )}

      {/* Készlet-visszavét modal: partnertől a képviselő raktárába/autójába */}
      {stockReturn && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div className="relative max-h-[90vh] w-full max-w-sm space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setStockReturn(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">↩ {t("cons.returnTitle")}</h2>
            <p className="text-xs text-slate-500">{t("cons.returnHint")}</p>
            <label className="block text-sm">
              {t("cons.returnWhat")}
              <SearchSelect
                items={stock.filter((s) => s.quantity > 0).map((s) => ({
                  id: s.product_id,
                  label: `${s.product_name} (${s.quantity} ${s.unit})`,
                }))}
                value={stockReturn.product_id}
                onChange={(id) => {
                  const row = stock.find((s) => s.product_id === id);
                  setStockReturn({
                    ...stockReturn,
                    product_id: id,
                    quantity: row ? String(row.quantity) : "",
                  });
                }}
                allowEmpty
                emptyLabel={t("cons.returnAllOption")}
                className="mt-1"
              />
            </label>
            {stockReturn.product_id !== "" && (
              <label className="block text-sm">
                {t("cons.returnQty")}
                <input
                  type="number" min={0} step="0.01"
                  value={stockReturn.quantity}
                  onChange={(e) => setStockReturn({ ...stockReturn, quantity: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                />
              </label>
            )}
            <label className="block text-sm">
              {t("cons.returnTarget")}
              <SearchSelect
                items={srcWarehouses.map((w) => ({
                  id: w.id,
                  label: `${w.kind === "van" ? "🚐" : "🏬"} ${w.name}`,
                }))}
                value={stockReturn.warehouse_id}
                onChange={(id) => setStockReturn({ ...stockReturn, warehouse_id: id })}
                className="mt-1"
              />
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setStockReturn(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button
                onClick={doStockReturn}
                disabled={busy || !stockReturn.warehouse_id || (stockReturn.product_id !== "" && !(Number(stockReturn.quantity) > 0))}
                className="rounded-lg bg-amber-600 px-4 py-2 text-sm font-medium text-white hover:bg-amber-700 disabled:opacity-50"
              >
                {busy ? t("common.saving") : t("cons.returnDo")}
              </button>
            </div>
          </div>
        </div>
      )}

      {detail && (() => {
        const s = detail.s;
        const lines = s.lines ?? [];
        const machines = s.machines ?? [];
        const isInfo = (l: SettlementLineRow) => l.amount_net === 0 && l.product_name.includes("átadva");
        const isContract = (l: SettlementLineRow) => l.product_id === null;
        const fmtQ = (n: number) => n.toLocaleString("hu-HU", { maximumFractionDigits: 2 });
        const describe = (e: TimelineEvent) => {
          if (e.kind === "stock") {
            const d = (e.detail ?? {}) as { product?: string; delta?: number; unit?: string; note?: string | null };
            const delta = Number(d.delta ?? 0);
            const qty = delta ? `${delta > 0 ? "+" : ""}${fmtQ(delta)} ${d.unit ?? ""}`.trim() : "";
            return [d.product, qty, d.note].filter(Boolean).join(" · ");
          }
          if (e.kind !== "audit") return e.text ?? e.action;
          const rawOv = (e.detail as { overrides?: unknown } | null)?.overrides;
          if (e.action === "settlement.override" && rawOv) {
            // kézi átírás olvashatóan: „Tenebre (16688487143): szerviz-adag 0 → 9” — lista VAGY egyetlen objektum
            type Ovr = { field?: string; target?: string; product?: string; from?: unknown; to?: unknown };
            const ov: Ovr[] = Array.isArray(rawOv) ? (rawOv as Ovr[]) : typeof rawOv === "object" ? [rawOv as Ovr] : [];
            const parts = ov.map((o) => {
              const fk = `cons.ovrField.${o.field ?? ""}`;
              const field = t(fk) !== fk ? t(fk) : (o.field ?? "");
              return `${o.product ?? ""}${o.target ? ` (${o.target})` : ""}: ${field} ${String(o.from ?? "—")} → ${String(o.to ?? "—")}`;
            });
            return `${t("cons.tl.settlement_override")} — ${parts.join("; ")}`;
          }
          const d = describeAudit({ action: e.action, entity_type: e.entity_type ?? "settlement", entity_id: e.entity_id, detail: e.detail }, lang === "hu" ? "hu" : "en");
          const key = `cons.tl.${e.action.replace(/\./g, "_")}`;
          const label = t(key) !== key ? t(key) : e.action;
          return d.generic ? `${label}${d.rest.length ? " — " + d.rest.join(", ") : ""}` : `${d.text}${d.rest.length ? " — " + d.rest.join(", ") : ""}`;
        };
        return (
          <div className="fixed inset-0 z-[60] flex items-start justify-center overflow-y-auto bg-black/40 p-4" onClick={() => setDetail(null)}>
            <div className="relative my-8 w-full max-w-4xl space-y-4 rounded-2xl bg-white p-6 shadow-xl" onClick={(e) => e.stopPropagation()}>
              <button type="button" onClick={() => setDetail(null)} aria-label={t("common.close")} className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
              <div>
                <h2 className="text-lg font-semibold">{t("cons.detailTitle", { date: fmt(s.created_at) })}</h2>
                <p className="text-sm text-slate-500">
                  {s.partner_name} · {t("cons.detailBy", { name: s.settled_by_name })} · {t(`cons.payments.${s.payment_method}`)}
                  {s.invoicing_company ? ` · ${COMPANY_SHORT[s.invoicing_company]}` : ""}
                  {s.no_vat ? ` · ${t("cons.detailNoVat")}` : ""}
                </p>
              </div>
              <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
                <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">{t("cons.amountNet")}</div><div className="font-semibold">{ft(s.total_net)}</div></div>
                <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">{t("cons.detailGross")}</div><div className="font-semibold">{ft(s.total_gross)}{s.rounding_adjust ? <span className="ml-1 text-xs font-normal text-slate-400">({t("cons.detailRounding")} {s.rounding_adjust > 0 ? "+" : ""}{s.rounding_adjust} Ft)</span> : null}</div></div>
                <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">{t("cons.debt")} / {t("cons.paidAmount")}</div><div className="font-semibold">{ft(s.debt_before ?? 0)} / {s.paid_amount != null ? ft(s.paid_amount) : "—"}</div></div>
                <div className="rounded-xl bg-slate-50 p-3"><div className="text-xs text-slate-500">{t("cons.detailInvoice")}</div><div className="font-semibold">
                  {s.billingo_document_number ?? (s.invoiced ? "✓" : "—")}
                  {s.storno_document_number ? <span className="ml-1 text-xs font-normal text-rose-600">✖ {s.storno_document_number}</span> : null}
                  {s.payment_status && s.payment_status !== "none" ? <span className="ml-1 text-xs font-normal text-slate-500">· {s.payment_status}</span> : null}
                </div></div>
              </div>
              {s.note?.startsWith("Régi rendszer #") && (
                <p className="rounded-lg bg-sky-50 px-3 py-2 text-xs text-sky-900">🗄 {t("cons.detailLegacy")}</p>
              )}
              {role === "admin" && (
                <div className="rounded-xl border border-dashed border-slate-300 p-3 text-sm">
                  <div className="mb-1 text-xs font-semibold uppercase text-slate-400">{t("cons.detailFix")}</div>
                  <p className="mb-2 text-xs text-slate-500">{t("cons.detailFixHint")}</p>
                  <div className="flex flex-wrap items-end gap-2">
                    <label className="text-xs">
                      {t("cons.detailFixPayment")}
                      <select value={metaFix?.payment ?? s.payment_method} onChange={(e) => setMetaFix({ payment: e.target.value, settler: metaFix?.settler ?? "", busy: false })} className="mt-0.5 block rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" disabled={!!s.billingo_document_id}>
                        {PAYMENTS.map((m) => <option key={m} value={m}>{t(`cons.payments.${m}`)}</option>)}
                      </select>
                    </label>
                    <label className="text-xs">
                      {t("cons.detailFixSettler")}
                      <select value={metaFix?.settler ?? ""} onChange={(e) => setMetaFix({ payment: metaFix?.payment ?? s.payment_method, settler: e.target.value, busy: false })} className="mt-0.5 block rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
                        <option value="">{s.settled_by_name} ({t("cons.detailFixKeep")})</option>
                        {histAgents.filter((a) => a.user_id).map((a) => <option key={a.user_id!} value={a.user_id!}>{a.name}</option>)}
                      </select>
                    </label>
                    <button type="button" disabled={!metaFix || metaFix.busy || (metaFix.payment === s.payment_method && !metaFix.settler)}
                      onClick={async () => {
                        if (!metaFix) return;
                        setMetaFix({ ...metaFix, busy: true });
                        try {
                          const upd = await api.patch<Settlement>(`/api/settlements/${s.id}/meta`, {
                            payment_method: metaFix.payment !== s.payment_method ? metaFix.payment : null,
                            settled_by_user_id: metaFix.settler || null,
                          });
                          setDetail({ ...detail, s: { ...s, ...upd } });
                          setMetaFix(null);
                          toast(t("cons.detailFixDone"), "success");
                          loadHistory();
                        } catch (err) {
                          toast(errorMessage(err), "error");
                          setMetaFix({ ...metaFix, busy: false });
                        }
                      }}
                      className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
                      💾 {t("cons.detailFixSave")}
                    </button>
                    {s.billingo_document_id && <span className="text-xs text-slate-400">{t("cons.detailFixInvoiced")}</span>}
                  </div>
                </div>
              )}
              {(s.late_fee_pct || s.note) && (
                <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 whitespace-pre-line">
                  {s.late_fee_pct ? `${t("cons.detailLateFee", { pct: s.late_fee_pct })}\n` : ""}{s.note ? `${t("cons.detailNote")}: ${s.note}` : ""}
                </p>
              )}
              {detail.loading ? (
                <p className="text-sm text-slate-400">{t("common.loading")}</p>
              ) : (
                <>
                  {machines.length > 0 && (
                    <div>
                      <h3 className="mb-1 text-xs font-semibold uppercase text-slate-400">{t("cons.detailMachines")}</h3>
                      <div className="overflow-x-auto rounded-xl border border-slate-200">
                        <table className="w-full text-sm">
                          <thead><tr className="bg-slate-50 text-left text-xs uppercase text-slate-500">
                            <th className="px-3 py-1.5">{t("cons.detailMachine")}</th><th className="px-3 py-1.5 text-right">{t("cons.detailCounter")}</th><th className="px-3 py-1.5 text-right">{t("cons.detailService")}</th><th className="px-3 py-1.5 text-right">{t("cons.detailBilled")}</th><th className="px-3 py-1.5 text-right">{t("cons.pricePerPortion")}</th><th className="px-3 py-1.5 text-right">{t("cons.amountNet")}</th>
                          </tr></thead>
                          <tbody>
                            {machines.map((m, i) => (
                              <tr key={i} className="border-t border-slate-100">
                                <td className="px-3 py-1.5">{m.asset_name} <span className="font-mono text-xs text-slate-400">{m.barcode}</span>{m.product_name ? <div className="text-xs text-slate-500">{m.product_name}</div> : null}</td>
                                <td className="px-3 py-1.5 text-right font-mono">{m.prev_counter} → {m.new_counter}{m.counters_detail && m.counters_detail.length > 1 ? <div className="text-xs text-slate-400">{m.counters_detail.map((c, j) => `${c.name ?? j + 1}: ${c.prev}→${c.new}`).join(" · ")}</div> : null}</td>
                                <td className="px-3 py-1.5 text-right">{m.service_portions}</td>
                                <td className="px-3 py-1.5 text-right font-medium">{fmtQ(m.portions_billed)}</td>
                                <td className="px-3 py-1.5 text-right">{m.price_per_portion} Ft</td>
                                <td className="px-3 py-1.5 text-right">{ft(m.amount_net)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
                  <div>
                    <h3 className="mb-1 text-xs font-semibold uppercase text-slate-400">{t("cons.detailLines")}</h3>
                    {lines.length === 0 ? <p className="text-sm text-slate-400">—</p> : (
                      <div className="overflow-x-auto rounded-xl border border-slate-200">
                        <table className="w-full text-sm">
                          <thead><tr className="bg-slate-50 text-left text-xs uppercase text-slate-500">
                            <th className="px-3 py-1.5">{t("cons.detailProduct")}</th><th className="px-3 py-1.5 text-right">{t("cons.detailQty")}</th><th className="px-3 py-1.5 text-right">{t("cons.detailUnitPrice")}</th><th className="px-3 py-1.5 text-right">{t("cons.amountNet")}</th><th className="px-3 py-1.5 text-right">{t("cons.detailGross")}</th>
                          </tr></thead>
                          <tbody>
                            {lines.map((l, i) => (
                              <tr key={i} className={`border-t border-slate-100 ${isInfo(l) ? "bg-sky-50 text-sky-900" : isContract(l) ? "bg-amber-50" : ""}`}>
                                <td className="px-3 py-1.5">{isInfo(l) ? "📦 " : isContract(l) ? "📄 " : ""}{l.product_name}{l.consumed_qty > 0 && !isInfo(l) && l.previous_qty + l.physical_qty > 0 ? <div className="text-xs text-slate-500">{t("cons.detailStockLine", { prev: fmtQ(l.previous_qty), phys: fmtQ(l.physical_qty), used: fmtQ(l.consumed_qty) })}</div> : null}</td>
                                <td className="px-3 py-1.5 text-right">{fmtQ(l.portions)}</td>
                                <td className="px-3 py-1.5 text-right">{l.price_per_portion ? `${l.price_per_portion} Ft` : "—"}</td>
                                <td className="px-3 py-1.5 text-right">{ft(l.amount_net)}</td>
                                <td className="px-3 py-1.5 text-right">{ft(l.amount_gross)}<span className="ml-1 text-xs text-slate-400">{l.vat_percent}%</span></td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                    <p className="mt-1 text-xs text-slate-400">{t("cons.detailLegend")}</p>
                  </div>
                  <div>
                    <h3 className="mb-1 text-xs font-semibold uppercase text-slate-400">{t("cons.detailTimeline")}</h3>
                    {detail.events.length === 0 ? <p className="text-sm text-slate-400">{t("cons.detailNoEvents")}</p> : (
                      <ol className="space-y-1 text-sm">
                        {detail.events.map((e, i) => (
                          <li key={i} className={`flex flex-wrap items-baseline gap-x-2 rounded-lg px-2 py-1 ${i % 2 ? "bg-slate-50" : ""}`}>
                            <span className="w-32 shrink-0 font-mono text-xs text-slate-500">{fmt(e.at)}</span>
                            <span className="shrink-0 text-xs">{e.kind === "stock" ? "📦" : e.kind === "delivery" ? "🚚" : "📝"}</span>
                            <span className="min-w-0 flex-1">{describe(e)}</span>
                            <span className="shrink-0 text-xs text-slate-500">{e.actor ?? ""}</span>
                          </li>
                        ))}
                      </ol>
                    )}
                  </div>
                </>
              )}
              <div className="flex flex-wrap justify-end gap-2 pt-1">
                <button type="button" onClick={() => downloadReceipt(s)} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100">📄 {t("cons.receiptPdf")}</button>
                {s.billingo_document_id && <button type="button" onClick={() => void openInvoiceLink(s.id)} className="rounded-lg border border-emerald-300 px-3 py-1.5 text-sm text-emerald-700 hover:bg-emerald-50">🔗 {t("cons.detailInvoice")}</button>}
                <button type="button" onClick={() => setDetail(null)} className="rounded-lg bg-slate-800 px-4 py-1.5 text-sm font-medium text-white">{t("common.close")}</button>
              </div>
            </div>
          </div>
        );
      })()}
      <PartnerInfo partnerId={infoPartner} onClose={() => setInfoPartner(null)} />
    </AppShell>
  );
}
