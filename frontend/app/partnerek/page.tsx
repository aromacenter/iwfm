"use client";

/** Partnerek törzsadat: cégadatok (adószám, cégjegyzékszám, bank, fizetési
 *  határidő), kapcsolattartó, székhely/számlázási cím — teljes nyilvántartás. */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell from "@/components/AppShell";
import PartnerInfo from "@/components/PartnerInfo";
import SearchSelect from "@/components/SearchSelect";
import IconLegend from "@/components/IconLegend";
import { api, downloadFile, errorMessage } from "@/lib/api";
import { HEALTH_CHIP, HEALTH_ICON, type HealthLevel, type PartnerHealthRow } from "@/lib/partnerHealth";
import { COMPANIES, COMPANY_CHIP, COMPANY_SHORT, type CompanyKey } from "@/lib/companies";
import { useT } from "@/lib/i18n";
import { usePerms } from "@/lib/perms";
import { useUI } from "@/lib/ui";

type PartnerType = "customer" | "supplier" | "both";

// 121. kör: kihelyezési / visszavételi / csere jegyzőkönyvek a partnerhez
interface ProtocolRow {
  id: string;
  serial: string;
  kind: "deploy" | "return" | "swap";
  asset_barcode: string | null;
  asset_name: string | null;
  on_site: boolean;
  signed_at: string | null;
  created_at: string;
  emailed_at: string | null;
  emailed_to: string | null;
}

interface PartnerDoc {
  id: string;
  created_at: string;
  total_gross: number;
  payment_method: string;
  invoiced: boolean;
  billingo_document_id?: string | null;
  billingo_document_number?: string | null;
  legacy?: boolean;
}

interface Partner {
  id: string;
  partner_code: string | null;
  name: string;
  company_name: string | null;
  invoicing_company: CompanyKey | null;
  partner_type: PartnerType;
  tax_number: string | null;
  eu_tax_number: string | null;
  group_tax_number: string | null;
  reg_number: string | null;
  contact_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  website: string | null;
  address: string | null;
  billing_address: string | null;
  address_zip: string | null;
  address_city: string | null;
  address_street: string | null;
  address_number: string | null;
  billing_zip: string | null;
  billing_city: string | null;
  billing_street: string | null;
  billing_number: string | null;
  bank_account: string | null;
  payment_terms_days: number | null;
  agent_user_id: string | null;
  contract_min_portions: number | null;
  contract_below_min_price: number | null;
  contract_min_kg: number | null;
  contract_below_min_price_kg: number | null;
  contract_no_min_until: string | null;
  contract_rent_if_below_min: boolean;
  notes: string | null;
  is_active: boolean;
  asset_count: number;
  placed_machine_count: number;
}

const EMPTY = {
  id: "",
  partner_code: "",
  name: "",
  company_name: "",
  invoicing_company: "",
  partner_type: "customer" as PartnerType,
  tax_number: "",
  eu_tax_number: "",
  group_tax_number: "",
  reg_number: "",
  contact_name: "",
  contact_email: "",
  contact_phone: "",
  website: "",
  address: "",
  billing_address: "",
  address_zip: "",
  address_city: "",
  address_street: "",
  address_number: "",
  billing_zip: "",
  billing_city: "",
  billing_street: "",
  billing_number: "",
  bank_account: "",
  payment_terms_days: "",
  agent_user_id: "",
  notes: "",
  is_active: true,
};

const TYPE_COLORS: Record<PartnerType, string> = {
  customer: "bg-sky-100 text-sky-800",
  supplier: "bg-violet-100 text-violet-800",
  both: "bg-emerald-100 text-emerald-800",
};

