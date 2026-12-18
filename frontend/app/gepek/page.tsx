"use client";

/** Készlet-nyilvántartás: eszközök (gépek) egyedi vonalkóddal, partner-
 * társítás (kihelyezés/visszavétel), vonalkód-olvasó és mozgástörténet. */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import AppShell from "@/components/AppShell";
import CameraScanner, { cameraScanSupported } from "@/components/CameraScanner";
import IconLegend from "@/components/IconLegend";
import PartnerInfo from "@/components/PartnerInfo";
import PartnerPicker from "@/components/PartnerPicker";
import SearchSelect from "@/components/SearchSelect";
import SignatureCanvas from "@/components/SignatureCanvas";
import { api, ApiError, downloadFile, downloadFilePost, errorMessage, printFile } from "@/lib/api";
import { setAssistantContext } from "@/lib/assistantContext";
import { useT } from "@/lib/i18n";
import { usePerms } from "@/lib/perms";
import { useUI } from "@/lib/ui";

interface Partner {
  id: string;
  name: string;
  contact_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  address: string | null;
  notes: string | null;
  is_active: boolean;
  asset_count: number;
}

// 121. kör: kihelyezési / visszavételi / csere jegyzőkönyv (A4 PDF, a szerződés melléklete)
interface ProtocolRow {
  id: string;
  serial: string;
  kind: "deploy" | "return" | "swap";
  partner_name: string | null;
  on_site: boolean;
  signer_name: string | null;
  signed_at: string | null;
  created_at: string;
  emailed_at: string | null;
  emailed_to: string | null;
}

interface Movement {
  id: string;
  action: string;
  partner_name: string | null;
  detail: string | null;
  actor_name?: string | null;
  created_at: string;
}

interface ServiceEntry {
  kind: "intake" | "task";
  at: string | null;
  serial: string | null;
  title: string;
  who: string | null;
  detail: string | null;
  counter_text: string | null;
  status: string | null;
  task_id: string | null;
  completed_at?: string | null;
  handed_over_at?: string | null;
  external_service?: boolean;
}

interface Asset {
  id: string;
  barcode: string;
  name: string; // Típus
  category: string | null;
  model: string | null;
  manufacturer: string | null;
  article_number: string | null;
  serial_number: string | null;
  location_type: string | null;
  counter: number | null;
  counter_count: number;
  counters: number[] | null;
  counter_names: (string | null)[] | null;
  norm: number | null;
  norms: number[] | null;
  default_product_id: string | null;
  counter_prices: (number | null)[] | null;
  tangible: boolean;
  customer_owned: boolean;
  rented: boolean;
  contract_min_portions: number | null;
  contract_below_min_price: number | null;
  rent_fee: number | null;
  maintenance_fee: number | null;
  status: "in_stock" | "deployed" | "maintenance" | "retired";
  partner_id: string | null;
  partner_name: string | null;
  deployed_at: string | null;
  notes: string | null;
  movements?: Movement[];
  service_history?: ServiceEntry[]; // 173. kör: átvételek + munkalapok
  service_task?: { task_id: string; worksheet_serial: string; status: string; assignee: string | null; technician: string | null; external: boolean; created_at: string | null; completed_at: string | null } | null; // 207. kör
}

const STATUS_COLORS: Record<string, string> = {
  in_stock: "bg-slate-100 text-slate-700",
  deployed: "bg-emerald-100 text-emerald-800",
  maintenance: "bg-amber-100 text-amber-800",
  retired: "bg-red-100 text-red-700",
};

const EMPTY_ASSET = {
  id: "",
  barcode: "",
  name: "",
  manufacturer: "",
  article_number: "",
  serial_number: "",
  maintenance_fee: "",
  counter: "",
  counter_count: "1",
  counters: [] as string[],
  counter_names: [] as string[],
  norm: "",
  norms: [] as string[],
  default_product_id: "",
  tangible: false,
  customer_owned: false,
  rented: false,
  notes: "",
  status: "in_stock",
};

