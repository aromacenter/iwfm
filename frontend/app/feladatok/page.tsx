"use client";

/** Feladatok (vezetői): online munkalap kiállítása dolgozóra
 * (opcionális skill-szűréssel + AI javaslattal), státuszok, kommentek, PDF. */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import AppShell from "@/components/AppShell";
import PhotoLightbox from "@/components/PhotoLightbox";
import PartnerInfo from "@/components/PartnerInfo";
import PartnerPicker from "@/components/PartnerPicker";
import ScanAssetButton from "@/components/ScanAssetButton";
import SearchSelect from "@/components/SearchSelect";
import { api, downloadFile, errorMessage, printFile } from "@/lib/api";
import { offerQrLabel } from "@/lib/qrLabel";
import { useT } from "@/lib/i18n";
import { useUI } from "@/lib/ui";
import type { EmployeeOut } from "@/lib/types";

interface Skill {
  id: number;
  name: string;
}

interface CommentOut {
  id: string;
  author_name: string | null;
  text: string;
  created_at: string;
}

interface TaskOut {
  id: string;
  title: string;
  description: string | null;
  employee_id: string;
  employee_name: string | null;
  helpers?: { employee_id: string; name: string }[]; // csapat (136. kör)
  rework?: boolean; // 154. kör: visszatérő / garanciális javítás
  due_date: string;
  required_skill: Skill | null;
  status: "open" | "done" | "needs_more_work";
  comments: CommentOut[];
  created_at: string;
  worksheet_serial: string | null;
  worksheet_completed: boolean;
  worksheet_external: boolean;
  worksheet_total_loss: boolean;
  completed_at: string | null;
  completed_by_name: string | null;
  worksheet_photos: string[];
  worksheet_onsite: boolean;
  worksheet_loaner: string | null;
  client_name: string | null;
  asset: { name?: string | null; barcode?: string | null; partner_name?: string | null } | null;
}

const STATUS_COLORS: Record<string, string> = {
  open: "bg-sky-100 text-sky-800",
  done: "bg-emerald-100 text-emerald-800",
  needs_more_work: "bg-amber-100 text-amber-800",
};

const STATUSES = ["open", "done", "needs_more_work"] as const;

function todayIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export default function FeladatokPage() {
  const [tasks, setTasks] = useState<TaskOut[]>([]);
  const [reloadTick, setReloadTick] = useState(0);
  const [employees, setEmployees] = useState<EmployeeOut[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  // Alapból a NYITOTT feladatok látszanak — a „Minden státusz" választható.
  const [statusFilter, setStatusFilter] = useState("open");
  const [kindFilter, setKindFilter] = useState<"all" | "normal" | "external">("all");
  const [externalService, setExternalService] = useState(false);
  // Helyszíni javítás: egyszerűsített munkalap, nincs ajánlat-folyamat
  const [onsite, setOnsite] = useState(false);
  // KSZ-munkalap tárgy-gépe: ebből jön a karbantartási díj és a számlázási partner
  const [taskAssetId, setTaskAssetId] = useState("");
  const [assetOptions, setAssetOptions] = useState<{ id: string; name: string; barcode: string; partner_name: string | null; manufacturer: string | null; category: string | null; article_number: string | null; serial_number: string | null }[]>([]);
  useEffect(() => {
    api.get<{ id: string; name: string; barcode: string; partner_name: string | null; manufacturer: string | null; category: string | null; article_number: string | null; serial_number: string | null }[]>("/api/assets")
      .then(setAssetOptions).catch(() => {});
  }, []);
  // Új (ügyfél-tulajdonú) gép felvétele közvetlenül a munkalap-űrlapról
  const [newAssetMode, setNewAssetMode] = useState(false);
  const [newAsset, setNewAsset] = useState({ name: "", manufacturer: "", serial_number: "", partner_id: "" });
  const [partnerOptions, setPartnerOptions] = useState<{ id: string; name: string; city?: string | null }[]>([]);
  useEffect(() => {
    if (!newAssetMode || partnerOptions.length > 0) return;
    api.get<{ id: string; name: string; city?: string | null }[]>("/api/partners")
      .then(setPartnerOptions).catch(() => {});
  }, [newAssetMode, partnerOptions.length]);
  const [showForm, setShowForm] = useState(false);
  const [form, setForm] = useState({
    title: "",
    description: "",
    employee_id: "",
    helper_ids: [] as string[],
    rework: false,
    due_date: todayIso(),
    required_skill_id: 0,
    client_name: "",
    client_location: "",
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  // Ügyfél-adatlap: a kártyán az ügyfél neve kattintható — ha van partner-
  // törzsadat ezen a néven, a PartnerInfo nyílik (077af934).
  const [infoPartner, setInfoPartner] = useState<string | null>(null);
  const partnersCache = useRef<{ id: string; name: string }[] | null>(null);
  async function openClient(name: string) {
    try {
      if (!partnersCache.current) {
        partnersCache.current = await api.get<{ id: string; name: string }[]>("/api/partners");
      }
      const hit = partnersCache.current.find(
        (p) => p.name.trim().toLowerCase() === name.trim().toLowerCase(),
      );
      if (hit) setInfoPartner(hit.id);
      else toast(t("tasks.clientNoPartner", { name }), "info");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Mas oldalrol (pl. Szerelo-atadas, Telegram) erkezo ?task= - kinyitjuk
  // es odagorgetjuk a konkret feladatot.
  useEffect(() => {
    const tid = new URLSearchParams(window.location.search).get("task");
    if (!tid || tasks.length === 0) return;
    if (!tasks.some((x) => x.id === tid)) return;
    setExpanded(tid);
    setStatusFilter(""); // a kesz feladat is latsszon
    setTimeout(() => {
      const el = document.getElementById(`task-${tid}`);
      if (el) {
        el.scrollIntoView({ block: "start", behavior: "smooth" });
        el.classList.add("ring-2", "ring-indigo-400");
        setTimeout(() => el.classList.remove("ring-2", "ring-indigo-400"), 4000);
      }
    }, 150);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasks.length]);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiSuggestion, setAiSuggestion] = useState<{
    employee_name: string;
    reason: string;
    open_tasks: number;
  } | null>(null);
  const { t, lang } = useT();
  const router = useRouter();
  const { toast, confirm, prompt } = useUI();
  const poRef = useRef<HTMLInputElement>(null); // 145. kör: PO-szám szerkesztés
  // Átütemezés a vezetői listából is (b6cf8baa): új nap + kötelező indok —
  // ugyanaz a szabály, mint a naptárban (a backend indok nélkül 422-t ad)
  const [resch, setResch] = useState<{ task: TaskOut; due: string; note: string } | null>(null);
  const [reschBusy, setReschBusy] = useState(false);
  async function saveResch(e: React.FormEvent) {
    e.preventDefault();
    if (!resch) return;
    if (resch.note.trim().length < 3) {
      toast(t("tasks.rescheduleNoteRequired"), "error");
      return;
    }
    setReschBusy(true);
    try {
      await api.patch(`/api/tasks/${resch.task.id}`, { due_date: resch.due, reschedule_note: resch.note.trim() });
      toast(t("tasks.rescheduleSaved"), "success");
      setResch(null);
      setReloadTick((n) => n + 1);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setReschBusy(false);
    }
  }

  const load = useCallback(() => {
    api
      .get<TaskOut[]>(`/api/tasks${statusFilter ? `?status=${statusFilter}` : ""}`)
      .then(setTasks)
      .catch(() => {});
    // reloadTick: az átütemezés utáni újratöltés kapcsolója
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusFilter, reloadTick]);

  useEffect(() => {
    api.get<EmployeeOut[]>("/api/employees").then(setEmployees).catch(() => {});
    api.get<Skill[]>("/api/settings/skills").then(setSkills).catch(() => {});
  }, []);
  useEffect(load, [load]);

  // Átvételből érkező előtöltés (?intake=<id>): minden adat megvan az
  // elismervényből — cím, gép, hibaleírás — csak dolgozót és határidőt kell
  // választani.
  // Az átvétel azonosítója, amiből a feladat készül — a mentéskor a
  // kapcsolat is tárolódik (az átvétel-lista így tudja: már van munkalap).
  // Fotónéző nagyítással (2aeefcbd)
  const [lightbox, setLightbox] = useState<string | null>(null);
  const [intakeIdForTask, setIntakeIdForTask] = useState<string | null>(null);
  // Átvételből kötelezően: az űrlap nem zárható be mentés nélkül (653a4e59)
  const [forcedIntake, setForcedIntake] = useState(false);
  // Az átvételkor megadott cseregép — a feladat létrejötte után rögzítjük
  const [intakeLoaner, setIntakeLoaner] = useState<string | null>(null);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const intakeId = params.get("intake");
    if (!intakeId) return;
    setIntakeIdForTask(intakeId);
    setForcedIntake(params.get("force") === "1");
    api
      .get<{
        id: string; asset_id: string | null; asset_name: string | null;
        asset_manufacturer: string | null; partner_name: string | null;
        client_name: string | null; client_address: string | null;
        accessories: string | null; faults: string | null; serial: string;
        loaner_barcode?: string | null; task_id?: string | null; worksheet_serial?: string | null;
      }[]>("/api/intakes")
      .then((rows) => {
        const r = rows.find((x) => x.id === intakeId);
        if (!r) return;
        // 208. kör (0c251826): az átvételhez MÁR van munkalap (frissítés / vissza-gomb
        // után nyílt újra az oldal) — nem nyitunk új űrlapot, a meglévőre ugrunk
        if (r.task_id) {
          toast(t("tasks.intakeHasTask", { serial: r.worksheet_serial ?? "" }), "info");
          router.replace(`/feladatok?task=${r.task_id}`);
          return;
        }
        // a címbe a gép mellé az ügyfél neve is bekerül
        const machine = [r.asset_name, r.asset_manufacturer].filter(Boolean).join(" — ");
        const client = r.client_name ?? r.partner_name ?? "";
        const title = ["Javítás", machine, client].filter(Boolean).join(" — ");
        setForm((f) => ({
          ...f,
          title,
          description: [
            `Átvétel: ${r.serial}`,
            r.faults && `Hiba: ${r.faults}`,
            r.accessories && `Tartozékok: ${r.accessories}`,
          ].filter(Boolean).join("\n"),
          client_name: r.client_name ?? r.partner_name ?? "",
          client_location: r.client_address ?? "",
        }));
        setExternalService(true);
        if (r.loaner_barcode) setIntakeLoaner(r.loaner_barcode);
        if (r.asset_id) setTaskAssetId(r.asset_id);
        setShowForm(true);
      })
      .catch(() => {});
    // csak első betöltéskor fusson
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const assignableEmployees = useMemo(() => {
    const active = employees.filter((e) => e.status === "active");
    if (!form.required_skill_id) return active.map((e) => ({ emp: e, hasSkill: true }));
    return active
      .map((e) => ({
        emp: e,
        hasSkill: (e.skills ?? []).some((s) => s.id === form.required_skill_id),
      }))
      .sort((a, b) => Number(b.hasSkill) - Number(a.hasSkill));
  }, [employees, form.required_skill_id]);

  async function askAi() {
    if (!form.title.trim()) {
      setError(t("tasks.aiNeedTitle"));
      return;
    }
    setAiBusy(true);
    setError(null);
    setAiSuggestion(null);
    try {
      const res = await api.post<{
        employee_id: string;
        employee_name: string;
        reason: string;
        open_tasks: number;
      }>("/api/tasks/suggest-assignee", {
        title: form.title,
        description: form.description || null,
        due_date: form.due_date,
        required_skill_id: form.required_skill_id || null,
      });
      setForm((f) => ({ ...f, employee_id: res.employee_id }));
      setAiSuggestion({
        employee_name: res.employee_name,
        reason: res.reason,
        open_tasks: res.open_tasks,
      });
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setAiBusy(false);
    }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      // Új ügyfél-gép felvétele menet közben: auto-vonalkód, mentés, kihelyezés
      let assetIdForTask = taskAssetId;
      let createdAsset: { id: string; barcode: string } | null = null;
      if (externalService && newAssetMode) {
        if (!newAsset.name.trim()) {
          setError(t("tasks.newAssetNameRequired"));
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
        if (newAsset.partner_id) {
          await api.post(`/api/assets/${createdAsset.id}/deploy`, { partner_id: newAsset.partner_id });
        }
        assetIdForTask = createdAsset.id;
      }
      const created = await api.post<TaskOut & { ai_reason?: string | null }>("/api/tasks", {
        title: form.title,
        description: form.description || null,
        // "auto" = az AI jelöli ki a legalkalmasabb dolgozót a szerveren
        employee_id: form.employee_id === "auto" ? null : form.employee_id,
        helper_employee_ids: form.helper_ids.filter((id) => id !== form.employee_id),
        rework: form.rework,
        due_date: form.due_date,
        required_skill_id: form.required_skill_id || null,
        client_name: form.client_name || null,
        client_location: form.client_location || null,
        external_service: externalService,
        onsite: !externalService && onsite,
        asset_id: externalService && assetIdForTask ? assetIdForTask : null,
        intake_id: intakeIdForTask,
      });
      // Átvételkor megadott cseregép rögzítése az új munkalapra
      if (intakeIdForTask && intakeLoaner) {
        try {
          await api.post(`/api/tasks/${created.id}/loaner`, { code: intakeLoaner });
        } catch {
          toast(t("tasks.loanerFromIntakeFailed", { code: intakeLoaner }), "error");
        }
        setIntakeLoaner(null);
      }
      setShowForm(false);
      setExternalService(false);
      setOnsite(false);
      // 208. kör: az ?intake=…&force=1 ne maradjon a címsorban — frissítésre ne nyíljon újra
      if (intakeIdForTask) router.replace(`/feladatok?task=${created.id}`);
      setIntakeIdForTask(null);
      setForcedIntake(false);
      setTaskAssetId("");
      setNewAssetMode(false);
      setNewAsset({ name: "", manufacturer: "", serial_number: "", partner_id: "" });
      setForm({
        title: "", description: "", employee_id: "", helper_ids: [], rework: false, due_date: todayIso(),
        required_skill_id: 0, client_name: "", client_location: "",
      });
      const messages: string[] = [];
      if (created.ai_reason) {
        messages.push(
          t("tasks.aiAssignedAlert", {
            name: created.employee_name ?? "?",
            reason: created.ai_reason,
          })
        );
      }
      if (created.worksheet_serial) {
        messages.push(t("tasks.issuedAlert", { serial: created.worksheet_serial }));
      }
      if (messages.length > 0) toast(messages.join("\n\n"), "success");
      load();
      if (createdAsset) {
        // frissítjük a gép-választót, és felkínáljuk a kávérendelős QR-címkét
        api.get<typeof assetOptions>("/api/assets").then(setAssetOptions).catch(() => {});
        await offerQrLabel(createdAsset, { t, confirm, toast }, errorMessage);
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  // Csapat (136. kör): segítők módosítása a soron
  async function setHelpers(task: TaskOut, ids: string[]) {
    try {
      await api.patch(`/api/tasks/${task.id}`, { helper_employee_ids: ids });
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function setStatus(task: TaskOut, status: string) {
    try {
      await api.patch(`/api/tasks/${task.id}`, { status });
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function emailWorksheet(task: TaskOut) {
    const to = await prompt(t("tasks.emailPrompt"), { type: "email", placeholder: "ugyfel@example.com" });
    if (!to) return;
    try {
      await api.post(`/api/tasks/${task.id}/worksheet/email`, { to });
      toast(t("tasks.emailSent", { to }), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Munkalap az irodai nyomtatóra a nyomtató-ügynökön át — telefonról is megy.
  async function printWorksheetOffice(task: TaskOut) {
    try {
      await api.post(
        `/api/tasks/${task.id}/worksheet/print${task.worksheet_external ? "?variant=customer" : ""}`,
        {},
      );
      toast(t("tasks.officeQueued"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function downloadWorksheet(task: TaskOut) {
    try {
      await downloadFile(
        `/api/tasks/${task.id}/worksheet/pdf`,
        `${task.worksheet_serial ?? "munkalap"}.pdf`
      );
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // KSZ-munkalap ügyfél-árainak szerkesztése — a képviselő állítja be, nem a
  // szervizes; a -1-es ügyfél-példányra ezek az árak kerülnek.
  interface WsData {
    work_description: string;
    works: { name: string; cost_net: number | null; price_net: number | null }[];
    repair_options: { name: string; cost_net: number | null; price_net: number | null }[];
    materials: { name: string; qty: string; unit: string; cost_net: number | null; price_net: number | null }[];
    // alkatrész-raktárból beépített tételek (parts modul) — itt csak olvasható
    used_parts?: { movement_id: string; sku: string; name: string; unit: string; quantity: number; price_net: number | null; cost_net: number | null; warehouse_name: string }[];
    hours_spent: number | null;
    client_name: string | null;
    client_location: string | null;
    maintenance_fee: number | null;
    fee_discount: boolean;
    invoiced: boolean;
  handover_document_id?: string | null;
    timer?: { state: string; first_started_at: string | null; last_ended_at: string | null; active_seconds: number; pause_seconds: number; pause_count: number; travel_seconds?: number; wait_seconds?: number } | null;
    customer_note: string | null;
    quote_status: "none" | "sent" | "accepted" | "declined";
    quote_email: string | null;
    suggested_email: string | null;
    billing_partner_id?: string | null;  // 208. kör: megrendelő / számlázási partner
    billing_partner_name?: string | null;
    quote_sent_at: string | null;
    quote_accepted_at: string | null;
    quote_selected_name: string | null;
    quote_serial?: string | null;
    po_number?: string | null;
    quote_signature_missing?: boolean | null;
    picked_up_at: string | null;
  }
  async function acceptInternal(optionName: string) {
    if (!priceEdit) return;
    if (!(await confirm(t("tasks.acceptInternalConfirm", { name: optionName })))) return;
    try {
      await api.post(`/api/tasks/${priceEdit.task.id}/quote/accept-internal`, {
        option_name: optionName,
      });
      toast(t("tasks.acceptInternalDone"), "success");
      setPriceEdit(null);
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Cseregép-modal: kézi beírás MELLETT kamerás QR-beolvasás is (5d25ca92)
  const [loanerFor, setLoanerFor] = useState<TaskOut | null>(null);
  // 190. kör: belső munkalap átadása külső szerviznek
  const [handoffFor, setHandoffFor] = useState<TaskOut | null>(null);
  const [handoffEmp, setHandoffEmp] = useState("");
  const [handoffNote, setHandoffNote] = useState("");
  const [handoffClose, setHandoffClose] = useState(true);
  const contractors = employees.filter((e) => e.status === "active" && (e.is_contractor || e.is_company));
  async function doHandoff() {
    if (!handoffFor || !handoffEmp) return;
    try {
      const created = await api.post<TaskOut>(`/api/tasks/${handoffFor.id}/handoff-external`, { employee_id: handoffEmp, note: handoffNote.trim() || null, close_original: handoffClose });
      toast(t("tasks.handoffDone", { serial: created.worksheet_serial ?? "KSZ" }), "success");
      setHandoffFor(null); setHandoffNote(""); setHandoffEmp("");
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }
  const [loanerCode, setLoanerCode] = useState("");

  function setLoaner(task: TaskOut) {
    setLoanerCode(task.worksheet_loaner ?? "");
    setLoanerFor(task);
  }

  async function saveLoaner(code: string) {
    if (!loanerFor) return;
    try {
      await api.post(`/api/tasks/${loanerFor.id}/loaner`, { code: code.trim() || null });
      toast(code.trim() ? t("tasks.loanerSet") : t("tasks.loanerCleared"), "success");
      setLoanerFor(null);
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Ajánlat-előzmény: felkínált konstrukciók + ki/mikor fogadta el (d925d451)
  const [quoteHistory, setQuoteHistory] = useState<{
    status: string; selected: string | null; accepted_by: string | null;
    accepted_at: string | null; options: { name: string; price_net: number | null }[];
  } | null>(null);
  const [priceEdit, setPriceEdit] = useState<{ task: TaskOut; ws: WsData; prices: string[]; workPrices: string[]; repairPrices: string[]; fee: string; discount: boolean; customerNote: string; baseWorks: number; baseRepair: number; billingPartnerId: string; billingPartnerName: string | null } | null>(null);
  const priceDecided = !!priceEdit && (priceEdit.ws.quote_status === "accepted" || priceEdit.ws.quote_status === "declined");
  // 203. kör (hibajegy 249a4dad): a képviselő/admin itt is felvehet munkát és konstrukciót —
  // nem kell megvárni, hogy a külsős szervizes rögzítse őket.
  function addPriceRow(kind: "works" | "repair_options") {
    if (!priceEdit) return;
    const row = { name: "", cost_net: null, price_net: null };
    const ws = { ...priceEdit.ws, [kind]: [...(priceEdit.ws[kind] ?? []), row] };
    setPriceEdit(kind === "works" ? { ...priceEdit, ws, workPrices: [...priceEdit.workPrices, ""] } : { ...priceEdit, ws, repairPrices: [...priceEdit.repairPrices, ""] });
  }
  function removePriceRow(kind: "works" | "repair_options", i: number) {
    if (!priceEdit) return;
    const rows = [...(priceEdit.ws[kind] ?? [])];
    rows.splice(i, 1);
    const ws = { ...priceEdit.ws, [kind]: rows };
    if (kind === "works") { const p = [...priceEdit.workPrices]; p.splice(i, 1); setPriceEdit({ ...priceEdit, ws, workPrices: p }); }
    else { const p = [...priceEdit.repairPrices]; p.splice(i, 1); setPriceEdit({ ...priceEdit, ws, repairPrices: p }); }
  }
  function setPriceRow(kind: "works" | "repair_options", i: number, patch: { name?: string; cost_net?: number | null }) {
    if (!priceEdit) return;
    const rows = [...(priceEdit.ws[kind] ?? [])];
    rows[i] = { ...rows[i], ...patch };
    setPriceEdit({ ...priceEdit, ws: { ...priceEdit.ws, [kind]: rows } });
  }

  async function openPriceEdit(task: TaskOut) {
    try {
      const raw = await api.get<WsData>(`/api/tasks/${task.id}/worksheet`);
      setQuoteHistory(null);
      if (raw.quote_status === "accepted" || raw.quote_status === "declined") {
        api
          .get<typeof quoteHistory>(`/api/tasks/${task.id}/worksheet/quote-history`)
          .then(setQuoteHistory)
          .catch(() => {});
      }
      // Az ügyfél döntése után CSAK a kiválasztott konstrukció jelenik meg
      const options =
        raw.quote_status === "accepted" && raw.quote_selected_name
          ? (raw.repair_options ?? []).filter((w) => w.name === raw.quote_selected_name)
          : raw.repair_options ?? [];
      const ws = { ...raw, repair_options: options };
      setPriceEdit({
        task,
        ws,
        prices: (ws.materials ?? []).map((m) => (m.price_net != null ? String(m.price_net) : "")),
        workPrices: (ws.works ?? []).map((w) => (w.price_net != null ? String(w.price_net) : "")),
        repairPrices: options.map((w) => (w.price_net != null ? String(w.price_net) : "")),
        fee: ws.maintenance_fee != null ? String(ws.maintenance_fee) : "",
        discount: ws.fee_discount,
        customerNote: ws.customer_note ?? "",
        baseWorks: (ws.works ?? []).length,
        baseRepair: options.length,
        billingPartnerId: ws.billing_partner_id ?? "",
        billingPartnerName: ws.billing_partner_name ?? null,
      });
      // a számlázási partner választójához a partnerlista (egyszer)
      if (partnerOptions.length === 0) {
        api.get<{ id: string; name: string; city?: string | null }[]>("/api/partners")
          .then(setPartnerOptions).catch(() => {});
      }
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function savePricesInner() {
    if (!priceEdit) return;
    await api.put(`/api/tasks/${priceEdit.task.id}/worksheet`, {
        work_description: priceEdit.ws.work_description,
        works: (priceEdit.ws.works ?? []).map((w, i) => ({
          name: w.name.trim(),
          cost_net: w.cost_net,
          price_net: priceEdit.workPrices[i] ? Number(priceEdit.workPrices[i]) : null,
        })).filter((w) => w.name),
        repair_options: (priceEdit.ws.repair_options ?? []).map((w, i) => ({
          name: w.name.trim(),
          cost_net: w.cost_net,
          price_net: priceEdit.repairPrices[i] ? Number(priceEdit.repairPrices[i]) : null,
        })).filter((w) => w.name),
        hours_spent: priceEdit.ws.hours_spent,
        client_name: priceEdit.ws.client_name,
        client_location: priceEdit.ws.client_location,
        billing_partner_id: priceEdit.billingPartnerId || null,
        materials: priceEdit.ws.materials.map((m, i) => ({
          name: m.name, qty: m.qty, unit: m.unit,
          cost_net: m.cost_net,
          price_net: priceEdit.prices[i] ? Number(priceEdit.prices[i]) : null,
        })),
      maintenance_fee: priceEdit.fee ? Number(priceEdit.fee) : null,
      fee_discount: priceEdit.discount,
      customer_note: priceEdit.customerNote,
    });
  }

  async function savePrices() {
    if (!priceEdit) return;
    try {
      await savePricesInner();
      setPriceEdit(null);
      toast(t("common.saved"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // A Billingó publikus számla-linkje a munkalaphoz (3fe1fdcb)
  async function openInvoiceLink(taskId: string) {
    try {
      const r = await api.get<{ url: string }>(`/api/tasks/${taskId}/handover/invoice-link`);
      window.open(r.url, "_blank", "noopener");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // Árajánlat kiküldése az ügyfélnek (linkkel) a javítási konstrukciókból
  async function sendQuote() {
    if (!priceEdit) return;
    const to = await prompt(t("tasks.quoteEmailPrompt"), {
      type: "text", // több cím vesszővel (db347fbd) — az e-mail típus tiltja a „;”-t
      placeholder: "ugyfel@example.com, masik@example.com",
      // előtöltve a munkalapról / átvételi elismervényről / partnertől
      initial: priceEdit.ws.quote_email ?? priceEdit.ws.suggested_email ?? "",
    });
    if (!to) return;
    try {
      // előbb elmentjük az aktuális árakat, hogy a link már azokat mutassa
      await savePricesInner();
      const ws = await api.post<WsData>(
        `/api/tasks/${priceEdit.task.id}/worksheet/send-quote`,
        { to }
      );
      setPriceEdit({ ...priceEdit, ws });
      toast(t("tasks.quoteSent", { to }), "success");
      // 152. kör: aláírás nélkül a hivatalos ajánlat-PDF-en üres az aláírás helye
      if (ws.quote_signature_missing) toast(t("tasks.quoteSignatureMissing"), "info");
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // A kész gépet elhoztuk a szerelőtől → az ügyfél e-mailt kap: átvehető
  async function markPickedUp() {
    if (!priceEdit) return;
    let to: string | null = priceEdit.ws.quote_email;
    if (to) {
      if (!(await confirm(t("tasks.pickupConfirm", { to })))) return;
    } else {
      to = await prompt(t("tasks.quoteEmailPrompt"), {
        type: "text",
        placeholder: "ugyfel@example.com, masik@example.com",
        initial: priceEdit.ws.suggested_email ?? "",
      });
      if (!to) return;
    }
    try {
      const ws = await api.post<WsData>(`/api/tasks/${priceEdit.task.id}/worksheet/picked-up`, { to });
      setPriceEdit({ ...priceEdit, ws });
      toast(t("tasks.pickupDone"), "success");
      // azonnal nyomtatási ablakban a vevői munkalap (átadás-QR-rel)
      try {
        await printFile(`/api/tasks/${priceEdit.task.id}/worksheet/pdf?variant=customer`);
      } catch (err) {
        toast(errorMessage(err), "error");
      }
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  // KSZ-munkalap ügyfél-példánya (-1): a mi szerviz-árainkkal, költségek nélkül
  async function downloadCustomerCopy(task: TaskOut) {
    try {
      await downloadFile(
        `/api/tasks/${task.id}/worksheet/pdf?variant=customer`,
        `${task.worksheet_serial ?? "munkalap"}-1.pdf`
      );
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function remove(task: TaskOut) {
    if (!(await confirm(t("tasks.deleteConfirm", { title: task.title })))) return;
    try {
      await api.delete(`/api/tasks/${task.id}`);
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold">{t("tasks.title")}</h1>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"
        >
          <option value="">{t("tasks.allStatuses")}</option>
          {STATUSES.map((status) => (
            <option key={status} value={status}>{t(`tasks.statuses.${status}`)}</option>
          ))}
        </select>
        <div className="flex gap-1.5">
          {([["all", t("contracts.filterAll")], ["normal", t("tasks.kindNormal")], ["external", t("tasks.kindExternal")]] as const).map(([key, label]) => (
            <button
              key={key}
              onClick={() => setKindFilter(key)}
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
        <button
          onClick={() => setShowForm(true)}
          className="ml-auto rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
        >
          {t("tasks.new")}
        </button>
      </div>

      <div className="space-y-3">
        {tasks
          .filter((task) =>
            kindFilter === "all"
              ? true
              : kindFilter === "external"
                ? task.worksheet_external
                : !task.worksheet_external
          )
          .map((task) => (
          <div key={task.id} id={`task-${task.id}`} className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
            {/* Infó-oszlop legalább ~28 rem széles; a gombsor tördelődik, és ha nem fér
                mellé, teljes szélességben a kártya aljára kerül (nem lebeg középen). */}
            <div className="flex flex-wrap items-start gap-3">
              <div className="min-w-0 flex-1 basis-[28rem]">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold">{task.title}</span>
                  {task.rework && (
                    <span title={t("tasks.reworkHint")} className="rounded bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800">↩ {t("tasks.reworkBadge")}</span>
                  )}
                  <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_COLORS[task.status]}`}>
                    {t(`tasks.statuses.${task.status}`)}
                  </span>
                  {task.required_skill && (
                    <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-xs text-indigo-700">
                      {task.required_skill.name}
                    </span>
                  )}
                  {task.worksheet_serial && (
                    <span
                      className={`rounded-full px-2 py-0.5 text-xs ${
                        task.worksheet_completed
                          ? "bg-emerald-50 text-emerald-700"
                          : "bg-amber-50 text-amber-700"
                      }`}
                      title={task.worksheet_completed ? t("tasks.worksheetDoneTitle") : t("tasks.worksheetIssuedTitle")}
                    >
                      📝 {task.worksheet_serial} · {task.worksheet_completed ? t("tasks.worksheetDone") : t("tasks.worksheetIssued")}
                    </span>
                  )}
                  {task.worksheet_external && (
                    <span className="rounded-full bg-orange-100 px-2 py-0.5 text-xs font-semibold text-orange-700">
                      🔧 {t("tasks.externalBadge")}
                    </span>
                  )}
                  {task.worksheet_onsite && (
                    <span className="rounded-full bg-teal-100 px-2 py-0.5 text-xs font-semibold text-teal-700">
                      📍 {t("tasks.onsiteBadge")}
                    </span>
                  )}
                  {task.worksheet_loaner && (
                    <span
                      title={t("tasks.loanerBadgeHint")}
                      className="rounded-full bg-sky-100 px-2 py-0.5 text-xs font-semibold text-sky-700"
                    >
                      🚐 {task.worksheet_loaner}
                    </span>
                  )}
                  {task.worksheet_total_loss && (
                    <span
                      title={t("tasks.totalLossBadgeHint")}
                      className="rounded-full bg-rose-100 px-2 py-0.5 text-xs font-semibold text-rose-700"
                    >
                      ⚠ {t("tasks.totalLossBadge")}
                    </span>
                  )}
                </div>
                {(task.client_name || task.asset) && (
                  <p className="text-sm">
                    {task.client_name && (
                      <button
                        onClick={() => void openClient(task.client_name!)}
                        title={t("tasks.clientInfoHint")}
                        className="font-medium text-indigo-700 hover:underline"
                      >
                        👤 {task.client_name}
                      </button>
                    )}
                    {task.client_name && task.asset && <span className="text-slate-400"> · </span>}
                    {task.asset && (
                      <Link
                        href={`/gepek?q=${encodeURIComponent(task.asset.barcode ?? task.asset.name ?? "")}`}
                        title={t("tasks.assetLinkHint")}
                        className="font-medium text-indigo-700 hover:underline"
                      >
                        ☕ {task.asset.name}{task.asset.barcode ? ` (${task.asset.barcode})` : ""}
                      </Link>
                    )}
                    {task.asset?.partner_name && (
                      <span
                        title={t("tasks.assetAtPartnerHint")}
                        className="ml-1 rounded bg-indigo-50 px-1.5 py-0.5 text-xs font-medium text-indigo-700"
                      >
                        📍 {task.asset.partner_name}
                      </span>
                    )}
                  </p>
                )}
                <p className="text-sm text-slate-500">
                  {task.employee_name} · {task.due_date}
                  {task.comments.length > 0 && ` · ${t("tasks.comments", { count: task.comments.length })}`}
                  {task.status !== "done" && (
                    <button
                      type="button"
                      onClick={() => setResch({ task, due: task.due_date, note: "" })}
                      className="ml-2 rounded-lg border border-slate-300 px-2 py-0.5 text-xs text-slate-700 hover:bg-slate-100"
                      title={t("tasks.rescheduleTitle")}
                    >
                      🔁 {t("tasks.reschedule")}
                    </button>
                  )}
                </p>
                {/* Csapat (136. kör): segítők + szerkesztés */}
                <details className="mt-0.5 text-xs text-slate-600">
                  <summary className="cursor-pointer select-none">
                    👥 {(task.helpers ?? []).length > 0 ? (task.helpers ?? []).map((h) => h.name).join(", ") : t("tasks.noHelpers")}
                  </summary>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {employees.filter((e) => e.id !== task.employee_id).map((e) => {
                      const on = (task.helpers ?? []).some((h) => h.employee_id === e.id);
                      return (
                        <button
                          type="button"
                          key={e.id}
                          onClick={() => void setHelpers(task, on ? (task.helpers ?? []).filter((h) => h.employee_id !== e.id).map((h) => h.employee_id) : [...(task.helpers ?? []).map((h) => h.employee_id), e.id])}
                          className={`rounded-full border px-2 py-0.5 ${on ? "border-indigo-400 bg-indigo-100 text-indigo-900" : "border-slate-300 hover:bg-slate-100"}`}
                        >
                          {on ? "✓ " : ""}{e.last_name} {e.first_name}
                        </button>
                      );
                    })}
                  </div>
                </details>
                {task.status === "done" && task.completed_at && (
                  <p className="text-xs font-medium text-emerald-700">
                    ✔ {t("tasks.completedBy", {
                      name: task.completed_by_name ?? task.employee_name ?? "?",
                      date: new Date(task.completed_at).toLocaleString("hu-HU", { dateStyle: "short", timeStyle: "short" }),
                    })}
                  </p>
                )}
                {(task.worksheet_photos ?? []).length > 0 && (
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {task.worksheet_photos.map((pid) => {
                      const src = `/api/tasks/${task.id}/worksheet/photos/${pid}`;
                      return (
                        <button
                          key={pid}
                          onClick={() => setLightbox(src)}
                          title={t("tasks.wsPhoto")}
                          className="overflow-hidden rounded-lg border border-slate-200 shadow-sm hover:ring-2 hover:ring-indigo-300"
                        >
                          {/* eslint-disable-next-line @next/next/no-img-element */}
                          <img src={src} alt="" className="h-12 w-12 object-cover" loading="lazy" />
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
              <div className="flex max-w-full flex-wrap items-center gap-2">
                {task.worksheet_serial && (
                  <>
                    <button
                      onClick={() => void setLoaner(task)}
                      title={t("tasks.loanerBtnHint")}
                      className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium ${task.worksheet_loaner ? "border-sky-300 bg-sky-50 text-sky-800" : "border-slate-300 text-slate-600 hover:bg-slate-50"}`}
                    >
                      🚐
                    </button>
                    {/* KSZ: alapból az ÜGYFÉL példánya — a belső (költséges) külön gombra */}
                    {task.worksheet_external ? (
                      <>
                        <button
                          onClick={() => downloadCustomerCopy(task)}
                          title={t("tasks.customerCopyTitle")}
                          className="rounded-lg border border-emerald-300 px-3 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50"
                        >
                          {t("tasks.worksheetPdf")}
                        </button>
                        <button
                          onClick={() => openPriceEdit(task)}
                          title={t("tasks.priceEditHint")}
                          className="rounded-lg border border-emerald-300 px-3 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50"
                        >
                          💰 {t("tasks.priceEdit")}
                        </button>
                        <button
                          onClick={() => downloadWorksheet(task)}
                          title={t("tasks.internalCopyHint")}
                          className="rounded-lg border border-orange-300 px-3 py-1.5 text-xs font-medium text-orange-700 hover:bg-orange-50"
                        >
                          {t("tasks.worksheetPdfInternal")}
                        </button>
                      </>
                    ) : (
                      <>
                        <button
                          onClick={() => downloadWorksheet(task)}
                          className="rounded-lg border border-emerald-300 px-3 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50"
                        >
                          {t("tasks.worksheetPdf")}
                        </button>
                        {task.status !== "done" && (
                          <button
                            onClick={() => { setHandoffFor(task); setHandoffEmp(contractors[0]?.id ?? ""); }}
                            title={t("tasks.handoffHint")}
                            className="rounded-lg border border-orange-300 px-3 py-1.5 text-xs font-medium text-orange-700 hover:bg-orange-50"
                          >
                            🔧 {t("tasks.handoffBtn")}
                          </button>
                        )}
                      </>
                    )}
                    <button
                      onClick={() => printWorksheetOffice(task)}
                      title={t("tasks.officePrintHint")}
                      className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100"
                    >
                      🖨️ {t("tasks.officePrint")}
                    </button>
                    <button
                      onClick={() => emailWorksheet(task)}
                      className="rounded-lg border border-emerald-300 px-3 py-1.5 text-xs font-medium text-emerald-700 hover:bg-emerald-50"
                    >
                      {t("tasks.worksheetEmail")}
                    </button>
                  </>
                )}
                {task.status !== "open" && (
                  <button
                    onClick={() => setStatus(task, "open")}
                    className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs hover:bg-slate-100"
                  >
                    {t("tasks.reopen")}
                  </button>
                )}
                {task.status !== "done" && (
                  <button
                    onClick={() => setStatus(task, "done")}
                    className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700"
                  >
                    {t("tasks.closeTask")}
                  </button>
                )}
                <button
                  onClick={() => setExpanded(expanded === task.id ? null : task.id)}
                  className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs hover:bg-slate-100"
                >
                  {expanded === task.id ? t("common.close") : t("common.details")}
                </button>
                <button
                  onClick={() => remove(task)}
                  className="rounded-lg border border-red-200 px-3 py-1.5 text-xs text-red-600 hover:bg-red-50"
                >
                  {t("common.delete")}
                </button>
              </div>
            </div>
            {expanded === task.id && (
              <div className="mt-3 border-t border-slate-100 pt-3 text-sm">
                {task.description && <p className="mb-2 whitespace-pre-wrap text-slate-600">{task.description}</p>}
                {task.comments.length === 0 ? (
                  <p className="text-slate-400">{t("tasks.noComments")}</p>
                ) : (
                  <ul className="space-y-1">
                    {task.comments.map((c) => (
                      <li key={c.id}>
                        <span className="font-medium">{c.author_name ?? "?"}:</span>{" "}
                        <span className="text-slate-600">{c.text}</span>{" "}
                        <span className="text-xs text-slate-400">
                          {new Date(c.created_at).toLocaleString(lang === "hu" ? "hu-HU" : "en-GB", { dateStyle: "short", timeStyle: "short" })}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </div>
        ))}
        {tasks.length === 0 && (
          <p className="rounded-2xl border border-slate-200 bg-white px-4 py-10 text-center text-slate-400">
            {t("tasks.empty")}
          </p>
        )}
      </div>

      {showForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={submit} className="relative max-h-[90vh] w-full max-w-md space-y-3 overflow-y-auto rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés); átvételből NINCS bezárás */}
            {!forcedIntake && (
              <button type="button" onClick={() => setShowForm(false)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            )}
            <h2 className="text-lg font-semibold">{t("tasks.newTitle")}</h2>
            <p className="text-xs text-slate-500">{forcedIntake ? t("tasks.intakeForcedHint") : t("tasks.newHint")}</p>
            <label className="block text-sm">
              {t("tasks.taskTitle")}
              <input required value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <label className="block text-sm">
              {t("tasks.description")}
              <textarea value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} rows={3} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <label className="block text-sm">
              {t("tasks.requiredSkill")}
              <select
                value={form.required_skill_id}
                onChange={(e) => setForm({ ...form, required_skill_id: Number(e.target.value) })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              >
                <option value={0}>{t("tasks.noSkill")}</option>
                {skills.map((s) => (
                  <option key={s.id} value={s.id}>{s.name}</option>
                ))}
              </select>
            </label>
            <div className="flex items-center justify-between">
              <button
                type="button"
                onClick={askAi}
                disabled={aiBusy}
                className="rounded-lg bg-violet-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-violet-700 disabled:opacity-50"
              >
                {aiBusy ? t("tasks.aiThinking") : t("tasks.aiButton")}
              </button>
            </div>
            {aiSuggestion && (
              <div className="rounded-xl border border-violet-200 bg-violet-50 p-3 text-sm">
                <p className="font-medium text-violet-900">
                  {t("tasks.aiSuggestion", { name: aiSuggestion.employee_name })}
                  <span className="ml-2 font-normal text-violet-600">
                    {t("tasks.aiOpenTasks", { count: aiSuggestion.open_tasks })}
                  </span>
                </p>
                {aiSuggestion.reason && (
                  <p className="mt-1 text-violet-800">{aiSuggestion.reason}</p>
                )}
                <p className="mt-1 text-xs text-violet-500">{t("tasks.aiFieldSet")}</p>
              </div>
            )}
            <label className="block text-sm">
              {t("tasks.employee")}
              <select
                required
                value={form.employee_id}
                onChange={(e) => setForm({ ...form, employee_id: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              >
                <option value="">{t("tasks.choose")}</option>
                <option value="auto">{t("tasks.autoAssign")}</option>
                {assignableEmployees.map(({ emp, hasSkill }) => (
                  <option key={emp.id} value={emp.id}>
                    {emp.last_name} {emp.first_name}
                    {form.required_skill_id ? (hasSkill ? t("tasks.hasSkill") : t("tasks.noSkillSuffix")) : ""}
                  </option>
                ))}
              </select>
            </label>
            {/* Csapat (136. kör): további szerelők ugyanazon a feladaton */}
            <div className="text-sm">
              <span className="block">👥 {t("tasks.helpers")}</span>
              <div className="mt-1 flex flex-wrap gap-1.5">
                {assignableEmployees.filter(({ emp }) => emp.id !== form.employee_id).map(({ emp }) => {
                  const on = form.helper_ids.includes(emp.id);
                  return (
                    <button
                      type="button"
                      key={emp.id}
                      onClick={() => setForm({ ...form, helper_ids: on ? form.helper_ids.filter((x) => x !== emp.id) : [...form.helper_ids, emp.id] })}
                      className={`rounded-full border px-2.5 py-0.5 text-xs ${on ? "border-indigo-400 bg-indigo-100 text-indigo-900" : "border-slate-300 text-slate-600 hover:bg-slate-100"}`}
                    >
                      {on ? "✓ " : ""}{emp.last_name} {emp.first_name}
                    </button>
                  );
                })}
              </div>
              <span className="mt-0.5 block text-xs text-slate-500">{t("tasks.helpersHint")}</span>
            </div>
            {/* 154. kör: visszatérő / garanciális javítás — a csapat- és egyéni statisztikához */}
            <label className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 p-2 text-sm">
              <input type="checkbox" checked={form.rework} onChange={(e) => setForm({ ...form, rework: e.target.checked })} className="mt-0.5 h-4 w-4" />
              <span>
                <span className="block font-medium text-amber-900">↩ {t("tasks.rework")}</span>
                <span className="block text-xs text-amber-800">{t("tasks.reworkHint")}</span>
              </span>
            </label>
            <label className="block text-sm">
              {t("tasks.dueDate")}
              <input required type="date" value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block text-sm">
                {t("tasks.client")}
                <input value={form.client_name} onChange={(e) => setForm({ ...form, client_name: e.target.value })} placeholder={t("tasks.clientPlaceholder")} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
              <label className="block text-sm">
                {t("tasks.location")}
                <input value={form.client_location} onChange={(e) => setForm({ ...form, client_location: e.target.value })} placeholder={t("tasks.locationPlaceholder")} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              </label>
            </div>
            <label className="flex items-start gap-2 rounded-xl border border-orange-200 bg-orange-50 p-3 text-sm text-orange-900">
              <input
                type="checkbox"
                checked={externalService}
                onChange={(e) => { setExternalService(e.target.checked); if (e.target.checked) setOnsite(false); }}
                className="mt-0.5 h-4 w-4"
              />
              <span>
                <span className="font-semibold">🔧 {t("tasks.externalCheckbox")}</span>
                <span className="mt-0.5 block text-xs text-orange-700">{t("tasks.externalCheckboxHint")}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 rounded-xl border border-teal-200 bg-teal-50 p-3 text-sm text-teal-900">
              <input
                type="checkbox"
                checked={onsite}
                onChange={(e) => { setOnsite(e.target.checked); if (e.target.checked) setExternalService(false); }}
                className="mt-0.5 h-4 w-4"
              />
              <span>
                <span className="font-semibold">📍 {t("tasks.onsiteCheckbox")}</span>
                <span className="mt-0.5 block text-xs text-teal-700">{t("tasks.onsiteCheckboxHint")}</span>
              </span>
            </label>
            {externalService && (
              <div className="block text-sm">
                {t("tasks.wsMachine")}
                {!newAssetMode && (
                  <>
                    <SearchSelect
                      items={assetOptions.map((a) => ({
                        id: a.id,
                        label: a.manufacturer ? `${a.name} — ${a.manufacturer}` : a.name,
                        sublabel: [a.category, a.partner_name].filter(Boolean).join(" · ") || null,
                        badge: a.barcode,
                        keywords: [a.article_number, a.serial_number].filter(Boolean).join(" ") || null,
                      }))}
                      value={taskAssetId}
                      onChange={setTaskAssetId}
                      placeholder={t("service.machineSearchPh")}
                      className="mt-1 w-full"
                    />
                    <span className="mt-0.5 block text-xs text-slate-400">{t("tasks.wsMachineHint")}</span>
                  </>
                )}
                <button
                  type="button"
                  onClick={() => { setNewAssetMode(!newAssetMode); setTaskAssetId(""); }}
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
                    <label className="block text-xs text-sky-800">
                      {t("tasks.newAssetPartner")}
                      <SearchSelect
                        items={partnerOptions.map((p) => ({ id: p.id, label: p.name, sublabel: p.city ?? null }))}
                        value={newAsset.partner_id}
                        onChange={(id) => setNewAsset({ ...newAsset, partner_id: id })}
                        placeholder={t("tasks.newAssetPartnerPh")}
                        className="mt-1 w-full"
                        allowEmpty
                      />
                    </label>
                  </div>
                )}
              </div>
            )}
            {error && <p className="text-sm text-red-600">{error}</p>}
            <div className="flex justify-end gap-2 pt-2">
              {!forcedIntake && (
                <button type="button" onClick={() => setShowForm(false)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              )}
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">{t("tasks.assign")}</button>
            </div>
          </form>
        </div>
      )}
      {/* KSZ ügyfél-árak szerkesztése (képviselő) */}
      {priceEdit && (
        <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/40 p-4">
          <div className="relative my-8 w-full max-w-lg space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setPriceEdit(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">💰 {t("tasks.priceEditTitle")}</h2>
            <p className="text-xs text-slate-500">
              {priceEdit.task.worksheet_serial} · {t("tasks.priceEditHint")}
            </p>
            {priceEdit.ws.timer && (() => {
              const tmr = priceEdit.ws.timer;
              const dur = (s: number) => { const h = Math.floor(s / 3600); const m = Math.round((s % 3600) / 60); return h > 0 ? `${h} ó ${String(m).padStart(2, "0")} p` : `${m} p`; };
              const tm = (s: string | null) => (s ? new Date(s).toLocaleString("hu-HU", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "…");
              const written = priceEdit.ws.hours_spent;
              const ratio = written && written > 0 ? Math.round((tmr.active_seconds / 3600 / written) * 100) : null;
              return (
                <p className="rounded-xl bg-slate-900 px-3 py-2 text-xs text-white">
                  ⏱ {tm(tmr.first_started_at)} → {tmr.state === "stopped" ? tm(tmr.last_ended_at) : <span className="text-emerald-300">{t(tmr.state === "paused" ? "tasks.timerPausedNow" : "tasks.timerRunning")}</span>}
                  {" · "}{t("tasks.timerMeasured")}: <b>{dur(tmr.active_seconds)}</b>
                  {tmr.pause_count > 0 && <> · {tmr.pause_count}× {t("tasks.timerPauses")} ({dur(tmr.pause_seconds)})</>}
                  {written != null && <> · {t("tasks.timerWritten")}: {written} ó</>}
                  {ratio != null && <> · {t("tasks.timerRatio")}: <b className={ratio < 70 ? "text-rose-300" : ratio < 85 ? "text-amber-300" : "text-emerald-300"}>{ratio} %</b></>}
                  {(tmr.travel_seconds ?? 0) > 0 && <> · {t("tasks.timerTravel")} {dur(tmr.travel_seconds ?? 0)}</>}
                  {(tmr.wait_seconds ?? 0) > 0 && <> · {t("tasks.timerWait")} {dur(tmr.wait_seconds ?? 0)}</>}
                  {tmr.state === "stopped" && !priceEdit.ws.invoiced && (
                    <button type="button" onClick={async () => { try { const r = await api.post<{ hours_spent: number }>(`/api/worktime/apply-measured/${priceEdit.task.id}/run`, {}); toast(t("tasks.applyMeasuredDone", { h: r.hours_spent }), "success"); setPriceEdit({ ...priceEdit, ws: { ...priceEdit.ws, hours_spent: r.hours_spent } }); } catch (err) { toast(errorMessage(err), "error"); } }} className="ml-2 rounded-lg bg-white/10 px-2 py-0.5 text-[11px] font-medium hover:bg-white/20">{t("tasks.applyMeasured")}</button>
                  )}
                </p>
              );
            })()}
            {!priceEdit.ws.work_description.trim() && (priceEdit.ws.works ?? []).length === 0 && !(priceEdit.ws.repair_options ?? []).some((w) => w.name.trim()) && priceEdit.ws.materials.length === 0 && (
              <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800">
                {t("tasks.priceEditNotFilled")}
              </p>
            )}
            {(priceEdit.ws.works ?? []).length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase text-slate-400">
                      <th className="py-1 pr-2">{t("tasks.workItemsCol")}</th>
                      <th className="py-1 pr-2 text-right">{t("myTasks.wsCostNet")}</th>
                      <th className="py-1 text-right">{t("myTasks.wsPriceNet")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {priceEdit.ws.works.map((w, i) => (
                      <tr key={i} className="border-t border-slate-100">
                        <td className="py-1.5 pr-2">
                          {i >= priceEdit.baseWorks ? (
                            <span className="flex items-center gap-1">
                              🔧 <input value={w.name} onChange={(e) => setPriceRow("works", i, { name: e.target.value })} placeholder={t("tasks.priceRowNamePh")} className="w-full rounded-lg border border-indigo-300 px-2 py-1 text-sm" autoFocus />
                              <button type="button" onClick={() => removePriceRow("works", i)} className="px-1 text-slate-400 hover:text-red-600" title={t("common.delete")}>✕</button>
                            </span>
                          ) : (
                            <>🔧 {w.name}</>
                          )}
                        </td>
                        <td className="py-1.5 pr-2 text-right text-orange-700">
                          {i >= priceEdit.baseWorks ? (
                            <input type="number" min={0} value={w.cost_net ?? ""} onChange={(e) => setPriceRow("works", i, { cost_net: e.target.value === "" ? null : Number(e.target.value) })} placeholder="—" className="w-24 rounded-lg border border-orange-200 px-2 py-1 text-right text-sm" />
                          ) : w.cost_net != null ? `${w.cost_net.toLocaleString("hu-HU")} Ft` : "—"}
                        </td>
                        <td className="py-1.5 text-right">
                          <input
                            type="number" min={0}
                            value={priceEdit.workPrices[i] ?? ""}
                            onChange={(e) => {
                              const next = [...priceEdit.workPrices];
                              next[i] = e.target.value;
                              setPriceEdit({ ...priceEdit, workPrices: next });
                            }}
                            className="w-28 rounded-lg border border-emerald-300 bg-emerald-50 px-2 py-1 text-right text-sm"
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {(priceEdit.ws.repair_options ?? []).length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase text-slate-400">
                      <th className="py-1 pr-2">{t("tasks.repairCol")}</th>
                      <th className="py-1 pr-2 text-right">{t("myTasks.wsCostNet")}</th>
                      <th className="py-1 text-right">{t("myTasks.wsPriceNet")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {priceEdit.ws.repair_options.map((w, i) => (
                      <tr key={i} className="border-t border-slate-100">
                        <td className="py-1.5 pr-2">
                          {i >= priceEdit.baseRepair ? (
                            <span className="flex items-center gap-1">
                              🛠 <input value={w.name} onChange={(e) => setPriceRow("repair_options", i, { name: e.target.value })} placeholder={t("tasks.priceRowNamePh")} className="w-full rounded-lg border border-indigo-300 px-2 py-1 text-sm" autoFocus />
                              <button type="button" onClick={() => removePriceRow("repair_options", i)} className="px-1 text-slate-400 hover:text-red-600" title={t("common.delete")}>✕</button>
                            </span>
                          ) : (
                            <>🛠 {w.name}</>
                          )}
                          {priceEdit.ws.quote_serial && w.price_net != null && (
                            <a
                              href={`/api/tasks/${priceEdit.task.id}/worksheet/quote-pdf?option=${i + 1}`}
                              target="_blank"
                              rel="noopener noreferrer"
                              title={t("tasks.quotePdf")}
                              className="ml-2 text-xs text-indigo-700 hover:underline"
                            >
                              📄 PDF
                            </a>
                          )}
                          {priceEdit.ws.quote_status !== "accepted" && priceEdit.ws.quote_status !== "declined" && (
                            <button
                              type="button"
                              onClick={() => void acceptInternal(w.name)}
                              title={t("tasks.acceptInternalHint")}
                              className="ml-2 rounded border border-emerald-300 bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-800 hover:bg-emerald-100"
                            >
                              ✓ {t("tasks.acceptInternal")}
                            </button>
                          )}
                        </td>
                        <td className="py-1.5 pr-2 text-right text-orange-700">
                          {i >= priceEdit.baseRepair ? (
                            <input type="number" min={0} value={w.cost_net ?? ""} onChange={(e) => setPriceRow("repair_options", i, { cost_net: e.target.value === "" ? null : Number(e.target.value) })} placeholder="—" className="w-24 rounded-lg border border-orange-200 px-2 py-1 text-right text-sm" />
                          ) : w.cost_net != null ? `${w.cost_net.toLocaleString("hu-HU")} Ft` : "—"}
                        </td>
                        <td className="py-1.5 text-right">
                          <input
                            type="number" min={0}
                            value={priceEdit.repairPrices[i] ?? ""}
                            onChange={(e) => {
                              const next = [...priceEdit.repairPrices];
                              next[i] = e.target.value;
                              setPriceEdit({ ...priceEdit, repairPrices: next });
                            }}
                            className="w-28 rounded-lg border border-emerald-300 bg-emerald-50 px-2 py-1 text-right text-sm"
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {/* a figyelmeztetés csak akkor, ha TÉNYLEG semmilyen tétel nincs */}
            {priceEdit.ws.materials.length === 0 &&
              priceEdit.ws.works.length === 0 &&
              (priceEdit.ws.repair_options ?? []).length === 0 && (
              <p className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800">
                {t("tasks.priceEditEmpty")}
              </p>
            )}
            {!priceDecided && (
              <div className="flex flex-wrap gap-2">
                <button type="button" onClick={() => addPriceRow("repair_options")} className="rounded-lg border border-indigo-300 bg-indigo-50 px-3 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100">+ {t("tasks.priceAddRepair")}</button>
                <button type="button" onClick={() => addPriceRow("works")} className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium hover:bg-slate-100">+ {t("tasks.priceAddWork")}</button>
                <span className="self-center text-xs text-slate-500">{t("tasks.priceAddHint")}</span>
              </div>
            )}
            {priceEdit.ws.materials.length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase text-slate-400">
                      <th className="py-1 pr-2">{t("myTasks.wsItemName")}</th>
                      <th className="py-1 pr-2">{t("myTasks.wsQty")}</th>
                      <th className="py-1 pr-2 text-right">{t("myTasks.wsCostNet")}</th>
                      <th className="py-1 text-right">{t("myTasks.wsPriceNet")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {priceEdit.ws.materials.map((m, i) => (
                      <tr key={i} className="border-t border-slate-100">
                        <td className="py-1.5 pr-2">{m.name}</td>
                        <td className="py-1.5 pr-2 text-slate-500">{m.qty} {m.unit}</td>
                        <td className="py-1.5 pr-2 text-right text-orange-700">
                          {m.cost_net != null ? `${m.cost_net.toLocaleString("hu-HU")} Ft` : "—"}
                        </td>
                        <td className="py-1.5 text-right">
                          <input
                            type="number" min={0}
                            value={priceEdit.prices[i] ?? ""}
                            onChange={(e) => {
                              const next = [...priceEdit.prices];
                              next[i] = e.target.value;
                              setPriceEdit({ ...priceEdit, prices: next });
                            }}
                            className="w-28 rounded-lg border border-emerald-300 bg-emerald-50 px-2 py-1 text-right text-sm"
                          />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {(priceEdit.ws.used_parts ?? []).length > 0 && (
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-2.5">
                <div className="mb-1 text-xs font-semibold text-slate-600">{t("tasks.usedParts")}</div>
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <tbody>
                      {(priceEdit.ws.used_parts ?? []).map((u) => (
                        <tr key={u.movement_id} className="border-t border-slate-100">
                          <td className="py-1 pr-2"><span className="font-mono text-[11px] text-slate-400">{u.sku}</span> {u.name} <span className="text-[11px] text-slate-400">· {u.warehouse_name}</span></td>
                          <td className="py-1 pr-2 text-right tabular-nums text-slate-500">{u.quantity} {u.unit}</td>
                          <td className="py-1 text-right tabular-nums">{u.price_net != null ? `${u.price_net.toLocaleString("hu-HU")} Ft` : "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
            {/* Karbantartási díj: a gépből előtöltve, átírható; kedvezmény = elengedve */}
            <div className="rounded-xl border border-indigo-200 bg-indigo-50 p-3">
              <div className="flex flex-wrap items-center gap-3">
                <label className="text-sm font-medium text-indigo-900">
                  {t("tasks.maintFee")}
                  <input
                    type="number" min={0} step="1"
                    value={priceEdit.fee}
                    onChange={(e) => setPriceEdit({ ...priceEdit, fee: e.target.value })}
                    disabled={priceEdit.ws.invoiced}
                    className="ml-2 w-32 rounded-lg border border-indigo-300 bg-white px-2 py-1 text-right text-sm"
                  /> Ft
                </label>
                <label className="flex items-center gap-2 text-sm text-indigo-900">
                  <input
                    type="checkbox"
                    checked={priceEdit.discount}
                    onChange={(e) => setPriceEdit({ ...priceEdit, discount: e.target.checked })}
                    disabled={priceEdit.ws.invoiced}
                    className="h-4 w-4"
                  />
                  {t("tasks.maintFeeDiscount")}
                </label>
                {priceEdit.ws.invoiced && (
                  <span className="rounded bg-emerald-100 px-2 py-0.5 text-xs font-medium text-emerald-800">
                    ✓ {t("tasks.maintFeeInvoiced")}
                  </span>
                )}
                {priceEdit.ws.handover_document_id && (
                  <button
                    type="button"
                    onClick={() => void openInvoiceLink(priceEdit.task.id)}
                    className="rounded border border-emerald-300 px-2 py-0.5 text-xs font-medium text-emerald-800 hover:bg-emerald-50"
                    title={t("tasks.invoiceLinkHint")}
                  >
                    🔗 {t("tasks.invoiceLink")}
                  </button>
                )}
              </div>
            </div>
            {/* 208. kör (2d2aea9c): megrendelő + számlázási partner — utólag cég nevére kért számla */}
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
              <p className="font-medium">🧾 {t("tasks.billingTitle")}</p>
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <label className="text-xs text-slate-600">
                  {t("tasks.clientNameLabel")}
                  <input
                    value={priceEdit.ws.client_name ?? ""}
                    onChange={(e) => setPriceEdit({ ...priceEdit, ws: { ...priceEdit.ws, client_name: e.target.value } })}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </label>
                <label className="text-xs text-slate-600">
                  {t("tasks.clientLocationLabel")}
                  <input
                    value={priceEdit.ws.client_location ?? ""}
                    onChange={(e) => setPriceEdit({ ...priceEdit, ws: { ...priceEdit.ws, client_location: e.target.value } })}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </label>
              </div>
              <div className="mt-2 text-xs text-slate-600">
                {t("tasks.billingPartner")}
                {priceEdit.billingPartnerName && (
                  <span className="ml-2 rounded bg-emerald-100 px-1.5 py-0.5 text-xs font-medium text-emerald-800">{priceEdit.billingPartnerName}</span>
                )}
                <PartnerPicker
                  partners={partnerOptions}
                  value={priceEdit.billingPartnerId}
                  onChange={(id) => {
                    const p = partnerOptions.find((x) => x.id === id);
                    setPriceEdit({
                      ...priceEdit,
                      billingPartnerId: id,
                      billingPartnerName: p?.name ?? null,
                      ws: id && p ? { ...priceEdit.ws, client_name: p.name } : priceEdit.ws,
                    });
                  }}
                  placeholder={t("tasks.billingPartnerPh")}
                  className="mt-1"
                />
              </div>
              <span className="mt-1 block text-xs text-slate-400">{t("tasks.billingPartnerHint")}</span>
            </div>
            {/* Az ügyfél-példány megjegyzése — a szervizes belső leírása helyett */}
            <label className="block text-sm">
              {t("tasks.customerNote")}
              <textarea
                value={priceEdit.customerNote}
                onChange={(e) => setPriceEdit({ ...priceEdit, customerNote: e.target.value })}
                rows={3}
                placeholder={t("tasks.customerNotePh")}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
              <span className="mt-0.5 block text-xs text-slate-400">{t("tasks.customerNoteHint")}</span>
            </label>
            {/* 145. kör: hivatalos ajánlat sorszáma + az ügyfél PO-száma (utólag szerkeszthető) */}
            {priceEdit.ws.quote_serial && (
              <div className="rounded-xl border border-indigo-200 bg-indigo-50 p-3 text-sm">
                <p className="font-medium text-indigo-900">📄 {t("tasks.quoteSerial")}: {priceEdit.ws.quote_serial}</p>
                <div className="mt-2 flex flex-wrap items-end gap-2">
                  <label className="text-xs text-slate-600">
                    {t("tasks.poNumber")}
                    <input
                      key={priceEdit.task.id}
                      ref={poRef}
                      defaultValue={priceEdit.ws.po_number ?? ""}
                      maxLength={64}
                      className="mt-1 block w-48 rounded-lg border border-slate-300 px-2 py-1 text-sm"
                    />
                  </label>
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        const ws = await api.patch<typeof priceEdit.ws>(`/api/tasks/${priceEdit.task.id}/worksheet/po`, { po_number: poRef.current?.value ?? null });
                        setPriceEdit({ ...priceEdit, ws });
                        toast(t("tasks.poSaved"), "success");
                      } catch (err) {
                        toast(errorMessage(err), "error");
                      }
                    }}
                    className="rounded-lg border border-indigo-300 bg-white px-3 py-1 text-xs font-medium text-indigo-800 hover:bg-indigo-100"
                  >
                    {t("tasks.poSave")}
                  </button>
                  <span className="text-xs text-slate-500">{t("tasks.poHint")}</span>
                </div>
              </div>
            )}
            {/* Ajánlat-előzmény: mik voltak az opciók, ki/mikor döntött */}
            {quoteHistory && (
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
                <p className="mb-1 font-medium text-slate-700">🕘 {t("tasks.quoteHistoryTitle")}</p>
                <p className="mb-1.5 text-xs text-slate-500">
                  {quoteHistory.status === "accepted"
                    ? t("tasks.quoteHistoryAccepted", {
                        by: quoteHistory.accepted_by ?? "—",
                        at: (quoteHistory.accepted_at ?? "").slice(0, 16).replace("T", " "),
                      })
                    : t("tasks.quoteHistoryDeclined", {
                        by: quoteHistory.accepted_by ?? "—",
                        at: (quoteHistory.accepted_at ?? "").slice(0, 16).replace("T", " "),
                      })}
                </p>
                <ul className="space-y-0.5">
                  {quoteHistory.options.map((o, i) => (
                    <li key={i} className={`flex justify-between gap-3 ${o.name === quoteHistory.selected ? "font-semibold text-emerald-700" : "text-slate-600"}`}>
                      <span className="min-w-0 flex-1">{o.name === quoteHistory.selected ? "✓ " : "· "}{o.name}</span>
                      {o.price_net != null && <span className="tabular-nums">{Math.round(o.price_net).toLocaleString("hu-HU")} Ft</span>}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {/* Árajánlat az ügyfélnek: linkes kiválasztás + jóváhagyás */}
            {(priceEdit.ws.repair_options ?? []).length > 0 && (
              <div className="rounded-xl border border-sky-200 bg-sky-50 p-3 text-sm">
                {priceEdit.ws.quote_status === "accepted" ? (
                  <p className="font-medium text-emerald-700">
                    🟢 {t("tasks.quoteAccepted", { option: priceEdit.ws.quote_selected_name ?? "" })}
                  </p>
                ) : priceEdit.ws.quote_status === "declined" ? (
                  <p className="font-medium text-rose-700">
                    🔴 {t("tasks.quoteDeclined")}
                  </p>
                ) : (
                  <>
                    {priceEdit.ws.quote_status === "sent" && (
                      <p className="mb-2 text-sky-800">
                        ⏳ {t("tasks.quoteSentInfo", {
                          to: priceEdit.ws.quote_email ?? "",
                          date: (priceEdit.ws.quote_sent_at ?? "").slice(0, 10),
                        })}
                      </p>
                    )}
                    <button
                      type="button"
                      onClick={sendQuote}
                      className="rounded-lg bg-sky-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-sky-700"
                    >
                      📤 {priceEdit.ws.quote_status === "sent" ? t("tasks.quoteResend") : t("tasks.quoteSend")}
                    </button>
                    <p className="mt-1 text-xs text-sky-700">{t("tasks.quoteHint")}</p>
                  </>
                )}
              </div>
            )}
            {/* A kész gép elhozása a szerelőtől → ügyfél-értesítés (átvehető) */}
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
              {priceEdit.ws.picked_up_at ? (
                <p className="font-medium text-emerald-700">
                  📦 {t("tasks.pickedUpAt", { date: priceEdit.ws.picked_up_at.slice(0, 10) })}
                </p>
              ) : (
                <>
                  <button
                    type="button"
                    onClick={markPickedUp}
                    className="rounded-lg bg-slate-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
                  >
                    🚚 {t("tasks.pickupButton")}
                  </button>
                  <p className="mt-1 text-xs text-slate-500">{t("tasks.pickupHint")}</p>
                </>
              )}
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button onClick={() => setPriceEdit(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button
                onClick={savePrices}
                disabled={!priceEdit.ws.work_description.trim() && (priceEdit.ws.works ?? []).length === 0 && (priceEdit.ws.repair_options ?? []).some((w) => w.name.trim()) === false && priceEdit.ws.materials.length === 0}
                className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                💾 {t("common.save")}
              </button>
            </div>
          </div>
        </div>
      )}

      <PartnerInfo partnerId={infoPartner} onClose={() => setInfoPartner(null)} />
      {handoffFor && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4">
          <div className="relative w-full max-w-md space-y-3 rounded-2xl bg-white p-4 shadow-xl">
            <button type="button" onClick={() => setHandoffFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <p className="font-semibold">🔧 {t("tasks.handoffTitle", { serial: handoffFor.worksheet_serial ?? "" })}</p>
            <p className="text-xs text-slate-500">{t("tasks.handoffPrompt")}</p>
            {contractors.length === 0 ? (
              <p className="rounded-lg border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">{t("tasks.handoffNoContractor")}</p>
            ) : (
              <label className="block text-sm">{t("tasks.handoffWho")}
                <select value={handoffEmp} onChange={(e) => setHandoffEmp(e.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm">
                  {contractors.map((e) => <option key={e.id} value={e.id}>{e.is_company && e.company_name ? `🏢 ${e.company_name}` : `${e.last_name} ${e.first_name}`}</option>)}
                </select>
              </label>
            )}
            <label className="block text-sm">{t("tasks.handoffNote")}
              <textarea rows={3} value={handoffNote} onChange={(e) => setHandoffNote(e.target.value)} placeholder={t("tasks.handoffNotePh")} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
            </label>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={handoffClose} onChange={(e) => setHandoffClose(e.target.checked)} /> {t("tasks.handoffClose")}</label>
            <div className="flex justify-end gap-2">
              <button onClick={() => setHandoffFor(null)} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm">{t("common.cancel")}</button>
              <button disabled={!handoffEmp} onClick={() => void doHandoff()} className="rounded-lg bg-orange-600 px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">{t("tasks.handoffBtn")}</button>
            </div>
          </div>
        </div>
      )}

      {loanerFor && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4"
        >
          <div className="relative w-full max-w-sm space-y-3 rounded-2xl bg-white p-4 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setLoanerFor(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <div className="flex items-center justify-between">
              <p className="font-semibold">🚐 {t("tasks.loanerTitle")}</p>
              <button onClick={() => setLoanerFor(null)} className="rounded px-2 py-1 text-lg leading-none text-slate-400 hover:text-slate-700">✕</button>
            </div>
            <p className="text-xs text-slate-500">{t("tasks.loanerPrompt")}</p>
            <div className="flex gap-2">
              <input
                value={loanerCode}
                onChange={(e) => setLoanerCode(e.target.value)}
                placeholder={t("tasks.loanerPh")}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
              <ScanAssetButton onBarcode={(bc) => setLoanerCode(bc)} />
            </div>
            <div className="flex justify-end gap-2">
              {loanerFor.worksheet_loaner && (
                <button
                  onClick={() => void saveLoaner("")}
                  className="rounded-lg border border-rose-300 px-3 py-1.5 text-sm text-rose-700"
                >
                  {t("tasks.loanerClear")}
                </button>
              )}
              <button
                onClick={() => void saveLoaner(loanerCode)}
                disabled={!loanerCode.trim()}
                className="rounded-lg bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
              >
                {t("common.save")}
              </button>
            </div>
          </div>
        </div>
      )}
      <PhotoLightbox src={lightbox} onClose={() => setLightbox(null)} />
      {/* Átütemezés a vezetői listából (b6cf8baa): új nap + kötelező indok */}
      {resch && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={saveResch} className="w-full max-w-md space-y-3 rounded-2xl bg-white p-5 shadow-xl">
            <h2 className="text-lg font-bold">🔁 {t("tasks.rescheduleTitle")}</h2>
            <p className="text-sm text-slate-600">{resch.task.title} · {resch.task.employee_name} · {resch.task.due_date}</p>
            <label className="block text-sm">
              {t("tasks.rescheduleDate")}
              <input
                type="date"
                required
                value={resch.due}
                onChange={(e) => setResch({ ...resch, due: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            <label className="block text-sm">
              {t("tasks.rescheduleNote")} <span className="text-rose-600">*</span>
              <textarea
                value={resch.note}
                onChange={(e) => setResch({ ...resch, note: e.target.value })}
                rows={3}
                required
                minLength={3}
                maxLength={512}
                placeholder={t("tasks.rescheduleNotePh")}
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2"
              />
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setResch(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={reschBusy || resch.note.trim().length < 3 || !resch.due || resch.due === resch.task.due_date} className="rounded-lg bg-amber-500 px-4 py-2 text-sm font-medium text-white hover:bg-amber-600 disabled:opacity-50">
                {t("tasks.reschedule")}
              </button>
            </div>
          </form>
        </div>
      )}
    </AppShell>
  );
}
