"use client";

/** Átvétel: az ügyfél behozott gépének rögzítése (tartozékok, hibák, márka…)
 *  + nyomtatható átvételi elismervény (AT-ÉÉÉÉ-NNNN). A dátum automatikusan a
 *  rögzítés időpontja. Új (nálunk még nem járt, ügyfél-tulajdonú) gép helyben
 *  felvehető, opcionális kávérendelős QR-címkével. */

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import AppShell from "@/components/AppShell";
import ScanAssetButton from "@/components/ScanAssetButton";
import CameraScanner, { cameraScanSupported } from "@/components/CameraScanner";
import { FLUSH_EVENT, idbDel, idbGet, idbPut, isNetworkError, readQueue, writeQueue } from "@/lib/offline";
import SearchSelect from "@/components/SearchSelect";
import SignatureCanvas from "@/components/SignatureCanvas";
import { api, downloadFile, errorMessage, printFile } from "@/lib/api";
import { offerQrLabel } from "@/lib/qrLabel";
import { useT } from "@/lib/i18n";
import { emailTypoSuggestion } from "@/lib/emailTypo";
import { usePerms } from "@/lib/perms";
import { useUI } from "@/lib/ui";

interface AssetOption {
  id: string;
  barcode: string;
  name: string;
  partner_name: string | null;
  manufacturer: string | null;
  category: string | null;
  article_number: string | null;
  serial_number: string | null;
  tangible?: boolean;
  customer_owned?: boolean;
  counter_count?: number; // 173. kör: több számlálós gépnél számlálónként kérjük az állást
  counter_names?: (string | null)[] | null;
}

interface Intake {
  id: string;
  serial: string;
  asset_name: string | null;
  asset_manufacturer: string | null;
  asset_serial: string | null;
  asset_barcode: string | null;
  partner_name: string | null;
  client_name: string | null;
  client_company: string | null;
  client_phone: string | null;
  client_email: string | null;
  client_address: string | null;
  accessories: string | null;
  faults: string | null;
  note: string | null;
  received_by_name: string | null;
  counter_text?: string | null; // 173. kör
  received_at: string;
  photo_count: number;
  task_id: string | null;
  on_site?: boolean;
  client_signer_name?: string | null;
  signed_at?: string | null;
  emailed_at?: string | null;
  worksheet_serial: string | null;
  worksheet_completed: boolean;
}

const EMPTY_FORM = {
  asset_id: "",
  partner_id: "",
  client_name: "",
  client_company: "",
  client_phone: "",
  client_email: "",
  client_address: "",
  accessories: "",
  faults: "",
  counter: "", // 173. kör: számláló-állás (kötelező, nem nulla)
  counters: [] as string[],
  loaner_barcode: "",
  note: "",
};

// 181. kör: offline sorba tett átvétel — a kis adatok a localStorage-ban, a fotók IndexedDB-ben
const INTAKE_QUEUE = "iwfm-intake-queue";
interface QueuedIntake {
  id: string;
  created_at: string;
  label: string;
  new_asset: { name: string; manufacturer: string | null; serial_number: string | null } | null;
  asset_id: string | null;
  new_partner: Record<string, string | null> | null;
  partner_id: string | null;
  body: Record<string, unknown>; // az /api/intakes törzse a fotók, asset_id és partner_id nélkül
  photo_count: number;
  error: string | null;
}

const EMPTY_PARTNER = {
  name: "",
  company_name: "",
  tax_number: "",
  contact_phone: "",
  contact_email: "",
  address_zip: "",
  address_city: "",
  address_street: "",
};