export default function GepekPage() {
  const { t, lang } = useT();
  const { toast, confirm } = useUI();
  const canDelete = usePerms().can("delete");
  const [assets, setAssets] = useState<Asset[]>([]);
  const [partners, setPartners] = useState<Partner[]>([]);
  const [search, setSearch] = useState("");
  // ?q=<vonalkód> — más oldalakról (feladatok, Telegram-link) ide ugorva a
  // VONALKÓD-KERESŐ útvonalon megy a keresés (5bd27fe1): az pontos
  // by-barcode találatot ad, és ismeretlen kódnál is értelmesen viselkedik.
  useEffect(() => {
    const q = new URLSearchParams(window.location.search).get("q");
    if (!q) return;
    // számszerű kódnál a vonalkód-lookup; másnál marad a szabad keresés
    if (/^[0-9A-Za-z-]{6,}$/.test(q.trim())) void lookupCode(q.trim());
    else setSearch(q);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const [statusFilter, setStatusFilter] = useState("");
  const [partnerFilter, setPartnerFilter] = useState("");
  const [scanMsg, setScanMsg] = useState<{ text: string; ok: boolean } | null>(null);

  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [infoPartner, setInfoPartner] = useState<string | null>(null);
  const [assetForm, setAssetForm] = useState<typeof EMPTY_ASSET | null>(null);
  const [deployFor, setDeployFor] = useState<Asset | null>(null);
  const EMPTY_DEPLOY = { partner_id: "", note: "", site_zip: "", site_city: "", site_street: "", site_number: "" };
  const [deploy, setDeploy] = useState({ ...EMPTY_DEPLOY });
  // 121. kör: jegyzőkönyv-adatok (helyszíni aláírás, számlálók, helyszín) a mozgás mellé
  const EMPTY_PROTO = { on_site: false, signer_name: "", signature: null as string | null, location: "", counters: "", note: "", delivery_mode: "", delivery_ref: "" };
  const [proto, setProto] = useState({ ...EMPTY_PROTO });
  const [returnFor, setReturnFor] = useState<Asset | null>(null);
  const [protocols, setProtocols] = useState<{ asset_id: string; rows: ProtocolRow[] } | null>(null);
  // a párbeszéd megnyitásakor a jegyzőkönyv-mezők a gép aktuális állásaival indulnak
  const resetProto = (a: Asset | null) =>
    setProto({ ...EMPTY_PROTO, counters: (a?.counters ?? (a?.counter != null ? [a.counter] : [])).join(", ") });
  function protoPayload() {
    const nums = proto.counters.trim() ? proto.counters.split(/[,;\s]+/).filter(Boolean).map(Number).filter((n) => !Number.isNaN(n)) : null;
    return {
      on_site: proto.on_site,
      signer_name: proto.signer_name.trim() || null,
      signature: proto.on_site ? proto.signature : null,
      location: proto.location.trim() || null,
      counters: nums && nums.length ? nums : null,
      note: proto.note.trim() || null,
      send_email: false,
      // 152. kör: az átadás módja (személyesen / futárszolgálattal)
      delivery_mode: proto.delivery_mode || null,
      delivery_ref: proto.delivery_mode === "courier" ? proto.delivery_ref.trim() || null : null,
    };
  }
  // A mozgás után felugró kérdés: menjen-e a jegyzőkönyv a partner beállított címére
  async function offerProtocolSend(res: { protocol_id?: string | null; protocol_serial?: string | null }, partnerId: string | null) {
    if (!res?.protocol_id) return;
    const p = partners.find((x) => x.id === partnerId);
    const to = (p?.contact_email ?? "").trim();
    if (!to) { toast(t("inv.protoCreatedNoEmail", { serial: res.protocol_serial ?? "" }), "info"); return; }
    if (!(await confirm(t("inv.protoSendConfirm", { serial: res.protocol_serial ?? "", to })))) return;
    try {
      await api.post(`/api/asset-protocols/${res.protocol_id}/send`, {});
      toast(t("inv.protoSent", { to }), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }
  const protocolBlock = (showCounters: boolean) => (
    <fieldset className="rounded-xl border border-violet-200 bg-violet-50 p-3">
      <legend className="px-1 text-xs font-semibold uppercase text-violet-700">📋 {t("inv.protoTitle")}</legend>
      <p className="mb-2 text-xs text-violet-700">{t("inv.protoHint")}</p>
      <input value={proto.location} onChange={(e) => setProto({ ...proto, location: e.target.value })} placeholder={t("inv.protoLocation")} className="mb-2 w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" />
      {showCounters && (
        <input value={proto.counters} onChange={(e) => setProto({ ...proto, counters: e.target.value })} placeholder={t("inv.protoCounters")} className="mb-2 w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" />
      )}
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <select value={proto.delivery_mode} onChange={(e) => setProto({ ...proto, delivery_mode: e.target.value })} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
          <option value="">{t("inv.protoDelivery")}</option>
          <option value="personal">🤝 {t("inv.protoDeliveryPersonal")}</option>
          <option value="courier">🚚 {t("inv.protoDeliveryCourier")}</option>
        </select>
        {proto.delivery_mode === "courier" && (
          <input value={proto.delivery_ref} onChange={(e) => setProto({ ...proto, delivery_ref: e.target.value })} maxLength={128} placeholder={t("inv.protoDeliveryRef")} className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" />
        )}
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={proto.on_site} onChange={(e) => setProto({ ...proto, on_site: e.target.checked })} className="h-4 w-4" />
        {t("inv.protoOnSite")}
      </label>
      {proto.on_site && (
        <div className="mt-2 space-y-2">
          <input value={proto.signer_name} onChange={(e) => setProto({ ...proto, signer_name: e.target.value })} placeholder={t("inv.protoSigner")} className="w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm" />
          <SignatureCanvas label={t("inv.protoSignature")} onChange={(d) => setProto((p) => ({ ...p, signature: d }))} />
        </div>
      )}
    </fieldset>
  );
  const [historyFor, setHistoryFor] = useState<Asset | null>(null);
  // Beépített alkatrészek (parts modul) — modul nélkül / jog nélkül üres marad
  interface InstalledPart { movement_id: string; created_at: string; sku: string; name: string; quantity: number; unit: string; serial_no: string | null; warranty_until: string | null; warranty_active: boolean; worksheet_serial: string | null; actor_name: string | null }
  const [installed, setInstalled] = useState<{ asset_id: string; rows: InstalledPart[] } | null>(null);
  useEffect(() => {
    if (!historyFor) return;
    let active = true;
    api.get<InstalledPart[]>(`/api/parts/asset/${historyFor.id}/history`)
      .then((rows) => { if (active) setInstalled({ asset_id: historyFor.id, rows }); })
      .catch(() => { /* parts modul nélkül nincs blokk */ });
    return () => { active = false; };
  }, [historyFor]);
  const installedParts = historyFor && installed?.asset_id === historyFor.id ? installed.rows : null;
  useEffect(() => {
    if (!historyFor) return;
    const id = historyFor.id;
    api.get<ProtocolRow[]>(`/api/asset-protocols?asset_id=${id}`)
      .then((rows) => setProtocols({ asset_id: id, rows }))
      .catch(() => setProtocols({ asset_id: id, rows: [] }));
  }, [historyFor]);
  const protocolRows = historyFor && protocols?.asset_id === historyFor.id ? protocols.rows : null;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const scanRef = useRef<HTMLInputElement>(null);

  const fmt = (dt: string) =>
    new Date(dt).toLocaleString(lang === "hu" ? "hu-HU" : "en-GB", { dateStyle: "short", timeStyle: "short" });

  const loadAssets = useCallback(() => {
    const params = new URLSearchParams();
    if (search) params.set("q", search);
    if (statusFilter) params.set("status", statusFilter);
    if (partnerFilter) params.set("partner_id", partnerFilter);
    api.get<Asset[]>(`/api/assets?${params}`).then(setAssets).catch(() => {});
  }, [search, statusFilter, partnerFilter]);

  // A pipával kijelölt gépek az AI-asszisztensnek is látszanak — így a
  // „csinálj hibajegyet a kijelölt gépre" kérés egyértelmű.
  useEffect(() => {
    const labels = assets
      .filter((a) => selected.has(a.id))
      .map((a) => `${a.barcode} (${a.name})`);
    setAssistantContext({ page: "Gépek", selected_machines: labels });
    return () => setAssistantContext(null);
  }, [assets, selected]);

  // 207. kör: szervizről vissza raktárba (ha a munkalap lezárult, ez magától megtörténik)
  async function backToStock(a: Asset) {
    if (!(await confirm(t("inv.backToStockConfirm", { name: a.name, barcode: a.barcode })))) return;
    try {
      await api.patch(`/api/assets/${a.id}`, { status: "in_stock" });
      toast(t("inv.backToStockDone"), "success");
      loadAssets();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  const loadPartners = useCallback(() => {
    api.get<Partner[]>("/api/partners").then(setPartners).catch(() => {});
  }, []);

  // Termékek az „Ebből főz" (gép→termék) hozzárendeléshez
  const [products, setProducts] = useState<{ id: string; name: string; is_active: boolean }[]>([]);
  useEffect(() => {
    api.get<{ id: string; name: string; is_active: boolean }[]>("/api/products")
      .then((rows) => setProducts(rows.filter((p) => p.is_active)))
      .catch(() => {});
  }, []);

  useEffect(loadPartners, [loadPartners]);
  useEffect(loadAssets, [loadAssets]);

  // Vonalkód-olvasó: a scanner beírja a kódot + Enter → eszköz kiemelése/keresése.
  async function onScan(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key !== "Enter") return;
    const code = scanRef.current?.value.trim();
    if (!code) return;
    e.preventDefault();
    await lookupCode(code);
  }

  async function lookupCode(code: string) {
    // A gépre ragasztott QR a támogatási URL-t kódolja — a kereséshez az
    // utolsó út-szakasz (a gép qr_tokenje) kell, nem a teljes URL.
    const raw = code.trim();
    const isUrl = raw.includes("/");
    const lookup = isUrl ? (raw.split("?")[0].split("/").filter(Boolean).pop() ?? raw) : raw;
    try {
      const a = await api.get<Asset>(`/api/assets/by-barcode/${encodeURIComponent(lookup)}`);
      setScanMsg({ text: t("inv.scannedFound", { name: a.name, barcode: a.barcode }), ok: true });
      setSearch(a.barcode);
    } catch (err) {
      if (err instanceof ApiError && err.code === "asset.barcode_not_found") {
        setScanMsg({ text: t("inv.scannedMissing", { barcode: lookup }), ok: false });
        // Ismeretlen KÉZI kód → új eszköz felvétele előtöltött vonalkóddal.
        // URL-ből jövő (QR) találat-hiánynál nem nyitunk űrlapot — egy URL
        // sosem vonalkód.
        if (!isUrl) setAssetForm({ ...EMPTY_ASSET, barcode: lookup });
      } else {
        setScanMsg({ text: errorMessage(err), ok: false });
      }
    }
    if (scanRef.current) scanRef.current.value = "";
    setTimeout(() => setScanMsg(null), 5000);
  }

  const [cameraOpen, setCameraOpen] = useState(false);
  // Gépcsere-modal kamerás beolvasója (telefonon/tableten nincs kézi szkenner)
  const [swapCameraOpen, setSwapCameraOpen] = useState(false);

  // Gyártó/típus javaslatok a meglévő állományból (szabad szöveg is mehet)
  const [typeOptions, setTypeOptions] = useState<{
    types: { name: string; manufacturer: string | null; article_number: string | null }[];
    manufacturers: string[];
  }>({ types: [], manufacturers: [] });
  useEffect(() => {
    api
      .get<typeof typeOptions>("/api/assets/type-options")
      .then(setTypeOptions)
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A gépcsere-kamera találata: QR-URL → token → gép feloldása vonalkódra
  async function swapScanDetect(value: string) {
    setSwapCameraOpen(false);
    const raw = value.trim();
    const lookup = raw.includes("/")
      ? (raw.split("?")[0].split("/").filter(Boolean).pop() ?? raw)
      : raw;
    try {
      const a = await api.get<Asset>(`/api/assets/by-barcode/${encodeURIComponent(lookup)}`);
      setSwapCode(a.barcode);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function generateBarcode() {
    try {
      const res = await api.get<{ barcode: string }>("/api/assets/generate-barcode");
      setAssetForm((f) => (f ? { ...f, barcode: res.barcode } : f));
    } catch (err) {
      toast(errorMessage(err), "error");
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

  // A sor QR-címke gombja nyomtatási ablakot nyit (nem letölt)
  async function downloadQrLabel(a: Asset) {
    try {
      await printFile(`/api/assets/${a.id}/qr-label`);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function downloadQrLabels(fmt: "a4" | "small" | "ezpl" | "ezpx" = "a4") {
    // kijelölés nélkül a szűrt lista ÖSSZES gépére készül címkeív
    const ids = selected.size > 0 ? [...selected] : assets.map((a) => a.id);
    if (ids.length === 0) return;
    const filename =
      fmt === "ezpl" ? "QR-cimkek.ezp"
      : fmt === "ezpx" ? (ids.length === 1 ? "cimke.ezpx" : "cimkek-ezpx.zip")
      : "QR-cimkek.pdf";
    try {
      await downloadFilePost("/api/assets/qr-labels", { ids, fmt }, filename);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Godex címkenyomtatás: a címkék a nyomtatási sorba kerülnek, az üzleti
  // PC-n futó nyomtató-ügynök küldi ki őket a nyomtatóra (mobilról is megy).
  async function printOnGodex() {
    const ids = selected.size > 0 ? [...selected] : assets.map((a) => a.id);
    if (ids.length === 0) return;
    if (!(await confirm(t("inv.godexConfirm", { count: ids.length })))) return;
    try {
      await api.post("/api/print-jobs", { ids });
      toast(t("inv.godexQueued", { count: ids.length }), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function bulkDelete() {
    if (selected.size === 0) return;
    if (!(await confirm(t("bulk.confirm", { count: selected.size })))) return;
    try {
      const res = await api.post<{ deleted: number; blocked: { name: string; code: string }[] }>(
        "/api/assets/bulk-delete",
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
      loadAssets();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Új gépnél: ha van már ilyen típusú gép, a cikkszám/gyártó/norma előtöltődik
  async function fillTypeDefaults() {
    if (!assetForm || assetForm.id || assetForm.name.trim().length < 2) return;
    try {
      const d = await api.get<{
        manufacturer: string | null;
        article_number: string | null;
        norm: number | null;
        norms: number[] | null;
        counter_count: number;
        counter_names: (string | null)[] | null;
      } | null>(`/api/assets/type-defaults?name=${encodeURIComponent(assetForm.name.trim())}`);
      if (!d) return;
      setAssetForm((f) => {
        if (!f || f.id) return f;
        return {
          ...f,
          manufacturer: f.manufacturer || d.manufacturer || "",
          article_number: f.article_number || d.article_number || "",
          norm: f.norm || (d.norm != null ? String(d.norm) : ""),
          norms: f.norms.some((x) => x !== "") ? f.norms : (d.norms ?? []).map(String),
          counter_names: f.counter_names.some((x) => (x ?? "").trim() !== "")
            ? f.counter_names
            : (d.counter_names ?? []).map((x) => x ?? ""),
          counter_count: f.counter_count !== "1" ? f.counter_count : String(d.counter_count || 1),
        };
      });
    } catch {
      /* best-effort */
    }
  }

  async function saveAsset(e: React.FormEvent) {
    e.preventDefault();
    if (!assetForm) return;
    setBusy(true);
    setError(null);
    try {
      const body = {
        barcode: assetForm.barcode,
        name: assetForm.name,
        manufacturer: assetForm.manufacturer || null,
        article_number: assetForm.article_number || null,
        serial_number: assetForm.serial_number || null,
        maintenance_fee: assetForm.maintenance_fee ? Number(assetForm.maintenance_fee) : null,
        counter: assetForm.counter !== "" ? Number(assetForm.counter) : null,
        counter_count: Number(assetForm.counter_count) || 1,
        counter_names:
          Number(assetForm.counter_count) > 1
            ? Array.from({ length: Number(assetForm.counter_count) }, (_, i) =>
                (assetForm.counter_names[i] ?? "").trim() || null)
            : null,
        counters:
          Number(assetForm.counter_count) > 1
            ? Array.from({ length: Number(assetForm.counter_count) }, (_, i) =>
                Number(assetForm.counters[i]) || 0)
            : null,
        norm: assetForm.norm !== "" ? Number(assetForm.norm) : null,
        // Több számlálós gép: norma számlálónként (g/adag; 0 = nem használ kávét)
        norms:
          Number(assetForm.counter_count) > 1
            ? Array.from({ length: Number(assetForm.counter_count) }, (_, i) =>
                Number(assetForm.norms[i]) || 0)
            : null,
        default_product_id: assetForm.default_product_id || null,
        tangible: assetForm.tangible,
        customer_owned: assetForm.customer_owned,
        rented: assetForm.rented,
        notes: assetForm.notes || null,
      };
      let created: { id: string; barcode: string } | null = null;
      if (assetForm.id) await api.patch(`/api/assets/${assetForm.id}`, body);
      else created = await api.post<{ id: string; barcode: string }>("/api/assets", body);
      setAssetForm(null);
      loadAssets();
      // Új gép: a vonalkód-címke felkínálása a Godex nyomtatási sorba (87858798)
      if (created && (await confirm(t("inv.newLabelConfirm", { barcode: created.barcode })))) {
        try {
          await api.post("/api/print-jobs", { ids: [created.id] });
          toast(t("inv.godexQueued", { count: 1 }), "success");
        } catch (err) {
          toast(errorMessage(err), "error");
        }
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function doDeploy(e: React.FormEvent) {
    e.preventDefault();
    if (!deployFor || !deploy.partner_id) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.post<Asset & { protocol_id?: string | null; protocol_serial?: string | null }>(`/api/assets/${deployFor.id}/deploy`, {
        partner_id: deploy.partner_id,
        note: deploy.note || null,
        // Telepítési cím: ha meg van adva, felülírja a partner címét
        // (a gépek gyakran nem a székhelyen üzemelnek)
        site_zip: deploy.site_zip || null,
        site_city: deploy.site_city || null,
        site_street: deploy.site_street || null,
        site_number: deploy.site_number || null,
        protocol: protoPayload(),
      });
      const partnerId = deploy.partner_id;
      setDeployFor(null);
      setDeploy({ ...EMPTY_DEPLOY });
      loadAssets();
      loadPartners();
      void offerProtocolSend(r, partnerId);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  // Gépcsere: a kihelyezett gép helyére raktári cseregép, szerződés-örökléssel.
  const [swapFor, setSwapFor] = useState<Asset | null>(null);
  // 152. kör: ?swap=<gép-azonosító> — a Gépcserék oldalról érkezve a kiválasztott
  // kihelyezett gép csere-ablaka azonnal megnyílik
  const swapParamDone = useRef(false);
  useEffect(() => {
    if (swapParamDone.current) return;
    const id = new URLSearchParams(window.location.search).get("swap");
    if (!id) { swapParamDone.current = true; return; }
    swapParamDone.current = true;
    api.get<Asset>(`/api/assets/${encodeURIComponent(id)}`)
      .then((a) => {
        if (a.status !== "deployed") { toast(t("inv.swapNotDeployed"), "error"); return; }
        setError(null); setSwapCode(""); resetProto(null); setSwapUnreadable(false); setSwapFor(a);
      })
      .catch((err) => toast(errorMessage(err), "error"))
      .finally(() => window.history.replaceState(null, "", window.location.pathname));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const [swapCode, setSwapCode] = useState("");
  const [inStock, setInStock] = useState<Asset[]>([]);
  // Számlálónkénti adagárak a cseregépre — eltérő kiosztásnál kézzel adandók.
  const [swapPrices, setSwapPrices] = useState<string[]>([]);
  // A leszerelt gép ZÁRÓ állásai (ebből számláz a következő elszámolás) és a
  // cseregép INDULÓ állásai (73cbc5ee) — több számlálósnál MIND megadandó.
  const [swapOldCounters, setSwapOldCounters] = useState<string[]>([]);
  const [swapUnreadable, setSwapUnreadable] = useState(false);  // 168. kör: zárlatos gép, záró állás a szervizben
  const [swapNewCounters, setSwapNewCounters] = useState<string[]>([]);
  // 210. kör (7ceaa4f8): a raktári lista legfeljebb 1000 gép — ami kimarad, azt
  // a szerveren keressük vonalkód szerint, és az állapotát is megmutatjuk.
  const [swapRemote, setSwapRemote] = useState<Asset | null>(null);
  const [swapRemoteState, setSwapRemoteState] = useState<"idle" | "searching" | "none">("idle");

  useEffect(() => {
    if (!swapFor) return;
    api.get<Asset[]>("/api/assets?status=in_stock").then(setInStock).catch(() => {});
    const olds = swapFor.counters?.length
      ? swapFor.counters
      : [swapFor.counter ?? 0];
    setSwapOldCounters(olds.map((c) => String(c ?? 0)));
  }, [swapFor]);

  const swapLocal = swapFor
    ? inStock.find(
        (x) => x.barcode.toLowerCase() === swapCode.trim().toLowerCase() || `${x.name} (${x.barcode})` === swapCode.trim(),
      ) ?? null
    : null;
  const swapReplacement = swapLocal ?? (swapRemote && swapRemote.status === "in_stock" ? swapRemote : null);

  // nincs helyi találat → a szerver keresi a vonalkódot (késleltetve, gépelés közben nem)
  useEffect(() => {
    const code = swapCode.trim();
    if (!swapFor || swapLocal || code.length < 4) {
      setSwapRemote(null);
      setSwapRemoteState("idle");
      return;
    }
    setSwapRemoteState("searching");
    const h = setTimeout(() => {
      api.get<Asset>(`/api/assets/by-barcode/${encodeURIComponent(code)}`)
        .then((a) => { setSwapRemote(a); setSwapRemoteState("idle"); })
        .catch(() => { setSwapRemote(null); setSwapRemoteState("none"); });
    }, 400);
    return () => clearTimeout(h);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [swapCode, swapFor?.id, swapLocal?.id]);

  // A kiválasztott cseregéphez előtöltjük az árakat: egyező számláló-kiosztásnál
  // a régi gép szerződéses adagárai jönnek, eltérőnél üres mezők.
  useEffect(() => {
    if (!swapFor || !swapReplacement) {
      setSwapPrices([]);
      return;
    }
    const n = swapReplacement.counter_count || 1;
    // Javasolt adagárak a KICSERÉLT gép árai alapján: egyező kiosztásnál
    // egy az egyben, eltérőnél az első szerződéses ár minden mezőbe.
    const oldPrices = swapFor.counter_prices ?? [];
    const fallback = oldPrices.find((x) => x != null);
    const inherited =
      n === (swapFor.counter_count || 1)
        ? oldPrices
        : Array.from({ length: n }, () => fallback ?? null);
    setSwapPrices(
      Array.from({ length: n }, (_, i) =>
        inherited[i] != null ? String(inherited[i]) : "",
      ),
    );
    const starts = swapReplacement.counters?.length
      ? swapReplacement.counters
      : [swapReplacement.counter ?? 0];
    setSwapNewCounters(starts.map((c) => String(c ?? 0)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [swapFor?.id, swapReplacement?.id]);

  async function doSwap(e: React.FormEvent) {
    e.preventDefault();
    if (!swapFor) return;
    const replacement = swapReplacement;
    if (!replacement) {
      setError(t("inv.swapNotFound"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const oldNums = swapOldCounters.map((c) => Number(c || 0));
      const newNums = swapNewCounters.map((c) => Number(c || 0));
      const r = await api.post<Asset & { protocol_id?: string | null; protocol_serial?: string | null }>(`/api/assets/${swapFor.id}/swap`, {
        replacement_asset_id: replacement.id,
        counter_prices: swapPrices.some((p) => p.trim())
          ? swapPrices.map((p) => (p.trim() ? Number(p) : null))
          : null,
        old_counters: swapUnreadable ? null : (oldNums.length > 1 ? oldNums : null),
        old_counter: swapUnreadable ? null : (oldNums.length === 1 ? oldNums[0] : null),
        counter_unreadable: swapUnreadable,
        new_counters: newNums.length > 1 ? newNums : null,
        new_counter: newNums.length === 1 ? newNums[0] : null,
        protocol: protoPayload(),
      });
      toast(t("inv.swapDone", { old: swapFor.barcode, new: replacement.barcode }), "success");
      const partnerId = swapFor.partner_id;
      setSwapFor(null);
      loadAssets();
      void offerProtocolSend(r, partnerId);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  // Számláló-nullázás a kontroll (0 Ft-os) számláló kivételével — naplózott,
  // az admin/manager Telegram-értesítést kap (74e44b49).
  async function resetCounters(asset: Asset) {
    if (!(await confirm(t("inv.resetCountersConfirm", { barcode: asset.barcode })))) return;
    try {
      await api.post(`/api/assets/${asset.id}/reset-counters`, {});
      toast(t("inv.resetCountersDone"), "success");
      loadAssets();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // 121. kör: a visszavétel is jegyzőkönyvvel megy (záró számlálók, helyszín, aláírás)
  async function returnAsset(asset: Asset) {
    setError(null);
    resetProto(asset);
    setReturnFor(asset);
  }
  async function doReturn(e: React.FormEvent) {
    e.preventDefault();
    if (!returnFor) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.post<Asset & { protocol_id?: string | null; protocol_serial?: string | null }>(`/api/assets/${returnFor.id}/return`, {
        note: proto.note.trim() || null,
        protocol: protoPayload(),
      });
      const partnerId = returnFor.partner_id;
      setReturnFor(null);
      loadAssets();
      loadPartners();
      void offerProtocolSend(r, partnerId);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  interface AssetPhoto {
    id: string;
    filename: string;
    note: string | null;
    created_at: string;
  }
  const [photos, setPhotos] = useState<AssetPhoto[]>([]);

  const loadPhotos = useCallback((assetId: string) => {
    api.get<AssetPhoto[]>(`/api/assets/${assetId}/photos`).then(setPhotos).catch(() => setPhotos([]));
  }, []);

  async function openHistory(asset: Asset) {
    try {
      const full = await api.get<Asset>(`/api/assets/${asset.id}`);
      setHistoryFor(full);
      loadPhotos(full.id);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  function onPhotoFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file || !historyFor) return;
    if (file.size > 4 * 1024 * 1024) {
      toast(t("inv.photoTooLarge"), "error");
      return;
    }
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        await api.post(`/api/assets/${historyFor.id}/photos`, { photos: [reader.result as string] });
        toast(t("inv.photoUploaded"), "success");
        loadPhotos(historyFor.id);
      } catch (err) {
        toast(errorMessage(err), "error");
      }
    };
    reader.readAsDataURL(file);
  }

  async function deletePhoto(photoId: string) {
    if (!historyFor) return;
    if (!(await confirm(t("inv.photoDeleteConfirm")))) return;
    try {
      await api.delete(`/api/assets/photos/${photoId}`);
      loadPhotos(historyFor.id);
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold">{t("inv.title")}</h1>
        <div className="flex items-center gap-1">
          <input
            ref={scanRef}
            onKeyDown={onScan}
            placeholder={t("inv.scanHint")}
            className="rounded-lg border-2 border-indigo-300 bg-indigo-50 px-3 py-2 text-sm placeholder:text-indigo-400"
            autoFocus
          />
          {cameraScanSupported() && (
            <button
              onClick={() => setCameraOpen(true)}
              title={t("scanner.title")}
              className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-sm hover:bg-slate-100"
            >
              📷
            </button>
          )}
        </div>
        {cameraOpen && (
          <CameraScanner
            onDetect={(code) => { setCameraOpen(false); void lookupCode(code); }}
            onClose={() => setCameraOpen(false)}
          />
        )}
        {swapCameraOpen && (
          <CameraScanner
            onDetect={(code) => { void swapScanDetect(code); }}
            onClose={() => setSwapCameraOpen(false)}
          />
        )}
        <button
          onClick={async () => {
            if (!(await confirm(t("inv.backfillOwnedConfirm")))) return;
            try {
              const res = await api.post<{ updated: number }>(
                "/api/assets/backfill-customer-owned", {},
              );
              toast(t("inv.backfillOwnedDone", { count: res.updated }), "success");
              loadAssets();
            } catch (err) {
              toast(errorMessage(err), "error");
            }
          }}
          title={t("inv.backfillOwnedHint")}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm hover:bg-slate-100"
        >
          🏷️ {t("inv.backfillOwnedBtn")}
        </button>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={t("inv.search")}
          className="min-w-48 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm"
        />
        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm">
          <option value="">{t("inv.allStatuses")}</option>
          {(["in_stock", "deployed", "customer", "maintenance", "retired"] as const).map((s) => (
            <option key={s} value={s}>{t(`inv.statuses.${s}`)}</option>
          ))}
        </select>
        <PartnerPicker
          partners={partners}
          value={partnerFilter}
          onChange={setPartnerFilter}
          placeholder={t("inv.allPartners")}
          includeInactive
          className="w-64 max-w-full"
        />
        {canDelete && selected.size > 0 && (
          <button
            onClick={bulkDelete}
            className="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white hover:bg-red-700"
          >
            {t("bulk.deleteSelected", { count: selected.size })}
          </button>
        )}
        {assets.length > 0 && (
          <>
            <button
              onClick={() => downloadQrLabels("a4")}
              title={t("inv.qrLabelsHint")}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100"
            >
              {selected.size > 0
                ? t("inv.qrLabels", { count: selected.size })
                : t("inv.qrLabelsAll", { count: assets.length })}
            </button>
            <button
              onClick={() => downloadQrLabels("small")}
              title={t("inv.qrLabelsSmallHint")}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100"
            >
              {t("inv.qrLabelsSmall")}
            </button>
            <button
              onClick={() => downloadQrLabels("ezpx")}
              title={t("inv.qrLabelsEzpxHint")}
              className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100"
            >
              🖨 {t("inv.qrLabelsEzpx")}
            </button>
            <button
              onClick={printOnGodex}
              title={t("inv.godexHint")}
              className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700"
            >
              🖨️ {t("inv.godexPrint")}
            </button>
          </>
        )}
        <Link href="/partnerek" className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm hover:bg-slate-100">
          {t("inv.partners")}
        </Link>
        <button onClick={() => { setError(null); setAssetForm({ ...EMPTY_ASSET }); }} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700">
          {t("inv.newAsset")}
        </button>
      </div>

      {scanMsg && (
        <p className={`mb-3 rounded-lg px-3 py-2 text-sm ${scanMsg.ok ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-700"}`}>
          {scanMsg.text}
        </p>
      )}

      <IconLegend
        items={[
          { icon: "📤", label: t("inv.deploy") },
          { icon: "📥", label: t("inv.returnBtn") },
          { icon: "🔳", label: t("inv.qrLabel") },
          { icon: "🕘", label: t("inv.history") },
          { icon: "✏️", label: t("common.edit") },
        ]}
      />
      {/* Nincs vízszintes görgetés: összevont oszlopok; a fejléc ragadós, hogy
          hosszú listánál is látható maradjon. */}
      <div className="rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs uppercase text-slate-500">
                <th className="sticky top-0 z-10 w-8 border-b border-slate-200 bg-white px-3 py-3">
                  <input
                    type="checkbox"
                    checked={assets.length > 0 && assets.every((a) => selected.has(a.id))}
                    onChange={(e) =>
                      setSelected(e.target.checked ? new Set(assets.map((a) => a.id)) : new Set())
                    }
                    className="h-4 w-4"
                  />
                </th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("inv.colMachine")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("inv.colIds")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("inv.colPlace")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3 text-right">{t("inv.counter")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3">{t("inv.status")}</th>
                <th className="sticky top-0 z-10 border-b border-slate-200 bg-white px-4 py-3"></th>
              </tr>
            </thead>
            <tbody>
              {assets.map((a) => (
                <tr key={a.id} className="border-b border-slate-100 last:border-0">
                  <td className="px-3 py-3">
                    <input
                      type="checkbox"
                      checked={selected.has(a.id)}
                      onChange={() => toggleSelect(a.id)}
                      className="h-4 w-4"
                    />
                  </td>
                  <td className="px-4 py-3">
                    <div className="font-medium">{a.name}</div>
                    <div className="font-mono text-xs font-semibold text-indigo-700">{a.barcode}</div>
                    <div className="text-xs text-slate-400">
                      {a.manufacturer ?? ""}{a.manufacturer && a.tangible ? " · " : ""}{a.tangible ? t("inv.tangible") : ""}
                    </div>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-500">
                    <div>
                      <span className="font-sans text-slate-400">{t("inv.articleNo")}: </span>
                      {a.article_number ?? "—"}
                    </div>
                    <div>
                      <span className="font-sans text-slate-400">{t("inv.serial")}: </span>
                      {a.serial_number ?? "—"}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    <div>
                      {a.partner_id && a.partner_name ? (
                        <button
                          onClick={() => setInfoPartner(a.partner_id)}
                          className="text-left text-indigo-700 hover:underline"
                        >
                          {a.partner_name}
                        </button>
                      ) : (
                        a.partner_name ?? <span className="text-slate-300">—</span>
                      )}
                    </div>
                    {a.location_type && a.location_type !== "service" && <div className="text-xs text-slate-400">{t(`inv.loc_${a.location_type}`)}</div>}
                    {a.status === "maintenance" && (
                      // 207. kör: kinél van a gép, melyik munkalapon — a feladatra kattintva nyílik
                      <div className="mt-0.5 text-xs">
                        {a.service_task ? (
                          <Link href={`/feladatok?task=${a.service_task.task_id}`} className="inline-flex flex-wrap items-center gap-1 rounded bg-amber-50 px-1.5 py-0.5 text-amber-800 hover:underline" title={t("inv.serviceOpenTask")}>
                            🔧 {t("inv.loc_service")} · {a.service_task.technician || a.service_task.assignee || "—"} · <span className="font-mono">{a.service_task.worksheet_serial}</span>
                            <span className={`rounded px-1 ${a.service_task.status === "done" ? "bg-emerald-100 text-emerald-800" : "bg-amber-200 text-amber-900"}`}>{a.service_task.status === "done" ? t("inv.serviceDone") : t("inv.serviceOpen")}</span>
                          </Link>
                        ) : (
                          <span className="text-slate-400">🔧 {t("inv.loc_service")} · {t("inv.serviceNoTask")}</span>
                        )}
                        {(!a.service_task || a.service_task.status === "done") && (
                          <button type="button" onClick={() => void backToStock(a)} className="ml-1 rounded border border-emerald-300 bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800 hover:bg-emerald-100" title={t("inv.backToStockHint")}>
                            📦 {t("inv.backToStock")}
                          </button>
                        )}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="tabular-nums font-medium">{a.counter ?? "—"}</div>
                    <div className="text-xs tabular-nums text-slate-400">
                      {a.counters && a.counters.length > 1 ? `${a.counters.join(" + ")} · ` : ""}
                      {a.norm != null ? `${t("inv.norm")}: ${a.norm}` : ""}
                    </div>
                  </td>
                  <td className="px-4 py-3">
                    {a.customer_owned && a.status === "deployed" ? (
                      <span className="rounded bg-sky-100 px-2 py-0.5 text-xs font-medium text-sky-700">
                        {t("inv.statuses.customer")}
                      </span>
                    ) : (
                      <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_COLORS[a.status]}`}>
                        {t(`inv.statuses.${a.status}`)}
                      </span>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex justify-end gap-1.5">
                      {a.status === "deployed" ? (
                        <>
                        <button onClick={() => returnAsset(a)} title={t("inv.returnBtn")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">
                          📥
                        </button>
                        <button onClick={() => { setError(null); setSwapCode(""); resetProto(null); setSwapFor(a); }} title={t("inv.swapBtn")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">
                          🔁
                        </button>
                        </>
                      ) : null}
                      {a.status !== "retired" && (
                        <button onClick={() => void resetCounters(a)} title={t("inv.resetCountersBtn")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">
                          0️⃣
                        </button>
                      )}
                      {a.status !== "deployed" && a.status !== "retired" ? (
                        <button onClick={() => { setError(null); setDeploy({ ...EMPTY_DEPLOY }); resetProto(a); setDeployFor(a); }} title={t("inv.deploy")} className="rounded bg-emerald-600 px-2 py-1 text-sm leading-none hover:bg-emerald-700">
                          📤
                        </button>
                      ) : null}
                      <button onClick={() => downloadQrLabel(a)} title={t("inv.qrLabel")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">
                        {/* mini QR-kód ikon */}
                        <svg viewBox="0 0 24 24" className="inline h-[1em] w-[1em] align-[-0.1em] text-slate-700" fill="currentColor" aria-hidden="true">
                          <path d="M3 3h8v8H3V3zm2 2v4h4V5H5zm1 1h2v2H6V6zM13 3h8v8h-8V3zm2 2v4h4V5h-4zm1 1h2v2h-2V6zM3 13h8v8H3v-8zm2 2v4h4v-4H5zm1 1h2v2H6v-2zM13 13h3v3h-3v-3zm5 0h3v3h-3v-3zm-5 5h3v3h-3v-3zm5 2h3v1h-3v-1zm2-4h1v3h-1v-3zm-4 1h2v2h-2v-2z" />
                        </svg>
                      </button>
                      <button onClick={() => openHistory(a)} title={t("inv.history")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">
                        🕘
                      </button>
                      <button onClick={() => { setError(null); setAssetForm({ id: a.id, barcode: a.barcode, name: a.name, manufacturer: a.manufacturer ?? "", article_number: a.article_number ?? "", serial_number: a.serial_number ?? "", maintenance_fee: a.maintenance_fee != null ? String(a.maintenance_fee) : "", counter: a.counter != null ? String(a.counter) : "", counter_count: String(a.counter_count || 1), counters: (a.counters ?? []).map(String), counter_names: (a.counter_names ?? []).map((x) => x ?? ""), norm: a.norm != null ? String(a.norm) : "", norms: (a.norms ?? []).map(String), default_product_id: a.default_product_id ?? "", tangible: a.tangible, customer_owned: a.customer_owned, rented: a.rented ?? false, notes: a.notes ?? "", status: a.status }); }} title={t("common.edit")} className="rounded border border-slate-300 px-2 py-1 text-sm leading-none hover:bg-slate-100">
                        ✏️
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
              {assets.length === 0 && (
                <tr><td colSpan={7} className="px-4 py-10 text-center text-slate-400">{t("inv.empty")}</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Eszköz űrlap */}
      {assetForm && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4">
          <form onSubmit={saveAsset} className="relative my-8 w-full max-w-md space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setAssetForm(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{assetForm.id ? t("inv.editAssetTitle") : t("inv.newAssetTitle")}</h2>
            <label className="block text-sm">
              {t("inv.barcode")} *
              <div className="mt-1 flex gap-2">
                <input required value={assetForm.barcode} onChange={(e) => setAssetForm({ ...assetForm, barcode: e.target.value })} className="flex-1 rounded-lg border border-slate-300 px-3 py-2 font-mono" />
                {!assetForm.id && (
                  <button type="button" onClick={generateBarcode} className="rounded-lg border border-slate-300 px-3 py-2 text-sm hover:bg-slate-100">
                    {t("inv.generate")}
                  </button>
                )}
              </div>
            </label>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              {/* Gyártó/típus: a meglévő állományból szűkíthető javaslatok
                  (datalist) — de szabad szöveg is megadható, ha új. Létező
                  típusnál a cikkszám/gyártó/norma automatikusan előtöltődik. */}
              <label className="block text-sm">
                {t("inv.manufacturer")}
                <input
                  list="asset-manufacturers"
                  value={assetForm.manufacturer}
                  onChange={(e) => setAssetForm({ ...assetForm, manufacturer: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                />
                <datalist id="asset-manufacturers">
                  {typeOptions.manufacturers.map((m) => <option key={m} value={m} />)}
                </datalist>
              </label>
              <label className="block text-sm">
                {t("inv.type")} *
                <input
                  required
                  list="asset-types"
                  value={assetForm.name}
                  onChange={(e) => setAssetForm({ ...assetForm, name: e.target.value })}
                  onBlur={() => fillTypeDefaults()}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                />
                <datalist id="asset-types">
                  {typeOptions.types.map((tp) => (
                    <option key={tp.name} value={tp.name}>
                      {[tp.manufacturer, tp.article_number].filter(Boolean).join(" · ")}
                    </option>
                  ))}
                </datalist>
              </label>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm">
                {t("inv.articleNo")}
                <input value={assetForm.article_number} onChange={(e) => setAssetForm({ ...assetForm, article_number: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono" />
              </label>
              <label className="block text-sm">
                {t("inv.serial")}
                <input value={assetForm.serial_number} onChange={(e) => setAssetForm({ ...assetForm, serial_number: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono" />
              </label>
              <label className="block text-sm sm:col-span-2">
                {t("inv.maintenanceFee")}
                <input type="number" min={0} step="1" value={assetForm.maintenance_fee} onChange={(e) => setAssetForm({ ...assetForm, maintenance_fee: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                <span className="mt-0.5 block text-xs text-slate-400">{t("inv.maintenanceFeeHint")}</span>
              </label>
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <label className="block text-sm">
                {t("inv.counterCount")}
                <input
                  type="number" min={1} max={99}
                  value={assetForm.counter_count}
                  onChange={(e) => setAssetForm({ ...assetForm, counter_count: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                />
              </label>
              {Number(assetForm.counter_count) <= 1 ? (
              <>
              <label className="block text-sm">
                {t("inv.counter")}
                <input type="number" min={0} value={assetForm.counter} onChange={(e) => setAssetForm({ ...assetForm, counter: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
              <label className="block text-sm">
                {t("inv.norm")}
                <input type="number" min={0} step="0.1" value={assetForm.norm} onChange={(e) => setAssetForm({ ...assetForm, norm: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
              </>
              ) : (
                Array.from({ length: Math.min(Number(assetForm.counter_count) || 1, 99) }, (_, i) => (
                  <div key={i} className="grid grid-cols-3 gap-2 sm:col-span-3">
                    <label className="block text-sm">
                      {t("inv.counterNameN", { n: i + 1 })}
                      <input
                        type="text"
                        maxLength={64}
                        value={assetForm.counter_names[i] ?? ""}
                        placeholder={t("inv.counterNamePh")}
                        onChange={(e) => {
                          const next = [...assetForm.counter_names];
                          next[i] = e.target.value;
                          setAssetForm({ ...assetForm, counter_names: next });
                        }}
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                      />
                    </label>
                    <label className="block text-sm">
                      {t("inv.counterN", { n: i + 1 })}
                      <input
                        type="number" min={0}
                        value={assetForm.counters[i] ?? ""}
                        onChange={(e) => {
                          const next = [...assetForm.counters];
                          next[i] = e.target.value;
                          setAssetForm({ ...assetForm, counters: next });
                        }}
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                      />
                    </label>
                    <label className="block text-sm">
                      {t("inv.normN", { n: i + 1 })}
                      <input
                        type="number" min={0} step="0.1"
                        value={assetForm.norms[i] ?? ""}
                        placeholder="0"
                        onChange={(e) => {
                          const next = [...assetForm.norms];
                          next[i] = e.target.value;
                          setAssetForm({ ...assetForm, norms: next });
                        }}
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                      />
                    </label>
                  </div>
                ))
              )}
            </div>
            {Number(assetForm.counter_count) > 1 && (
              <p className="text-xs text-slate-400">{t("inv.normPerCounterHint")}</p>
            )}
            {/* „Ebből főz" NEM itt: az elszámoláskor / szerződéskor dől el */}
            {/* Vagy tárgyi eszköz, vagy az ügyfél gépe — a kettő kizárja egymást */}
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={assetForm.tangible}
                onChange={(e) => setAssetForm({ ...assetForm, tangible: e.target.checked, customer_owned: e.target.checked ? false : assetForm.customer_owned })}
                className="h-4 w-4"
              />
              {t("inv.tangible")}
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={assetForm.customer_owned}
                onChange={(e) => setAssetForm({ ...assetForm, customer_owned: e.target.checked, tangible: e.target.checked ? false : assetForm.tangible, rented: e.target.checked ? false : assetForm.rented })}
                className="h-4 w-4"
              />
              {t("inv.customerOwned")}
            </label>
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={assetForm.rented}
                onChange={(e) => setAssetForm({ ...assetForm, rented: e.target.checked, tangible: e.target.checked ? true : assetForm.tangible, customer_owned: e.target.checked ? false : assetForm.customer_owned })}
                className="mt-0.5 h-4 w-4"
              />
              <span>
                {t("inv.rented")}
                <span className="block text-xs text-slate-500">{t("inv.rentedHint")}</span>
              </span>
            </label>
            {/* Szerződéses feltételek NEM itt: a partner Szerződések moduljában */}
            <label className="block text-sm">
              {t("inv.notes")}
              <textarea value={assetForm.notes} onChange={(e) => setAssetForm({ ...assetForm, notes: e.target.value })} rows={2} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setAssetForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{busy ? t("common.saving") : t("common.save")}</button>
            </div>
          </form>
        </div>
      )}

      {/* Kihelyezés */}
      {deployFor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={doDeploy} className="relative max-h-[90vh] w-full max-w-sm space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setDeployFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("inv.deployTitle")}</h2>
            <p className="text-sm text-slate-500">{deployFor.name} · <span className="font-mono">{deployFor.barcode}</span></p>
            <label className="block text-sm">
              {t("inv.deployTo")}
              <PartnerPicker
                partners={partners}
                value={deploy.partner_id}
                onChange={(id) => setDeploy({ ...deploy, partner_id: id })}
                placeholder={t("inv.choosePartner")}
                required
                className="mt-1"
              />
            </label>
            <label className="block text-sm">
              {t("inv.deployNote")}
              <input value={deploy.note} onChange={(e) => setDeploy({ ...deploy, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <fieldset className="rounded-xl border border-sky-200 bg-sky-50 p-3">
              <legend className="px-1 text-xs font-semibold uppercase text-sky-600">
                📍 {t("inv.siteAddress")}
              </legend>
              <p className="mb-2 text-xs text-sky-700">{t("inv.siteAddressHint")}</p>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-6">
                <input
                  value={deploy.site_zip}
                  onChange={async (e) => {
                    const zip = e.target.value;
                    setDeploy((d) => ({ ...d, site_zip: zip }));
                    if (zip.length === 4) {
                      try {
                        const res = await api.get<{ city: string | null }>(`/api/geo/zip/${zip}`);
                        if (res.city) setDeploy((d) => (d.site_city ? d : { ...d, site_city: res.city! }));
                      } catch { /* nincs találat */ }
                    }
                  }}
                  placeholder={t("partners.zip")}
                  className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm sm:col-span-1"
                />
                <input value={deploy.site_city} onChange={(e) => setDeploy({ ...deploy, site_city: e.target.value })} placeholder={t("partners.city")} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm sm:col-span-2" />
                <input value={deploy.site_street} onChange={(e) => setDeploy({ ...deploy, site_street: e.target.value })} placeholder={t("partners.street")} className="col-span-2 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm sm:col-span-2" />
                <input value={deploy.site_number} onChange={(e) => setDeploy({ ...deploy, site_number: e.target.value })} placeholder={t("partners.houseNo")} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm sm:col-span-1" />
              </div>
            </fieldset>
            {protocolBlock(true)}
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setDeployFor(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50">{t("inv.deploy")}</button>
            </div>
          </form>
        </div>
      )}

      {/* Mozgástörténet */}
      {returnFor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={doReturn} className="relative max-h-[90vh] w-full max-w-sm space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            <button type="button" onClick={() => setReturnFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("inv.returnTitle")}</h2>
            <p className="text-sm text-slate-500">{returnFor.name} · <span className="font-mono">{returnFor.barcode}</span>{returnFor.partner_name && ` ← ${returnFor.partner_name}`}</p>
            <label className="block text-sm">
              {t("inv.deployNote")}
              <input value={proto.note} onChange={(e) => setProto({ ...proto, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {protocolBlock(true)}
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setReturnFor(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-amber-600 px-4 py-2 text-sm font-medium text-white hover:bg-amber-700 disabled:opacity-50">📥 {t("inv.returnBtn")}</button>
            </div>
          </form>
        </div>
      )}

      {historyFor && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4">
          <div className="relative my-8 w-full max-w-md space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setHistoryFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("inv.historyTitle", { name: historyFor.name })}</h2>
            {(historyFor.movements ?? []).length === 0 ? (
              <p className="text-sm text-slate-400">{t("inv.noHistory")}</p>
            ) : (
              <ul className="space-y-2 text-sm">
                {historyFor.movements!.map((m) => (
                  <li key={m.id} className="flex items-start justify-between gap-3 border-b border-slate-100 pb-2">
                    <div>
                      <span className="font-medium">{t(`inv.moves.${m.action}`)}</span>
                      {m.partner_name && <span className="text-slate-500"> → {m.partner_name}</span>}
                      {/* ki csinálta (230771e0) */}
                      {m.actor_name && <span className="ml-1 text-xs text-indigo-600">· 👤 {m.actor_name}</span>}
                      {m.detail && <div className="text-xs text-slate-400">{m.detail}</div>}
                    </div>
                    <span className="whitespace-nowrap text-xs text-slate-400">{fmt(m.created_at)}</span>
                  </li>
                ))}
              </ul>
            )}
            {/* 173. kör (5dfe9c67): szerviztörténet — ki, mikor, mit csinált a géppel */}
            <div className="border-t border-slate-200 pt-3">
              <p className="mb-1 text-sm font-semibold">🛠 {t("inv.serviceHistory")} ({(historyFor.service_history ?? []).length})</p>
              {(historyFor.service_history ?? []).length === 0 ? (
                <p className="text-xs text-slate-400">{t("inv.serviceHistoryEmpty")}</p>
              ) : (
                <ul className="space-y-2 text-sm">
                  {historyFor.service_history!.map((e, i) => (
                    <li key={`${e.kind}-${e.serial ?? i}`} className="flex items-start justify-between gap-3 border-b border-slate-100 pb-2">
                      <div className="min-w-0">
                        <span className="font-medium">{e.kind === "intake" ? "📥" : e.external_service ? "🏭" : "🔧"} {e.title}</span>
                        {e.serial && <span className="ml-1 font-mono text-xs text-slate-500">{e.serial}</span>}
                        {e.kind === "task" && e.status && (
                          <span className={`ml-1 rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${e.status === "done" ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-800"}`}>
                            {t(`inv.svcStatus.${e.status}`)}
                          </span>
                        )}
                        {e.who && <span className="ml-1 text-xs text-indigo-600">· 👤 {e.who}</span>}
                        {e.detail && <div className="line-clamp-3 text-xs text-slate-500">{e.detail}</div>}
                        {(e.counter_text || e.handed_over_at) && (
                          <div className="text-xs text-slate-400">
                            {e.counter_text && <>🔢 {e.counter_text}</>}
                            {e.handed_over_at && <> · 🤝 {fmt(e.handed_over_at)}</>}
                          </div>
                        )}
                      </div>
                      <span className="whitespace-nowrap text-xs text-slate-400">{e.at ? fmt(e.at) : ""}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            {protocolRows && protocolRows.length > 0 && (
              <div className="border-t border-slate-200 pt-3">
                <p className="mb-1 text-sm font-semibold">📋 {t("inv.protoListTitle")}</p>
                <ul className="space-y-1 text-sm">
                  {protocolRows.map((p) => (
                    <li key={p.id} className="flex items-center justify-between gap-2">
                      <span><span className="font-mono text-xs">{p.serial}</span> · {t(`inv.protoKind.${p.kind}`)}{p.partner_name && ` · ${p.partner_name}`}{p.signed_at && " · ✍️"}{p.emailed_at && " · 📧"}</span>
                      <button type="button" onClick={() => void downloadFile(`/api/asset-protocols/${p.id}/pdf`, `${p.serial}.pdf`).catch((err) => toast(errorMessage(err), "error"))} className="rounded border border-slate-300 px-2 py-0.5 text-xs hover:bg-slate-100">📄 PDF</button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {installedParts !== null && (
              <div className="border-t border-slate-200 pt-3">
                <p className="mb-1 text-sm font-semibold">{t("inv.partsHistory")} ({installedParts.length})</p>
                {installedParts.length === 0 ? <p className="text-xs text-slate-400">{t("inv.partsHistoryEmpty")}</p> : (
                  <ul className="space-y-1 text-sm">
                    {installedParts.map((p) => (
                      <li key={p.movement_id} className="flex items-start justify-between gap-2 border-b border-slate-100 pb-1">
                        <div>
                          <span className="font-mono text-xs text-slate-400">{p.sku}</span> {p.name} · {p.quantity} {p.unit}
                          {p.serial_no && <span className="ml-1 text-xs text-slate-500">· gy.sz. {p.serial_no}</span>}
                          {p.warranty_until && <span className={`ml-1 rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${p.warranty_active ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-800"}`}>{t("parts.warranty")} {p.warranty_until}</span>}
                          <div className="text-xs text-slate-400">{p.worksheet_serial ?? ""}{p.actor_name && ` · 👤 ${p.actor_name}`}</div>
                        </div>
                        <span className="whitespace-nowrap text-xs text-slate-400">{fmt(p.created_at)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            {/* Fotók a gépről */}
            <div className="border-t border-slate-200 pt-3">
              <div className="mb-2 flex items-center justify-between">
                <p className="text-sm font-semibold">{t("inv.photosTitle", { count: photos.length })}</p>
                <label className="cursor-pointer rounded-lg border border-slate-300 px-3 py-1.5 text-xs hover:bg-slate-100">
                  📷 {t("inv.photoAdd")}
                  <input type="file" accept="image/*" capture="environment" className="hidden" onChange={onPhotoFile} />
                </label>
              </div>
              {photos.length === 0 ? (
                <p className="text-xs text-slate-400">{t("inv.noPhotos")}</p>
              ) : (
                <div className="grid grid-cols-3 gap-2">
                  {photos.map((p) => (
                    <div key={p.id} className="group relative">
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <a href={`/api/assets/photos/${p.id}`} target="_blank" rel="noreferrer">
                        <img src={`/api/assets/photos/${p.id}`} alt={p.filename} className="h-24 w-full rounded-lg object-cover" />
                      </a>
                      <button
                        onClick={() => deletePhoto(p.id)}
                        title={t("common.delete")}
                        className="absolute right-1 top-1 hidden rounded bg-black/60 px-1.5 text-xs text-white group-hover:block"
                      >
                        ✕
                      </button>
                      <p className="mt-0.5 truncate text-[10px] text-slate-400">{fmt(p.created_at)}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
            <div className="flex justify-end">
              <button onClick={() => setHistoryFor(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.close")}</button>
            </div>
          </div>
        </div>
      )}

      {/* Gépcsere */}
      {swapFor && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={doSwap} className="relative max-h-[90vh] w-full max-w-sm space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setSwapFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">{t("inv.swapTitle")}</h2>
            <p className="text-sm text-slate-500">
              {swapFor.name} · <span className="font-mono">{swapFor.barcode}</span> → {swapFor.partner_name}
            </p>
            <p className="text-xs text-slate-500">{t("inv.swapHint")}</p>
            <div className="rounded-xl border border-amber-200 bg-amber-50 p-3">
              <p className="text-sm font-medium text-amber-900">⏱ {t("inv.swapOldCounters")}</p>
              <p className="text-xs text-amber-800">{t("inv.swapOldCountersHint")}</p>
              <div className="mt-2 flex flex-wrap gap-2">
                <label className="mb-1 flex items-center gap-2 text-xs text-amber-800">
                  <input type="checkbox" checked={swapUnreadable} onChange={(e) => setSwapUnreadable(e.target.checked)} className="h-4 w-4" />
                  {t("inv.swapCounterUnreadable")}
                </label>
                {swapUnreadable && <p className="mb-1 text-xs text-amber-700">{t("inv.swapCounterUnreadableHint")}</p>}
                {!swapUnreadable && swapOldCounters.map((c, i) => (
                  <label key={i} className="block text-xs text-amber-900">
                    {t("inv.counterN", { n: i + 1 })}
                    <input
                      required
                      type="number"
                      min={0}
                      value={c}
                      onChange={(e) =>
                        setSwapOldCounters((arr) => arr.map((v, j) => (j === i ? e.target.value : v)))
                      }
                      className="mt-0.5 block w-24 rounded-lg border border-amber-300 px-2 py-1.5 text-sm"
                    />
                  </label>
                ))}
              </div>
            </div>
            <label className="block text-sm">
              {t("inv.swapReplacement")}
              <div className="mt-1 flex gap-2">
                <input
                  required
                  list="instock-assets"
                  value={swapCode}
                  onChange={(e) => setSwapCode(e.target.value)}
                  placeholder={t("inv.swapPh")}
                  className="flex-1 rounded-lg border border-slate-300 px-3 py-2 font-mono"
                />
                {cameraScanSupported() && (
                  <button
                    type="button"
                    onClick={() => setSwapCameraOpen(true)}
                    title={t("scanner.title")}
                    className="rounded-lg border border-slate-300 px-3 py-2 hover:bg-slate-100"
                  >
                    📷
                  </button>
                )}
              </div>
              <datalist id="instock-assets">
                {inStock.map((x) => (
                  <option key={x.id} value={x.barcode}>{x.name}</option>
                ))}
              </datalist>
              {/* 210. kör: miért nem jó a beírt gép — állapot és hely a szerverről */}
              {!swapReplacement && swapRemote && (
                <p className="mt-1 rounded-lg bg-amber-50 px-2 py-1 text-xs text-amber-800">
                  ⚠️ {t("inv.swapRemoteStatus", {
                    barcode: swapRemote.barcode,
                    status: t(`inv.statuses.${swapRemote.status}`),
                    partner: swapRemote.partner_name ? ` — ${swapRemote.partner_name}` : "",
                  })}
                  {swapRemote.status === "maintenance" && ` ${t("inv.swapRemoteMaint")}`}
                </p>
              )}
              {!swapReplacement && swapRemoteState === "none" && (
                <p className="mt-1 text-xs text-rose-700">{t("inv.swapRemoteNone")}</p>
              )}
              {!swapReplacement && swapRemoteState === "searching" && (
                <p className="mt-1 text-xs text-slate-400">{t("inv.swapRemoteSearching")}</p>
              )}
            </label>
            {swapReplacement && (
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-3">
                <p className="text-sm font-medium text-slate-700">
                  {swapReplacement.name} · <span className="font-mono">{swapReplacement.barcode}</span>
                </p>
                <p className="mt-1 text-xs text-slate-500">
                  {(swapReplacement.counter_count || 1) === (swapFor.counter_count || 1)
                    ? t("inv.swapPricesInherit")
                    : t("inv.swapPricesDiffer", {
                        old: swapFor.counter_count || 1,
                        new: swapReplacement.counter_count || 1,
                      })}
                </p>
                <p className="mt-2 text-xs font-medium text-slate-700">{t("inv.swapNewCounters")}</p>
                <p className="text-xs text-slate-500">{t("inv.swapNewCountersHint")}</p>
                <div className="mt-1 flex flex-wrap gap-2">
                  {swapNewCounters.map((c, i) => (
                    <label key={i} className="block text-xs text-slate-600">
                      {t("inv.counterN", { n: i + 1 })}
                      <input
                        required
                        type="number"
                        min={0}
                        value={c}
                        onChange={(e) =>
                          setSwapNewCounters((arr) => arr.map((v, j) => (j === i ? e.target.value : v)))
                        }
                        className="mt-0.5 block w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                      />
                    </label>
                  ))}
                </div>
                <p className="mt-2 text-xs font-medium text-slate-700">{t("inv.swapPricesTitle")}</p>
                <div className="mt-1 flex flex-wrap gap-2">
                  {swapPrices.map((p, i) => (
                    <label key={i} className="block text-xs text-slate-600">
                      {t("inv.counterN", { n: i + 1 })}
                      <input
                        type="number"
                        min={0}
                        step="0.01"
                        value={p}
                        onChange={(e) =>
                          setSwapPrices((arr) => arr.map((v, j) => (j === i ? e.target.value : v)))
                        }
                        placeholder={t("inv.counterPricePh")}
                        className="mt-0.5 block w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm"
                      />
                    </label>
                  ))}
                </div>
              </div>
            )}
            {protocolBlock(false)}
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setSwapFor(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("inv.swapBtn")}</button>
            </div>
          </form>
        </div>
      )}

      <PartnerInfo partnerId={infoPartner} onClose={() => setInfoPartner(null)} />
    </AppShell>
  );
}