export default function PartnerekPage() {
  const { t } = useT();
  const { toast, confirm } = useUI();
  const canDelete = usePerms().can("delete");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [partners, setPartners] = useState<Partner[]>([]);
  const [search, setSearch] = useState("");
  const [typeFilter, setTypeFilter] = useState("");
  const [companyFilter, setCompanyFilter] = useState("");
  // Partner (kihelyezett tárgyi-eszköz géppel — velük van elszámolás) vagy
  // ügyfél (csak vásárol / a saját gépét javíttatja) szerinti szűrés.
  const [kindFilter, setKindFilter] = useState<"" | "partner" | "customer">("");
  const [form, setForm] = useState<typeof EMPTY | null>(null);
  const [infoPartner, setInfoPartner] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Felelős képviselő választóhoz (üzletkötők/vezetők)
  const [agents, setAgents] = useState<{ id: string; display_name: string }[]>([]);

  const load = useCallback(() => {
    api.get<Partner[]>("/api/partners").then(setPartners).catch(() => {});
    api.get<{ id: string; display_name: string }[]>("/api/quotes/agents").then(setAgents).catch(() => {});
  }, []);

  useEffect(load, [load]);

  // Képviselő-szűrő ("" = mind, "none" = nincs képviselő, user_id = övé) +
  // képviselő-oszlop szerinti rendezés (b05bc541).
  const [agentFilter, setAgentFilter] = useState<string>("");
  // Állapot-szűrő: alapértelmezésben CSAK az aktív partnerek (002de7c6)
  const [statusFilter, setStatusFilter] = useState<"active" | "inactive" | "">("active");
  const [sortByAgent, setSortByAgent] = useState(false);
  // 127. kör: partner-egészség pontszám partnerenként (csak elszámolós partnerre).
  // A `filtered` memo ELŐTT kell állnia: a szűrő használja, és a `const`
  // deklaráció előtti hivatkozás ReferenceError-ral dobta el az egész oldalt
  // ("Cannot access ... before initialization" — /partnerek üres lap, 2026-11-03).
  const [health, setHealth] = useState<Record<string, PartnerHealthRow>>({});
  const [healthFilter, setHealthFilter] = useState<"" | HealthLevel>("");
  useEffect(() => {
    api.get<PartnerHealthRow[]>("/api/partners/health")
      .then((rows) => setHealth(Object.fromEntries(rows.map((r) => [r.partner_id, r]))))
      .catch(() => {});
  }, [partners.length]);
  const agentName = useMemo(
    () => Object.fromEntries(agents.map((a) => [a.id, a.display_name])),
    [agents],
  );
  // Képviselőnként hány AKTÍV partnert kezel (72b29dbb)
  const agentCounts = useMemo(() => {
    const m: Record<string, number> = {};
    for (const p of partners) {
      if (!p.is_active || !p.agent_user_id) continue;
      m[p.agent_user_id] = (m[p.agent_user_id] ?? 0) + 1;
    }
    return m;
  }, [partners]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    const rows = partners.filter((p) => {
      if (kindFilter === "partner" && (p.placed_machine_count ?? 0) === 0) return false;
      if (healthFilter && health[p.id]?.level !== healthFilter) return false;
      if (kindFilter === "customer" && (p.placed_machine_count ?? 0) > 0) return false;
      if (typeFilter && p.partner_type !== typeFilter) return false;
      if (companyFilter === "none" && p.invoicing_company) return false;
      if (companyFilter && companyFilter !== "none" && p.invoicing_company !== companyFilter) return false;
      if (agentFilter === "none" && p.agent_user_id) return false;
      if (agentFilter && agentFilter !== "none" && p.agent_user_id !== agentFilter) return false;
      if (statusFilter === "active" && !p.is_active) return false;
      if (statusFilter === "inactive" && p.is_active) return false;
      if (!q) return true;
      return (
        p.name.toLowerCase().includes(q) ||
        (p.company_name ?? "").toLowerCase().includes(q) ||
        (p.partner_code ?? "").toLowerCase().includes(q) ||
        (p.tax_number ?? "").toLowerCase().includes(q) ||
        (p.contact_name ?? "").toLowerCase().includes(q) ||
        (p.contact_email ?? "").toLowerCase().includes(q)
      );
    });
    if (sortByAgent) {
      rows.sort((a, b) => {
        const an = a.agent_user_id ? (agentName[a.agent_user_id] ?? "~") : "";
        const bn = b.agent_user_id ? (agentName[b.agent_user_id] ?? "~") : "";
        return an.localeCompare(bn, "hu") || a.name.localeCompare(b.name, "hu");
      });
    }
    return rows;
  }, [partners, search, typeFilter, companyFilter, kindFilter, agentFilter, statusFilter, sortByAgent, agentName, health, healthFilter]);

  // Portál-link e-mailben a partner beállított címeire — megerősítés után (26e6a4fc)
  async function sendPortalLink(p: Partner) {
    const to = (p.contact_email ?? "").trim();
    if (!to) { toast(t("portal.noEmail"), "error"); return; }
    if (!(await confirm(t("portal.sendConfirm", { name: p.name, to })))) return;
    try {
      const res = await api.post<{ sent_to: string[] }>(`/api/partners/${p.id}/portal-link/send`);
      toast(t("portal.sent", { to: res.sent_to.join(", ") }), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // A partner bizonylatai: elszámolás-PDF (A4) + Billingó-számla letöltése (26e6a4fc)
  const [docsFor, setDocsFor] = useState<{ id: string; name: string; rows: PartnerDoc[]; protocols: ProtocolRow[] } | null>(null);
  // 120. kör: alapból CSAK az ebben a rendszerben készült elszámolások; a régi
  // (migrált) sorok kérésre, és azokról A4-et nem gyártunk — Billingóban új
  // bizonylat innen sosem jön létre, csak a meglévő számlakép tölthető le.
  const [docsLegacy, setDocsLegacy] = useState(false);
  async function openDocs(p: Partner, includeLegacy = false) {
    try {
      const rows = await api.get<PartnerDoc[]>(`/api/settlements?partner_id=${p.id}&scope=${includeLegacy ? "all" : "system"}`);
      const protocols = await api.get<ProtocolRow[]>(`/api/asset-protocols?partner_id=${p.id}`).catch(() => [] as ProtocolRow[]);
      setDocsLegacy(includeLegacy);
      setDocsFor({ id: p.id, name: p.name, rows, protocols });
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }
  async function openInvoiceLink(settlementId: string) {
    try {
      const r = await api.get<{ url: string }>(`/api/settlements/${settlementId}/invoice-link`);
      window.open(r.url, "_blank", "noopener");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function copyPortalLink(p: Partner) {
    try {
      const res = await api.post<{ path: string }>(`/api/partners/${p.id}/portal-link`);
      const url = `${window.location.origin}${res.path}`;
      try {
        await navigator.clipboard.writeText(url);
        toast(t("portal.linkCopied"), "success");
      } catch {
        toast(url, "info"); // vágólap-hozzáférés híján legalább mutassuk
      }
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  function edit(p: Partner) {
    setError(null);
    setForm({
      id: p.id,
      partner_code: p.partner_code ?? "",
      name: p.name,
      company_name: p.company_name ?? "",
      invoicing_company: p.invoicing_company ?? "",
      partner_type: p.partner_type,
      tax_number: p.tax_number ?? "",
      eu_tax_number: p.eu_tax_number ?? "",
      group_tax_number: p.group_tax_number ?? "",
      reg_number: p.reg_number ?? "",
      contact_name: p.contact_name ?? "",
      contact_email: p.contact_email ?? "",
      contact_phone: p.contact_phone ?? "",
      website: p.website ?? "",
      address: p.address ?? "",
      billing_address: p.billing_address ?? "",
      address_zip: p.address_zip ?? "",
      address_city: p.address_city ?? "",
      address_street: p.address_street ?? "",
      address_number: p.address_number ?? "",
      billing_zip: p.billing_zip ?? "",
      billing_city: p.billing_city ?? "",
      billing_street: p.billing_street ?? "",
      billing_number: p.billing_number ?? "",
      bank_account: p.bank_account ?? "",
      payment_terms_days: p.payment_terms_days != null ? String(p.payment_terms_days) : "",
      agent_user_id: p.agent_user_id ?? "",
      notes: p.notes ?? "",
      is_active: p.is_active,
    });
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
    if (!(await confirm(t("bulk.confirm", { count: selected.size })))) return;
    try {
      const res = await api.post<{ deleted: number; blocked: { name: string; code: string }[] }>(
        "/api/partners/bulk-delete",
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
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!form) return;
    setBusy(true);
    setError(null);
    try {
      const body = {
        name: form.name,
        company_name: form.company_name || null,
        invoicing_company: form.invoicing_company || null,
        partner_type: form.partner_type,
        tax_number: form.tax_number || null,
        eu_tax_number: form.eu_tax_number || null,
        group_tax_number: form.group_tax_number || null,
        reg_number: form.reg_number || null,
        contact_name: form.contact_name || null,
        contact_email: form.contact_email || null,
        contact_phone: form.contact_phone || null,
        website: form.website || null,
        address: form.address || null,
        billing_address: form.billing_address || null,
        address_zip: form.address_zip || null,
        address_city: form.address_city || null,
        address_street: form.address_street || null,
        address_number: form.address_number || null,
        billing_zip: form.billing_zip || null,
        billing_city: form.billing_city || null,
        billing_street: form.billing_street || null,
        billing_number: form.billing_number || null,
        bank_account: form.bank_account || null,
        payment_terms_days: form.payment_terms_days ? Number(form.payment_terms_days) : null,
        agent_user_id: form.agent_user_id || null,
        notes: form.notes || null,
        is_active: form.is_active,
      };
      if (form.id) await api.patch(`/api/partners/${form.id}`, body);
      else await api.post("/api/partners", body);
      setForm(null);
      load();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  // ── Szerződések (külön entitás, érvényességgel) ──
  interface Contract {
    id: string;
    valid_from: string;
    valid_to: string | null;
    min_portions: number | null;
    below_min_price: number | null;
    min_kg: number | null;
    below_min_price_kg: number | null;
    rent_if_below_min: boolean;
    settlement_weeks: number;
    payment_method: string | null;
    payment_terms_days: number | null;
    no_minimum: boolean;
    auto_billing: boolean;
    fixed_rental?: boolean;
    billing_day?: number | null;
    rental_merge_company?: boolean;
    rent_fee?: number | null;
    invoice_reference?: string | null;
    invoice_monthly_rent?: boolean;
    billing_cycle?: string;
    billing_weekday?: number | null;
    billing_time?: string | null;
    auto_settlement?: boolean;
    phone_settlement: boolean;
    visit_weeks: number | null;
    sla_response_hours?: number | null;
    sla_resolve_hours?: number | null;
    price_tiers: { qty_from: number; qty_to: number | null; price: number }[] | null;
    invoice_norma: number | null;
    default_product_id: string | null;
    default_product_name: string | null;
    note: string | null;
    status: "active" | "future" | "expired";
  }

  // Kávé-termékek a szerződés alap-kávé választójához (lustán töltve).
  const [coffeeProducts, setCoffeeProducts] = useState<
    { id: string; name: string; code: string | null; is_consignment: boolean; is_active: boolean }[]
  >([]);
  useEffect(() => {
    api
      .get<{ id: string; name: string; code: string | null; is_consignment: boolean; is_active: boolean }[]>(
        "/api/products",
      )
      .then((rows) => setCoffeeProducts(rows.filter((p) => p.is_consignment && p.is_active)))
      .catch(() => {});
  }, []);
  const [contractsFor, setContractsFor] = useState<{ id: string; name: string } | null>(null);
  // /szerzodesek "Szerkesztés" gombja: ?contracts=<partner_id> → a partner
  // szerződés-modálja automatikusan megnyílik (9f806390).
  const contractsParamDone = useRef(false);
  useEffect(() => {
    if (contractsParamDone.current || partners.length === 0) return;
    const params = new URLSearchParams(window.location.search);
    const pid = params.get("contracts");
    const editId = params.get("edit"); // a térkép „Cím javítása” linkje (7836fee3)
    if (!pid && !editId) { contractsParamDone.current = true; return; }
    const p = partners.find((x) => x.id === (pid ?? editId));
    if (p) {
      contractsParamDone.current = true;
      if (pid) void openContracts({ id: p.id, name: p.name });
      else edit(p);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [partners]);
  const [contracts, setContracts] = useState<Contract[]>([]);
  const [cForm, setCForm] = useState<{
    id: string; valid_from: string; valid_to: string; min_portions: string;
    below_min_price: string; min_kg: string; below_min_price_kg: string;
    rent_if_below_min: boolean; settlement_weeks: string;
    payment_method: string; payment_terms_days: string;
    no_minimum: boolean; auto_billing: boolean; fixed_rental: boolean; billing_day: string; rental_merge_company: boolean; rent_fee: string; billing_cycle: string; billing_weekday: string; billing_time: string; auto_settlement: boolean; phone_settlement: boolean; visit_weeks: string; sla_response_hours: string; sla_resolve_hours: string; tiers: { from: string; to: string; price: string }[]; invoice_norma: string; default_product_id: string; note: string;
    invoice_reference: string; invoice_monthly_rent: boolean;
  } | null>(null);
  const [cError, setCError] = useState<string | null>(null);
  const [cBusy, setCBusy] = useState(false);

  // Kihelyezett gépek számlálónkénti szerződéses adagárai (nettó Ft/adag) —
  // a szerződés-ablakban rögzíthetők, az elszámolás ezekkel súlyoz.
  interface ContractMachine {
    id: string;
    barcode: string;
    name: string;
    counter_count: number;
    counter_names: (string | null)[] | null;
    counter_prices: (number | null)[] | null;
  }
  const [cMachines, setCMachines] = useState<ContractMachine[]>([]);
  const [machinePrices, setMachinePrices] = useState<Record<string, string[]>>({});
  const [mpBusy, setMpBusy] = useState<string | null>(null);

  async function openContracts(p: { id: string; name: string }) {
    setContractsFor(p);
    setCForm(null);
    setCError(null);
    try {
      setContracts(await api.get<Contract[]>(`/api/partners/${p.id}/contracts`));
    } catch {
      setContracts([]);
    }
    try {
      const machines = await api.get<ContractMachine[]>(
        `/api/assets?partner_id=${p.id}&status=deployed`,
      );
      setCMachines(machines);
      const prices: Record<string, string[]> = {};
      for (const m of machines) {
        prices[m.id] = Array.from({ length: m.counter_count || 1 }, (_, i) =>
          m.counter_prices?.[i] != null ? String(m.counter_prices[i]) : "",
        );
      }
      setMachinePrices(prices);
    } catch {
      setCMachines([]);
    }
  }

  async function saveMachinePrices(m: ContractMachine) {
    const arr = machinePrices[m.id] ?? [];
    setMpBusy(m.id);
    try {
      await api.patch(`/api/assets/${m.id}`, {
        counter_prices: arr.some((p) => p.trim())
          ? arr.map((p) => (p.trim() ? Number(p) : null))
          : null,
      });
      toast(t("contracts.counterPricesSaved", { barcode: m.barcode }), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setMpBusy(null);
    }
  }

  function newContractForm() {
    setCError(null);
    setCForm({
      id: "", valid_from: new Date().toISOString().slice(0, 10), valid_to: "",
      min_portions: "", below_min_price: "", min_kg: "", below_min_price_kg: "",
      rent_if_below_min: false, settlement_weeks: "4",
      payment_method: "", payment_terms_days: "",
      no_minimum: false, auto_billing: false, fixed_rental: false, billing_day: "", rental_merge_company: false, rent_fee: "", billing_cycle: "monthly", billing_weekday: "0", billing_time: "06:00", auto_settlement: true, phone_settlement: false, visit_weeks: "", sla_response_hours: "", sla_resolve_hours: "", tiers: [], invoice_norma: "", default_product_id: "", note: "",
      invoice_reference: "", invoice_monthly_rent: false,
    });
  }

  function editContractForm(c: Contract) {
    setCError(null);
    setCForm({
      id: c.id, valid_from: c.valid_from, valid_to: c.valid_to ?? "",
      min_portions: c.min_portions != null ? String(c.min_portions) : "",
      below_min_price: c.below_min_price != null ? String(c.below_min_price) : "",
      min_kg: c.min_kg != null ? String(c.min_kg) : "",
      below_min_price_kg: c.below_min_price_kg != null ? String(c.below_min_price_kg) : "",
      rent_if_below_min: c.rent_if_below_min,
      settlement_weeks: String(c.settlement_weeks || 4),
      payment_method: c.payment_method ?? "",
      payment_terms_days: c.payment_terms_days != null ? String(c.payment_terms_days) : "",
      no_minimum: c.no_minimum,
      auto_billing: c.auto_billing,
      fixed_rental: c.fixed_rental ?? false,
      billing_day: c.billing_day != null ? String(c.billing_day) : "",
      rental_merge_company: c.rental_merge_company ?? false,
      rent_fee: c.rent_fee != null ? String(c.rent_fee) : "",
      billing_cycle: c.billing_cycle ?? "monthly",
      billing_weekday: c.billing_weekday != null ? String(c.billing_weekday) : "0",
      billing_time: c.billing_time ?? "06:00",
      auto_settlement: c.auto_settlement ?? true,
      phone_settlement: c.phone_settlement,
      visit_weeks: c.visit_weeks != null ? String(c.visit_weeks) : "",
      sla_response_hours: c.sla_response_hours != null ? String(c.sla_response_hours) : "",
      sla_resolve_hours: c.sla_resolve_hours != null ? String(c.sla_resolve_hours) : "",
      tiers: (c.price_tiers || []).map((tr) => ({
        from: String(tr.qty_from), to: tr.qty_to != null ? String(tr.qty_to) : "", price: String(tr.price),
      })),
      invoice_norma: c.invoice_norma != null ? String(c.invoice_norma) : "",
      invoice_reference: c.invoice_reference ?? "",
      invoice_monthly_rent: c.invoice_monthly_rent ?? false,
      default_product_id: c.default_product_id ?? "",
      note: c.note ?? "",
    });
  }

  async function saveContract(e: React.FormEvent) {
    e.preventDefault();
    if (!cForm || !contractsFor) return;
    setCBusy(true);
    setCError(null);
    try {
      const body = {
        valid_from: cForm.valid_from,
        valid_to: cForm.valid_to || null,
        min_portions: cForm.min_portions ? Number(cForm.min_portions) : null,
        below_min_price: cForm.below_min_price ? Number(cForm.below_min_price) : null,
        min_kg: cForm.min_kg ? Number(cForm.min_kg) : null,
        below_min_price_kg: cForm.below_min_price_kg ? Number(cForm.below_min_price_kg) : null,
        rent_if_below_min: cForm.rent_if_below_min,
        settlement_weeks: Number(cForm.settlement_weeks) || 4,
        payment_method: cForm.payment_method || null,
        payment_terms_days: cForm.payment_terms_days ? Number(cForm.payment_terms_days) : null,
        no_minimum: cForm.no_minimum,
        auto_billing: cForm.auto_billing,
        fixed_rental: cForm.fixed_rental,
        billing_day: cForm.fixed_rental && cForm.billing_day ? Number(cForm.billing_day) : null,
        rental_merge_company: cForm.fixed_rental && cForm.rental_merge_company,
        rent_fee: cForm.rent_fee.trim() ? Number(cForm.rent_fee) : null,
        billing_cycle: cForm.billing_cycle || "monthly",
        billing_weekday: cForm.billing_cycle !== "monthly" ? Number(cForm.billing_weekday) : null,
        billing_time: cForm.billing_time || null,
        auto_settlement: cForm.auto_settlement,
        phone_settlement: cForm.phone_settlement,
        visit_weeks: cForm.phone_settlement && cForm.visit_weeks ? Number(cForm.visit_weeks) : null,
        sla_response_hours: cForm.sla_response_hours ? Number(cForm.sla_response_hours) : null,
        sla_resolve_hours: cForm.sla_resolve_hours ? Number(cForm.sla_resolve_hours) : null,
        price_tiers: cForm.tiers.filter((tr) => tr.price !== "").length
          ? cForm.tiers
              .filter((tr) => tr.price !== "")
              .map((tr) => ({
                qty_from: tr.from ? Number(tr.from) : 0,
                qty_to: tr.to ? Number(tr.to) : null,
                price: Number(tr.price),
              }))
          : null,
        invoice_norma: cForm.invoice_norma ? Number(cForm.invoice_norma) : null,
        invoice_reference: cForm.invoice_reference.trim() || null,
        invoice_monthly_rent: cForm.invoice_monthly_rent,
        default_product_id: cForm.default_product_id || null,
        note: cForm.note || null,
      };
      if (cForm.id) await api.patch(`/api/partners/${contractsFor.id}/contracts/${cForm.id}`, body);
      else await api.post(`/api/partners/${contractsFor.id}/contracts`, body);
      toast(t("contracts.saved"), "success");
      setCForm(null);
      await openContracts(contractsFor);
      load();
    } catch (err) {
      setCError(errorMessage(err));
    } finally {
      setCBusy(false);
    }
  }

  async function deleteContract(c: Contract) {
    if (!contractsFor) return;
    if (!(await confirm(t("contracts.deleteConfirm", { from: c.valid_from })))) return;
    try {
      await api.delete(`/api/partners/${contractsFor.id}/contracts/${c.id}`);
      toast(t("contracts.deleted"), "success");
      await openContracts(contractsFor);
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Közhiteles cégadat-lekérés adószámból (EU VIES): hivatalos cégnév +
  // székhely. Csak az üres mezőket tölti ki, kézi értéket nem ír felül.
  const [lookupBusy, setLookupBusy] = useState(false);

  async function taxLookup() {
    if (!form || !form.tax_number.trim()) return;
    setLookupBusy(true);
    try {
      const res = await api.get<{
        found: boolean;
        company_name?: string | null;
        address_zip?: string | null;
        address_city?: string | null;
        address_street?: string | null;
      }>(`/api/partners/tax-lookup?tax_number=${encodeURIComponent(form.tax_number.trim())}`);
      if (!res.found) {
        toast(t("partners.lookupNotFound"), "error");
        return;
      }
      setForm((f) =>
        f
          ? {
              ...f,
              company_name: f.company_name || res.company_name || "",
              address_zip: f.address_zip || res.address_zip || "",
              address_city: f.address_city || res.address_city || "",
              address_street: f.address_street || res.address_street || "",
            }
          : f,
      );
      toast(t("partners.lookupDone"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setLookupBusy(false);
    }
  }

  // Irányítószám → város automatikus kitöltés (4 számjegynél, ha a város üres
  // vagy egy korábbi auto-kitöltés eredménye).
  const lastAutoCity = useRef<Record<string, string>>({});

  async function zipLookup(zipKey: "address_zip" | "billing_zip", zip: string) {
    const cityKey = zipKey === "address_zip" ? "address_city" : "billing_city";
    if (!/^\d{4}$/.test(zip)) return;
    try {
      const res = await api.get<{ city: string }>(`/api/geo/zip/${zip}`);
      setForm((f) => {
        if (!f) return f;
        const current = String(f[cityKey] ?? "").trim();
        if (current && current !== lastAutoCity.current[cityKey]) return f; // kézi értéket nem írunk felül
        lastAutoCity.current[cityKey] = res.city;
        return { ...f, [cityKey]: res.city };
      });
    } catch {
      /* ismeretlen irányítószám — nem töltünk ki semmit */
    }
  }

  const field = (
    label: string,
    key: keyof typeof EMPTY,
    opts: { type?: string; mono?: boolean } = {},
  ) => (
    <label className="block text-sm">
      {label}
      <input
        type={opts.type ?? "text"}
        value={form ? String(form[key] ?? "") : ""}
        onChange={(e) => {
          if (!form) return;
          const value = e.target.value;
          setForm({ ...form, [key]: value });
          if (key === "address_zip" || key === "billing_zip") zipLookup(key, value.trim());
        }}
        className={`mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 ${opts.mono ? "font-mono" : ""}`}
      />
    </label>
  );

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold">{t("partners.title")}</h1>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={t("partners.search")}
          className="min-w-48 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <div className="flex gap-1.5">
          {([["", t("partners.kindAll")], ["partner", `🤝 ${t("partners.kindPartner")}`], ["customer", `👤 ${t("partners.kindCustomer")}`]] as const).map(([key, label]) => (
            <button
              key={key}
              onClick={() => setKindFilter(key as "" | "partner" | "customer")}
              title={key === "partner" ? t("partners.kindPartnerHint") : key === "customer" ? t("partners.kindCustomerHint") : undefined}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition ${
                kindFilter === key
                  ? "bg-indigo-600 text-white"
                  : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="flex gap-1.5">
          {([["", t("partners.healthFilterAll")], ["good", t("partners.healthGood")], ["watch", t("partners.healthWatch")], ["risk", t("partners.healthRisk")]] as const).map(([key, label]) => (
            <button
              key={`h-${key}`}
              onClick={() => setHealthFilter(key as "" | HealthLevel)}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition ${
                healthFilter === key ? "bg-slate-800 text-white" : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="flex gap-1.5">
          {([["active", t("partners.statusActive")], ["inactive", t("partners.statusInactive")], ["", t("partners.statusAll")]] as const).map(([key, label]) => (
            <button
              key={key}
              onClick={() => setStatusFilter(key as "active" | "inactive" | "")}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition ${
                statusFilter === key
                  ? "bg-emerald-600 text-white"
                  : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <select
          value={typeFilter}
          onChange={(e) => setTypeFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
        >
          <option value="">{t("partners.allTypes")}</option>
          {(["customer", "supplier", "both"] as const).map((tp) => (
            <option key={tp} value={tp}>{t(`partners.types.${tp}`)}</option>
          ))}
        </select>
        <select
          value={companyFilter}
          onChange={(e) => setCompanyFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
        >
          <option value="">{t("partners.allCompanies")}</option>
          <option value="xp">{COMPANY_SHORT.xp}</option>
          <option value="pc">{COMPANY_SHORT.pc}</option>
          <option value="none">{t("partners.noCompany")}</option>
        </select>
        <select
          value={agentFilter}
          onChange={(e) => setAgentFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
        >
          <option value="">{t("partners.allAgents")}</option>
          <option value="none">{t("partners.noAgent")}</option>
          {agents.map((a) => (
            <option key={a.id} value={a.id}>💼 {a.display_name} ({agentCounts[a.id] ?? 0})</option>
          ))}
        </select>
        {selected.size > 0 && (
          <button
            onClick={bulkDelete}
            className="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700"
          >
            {t("bulk.deleteSelected", { count: selected.size })}
          </button>
        )}
        <button
          onClick={() => { setError(null); setForm({ ...EMPTY }); }}
          className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
        >
          {t("partners.new")}
        </button>
      </div>

      {/* Dinamikus számláló: a szűrésnek/kijelölésnek megfelelő partner- és
          gépszám (72b29dbb) */}
      <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
        <span className="rounded-lg bg-indigo-50 px-3 py-1.5 font-medium text-indigo-800">
          🤝 {filtered.length} {t("partners.countPartners")} · ☕{" "}
          {filtered.reduce((acc, p) => acc + (p.placed_machine_count ?? 0), 0)}{" "}
          {t("partners.countMachines")}
        </span>
        {selected.size > 0 && (
          <span className="rounded-lg bg-emerald-50 px-3 py-1.5 font-medium text-emerald-800">
            ✅ {t("partners.countSelected")}: {selected.size} {t("partners.countPartners")} · ☕{" "}
            {filtered
              .filter((p) => selected.has(p.id))
              .reduce((acc, p) => acc + (p.placed_machine_count ?? 0), 0)}{" "}
            {t("partners.countMachines")}
          </span>
        )}
        {agentFilter && agentFilter !== "none" && (
          <span className="rounded-lg bg-slate-100 px-3 py-1.5 text-slate-600">
            💼 {agentName[agentFilter]}: {agentCounts[agentFilter] ?? 0} {t("partners.countActivePartners")}
          </span>
        )}
      </div>

      <IconLegend
        items={[
          { icon: "🔗", label: t("portal.linkBtn") },
          { icon: "📜", label: t("contracts.title") },
          { icon: "✏️", label: t("common.edit") },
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
                    checked={filtered.length > 0 && filtered.every((p) => selected.has(p.id))}
                    onChange={(e) =>
                      setSelected(e.target.checked ? new Set(filtered.map((p) => p.id)) : new Set())
                    }
                    className="h-4 w-4"
                  />
                </th>
                )}
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("partners.name")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("partners.taxNumber")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">
                  <button
                    onClick={() => setSortByAgent((v) => !v)}
                    title={t("partners.agentSortHint")}
                    className="uppercase hover:text-indigo-700"
                  >
                    💼 {t("partners.agentCol")}{sortByAgent ? " ↓" : ""}
                  </button>
                </th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("partners.contact")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3 text-right">{t("partners.assets")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3"></th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((p) => (
                <tr key={p.id} className="border-b border-slate-100 last:border-0">
                  {canDelete && (
                  <td className="px-3 py-3">
                    <input
                      type="checkbox"
                      checked={selected.has(p.id)}
                      onChange={() => toggleSelect(p.id)}
                      className="h-4 w-4"
                    />
                  </td>
                  )}
                  <td className="px-4 py-3">
                    <button
                      onClick={() => setInfoPartner(p.id)}
                      className="text-left font-medium text-indigo-700 hover:underline"
                    >
                      {p.name}
                    </button>
                    {health[p.id] && (
                      <span
                        title={health[p.id].reasons.length ? health[p.id].reasons.join(" · ") : t("partners.healthOk")}
                        className={`ml-2 inline-flex cursor-help items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${HEALTH_CHIP[health[p.id].level]}`}
                      >
                        {HEALTH_ICON[health[p.id].level]} {health[p.id].score}
                      </span>
                    )}
                    {p.company_name && p.company_name !== p.name && (
                      <div className="text-xs text-slate-400">{p.company_name}</div>
                    )}
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono text-xs font-semibold text-indigo-700">{p.partner_code ?? "—"}</span>
                      {(p.placed_machine_count ?? 0) > 0 ? (
                        <span
                          title={t("partners.kindPartnerHint")}
                          className="rounded bg-indigo-100 px-1.5 py-0.5 text-xs font-semibold text-indigo-800"
                        >
                          🤝 {t("partners.kindPartner")}
                        </span>
                      ) : (
                        <span
                          title={t("partners.kindCustomerHint")}
                          className="rounded bg-slate-100 px-1.5 py-0.5 text-xs font-medium text-slate-600"
                        >
                          👤 {t("partners.kindCustomer")}
                        </span>
                      )}
                      <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${TYPE_COLORS[p.partner_type]}`}>
                        {t(`partners.types.${p.partner_type}`)}
                      </span>
                      {p.invoicing_company && (
                        <span
                          title={COMPANIES[p.invoicing_company]}
                          className={`rounded px-1.5 py-0.5 text-xs font-medium ${COMPANY_CHIP[p.invoicing_company]}`}
                        >
                          {COMPANY_SHORT[p.invoicing_company]}
                        </span>
                      )}
                      {!p.is_active && (
                        <span className="rounded bg-slate-200 px-1.5 py-0.5 text-xs">{t("partners.inactive")}</span>
                      )}
                    </div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-500">{p.tax_number ?? "—"}</td>
                  <td className="px-4 py-3 text-slate-500">
                    {p.agent_user_id && agentName[p.agent_user_id] ? (
                      <span className="text-slate-700">💼 {agentName[p.agent_user_id]}</span>
                    ) : (
                      <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-medium text-amber-800">
                        {t("partners.noAgent")}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-slate-500">
                    {p.contact_name ?? "—"}
                    {p.contact_phone && <div className="text-xs text-slate-400">{p.contact_phone}</div>}
                  </td>
                  <td className="px-4 py-3 text-right text-slate-500">{p.asset_count}</td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex items-center justify-end gap-1.5">
                      <button
                        onClick={() => copyPortalLink(p)}
                        title={t("portal.linkBtn")}
                        className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                      >
                        🔗
                      </button>
                      <button
                        onClick={() => void sendPortalLink(p)}
                        title={t("portal.sendBtn")}
                        className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                      >
                        ✉️
                      </button>
                      <button
                        onClick={() => void openDocs(p)}
                        title={t("partners.docsBtn")}
                        className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                      >
                        🧾
                      </button>
                      <button
                        onClick={() => openContracts({ id: p.id, name: p.name })}
                        title={t("contracts.title")}
                        className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                      >
                        📜
                      </button>
                      <button
                        onClick={() => edit(p)}
                        title={t("common.edit")}
                        className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100"
                      >
                        ✏️
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
              {filtered.length === 0 && (
                <tr><td colSpan={6} className="px-4 py-10 text-center text-slate-400">{t("partners.empty")}</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {form && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4">
          <form onSubmit={save} className="relative my-8 w-full max-w-2xl space-y-4 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setForm(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">
              {form.id ? t("partners.editTitle") : t("partners.newTitle")}
              {form.partner_code && (
                <span className="ml-2 font-mono text-sm font-semibold text-indigo-700">{form.partner_code}</span>
              )}
            </h2>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm sm:col-span-2">
                {t("partners.name")} *
                <input
                  required
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                />
              </label>
              <label className="block text-sm">
                {t("partners.type")}
                <select
                  value={form.partner_type}
                  onChange={(e) => setForm({ ...form, partner_type: e.target.value as PartnerType })}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"
                >
                  {(["customer", "supplier", "both"] as const).map((tp) => (
                    <option key={tp} value={tp}>{t(`partners.types.${tp}`)}</option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2 text-sm sm:mt-6">
                <input
                  type="checkbox"
                  checked={form.is_active}
                  onChange={(e) => setForm({ ...form, is_active: e.target.checked })}
                  className="h-4 w-4"
                />
                {t("partners.active")}
              </label>
            </div>

            <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
              <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("partners.legalSection")}</legend>
              <label className="block text-sm">
                {t("partners.invoicingCompany")}
                <select
                  value={form.invoicing_company}
                  onChange={(e) => setForm({ ...form, invoicing_company: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"
                >
                  <option value="">{t("partners.noCompany")}</option>
                  <option value="xp">{COMPANIES.xp}</option>
                  <option value="pc">{COMPANIES.pc}</option>
                </select>
              </label>
              <div className="flex flex-wrap items-end gap-3">
                <div className="min-w-56 flex-1">{field(t("partners.companyName"), "company_name")}</div>
                <button
                  type="button"
                  onClick={taxLookup}
                  disabled={lookupBusy || !form.tax_number.trim()}
                  title={t("partners.lookupHint")}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm hover:bg-slate-100 disabled:opacity-50"
                >
                  {lookupBusy ? t("common.loading") : t("partners.lookupBtn")}
                </button>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {field(t("partners.taxNumber"), "tax_number", { mono: true })}
                {field(t("partners.euTaxNumber"), "eu_tax_number", { mono: true })}
                {field(t("partners.groupTaxNumber"), "group_tax_number", { mono: true })}
                <p className="text-xs text-slate-500 sm:col-span-2">{t("partners.groupTaxNumberHint")}</p>
                {field(t("partners.regNumber"), "reg_number", { mono: true })}
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {field(t("partners.bankAccount"), "bank_account", { mono: true })}
                {field(t("partners.paymentTerms"), "payment_terms_days", { type: "number" })}
                <label className="block text-sm">
                  {t("partners.agent")}
                  <select
                    value={form.agent_user_id}
                    onChange={(e) => setForm({ ...form, agent_user_id: e.target.value })}
                    className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"
                  >
                    <option value="">—</option>
                    {agents.map((a) => (
                      <option key={a.id} value={a.id}>{a.display_name}</option>
                    ))}
                  </select>
                  <span className="mt-0.5 block text-xs text-slate-400">{t("partners.agentHint")}</span>
                </label>
              </div>
            </fieldset>

            <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
              <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("partners.contactSection")}</legend>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {field(t("partners.contactName"), "contact_name")}
                {field(t("partners.contactPhone"), "contact_phone")}
                <div>
                  {field(t("partners.contactEmail"), "contact_email")}
                  <p className="mt-0.5 text-xs text-slate-500">{t("partners.contactEmailHint")}</p>
                </div>
              </div>
              {field(t("partners.website"), "website")}
            </fieldset>

            <fieldset className="space-y-3 rounded-xl border border-slate-200 p-3">
              <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("partners.addressSection")}</legend>
              <div>
                <p className="mb-1 text-sm font-medium text-slate-600">{t("partners.address")}</p>
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  {field(t("partners.zip"), "address_zip")}
                  {field(t("partners.city"), "address_city")}
                  {field(t("partners.street"), "address_street")}
                  {field(t("partners.houseNo"), "address_number")}
                </div>
                {form.address && !form.address_zip && !form.address_city && !form.address_street && (
                  <p className="mt-1 text-xs text-slate-400">{t("partners.legacyAddress", { address: form.address })}</p>
                )}
              </div>
              <div>
                <p className="mb-1 text-sm font-medium text-slate-600">{t("partners.billingAddress")}</p>
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  {field(t("partners.zip"), "billing_zip")}
                  {field(t("partners.city"), "billing_city")}
                  {field(t("partners.street"), "billing_street")}
                  {field(t("partners.houseNo"), "billing_number")}
                </div>
                {form.billing_address && !form.billing_zip && !form.billing_city && !form.billing_street && (
                  <p className="mt-1 text-xs text-slate-400">{t("partners.legacyAddress", { address: form.billing_address })}</p>
                )}
              </div>
            </fieldset>

            <fieldset className="space-y-2 rounded-xl border border-slate-200 p-3">
              <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("partners.contractSection")}</legend>
              <p className="text-xs text-slate-400">{t("contracts.movedHint")}</p>
              {form.id ? (
                <button
                  type="button"
                  onClick={() => openContracts({ id: form.id, name: form.name })}
                  className="rounded-lg border border-indigo-300 px-3 py-2 text-sm font-medium text-indigo-700 hover:bg-indigo-50"
                >
                  📜 {t("contracts.manage")}
                </button>
              ) : (
                <p className="text-xs text-slate-400">{t("contracts.afterSaveHint")}</p>
              )}
            </fieldset>

            <label className="block text-sm">
              {t("partners.notes")}
              <textarea
                value={form.notes}
                onChange={(e) => setForm({ ...form, notes: e.target.value })}
                rows={2}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>

            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">
                {t("common.cancel")}
              </button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
                {busy ? t("common.saving") : t("common.save")}
              </button>
            </div>
          </form>
        </div>
      )}

      {docsFor && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4">
          <div className="relative my-8 w-full max-w-2xl space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            <button type="button" onClick={() => setDocsFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">🧾 {t("partners.docsTitle", { name: docsFor.name })}</h2>
            <p className="text-xs text-slate-500">{t("partners.docsHint")}</p>
            <label className="flex items-center gap-2 text-xs text-slate-600">
              <input type="checkbox" checked={docsLegacy} onChange={(e) => void openDocs({ id: docsFor.id, name: docsFor.name } as Partner, e.target.checked)} className="h-4 w-4" />
              {t("partners.docsLegacyToggle")}
            </label>
            {docsLegacy && <p className="rounded-lg bg-amber-50 px-3 py-1.5 text-xs text-amber-800">{t("partners.docsLegacyHint")}</p>}
            {docsFor.rows.length === 0 ? (
              <p className="py-6 text-center text-sm text-slate-400">{t("partners.docsEmpty")}</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase text-slate-500">
                      <th className="py-2 pr-3">{t("partners.docDate")}</th>
                      <th className="py-2 pr-3 text-right">{t("partners.docTotal")}</th>
                      <th className="py-2 pr-3">{t("partners.docInvoice")}</th>
                      <th className="py-2 text-right"></th>
                    </tr>
                  </thead>
                  <tbody>
                    {docsFor.rows.map((d) => (
                      <tr key={d.id} className="border-t border-slate-100">
                        <td className="py-2 pr-3 whitespace-nowrap">{new Date(d.created_at).toLocaleString("hu-HU", { dateStyle: "short", timeStyle: "short" })}</td>
                        <td className="py-2 pr-3 text-right font-medium tabular-nums">{Math.round(d.total_gross).toLocaleString("hu-HU")} Ft</td>
                        <td className="py-2 pr-3 text-xs">
                          {d.invoiced ? (
                            <span className="rounded bg-emerald-100 px-2 py-0.5 font-medium text-emerald-800">{d.billingo_document_number ?? t("partners.docInvoiced")}</span>
                          ) : (
                            <span className="text-slate-400">—</span>
                          )}
                        </td>
                        <td className="py-2 text-right">
                          <div className="flex items-center justify-end gap-1.5">
                            {d.legacy ? (
                              <span className="rounded bg-slate-100 px-2 py-0.5 text-[10px] text-slate-500">{t("partners.docLegacy")}</span>
                            ) : (
                            <button
                              onClick={() => void downloadFile(`/api/settlements/${d.id}/pdf`, `ELSZ-${d.id.slice(0, 8).toUpperCase()}.pdf`).catch((err) => toast(errorMessage(err), "error"))}
                              title={t("partners.docA4")}
                              className="rounded border border-slate-300 px-2 py-1 text-xs leading-none hover:bg-slate-100"
                            >
                              📄 A4
                            </button>
                            )}
                            {d.billingo_document_id && (
                              <>
                                <button
                                  onClick={() => void downloadFile(`/api/settlements/${d.id}/invoice-pdf`, `szamla-${(d.billingo_document_number ?? d.id.slice(0, 8)).replace(/[^A-Za-z0-9_-]+/g, "_")}.pdf`).catch((err) => toast(errorMessage(err), "error"))}
                                  title={t("partners.docBillingo")}
                                  className="rounded border border-emerald-300 px-2 py-1 text-xs leading-none text-emerald-700 hover:bg-emerald-50"
                                >
                                  🧾 PDF
                                </button>
                                <button
                                  onClick={() => void openInvoiceLink(d.id)}
                                  title={t("cons.invoiceLinkHint")}
                                  className="rounded border border-emerald-300 px-2 py-1 text-xs leading-none text-emerald-700 hover:bg-emerald-50"
                                >
                                  🔗
                                </button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="border-t border-slate-200 pt-3">
              <p className="mb-1 text-sm font-semibold">📋 {t("partners.protoTitle")}</p>
              <p className="mb-2 text-xs text-slate-500">{t("partners.protoHint")}</p>
              {docsFor.protocols.length === 0 ? (
                <p className="text-sm text-slate-400">{t("partners.protoEmpty")}</p>
              ) : (
                <ul className="space-y-1 text-sm">
                  {docsFor.protocols.map((p) => (
                    <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-1">
                      <span>
                        <span className="font-mono text-xs">{p.serial}</span> · {t(`partners.protoKind.${p.kind}`)} · {p.asset_name}{p.asset_barcode && ` (${p.asset_barcode})`}
                        <span className="ml-1 text-xs text-slate-400">{new Date(p.created_at).toLocaleDateString("hu-HU")}{p.signed_at && " · ✍️"}{p.emailed_to && ` · 📧 ${p.emailed_to}`}</span>
                      </span>
                      <span className="flex gap-1.5">
                        <button type="button" onClick={() => void downloadFile(`/api/asset-protocols/${p.id}/pdf`, `${p.serial}.pdf`).catch((err) => toast(errorMessage(err), "error"))} className="rounded border border-slate-300 px-2 py-1 text-xs leading-none hover:bg-slate-100">📄 A4</button>
                        <button
                          type="button"
                          onClick={async () => {
                            if (!(await confirm(t("partners.protoSendConfirm", { serial: p.serial })))) return;
                            try { await api.post(`/api/asset-protocols/${p.id}/send`, {}); toast(t("partners.protoSent"), "success"); void openDocs({ id: docsFor.id, name: docsFor.name } as Partner, docsLegacy); }
                            catch (err) { toast(errorMessage(err), "error"); }
                          }}
                          className="rounded border border-violet-300 px-2 py-1 text-xs leading-none text-violet-700 hover:bg-violet-50"
                        >
                          📧 {t("partners.protoSendBtn")}
                        </button>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      )}

      {contractsFor && (
        <div
          className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4"
        >
          <div className="relative my-8 w-full max-w-2xl space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setContractsFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold">📜 {t("contracts.titleFor", { name: contractsFor.name })}</h2>
              <button onClick={() => setContractsFor(null)} className="text-sm text-slate-500 hover:underline">
                ✕ {t("common.close")}
              </button>
            </div>
            <p className="text-xs text-slate-400">{t("contracts.hint")}</p>

            {!cForm && (
              <>
                <button
                  onClick={newContractForm}
                  className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700"
                >
                  {t("contracts.new")}
                </button>
                <div className="space-y-2">
                  {contracts.map((c) => (
                    <div key={c.id} className="rounded-xl border border-slate-200 p-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${
                          c.status === "active" ? "bg-emerald-100 text-emerald-800"
                          : c.status === "future" ? "bg-sky-100 text-sky-800"
                          : "bg-slate-200 text-slate-500"
                        }`}>
                          {t(`contracts.status_${c.status}`)}
                        </span>
                        <span className="text-sm font-medium">
                          {c.valid_from} → {c.valid_to ?? t("contracts.openEnded")}
                        </span>
                        <span className="ml-auto flex gap-1">
                          <button onClick={() => editContractForm(c)} title={t("common.edit")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">✏️</button>
                          <button onClick={() => deleteContract(c)} title={t("contracts.delete")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-red-50">🗑️</button>
                        </span>
                      </div>
                      <div className="mt-1 text-xs text-slate-600">
                        {[
                          t("cons.dueEveryWeeks", { weeks: c.settlement_weeks || 4 }),
                          c.payment_method ? t(`cons.payments.${c.payment_method}`) : null,
                          c.payment_terms_days != null ? t("contracts.sumTerms", { days: c.payment_terms_days }) : null,
                          c.no_minimum ? t("contracts.sumNoMinimum") : null,
                          !c.no_minimum && c.min_portions != null ? t("contracts.sumMinPortions", { n: c.min_portions, price: c.below_min_price ?? "—" }) : null,
                          !c.no_minimum && c.min_kg != null ? t("contracts.sumMinKg", { n: c.min_kg, price: c.below_min_price_kg ?? "—" }) : null,
                          c.rent_if_below_min ? t("contracts.sumRent") : null,
                          c.default_product_name ? `☕ ${c.default_product_name}` : null,
                          c.auto_billing ? `⚡ ${t("contracts.autoBilling")}` : null,
                          c.phone_settlement ? `📞 ${t("contracts.phoneSettlement")}${c.visit_weeks ? ` (${t("contracts.visitEveryWeeks", { n: c.visit_weeks })})` : ""}` : null,
                          c.price_tiers?.length ? `📊 ${t("contracts.tiersSummary", { n: c.price_tiers.length })}` : null,
                          c.sla_response_hours || c.sla_resolve_hours ? `⏱ SLA ${c.sla_response_hours ?? "–"}h / ${c.sla_resolve_hours ?? "–"}h` : null,
                          c.invoice_norma != null ? t("contracts.sumInvoiceNorma", { n: c.invoice_norma }) : null,
                          c.note,
                        ].filter(Boolean).join(" · ") || t("contracts.noTerms")}
                      </div>
                    </div>
                  ))}
                  {contracts.length === 0 && (
                    <p className="rounded-xl border border-dashed border-slate-300 px-3 py-6 text-center text-sm text-slate-400">
                      {t("contracts.empty")}
                    </p>
                  )}
                </div>

                {cMachines.length > 0 && (
                  <fieldset className="rounded-xl border border-slate-200 p-3">
                    <legend className="px-1 text-xs font-semibold uppercase text-slate-400">
                      ☕ {t("contracts.machinePrices")}
                    </legend>
                    <p className="mb-2 text-xs text-slate-400">{t("contracts.machinePricesHint")}</p>
                    <div className="space-y-3">
                      {cMachines.map((m) => (
                        <div key={m.id} className="rounded-lg border border-slate-200 p-2.5">
                          <p className="text-sm font-medium text-slate-700">
                            {m.name} · <span className="font-mono">{m.barcode}</span>
                          </p>
                          <div className="mt-2 flex flex-wrap items-end gap-2">
                            {(machinePrices[m.id] ?? []).map((p, i) => (
                              <label key={i} className="block text-xs text-slate-600">
                                {m.counter_names?.[i]?.trim() || t("inv.counterN", { n: i + 1 })}
                                <input
                                  type="number"
                                  min={0}
                                  step="0.01"
                                  value={p}
                                  onChange={(e) =>
                                    setMachinePrices((mp) => ({
                                      ...mp,
                                      [m.id]: (mp[m.id] ?? []).map((v, j) =>
                                        j === i ? e.target.value : v,
                                      ),
                                    }))
                                  }
                                  placeholder={t("inv.counterPricePh")}
                                  className="mt-0.5 block w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                                />
                              </label>
                            ))}
                            <button
                              type="button"
                              onClick={() => saveMachinePrices(m)}
                              disabled={mpBusy === m.id}
                              className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100 disabled:opacity-50"
                            >
                              {mpBusy === m.id ? t("common.saving") : t("common.save")}
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  </fieldset>
                )}
              </>
            )}

            {cForm && (
              <form onSubmit={saveContract} className="space-y-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("contracts.validFrom")} *
                    <input required type="date" value={cForm.valid_from} onChange={(e) => setCForm({ ...cForm, valid_from: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                  </label>
                  <label className="block text-sm">
                    {t("contracts.validTo")}
                    <input type="date" value={cForm.valid_to} onChange={(e) => setCForm({ ...cForm, valid_to: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                    <span className="mt-0.5 block text-xs text-slate-400">{t("contracts.validToHint")}</span>
                  </label>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("partners.contractMinPortions")}
                    <input type="number" min={0} value={cForm.min_portions} onChange={(e) => setCForm({ ...cForm, min_portions: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                    <span className="mt-0.5 block text-xs text-slate-400">{t("partners.contractMinPortionsHint")}</span>
                  </label>
                  <label className="block text-sm">
                    {t("partners.contractBelowMinPrice")}
                    <input type="number" min={0} step="0.01" value={cForm.below_min_price} onChange={(e) => setCForm({ ...cForm, below_min_price: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                  </label>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block text-sm">
                    {t("partners.contractMinKg")}
                    <input type="number" min={0} step="0.1" value={cForm.min_kg} onChange={(e) => setCForm({ ...cForm, min_kg: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                  </label>
                  <label className="block text-sm">
                    {t("partners.contractBelowMinPriceKg")}
                    <input type="number" min={0} step="0.01" value={cForm.below_min_price_kg} onChange={(e) => setCForm({ ...cForm, below_min_price_kg: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                  </label>
                </div>
                <label className="flex items-start gap-2 text-sm">
                  <input type="checkbox" checked={cForm.rent_if_below_min} onChange={(e) => setCForm({ ...cForm, rent_if_below_min: e.target.checked })} className="mt-0.5 h-4 w-4" />
                  <span>
                    {t("partners.contractRentIfBelowMin")}
                    <span className="block text-xs text-slate-400">{t("partners.contractRentIfBelowMinHint")}</span>
                  </span>
                </label>
                <label className="flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm">
                  <input type="checkbox" checked={cForm.no_minimum} onChange={(e) => setCForm({ ...cForm, no_minimum: e.target.checked })} className="mt-0.5 h-4 w-4" />
                  <span>
                    {t("contracts.noMinimum")}
                    <span className="block text-xs text-emerald-700">{t("contracts.noMinimumHint")}</span>
                  </span>
                </label>
                <label className="flex items-start gap-2 rounded-xl border border-violet-200 bg-violet-50 p-3 text-sm">
                  <input type="checkbox" checked={cForm.auto_billing} onChange={(e) => setCForm({ ...cForm, auto_billing: e.target.checked })} className="mt-0.5 h-4 w-4" />
                  <span>
                    ⚡ {t("contracts.autoBilling")}
                    <span className="block text-xs text-violet-700">{t("contracts.autoBillingHint")}</span>
                  </span>
                </label>
                {/* Fix bérleti díjas konstrukció (1b2a4153/8e843400) */}
                <div className="rounded-xl border border-sky-200 bg-sky-50 p-3 text-sm">
                  <label className="flex items-start gap-2">
                    <input type="checkbox" checked={cForm.fixed_rental} onChange={(e) => setCForm({ ...cForm, fixed_rental: e.target.checked })} className="mt-0.5 h-4 w-4" />
                    <span>
                      🏷️ {t("contracts.fixedRental")}
                      <span className="block text-xs text-sky-700">{t("contracts.fixedRentalHint")}</span>
                    </span>
                  </label>
                  {cForm.fixed_rental && (
                    <div className="mt-2 space-y-2 pl-6">
                      <label className="block text-xs text-sky-900">
                        {t("contracts.contractRentFee")}
                        <input
                          type="number" min={0} step="1" required
                          value={cForm.rent_fee}
                          onChange={(e) => setCForm({ ...cForm, rent_fee: e.target.value })}
                          className="ml-2 w-32 rounded-lg border border-sky-300 px-2 py-1"
                        />
                        <span className="ml-1">Ft / {t(`contracts.per.${cForm.billing_cycle || "monthly"}`)}</span>
                        <span className="block text-sky-700">{t("contracts.contractRentFeeHint")}</span>
                      </label>
                      <label className="flex items-start gap-2 text-xs text-sky-900">
                        <input type="checkbox" checked={cForm.auto_settlement} onChange={(e) => setCForm({ ...cForm, auto_settlement: e.target.checked })} className="mt-0.5 h-4 w-4" />
                        <span>
                          {t("contracts.autoSettlement")}
                          <span className="block text-sky-700">{t("contracts.autoSettlementHint")}</span>
                        </span>
                      </label>
                      <label className="block text-xs text-sky-900">
                        {t("contracts.billingCycle")}
                        <select value={cForm.billing_cycle} onChange={(e) => setCForm({ ...cForm, billing_cycle: e.target.value })} className="ml-2 rounded-lg border border-sky-300 px-2 py-1">
                          <option value="monthly">{t("contracts.cycle.monthly")}</option>
                          <option value="weekly">{t("contracts.cycle.weekly")}</option>
                          <option value="biweekly">{t("contracts.cycle.biweekly")}</option>
                          <option value="four_weekly">{t("contracts.cycle.four_weekly")}</option>
                        </select>
                      </label>
                      {cForm.billing_cycle === "monthly" ? (
                        <label className="block text-xs text-sky-900">
                          {t("contracts.billingDay")}
                          <input
                            type="number" min={1} max={28} required
                            value={cForm.billing_day}
                            onChange={(e) => setCForm({ ...cForm, billing_day: e.target.value })}
                            className="ml-2 w-20 rounded-lg border border-sky-300 px-2 py-1"
                          />
                        </label>
                      ) : (
                        <label className="block text-xs text-sky-900">
                          {t("contracts.billingWeekday")}
                          <select value={cForm.billing_weekday} onChange={(e) => setCForm({ ...cForm, billing_weekday: e.target.value })} className="ml-2 rounded-lg border border-sky-300 px-2 py-1">
                            {["0", "1", "2", "3", "4", "5", "6"].map((d) => (
                              <option key={d} value={d}>{t(`contracts.weekday.${d}`)}</option>
                            ))}
                          </select>
                        </label>
                      )}
                      <label className="block text-xs text-sky-900">
                        {t("contracts.billingTime")}
                        <input type="time" value={cForm.billing_time} onChange={(e) => setCForm({ ...cForm, billing_time: e.target.value })} className="ml-2 rounded-lg border border-sky-300 px-2 py-1" />
                        <span className="block text-sky-700">{t("contracts.billingTimeHint")}</span>
                      </label>
                      <label className="flex items-start gap-2 text-xs text-sky-900">
                        <input type="checkbox" checked={cForm.rental_merge_company} onChange={(e) => setCForm({ ...cForm, rental_merge_company: e.target.checked })} className="mt-0.5 h-4 w-4" />
                        <span>
                          {t("contracts.rentalMerge")}
                          <span className="block text-sky-700">{t("contracts.rentalMergeHint")}</span>
                        </span>
                      </label>
                      <p className="text-xs text-sky-700">{t("contracts.rentalFeeHint")}</p>
                    </div>
                  )}
                </div>
                <div className="rounded-xl border border-violet-200 bg-violet-50 p-3 text-sm">
                  <label className="flex items-start gap-2">
                    <input type="checkbox" checked={cForm.phone_settlement} onChange={(e) => setCForm({ ...cForm, phone_settlement: e.target.checked })} className="mt-0.5 h-4 w-4" />
                    <span>
                      📞 {t("contracts.phoneSettlement")}
                      <span className="block text-xs text-violet-700">{t("contracts.phoneSettlementHint")}</span>
                    </span>
                  </label>
                  <div className="mt-2 rounded-lg border border-sky-200 bg-sky-50 p-2 text-xs text-sky-900">
                    <span className="font-semibold">⏱ {t("contracts.sla")}</span>
                    <span className="ml-2">{t("contracts.slaResp")}</span>
                    <input type="number" min={1} max={720} value={cForm.sla_response_hours} onChange={(e) => setCForm({ ...cForm, sla_response_hours: e.target.value })} placeholder="24" className="ml-1 w-16 rounded-lg border border-sky-300 px-2 py-1" />
                    <span className="ml-2">{t("contracts.slaRes")}</span>
                    <input type="number" min={1} max={2000} value={cForm.sla_resolve_hours} onChange={(e) => setCForm({ ...cForm, sla_resolve_hours: e.target.value })} placeholder="72" className="ml-1 w-16 rounded-lg border border-sky-300 px-2 py-1" />
                    <span className="mt-1 block">{t("contracts.slaHint")}</span>
                  </div>
                  {cForm.phone_settlement && (
                    <label className="mt-2 block text-xs text-violet-900">
                      🔧 {t("contracts.visitWeeks")}
                      <input
                        type="number" min={1} max={52}
                        value={cForm.visit_weeks}
                        onChange={(e) => setCForm({ ...cForm, visit_weeks: e.target.value })}
                        placeholder={t("contracts.visitWeeksPh")}
                        className="ml-2 w-20 rounded-lg border border-violet-300 px-2 py-1"
                      />
                      <span className="ml-1">{t("cons.dueDaysUnit") === "nap" ? "hét" : "weeks"}</span>
                      <span className="mt-1 block">{t("contracts.visitWeeksHint")}</span>
                    </label>
                  )}
                </div>
                <div className="rounded-xl border border-sky-200 bg-sky-50 p-3 text-sm">
                  <div className="font-medium">📊 {t("contracts.tiers")}</div>
                  <p className="mb-2 text-xs text-sky-700">{t("contracts.tiersHint")}</p>
                  {cForm.tiers.map((tr, i) => (
                    <div key={i} className="mb-1.5 flex items-center gap-2 text-xs">
                      <input
                        type="number" min={0} value={tr.from}
                        onChange={(e) => setCForm({ ...cForm, tiers: cForm.tiers.map((x, j) => (j === i ? { ...x, from: e.target.value } : x)) })}
                        placeholder="0" className="w-20 rounded-lg border border-sky-300 px-2 py-1"
                      />
                      <span>–</span>
                      <input
                        type="number" min={0} value={tr.to}
                        onChange={(e) => setCForm({ ...cForm, tiers: cForm.tiers.map((x, j) => (j === i ? { ...x, to: e.target.value } : x)) })}
                        placeholder="∞" className="w-20 rounded-lg border border-sky-300 px-2 py-1"
                      />
                      <span>{t("contracts.tierPortions")}:</span>
                      <input
                        type="number" min={0} step="0.01" value={tr.price}
                        onChange={(e) => setCForm({ ...cForm, tiers: cForm.tiers.map((x, j) => (j === i ? { ...x, price: e.target.value } : x)) })}
                        placeholder="Ft/adag" className="w-24 rounded-lg border border-sky-300 px-2 py-1"
                      />
                      <span>Ft</span>
                      <button
                        type="button"
                        onClick={() => setCForm({ ...cForm, tiers: cForm.tiers.filter((_, j) => j !== i) })}
                        className="rounded px-1.5 py-0.5 text-rose-500 hover:bg-rose-100"
                      >✕</button>
                    </div>
                  ))}
                  <button
                    type="button"
                    onClick={() => {
                      const last = cForm.tiers[cForm.tiers.length - 1];
                      const nextFrom = last && last.to ? String(Number(last.to) + 1) : last ? "" : "0";
                      setCForm({ ...cForm, tiers: [...cForm.tiers, { from: nextFrom, to: "", price: "" }] });
                    }}
                    className="mt-1 rounded-lg border border-sky-300 px-2 py-1 text-xs text-sky-700 hover:bg-sky-100"
                  >
                    ➕ {t("contracts.tierAdd")}
                  </button>
                </div>
                <label className="block rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm">
                  ☕ {t("contracts.invoiceNorma")}
                  <input
                    type="number" min={1} max={1000}
                    value={cForm.invoice_norma}
                    onChange={(e) => setCForm({ ...cForm, invoice_norma: e.target.value })}
                    placeholder={t("contracts.invoiceNormaPh")}
                    className="mt-1 w-32 rounded-lg border border-amber-300 px-2 py-1.5"
                  />
                  <span className="mt-0.5 block text-xs text-amber-800">{t("contracts.invoiceNormaHint")}</span>
                </label>
                {/* 144. kör: számla-referencia + havi bérleti díjas számlasor */}
                <label className="block text-sm">
                  🧾 {t("contracts.invoiceReference")}
                  <input
                    value={cForm.invoice_reference}
                    maxLength={256}
                    onChange={(e) => setCForm({ ...cForm, invoice_reference: e.target.value })}
                    placeholder={t("contracts.invoiceReferencePh")}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                  <span className="mt-0.5 block text-xs text-slate-400">{t("contracts.invoiceReferenceHint")}</span>
                </label>
                <label className="flex items-start gap-2 rounded-xl border border-slate-200 p-3 text-sm">
                  <input type="checkbox" className="mt-1" checked={cForm.invoice_monthly_rent} onChange={(e) => setCForm({ ...cForm, invoice_monthly_rent: e.target.checked })} />
                  <span>
                    {t("contracts.invoiceMonthlyRent")}
                    <span className="mt-0.5 block text-xs text-slate-400">{t("contracts.invoiceMonthlyRentHint")}</span>
                  </span>
                </label>
                <div className="block text-sm">
                  ☕ {t("contracts.defaultCoffee")}
                  <SearchSelect
                    items={coffeeProducts.map((p) => ({
                      id: p.id, label: p.name, badge: p.code ?? undefined, keywords: p.code,
                    }))}
                    value={cForm.default_product_id}
                    onChange={(id) => setCForm({ ...cForm, default_product_id: id })}
                    placeholder={t("contracts.defaultCoffeePh")}
                    className="mt-1 w-full"
                  />
                  <span className="mt-0.5 block text-xs text-slate-400">{t("contracts.defaultCoffeeHint")}</span>
                </div>
                <fieldset className="rounded-xl border border-slate-200 p-3">
                  <legend className="px-1 text-xs font-semibold uppercase text-slate-400">{t("contracts.scheduleSection")}</legend>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <label className="block text-sm">
                      {t("contracts.settlementWeeks")}
                      <select value={cForm.settlement_weeks} onChange={(e) => setCForm({ ...cForm, settlement_weeks: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2">
                        <option value="1">{t("contracts.weekly")}</option>
                        <option value="2">{t("contracts.biweekly")}</option>
                        <option value="4">{t("contracts.fourWeekly")}</option>
                      </select>
                    </label>
                    <label className="block text-sm">
                      {t("contracts.paymentMethod")}
                      <select value={cForm.payment_method} onChange={(e) => setCForm({ ...cForm, payment_method: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2">
                        <option value="">—</option>
                        <option value="cash">{t("cons.payments.cash")}</option>
                        <option value="card">{t("cons.payments.card")}</option>
                        <option value="transfer">{t("cons.payments.transfer")}</option>
                        <option value="cod">{t("cons.payments.cod")}</option>
                      </select>
                    </label>
                    <label className="block text-sm">
                      {t("contracts.paymentTerms")}
                      <input type="number" min={0} max={365} value={cForm.payment_terms_days} onChange={(e) => setCForm({ ...cForm, payment_terms_days: e.target.value })} placeholder="8" className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                    </label>
                  </div>
                  <p className="mt-1 text-xs text-slate-400">{t("contracts.scheduleHint")}</p>
                </fieldset>
                <label className="block text-sm">
                  {t("partners.notes")}
                  <input value={cForm.note} onChange={(e) => setCForm({ ...cForm, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                </label>
                {cError && <p className="text-sm text-red-600">{cError}</p>}
                <div className="flex justify-end gap-2 pt-1">
                  <button type="button" onClick={() => setCForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
                  <button disabled={cBusy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{cBusy ? t("common.saving") : t("common.save")}</button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}

      <PartnerInfo partnerId={infoPartner} onClose={() => setInfoPartner(null)} />
    </AppShell>
  );
}