export default function AtvetelPage() {
  const { t } = useT();
  const { toast, confirm } = useUI();
  const router = useRouter();
  const perms = usePerms();
  const canDelete = perms.can("delete");
  const canPartners = perms.can("partners");
  const canTasks = perms.can("tasks");

  interface PartnerOption {
    id: string;
    name: string;
    company_name: string | null;
    contact_phone: string | null;
    contact_email: string | null;
    address: string | null;
    address_zip: string | null;
    address_city: string | null;
    address_street: string | null;
    address_number: string | null;
  }
  const [intakes, setIntakes] = useState<Intake[]>([]);
  // 183. kör: Telegram-linkről (?intake=) kiemelés + odagörgetés
  const [highlightId] = useState<string | null>(() => (typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("intake")));
  useEffect(() => {
    if (!highlightId || intakes.length === 0) return;
    document.getElementById(`intake-${highlightId}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [highlightId, intakes]);
  const [assets, setAssets] = useState<AssetOption[]>([]);
  const [partners, setPartners] = useState<PartnerOption[]>([]);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  // 208. kör (cf60ee6a): ha az átvétel mentése elbukik a partner felvétele UTÁN,
  // az újrapróbálás ugyanazt a kartont használja — nem jön létre második.
  const createdPartnerRef = useRef<{ key: string; id: string; name: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Állapot-fotók a gépről (mobilon kamerával, PC-n fájlból); feltöltés
  // előtt ~1600px-re kicsinyítjük, hogy gyors és kicsi legyen.
  const [photos, setPhotos] = useState<string[]>([]);
  // Helyszíni átvétel (113. kör): aláírások a képernyőn + e-mail az ügyfélnek
  const [onSite, setOnSite] = useState(false);
  const [signerName, setSignerName] = useState("");
  const [clientSig, setClientSig] = useState<string | null>(null);
  const [empSig, setEmpSig] = useState<string | null>(null);
  const [useSample, setUseSample] = useState(true);
  const [sendEmail, setSendEmail] = useState(true);
  const [sigSample, setSigSample] = useState<string | null>(null);
  useEffect(() => {
    api.get<{ signature: string | null }>("/api/auth/me/signature")
      .then((r) => setSigSample(r.signature))
      .catch(() => {});
  }, []);
  async function saveSigSample(dataUrl: string) {
    try {
      await api.put("/api/auth/me/signature", { signature: dataUrl });
      setSigSample(dataUrl);
      toast(t("myTasks.sigSampleSaved"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }
  function resetOnSite() {
    setOnSite(false);
    setSignerName("");
    setClientSig(null);
    setEmpSig(null);
    setUseSample(true);
    setSendEmail(true);
  }

  function shrinkImage(file: File): Promise<string> {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const img = new Image();
        img.onload = () => {
          const maxSide = 1600;
          const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
          const canvas = document.createElement("canvas");
          canvas.width = Math.round(img.width * scale);
          canvas.height = Math.round(img.height * scale);
          const ctx = canvas.getContext("2d");
          if (!ctx) return reject(new Error("canvas"));
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          resolve(canvas.toDataURL("image/jpeg", 0.8));
        };
        img.onerror = reject;
        img.src = String(reader.result);
      };
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  async function addPhotos(files: FileList | null) {
    if (!files) return;
    for (const f of Array.from(files).slice(0, 8 - photos.length)) {
      try {
        const dataUrl = await shrinkImage(f);
        setPhotos((p) => [...p, dataUrl]);
      } catch {
        toast(t("intake.photoFailed"), "error");
      }
    }
  }

  // Új (ügyfél-tulajdonú) gép felvétele helyben
  const [newAssetMode, setNewAssetMode] = useState(false);
  const [newAsset, setNewAsset] = useState({ name: "", manufacturer: "", serial_number: "" });

  // Kamerás beolvasás: a gép vonalkódja VAGY a ráragasztott QR-címke (a QR a
  // támogatási URL-t kódolja — az utolsó szakasza a gép qr_tokenje).
  const [scanOpen, setScanOpen] = useState(false);

  async function onScanDetect(value: string) {
    setScanOpen(false);
    const raw = value.trim();
    const token = raw.includes("/") ? (raw.split("/").filter(Boolean).pop() ?? raw) : raw;
    const local = assets.find((a) => a.barcode === raw || a.barcode === token);
    if (local) {
      setNewAssetMode(false);
      setForm((f) => ({ ...f, asset_id: local.id }));
      toast(t("intake.scanFound", { name: local.name, barcode: local.barcode }), "success");
      return;
    }
    try {
      const a = await api.get<AssetOption>(
        `/api/assets/by-barcode/${encodeURIComponent(token)}`,
      );
      setAssets((list) => (list.some((x) => x.id === a.id) ? list : [a, ...list]));
      setNewAssetMode(false);
      setForm((f) => ({ ...f, asset_id: a.id }));
      toast(t("intake.scanFound", { name: a.name, barcode: a.barcode }), "success");
    } catch {
      toast(t("intake.scanNotFound", { code: raw.slice(0, 40) }), "error");
    }
  }
  // Új ügyfél (partner) felvétele minden adatával
  const [newPartnerMode, setNewPartnerMode] = useState(false);
  const [newPartner, setNewPartner] = useState(EMPTY_PARTNER);
  // Saját tárgyi gép (nem az ügyfélé): nincs kinek szólni → az elérhetőség nem kötelező (dc134f9f)
  const selectedAsset = assets.find((a) => a.id === form.asset_id);
  const counterCount = newAssetMode ? 1 : Math.max(1, selectedAsset?.counter_count ?? 1);
  const counterNames = (newAssetMode ? [] : selectedAsset?.counter_names) ?? [];
  // 157. kör (1b978d56): saját gép = nem az ügyfélé (a tárgyi jelölés nem számít)
  const ownMachine = !newAssetMode && !!selectedAsset && !selectedAsset.customer_owned;

  const load = useCallback(() => {
    api.get<Intake[]>("/api/intakes").then(setIntakes).catch(() => {});
    api.get<AssetOption[]>("/api/assets").then(setAssets).catch(() => {});
    api.get<PartnerOption[]>("/api/partners").then(setPartners).catch(() => {});
     
  }, []);

  // Meglévő partner kiválasztásakor minden ügyfél-mezőt automatikusan
  // kitöltünk a törzsadatokból (utána szabadon átírható).
  function selectPartner(id: string) {
    const p = partners.find((x) => x.id === id);
    if (!p) {
      setForm((f) => ({ ...f, partner_id: id }));
      return;
    }
    const address =
      (p.address || "").trim() ||
      [p.address_zip, p.address_city, p.address_street, p.address_number]
        .map((s) => (s || "").trim())
        .filter(Boolean)
        .join(" ");
    setForm((f) => ({
      ...f,
      partner_id: id,
      client_name: p.name,
      client_company: p.company_name ?? "",
      client_phone: p.contact_phone ?? "",
      client_email: p.contact_email ?? "",
      client_address: address,
    }));
  }
  useEffect(load, [load]);

  // ── 181. kör: offline várólista ──
  const [queued, setQueued] = useState<QueuedIntake[]>(() => readQueue<QueuedIntake>(INTAKE_QUEUE));
  const [flushing, setFlushing] = useState(false);
  const refreshQueue = useCallback(() => setQueued(readQueue<QueuedIntake>(INTAKE_QUEUE)), []);

  const flushQueue = useCallback(async () => {
    if (flushing || typeof navigator !== "undefined" && !navigator.onLine) return;
    const items = readQueue<QueuedIntake>(INTAKE_QUEUE);
    if (items.length === 0) return;
    setFlushing(true);
    let done = 0;
    for (const item of items) {
      try {
        if (item.new_asset && !item.asset_id) {
          const { barcode } = await api.get<{ barcode: string }>("/api/assets/generate-barcode");
          const a = await api.post<{ id: string }>("/api/assets", { barcode, ...item.new_asset, customer_owned: true });
          item.asset_id = a.id;
          writeQueue(INTAKE_QUEUE, readQueue<QueuedIntake>(INTAKE_QUEUE).map((x) => (x.id === item.id ? { ...x, asset_id: a.id } : x)));
        }
        if (item.new_partner && !item.partner_id) {
          const p = await api.post<{ id: string }>("/api/partners", item.new_partner);
          item.partner_id = p.id;
          writeQueue(INTAKE_QUEUE, readQueue<QueuedIntake>(INTAKE_QUEUE).map((x) => (x.id === item.id ? { ...x, partner_id: p.id } : x)));
        }
        let photos: string[] = [];
        try { photos = (await idbGet<string[]>(`intake:${item.id}`)) ?? []; } catch { photos = []; }
        const created = await api.post<Intake>("/api/intakes", { ...item.body, asset_id: item.asset_id, partner_id: item.partner_id, photos });
        writeQueue(INTAKE_QUEUE, readQueue<QueuedIntake>(INTAKE_QUEUE).filter((x) => x.id !== item.id));
        try { await idbDel(`intake:${item.id}`); } catch { /* már nincs */ }
        done += 1;
        toast(t("intake.offlineUploaded", { serial: created.serial, label: item.label }), "success");
      } catch (err) {
        if (isNetworkError(err)) break; // még mindig nincs net — a többi marad
        const msg = errorMessage(err);
        writeQueue(INTAKE_QUEUE, readQueue<QueuedIntake>(INTAKE_QUEUE).map((x) => (x.id === item.id ? { ...x, error: msg } : x)));
      }
    }
    setFlushing(false);
    refreshQueue();
    if (done) load();
  }, [flushing, refreshQueue, load, t, toast]);

  useEffect(() => {
    const onFlush = () => { void flushQueue(); };
    window.addEventListener(FLUSH_EVENT, onFlush);
    window.addEventListener("online", onFlush);
    const id = window.setTimeout(onFlush, 1500);
    return () => { window.removeEventListener(FLUSH_EVENT, onFlush); window.removeEventListener("online", onFlush); window.clearTimeout(id); };
  }, [flushQueue]);

  async function dropQueued(item: QueuedIntake) {
    if (!(await confirm(t("intake.offlineDropConfirm", { label: item.label })))) return;
    writeQueue(INTAKE_QUEUE, readQueue<QueuedIntake>(INTAKE_QUEUE).filter((x) => x.id !== item.id));
    try { await idbDel(`intake:${item.id}`); } catch { /* nincs */ }
    refreshQueue();
  }

  async function enqueueIntake(assetId: string | null, partnerId: string | null, client: Record<string, string | null>, body: Record<string, unknown>) {
    const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    const label = `${newAssetMode ? newAsset.name.trim() : (selectedAsset?.name ?? selectedAsset?.barcode ?? "?")} · ${client.client_name ?? "—"}`;
    let photoCount = photos.length;
    try { await idbPut(`intake:${id}`, photos); } catch { photoCount = 0; }
    const item: QueuedIntake = {
      id, created_at: new Date().toISOString(), label,
      new_asset: newAssetMode ? { name: newAsset.name.trim(), manufacturer: newAsset.manufacturer.trim() || null, serial_number: newAsset.serial_number.trim() || null } : null,
      asset_id: newAssetMode ? null : assetId,
      new_partner: newPartnerMode ? {
        name: newPartner.name.trim(), company_name: newPartner.company_name.trim() || null, tax_number: newPartner.tax_number.trim() || null,
        contact_phone: newPartner.contact_phone.trim() || null, contact_email: newPartner.contact_email.trim() || null,
        address_zip: newPartner.address_zip.trim() || null, address_city: newPartner.address_city.trim() || null, address_street: newPartner.address_street.trim() || null,
      } : null,
      partner_id: newPartnerMode ? null : partnerId,
      body, photo_count: photoCount, error: null,
    };
    writeQueue(INTAKE_QUEUE, [...readQueue<QueuedIntake>(INTAKE_QUEUE), item]);
    refreshQueue();
    setShowForm(false); setForm(EMPTY_FORM); setPhotos([]); resetOnSite();
    setNewAssetMode(false); setNewAsset({ name: "", manufacturer: "", serial_number: "" });
    setNewPartnerMode(false); setNewPartner(EMPTY_PARTNER);
    toast(t("intake.offlineQueued", { label }), "success");
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    // 181. kör: a sorba tételhez a törzs már a hálózati hívások ELŐTT összeáll
    let queueBody: Record<string, unknown> | null = null;
    let queueClient: Record<string, string | null> = {};
    try {
      let assetId = form.asset_id;
      let createdAsset: { id: string; barcode: string } | null = null;
      if (newAssetMode) {
        if (!newAsset.name.trim()) {
          setError(t("intake.newAssetNameRequired"));
          setBusy(false);
          return;
        }
        const { barcode } = await api.get<{ barcode: string }>("/api/assets/generate-barcode");
        createdAsset = await api.post<{ id: string; barcode: string }>("/api/assets", {
          barcode,
          name: newAsset.name.trim(),
          manufacturer: newAsset.manufacturer.trim() || null,
          serial_number: newAsset.serial_number.trim() || null,
          customer_owned: true,
        });
        assetId = createdAsset.id;
      }
      if (!assetId) {
        setError(t("intake.assetRequired"));
        setBusy(false);
        return;
      }
      // 173. kör: számláló-állás kötelező, nem nulla (több számlálósnál mindegyik)
      const counterVals = counterCount > 1 ? form.counters : [form.counter];
      if (counterVals.length !== counterCount || counterVals.some((v) => !/^\d+$/.test(String(v).trim()) || Number(v) < 1)) {
        setError(t("intake.counterRequired"));
        setBusy(false);
        return;
      }
      // Ügyfél: meglévő partner, teljes adatú új partner, vagy szabad szöveg
      let partnerId = form.partner_id || null;
      let client = {
        client_name: form.client_name || null,
        client_company: form.client_company || null,
        client_phone: form.client_phone || null,
        client_email: form.client_email || null,
        client_address: form.client_address || null,
      };
      if (newPartnerMode) {
        if (!newPartner.name.trim()) {
          setError(t("intake.partnerNameRequired"));
          setBusy(false);
          return;
        }
        const partnerKey = [newPartner.name.trim(), newPartner.contact_phone.trim(), newPartner.contact_email.trim()].join("|");
        const p = createdPartnerRef.current?.key === partnerKey
          ? { id: createdPartnerRef.current.id, name: createdPartnerRef.current.name }
          : await api.post<{ id: string; name: string }>("/api/partners", {
          name: newPartner.name.trim(),
          company_name: newPartner.company_name.trim() || null,
          tax_number: newPartner.tax_number.trim() || null,
          contact_phone: newPartner.contact_phone.trim() || null,
          contact_email: newPartner.contact_email.trim() || null,
          address_zip: newPartner.address_zip.trim() || null,
          address_city: newPartner.address_city.trim() || null,
          address_street: newPartner.address_street.trim() || null,
        });
        createdPartnerRef.current = { key: partnerKey, id: p.id, name: p.name };
        partnerId = p.id;
        client = {
          client_name: newPartner.name.trim(),
          client_company: newPartner.company_name.trim() || null,
          client_phone: newPartner.contact_phone.trim() || null,
          client_email: newPartner.contact_email.trim() || null,
          client_address: [newPartner.address_zip, newPartner.address_city, newPartner.address_street]
            .map((s) => s.trim())
            .filter(Boolean)
            .join(" ") || null,
        };
        toast(t("intake.partnerCreated", { name: p.name }), "success");
      }
      // Elérhetőség kötelező: telefon + e-mail nélkül nincs átvétel.
      if (!ownMachine && (!(client.client_phone ?? "").trim() || !(client.client_email ?? "").trim())) {
        setError(t("intake.contactRequired"));
        setBusy(false);
        return;
      }
      // Helyszíni átvétel: ügyfél-aláírás + begépelt név kötelező
      if (onSite && (!clientSig || signerName.trim().length < 2)) {
        setError(t("intake.onSiteSigRequired"));
        setBusy(false);
        return;
      }
      queueClient = client;
      queueBody = {
        ...client,
        accessories: form.accessories || null,
        faults: form.faults || null,
        counter: counterCount > 1 ? null : Number(form.counter),
        counters: counterCount > 1 ? form.counters.map((v) => Number(v)) : null,
        loaner_barcode: form.loaner_barcode || null,
        note: form.note || null,
        on_site: onSite,
        client_signature: onSite ? clientSig : null,
        client_signer_name: onSite ? signerName.trim() : null,
        employee_signature: onSite ? (useSample && sigSample ? sigSample : empSig) : null,
        send_email: onSite ? sendEmail : false,
      };
      const created = await api.post<Intake>("/api/intakes", { ...queueBody, asset_id: assetId, partner_id: partnerId, photos });
      const emailedTo = onSite && sendEmail && (client.client_email ?? "").trim();
      setShowForm(false);
      setForm(EMPTY_FORM);
      setPhotos([]);
      resetOnSite();
      if (emailedTo) toast(t("intake.onSiteEmailed", { email: emailedTo }), "success");
      setNewAssetMode(false);
      setNewAsset({ name: "", manufacturer: "", serial_number: "" });
      setNewPartnerMode(false);
      setNewPartner(EMPTY_PARTNER);
      toast(t("intake.created", { serial: created.serial }), "success");
      createdPartnerRef.current = null;
      load();
      // Elismervény nyomtatása: ELŐSZÖR az irodai nyomtató (ügynökön át —
      // telefonról is működik), másodikként a helyi nyomtatási ablak.
      if (await confirm(t("intake.printOfficeConfirm", { serial: created.serial }))) {
        try {
          await api.post(`/api/intakes/${created.id}/print`, {});
          toast(t("intake.officePrintQueued"), "success");
        } catch (err) {
          toast(errorMessage(err), "error");
        }
      } else if (await confirm(t("intake.printConfirm", { serial: created.serial }))) {
        try {
          await printFile(`/api/intakes/${created.id}/pdf`);
        } catch (err) {
          toast(errorMessage(err), "error");
        }
      }
      // új gépnél a QR-matrica: Godex nyomtatási sor, ügynök nélkül letöltés (123. kör)
      if (createdAsset) await offerQrLabel(createdAsset, { t, confirm, toast }, errorMessage);
      // minden adat megvan → a munkalap-űrlap kérdés NÉLKÜL nyílik (az átvevő
      // választja a szervizest), és ott nincs Mégse (653a4e59, újranyitva)
      if (canTasks) {
        router.push(`/feladatok?intake=${created.id}&force=1`);
        return;
      }
      // 25fb7952: feladat-jog nélküli átvevőnél (pl. üzletkötő) is készüljön munkalap
      // automatikusan — a felelős az átvevő, a vezető a Feladatokban átteszi
      try {
        const ws = await api.post<{ worksheet_serial?: string | null }>(`/api/intakes/${created.id}/worksheet`);
        toast(t("intake.worksheetAuto", { serial: ws.worksheet_serial ?? "" }), "success");
      } catch (err) {
        toast(errorMessage(err), "error");
      }
    } catch (err) {
      // 181. kör: nincs net → sorba tesszük, és feltöltjük, amint lesz
      if (isNetworkError(err) && queueBody) {
        await enqueueIntake(form.asset_id || null, form.partner_id || null, queueClient, queueBody);
        return;
      }
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  // fotó-galéria egy átvételhez
  const [gallery, setGallery] = useState<{ intakeId: string; ids: string[] } | null>(null);
  async function openGallery(intakeId: string) {
    try {
      const rows = await api.get<{ id: string }[]>(`/api/intakes/${intakeId}/photos`);
      setGallery({ intakeId, ids: rows.map((r) => r.id) });
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function removeIntake(row: Intake) {
    if (!(await confirm(t("intake.deleteConfirm", { serial: row.serial })))) return;
    try {
      await api.delete(`/api/intakes/${row.id}`);
      toast(t("intake.deletedOk"), "success");
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  return (
    <AppShell>
      {queued.length > 0 && (
        <div className="mb-4 rounded-2xl border border-amber-300 bg-amber-50 p-3 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-amber-900">📴 {t("intake.offlinePending", { count: queued.length })}</span>
            <span className="text-xs text-amber-800">{t("intake.offlinePendingHint")}</span>
            <button type="button" onClick={() => void flushQueue()} disabled={flushing} className="ml-auto rounded-lg border border-amber-400 bg-white px-3 py-1 text-xs font-medium hover:bg-amber-100 disabled:opacity-50">{flushing ? "…" : t("intake.offlineRetry")}</button>
          </div>
          <ul className="mt-2 space-y-1">
            {queued.map((q) => (
              <li key={q.id} className="flex flex-wrap items-center gap-2 rounded-lg bg-white px-2 py-1">
                <span className="font-medium">{q.label}</span>
                <span className="text-xs text-slate-500">{new Date(q.created_at).toLocaleString("hu-HU")}{q.photo_count ? ` · 📷 ${q.photo_count}` : ""}</span>
                {q.error && <span className="text-xs text-rose-700">⚠ {q.error}</span>}
                <button type="button" onClick={() => void dropQueued(q)} className="ml-auto rounded border border-rose-300 px-2 py-0.5 text-xs text-rose-700 hover:bg-rose-50">🗑</button>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold">📥 {t("intake.title")}</h1>
          <p className="text-sm text-slate-500">{t("intake.subtitle")}</p>
        </div>
        <button
          onClick={() => setShowForm(true)}
          className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
        >
          {t("intake.new")}
        </button>
      </div>

      <div className="space-y-3">
        {intakes.length === 0 && (
          <p className="rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
            {t("intake.empty")}
          </p>
        )}
        {intakes.map((row) => (
          <div key={row.id} id={`intake-${row.id}`} className={`rounded-2xl border bg-white p-4 shadow-sm ${highlightId === row.id ? "border-amber-400 ring-2 ring-amber-300" : "border-slate-200"}`}>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <p className="font-semibold">
                  {row.serial}
                  <span className="ml-2 font-normal text-slate-600">
                    {row.asset_name}
                    {row.asset_manufacturer ? ` — ${row.asset_manufacturer}` : ""}
                  </span>
                </p>
                <p className="mt-0.5 text-xs text-slate-500">
                  {new Date(row.received_at).toLocaleString("hu-HU")}
                  {row.client_name ? ` · ${row.client_name}` : row.partner_name ? ` · ${row.partner_name}` : ""}
                  {row.asset_serial ? ` · ${t("myTasks.assetSerial")}: ${row.asset_serial}` : ""}
                  {row.received_by_name ? ` · ${t("intake.receivedBy")}: ${row.received_by_name}` : ""}
                </p>
                {row.on_site && (
                  <p className="mt-0.5 text-xs text-emerald-700">
                    ✍️ {t("intake.onSiteBadge", { name: row.client_signer_name ?? "", at: row.signed_at ? new Date(row.signed_at).toLocaleString("hu-HU") : "" })}
                    {row.emailed_at ? ` · ✉️ ${t("intake.emailedAt", { at: new Date(row.emailed_at).toLocaleString("hu-HU") })}` : ""}
                  </p>
                )}
                {row.faults && (
                  <p className="mt-1 text-sm text-slate-600">⚠️ {row.faults}</p>
                )}
                {row.accessories && (
                  <p className="mt-0.5 text-xs text-slate-500">🧰 {row.accessories}</p>
                )}
              </div>
              <div className="flex shrink-0 gap-2">
                {row.photo_count > 0 && (
                  <button
                    onClick={() => openGallery(row.id)}
                    className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
                  >
                    📷 ×{row.photo_count}
                  </button>
                )}
                <button
                  onClick={async () => {
                    try {
                      await printFile(`/api/intakes/${row.id}/pdf`);
                    } catch (err) {
                      toast(errorMessage(err), "error");
                    }
                  }}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
                >
                  🖨 {t("intake.print")}
                </button>
                <button
                  onClick={async () => {
                    try {
                      await api.post(`/api/intakes/${row.id}/print`, {});
                      toast(t("intake.officeQueued"), "success");
                    } catch (err) {
                      toast(errorMessage(err), "error");
                    }
                  }}
                  title={t("intake.officePrintHint")}
                  className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-sm text-indigo-800 hover:bg-indigo-100"
                >
                  🖨️ {t("intake.officePrint")}
                </button>
                {row.client_email && (
                  <button
                    onClick={async () => {
                      if (!(await confirm(t("intake.emailConfirm", { email: row.client_email ?? "" })))) return;
                      try {
                        const r = await api.post<{ ok: boolean }>(`/api/intakes/${row.id}/email`, {});
                        toast(r.ok ? t("intake.emailSent") : t("intake.emailFailed"), r.ok ? "success" : "error");
                        load();
                      } catch (err) {
                        toast(errorMessage(err), "error");
                      }
                    }}
                    title={t("intake.emailHint")}
                    className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100"
                  >
                    ✉️
                  </button>
                )}
                {/* Már kiadott munkalap: nem adható ki még egyszer — helyette a
                    kész munkalap / aláírt átadási papír nyitható meg. */}
                {canTasks && !row.task_id && (
                  <button
                    onClick={() => router.push(`/feladatok?intake=${row.id}`)}
                    className="rounded-lg border border-indigo-200 px-3 py-1.5 text-sm text-indigo-700 hover:bg-indigo-50"
                  >
                    📝 {t("intake.worksheet")}
                  </button>
                )}
                {canTasks && row.task_id && (
                  <button
                    onClick={async () => {
                      try {
                        await printFile(
                          `/api/tasks/${row.task_id}/worksheet/pdf?variant=customer`,
                        );
                      } catch (err) {
                        toast(errorMessage(err), "error");
                      }
                    }}
                    title={t("intake.handoverPaperHint", { serial: row.worksheet_serial ?? "" })}
                    className={`rounded-lg border px-3 py-1.5 text-sm ${
                      row.worksheet_completed
                        ? "border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100"
                        : "border-slate-300 text-slate-600 hover:bg-slate-100"
                    }`}
                  >
                    📄 {t("intake.handoverPaper")}{row.worksheet_completed ? " ✓" : ""}
                  </button>
                )}
                {canDelete && (
                  <button
                    onClick={() => removeIntake(row)}
                    className="rounded-lg border border-rose-200 px-3 py-1.5 text-sm text-rose-600 hover:bg-rose-50"
                  >
                    {t("common.delete")}
                  </button>
                )}
              </div>
            </div>
          </div>
        ))}
      </div>

      {scanOpen && (
        <CameraScanner
          onDetect={(code) => { void onScanDetect(code); }}
          onClose={() => setScanOpen(false)}
        />
      )}

      {showForm && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4">
          <form onSubmit={submit} className="relative my-8 w-full max-w-md space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setShowForm(false)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">📥 {t("intake.newTitle")}</h2>
            <p className="text-xs text-slate-500">{t("intake.newHint")}</p>

            <div className="block text-sm">
              {t("intake.machine")}
              {!newAssetMode && (
                <div className="mt-1 flex items-start gap-1.5">
                  <SearchSelect
                    items={assets.map((a) => ({
                      id: a.id,
                      label: a.manufacturer ? `${a.name} — ${a.manufacturer}` : a.name,
                      sublabel: [a.category, a.partner_name].filter(Boolean).join(" · ") || null,
                      badge: a.barcode,
                      keywords: [a.article_number, a.serial_number].filter(Boolean).join(" ") || null,
                    }))}
                    value={form.asset_id}
                    onChange={(id) => setForm({ ...form, asset_id: id })}
                    placeholder={t("service.machineSearchPh")}
                    className="w-full"
                  />
                  {cameraScanSupported() && (
                    <button
                      type="button"
                      onClick={() => setScanOpen(true)}
                      title={t("scanner.title")}
                      className="shrink-0 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-base hover:bg-slate-100"
                    >
                      📷
                    </button>
                  )}
                </div>
              )}
              <button
                type="button"
                onClick={() => { setNewAssetMode(!newAssetMode); setForm({ ...form, asset_id: "" }); }}
                className="mt-1 block text-sm font-medium text-indigo-600 hover:text-indigo-800"
              >
                {newAssetMode ? t("tasks.newAssetBack") : t("tasks.newAssetToggle")}
              </button>
              {newAssetMode && (
                <div className="mt-2 space-y-2 rounded-xl border border-sky-200 bg-sky-50 p-3">
                  <p className="text-xs text-sky-800">{t("tasks.newAssetHint")}</p>
                  <input
                    value={newAsset.name}
                    onChange={(e) => setNewAsset({ ...newAsset, name: e.target.value })}
                    placeholder={t("tasks.newAssetName")}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                  <div className="flex gap-2">
                    <input
                      value={newAsset.manufacturer}
                      onChange={(e) => setNewAsset({ ...newAsset, manufacturer: e.target.value })}
                      placeholder={t("tasks.newAssetManufacturer")}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                    <input
                      value={newAsset.serial_number}
                      onChange={(e) => setNewAsset({ ...newAsset, serial_number: e.target.value })}
                      placeholder={t("tasks.newAssetSerial")}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                  </div>
                </div>
              )}
            </div>

            <div className="block text-sm">
              {t("intake.customer")}
              {canPartners && !newPartnerMode && (
                <SearchSelect
                  items={partners.map((p) => ({
                    id: p.id,
                    label: p.name,
                    sublabel: [p.address_city, p.company_name].filter(Boolean).join(" · ") || null,
                    keywords: [p.contact_email, p.contact_phone].filter(Boolean).join(" ") || null,
                  }))}
                  value={form.partner_id}
                  onChange={selectPartner}
                  placeholder={t("intake.partnerPh")}
                  className="mt-1 w-full"
                  allowEmpty
                  emptyLabel={t("intake.noPartner")}
                />
              )}
              {canPartners && (
                <button
                  type="button"
                  onClick={() => { setNewPartnerMode(!newPartnerMode); setForm({ ...form, partner_id: "" }); }}
                  className="mt-1 block text-sm font-medium text-indigo-600 hover:text-indigo-800"
                >
                  {newPartnerMode ? t("intake.newPartnerBack") : t("intake.newPartnerToggle")}
                </button>
              )}
              {newPartnerMode ? (
                <div className="mt-2 space-y-2 rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                  <p className="text-xs text-emerald-800">{t("intake.newPartnerHint")}</p>
                  <input
                    value={newPartner.name}
                    onChange={(e) => setNewPartner({ ...newPartner, name: e.target.value })}
                    placeholder={t("intake.pName")}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                  <input
                    value={newPartner.company_name}
                    onChange={(e) => setNewPartner({ ...newPartner, company_name: e.target.value })}
                    placeholder={t("intake.pCompany")}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                  <div className="flex gap-2">
                    <input
                      value={newPartner.tax_number}
                      onChange={(e) => setNewPartner({ ...newPartner, tax_number: e.target.value })}
                      placeholder={t("intake.pTax")}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                    <input
                      value={newPartner.contact_phone}
                      onChange={(e) => setNewPartner({ ...newPartner, contact_phone: e.target.value })}
                      placeholder={t("intake.clientPhone")}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                  </div>
                  <input
                    type="email"
                    value={newPartner.contact_email}
                    onChange={(e) => setNewPartner({ ...newPartner, contact_email: e.target.value })}
                    placeholder={t("intake.clientEmail")}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                  {emailTypoSuggestion(newPartner.contact_email) && (
                    <button type="button" onClick={() => setNewPartner({ ...newPartner, contact_email: emailTypoSuggestion(newPartner.contact_email)! })} className="text-left text-xs font-medium text-amber-700 hover:underline">
                      ⚠️ {t("intake.emailTypo", { suggestion: emailTypoSuggestion(newPartner.contact_email)! })}
                    </button>
                  )}
                  <div className="flex gap-2">
                    <input
                      value={newPartner.address_zip}
                      onChange={(e) => setNewPartner({ ...newPartner, address_zip: e.target.value })}
                      placeholder={t("intake.pZip")}
                      className="w-20 rounded-lg border border-slate-300 px-3 py-2"
                    />
                    <input
                      value={newPartner.address_city}
                      onChange={(e) => setNewPartner({ ...newPartner, address_city: e.target.value })}
                      placeholder={t("intake.pCity")}
                      className="flex-1 rounded-lg border border-slate-300 px-3 py-2"
                    />
                  </div>
                  <input
                    value={newPartner.address_street}
                    onChange={(e) => setNewPartner({ ...newPartner, address_street: e.target.value })}
                    placeholder={t("intake.pStreet")}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                </div>
              ) : (
                <div className="mt-2 space-y-2">
                  <div className="flex gap-2">
                    <input
                      value={form.client_name}
                      onChange={(e) => setForm({ ...form, client_name: e.target.value })}
                      placeholder={t("intake.clientName")}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                    <input
                      value={form.client_company}
                      onChange={(e) => setForm({ ...form, client_company: e.target.value })}
                      placeholder={t("intake.pCompany")}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                  </div>
                  {/* Telefonszám és e-mail KÖTELEZŐ — enélkül nem tudjuk
                      értesíteni az ügyfelet (ajánlat, kész gép). */}
                  {ownMachine && (
                    <p className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-500">🏭 {t("intake.ownMachineHint")}</p>
                  )}
                  <div className="flex gap-2">
                    <input
                      required={!ownMachine}
                      value={form.client_phone}
                      onChange={(e) => setForm({ ...form, client_phone: e.target.value })}
                      placeholder={`${t("intake.clientPhone")}${ownMachine ? "" : " *"}`}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                    <input
                      required={!ownMachine}
                      type="email"
                      value={form.client_email}
                      onChange={(e) => setForm({ ...form, client_email: e.target.value })}
                      placeholder={`${t("intake.clientEmail")}${ownMachine ? "" : " *"}`}
                      className="w-1/2 rounded-lg border border-slate-300 px-3 py-2"
                    />
                  </div>
                  {emailTypoSuggestion(form.client_email) && (
                    <button type="button" onClick={() => setForm({ ...form, client_email: emailTypoSuggestion(form.client_email)! })} className="text-left text-xs font-medium text-amber-700 hover:underline">
                      ⚠️ {t("intake.emailTypo", { suggestion: emailTypoSuggestion(form.client_email)! })}
                    </button>
                  )}
                  <input
                    value={form.client_address}
                    onChange={(e) => setForm({ ...form, client_address: e.target.value })}
                    placeholder={t("intake.clientAddress")}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2"
                  />
                </div>
              )}
            </div>

            <label className="block text-sm">
              {t("intake.accessories")}
              <textarea
                value={form.accessories}
                onChange={(e) => setForm({ ...form, accessories: e.target.value })}
                rows={2}
                placeholder={t("intake.accessoriesPh")}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>

            <div className="block rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm">
              🔢 {t("intake.counter")} <span className="text-rose-600">*</span>
              {counterCount > 1 ? (
                <div className="mt-1 grid gap-2 sm:grid-cols-2">
                  {Array.from({ length: counterCount }).map((_, i) => (
                    <label key={i} className="text-xs text-slate-600">
                      {counterNames[i] || t("intake.counterN", { n: i + 1 })}
                      <input
                        type="number"
                        min={1}
                        inputMode="numeric"
                        required
                        value={form.counters[i] ?? ""}
                        onChange={(e) => setForm((f) => { const c = [...f.counters]; c[i] = e.target.value; return { ...f, counters: c }; })}
                        className="mt-0.5 w-full rounded-lg border border-amber-300 px-3 py-2 font-mono"
                      />
                    </label>
                  ))}
                </div>
              ) : (
                <input
                  type="number"
                  min={1}
                  inputMode="numeric"
                  required
                  value={form.counter}
                  onChange={(e) => setForm({ ...form, counter: e.target.value })}
                  placeholder={t("intake.counterPh")}
                  className="mt-1 w-full rounded-lg border border-amber-300 px-3 py-2 font-mono"
                />
              )}
              <p className="mt-1 text-xs text-amber-700">{t("intake.counterHint")}</p>
            </div>

            <label className="block text-sm">
              {t("intake.faults")}
              <textarea
                value={form.faults}
                onChange={(e) => setForm({ ...form, faults: e.target.value })}
                rows={3}
                placeholder={t("intake.faultsPh")}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>

            <div className="block rounded-xl border border-sky-200 bg-sky-50 p-3 text-sm">
              🚐 {t("intake.loaner")}
              <div className="mt-1 flex gap-2">
                <input
                  value={form.loaner_barcode}
                  onChange={(e) => setForm({ ...form, loaner_barcode: e.target.value })}
                  placeholder={t("intake.loanerPh")}
                  className="w-full rounded-lg border border-sky-300 px-3 py-2 font-mono"
                />
                <ScanAssetButton onBarcode={(bc) => setForm((f) => ({ ...f, loaner_barcode: bc }))} />
              </div>
              <p className="mt-1 text-xs text-sky-700">{t("intake.loanerHint")}</p>
            </div>

            <label className="block text-sm">
              {t("intake.note")}
              <textarea
                value={form.note}
                onChange={(e) => setForm({ ...form, note: e.target.value })}
                rows={2}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>

            {/* Állapot-fotók: mobilon egyből a kamera nyílik */}
            <div className="rounded-xl border border-slate-200 p-3">
              <p className="mb-2 text-sm font-medium">📷 {t("intake.photosTitle")}</p>
              <div className="flex flex-wrap gap-2">
                {photos.map((p, i) => (
                  <div key={i} className="relative">
                    {/* eslint-disable-next-line @next/next/no-img-element */}
                    <img src={p} alt="" className="h-20 w-28 rounded-lg border border-slate-200 object-cover" />
                    <button
                      type="button"
                      onClick={() => setPhotos((arr) => arr.filter((_, j) => j !== i))}
                      className="absolute -right-1.5 -top-1.5 flex h-5 w-5 items-center justify-center rounded-full bg-rose-600 text-[11px] font-bold text-white"
                    >
                      ✕
                    </button>
                  </div>
                ))}
                {photos.length < 8 && (
                  <label className="flex h-20 w-28 cursor-pointer items-center justify-center rounded-lg border border-dashed border-slate-300 text-center text-xs text-slate-500 hover:border-indigo-400">
                    📸 {t("intake.photoAdd")}
                    <input
                      type="file"
                      accept="image/*"
                      capture="environment"
                      multiple
                      className="hidden"
                      onChange={(e) => { addPhotos(e.target.files); e.target.value = ""; }}
                    />
                  </label>
                )}
              </div>
              <p className="mt-1 text-[11px] text-slate-400">{t("intake.photosHint")}</p>
            </div>

            {/* Helyszíni átvétel: aláírások a képernyőn, időbélyeggel az elismervényen */}
            <div className={`rounded-xl border p-3 ${onSite ? "border-emerald-300 bg-emerald-50/40" : "border-slate-200"}`}>
              <label className="flex items-center gap-2 text-sm font-medium">
                <input type="checkbox" checked={onSite} onChange={(e) => setOnSite(e.target.checked)} className="h-4 w-4" />
                ✍️ {t("intake.onSite")}
              </label>
              <p className="mt-1 text-xs text-slate-500">{t("intake.onSiteHint")}</p>
              {onSite && (
                <div className="mt-3 space-y-3">
                  <label className="block text-sm">
                    {t("intake.onSiteSigner")} <span className="text-rose-600">*</span>
                    <input
                      value={signerName}
                      onChange={(e) => setSignerName(e.target.value)}
                      placeholder={form.client_name || t("intake.onSiteSignerPh")}
                      maxLength={256}
                      className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
                    />
                  </label>
                  <SignatureCanvas label={t("intake.onSiteClientSig")} onChange={setClientSig} />
                  <div>
                    <p className="text-sm font-medium">{t("intake.onSiteEmpSig")}</p>
                    {sigSample && (
                      <label className="mt-1 flex items-center gap-2 text-sm">
                        <input type="checkbox" checked={useSample} onChange={(e) => setUseSample(e.target.checked)} className="h-4 w-4" />
                        {t("intake.onSiteUseSample")}
                      </label>
                    )}
                    {sigSample && useSample ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img src={sigSample} alt="" className="mt-1 h-16 rounded-lg border border-slate-200 bg-white" />
                    ) : (
                      <SignatureCanvas
                        label={t("intake.onSiteEmpSigDraw")}
                        onChange={setEmpSig}
                        preset={sigSample}
                        onSavePreset={saveSigSample}
                      />
                    )}
                  </div>
                  <label className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={sendEmail} onChange={(e) => setSendEmail(e.target.checked)} className="h-4 w-4" />
                    ✉️ {t("intake.onSiteSendEmail")}
                    {form.client_email && <span className="text-xs text-slate-500">({form.client_email})</span>}
                  </label>
                </div>
              )}
            </div>

            <p className="rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-500">
              {t("intake.clauseInfo")}
            </p>

            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setShowForm(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
                💾 {t("intake.save")}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Fotó-galéria az átvételhez */}
      {gallery && (
        <div
          className="fixed inset-0 z-50 flex flex-col items-center gap-3 overflow-y-auto bg-black/85 p-4"
          onClick={() => setGallery(null)}
        >
          {gallery.ids.map((pid) => (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              key={pid}
              src={`/api/intakes/${gallery.intakeId}/photos/${pid}`}
              alt=""
              className="max-w-[95vw] rounded-xl shadow-2xl"
            />
          ))}
        </div>
      )}
    </AppShell>
  );
}
