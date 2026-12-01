"use client";

/** Gépcímke-szerkesztő (202. kör): a címkenyomtatóra kerülő gépcímke sablonjai.
 *  Három beépített (Kártya — alapértelmezett, zárt elrendezés, csak a szövegei
 *  írhatók át; Sáv; Fejléc) és saját sablonok új néven. Az előnézetet a szerver
 *  rajzolja (a Godex bitképe, 8 dot/mm), így pixelre az látszik, ami kijön a
 *  nyomtatóból. Egy sablon aktív; próbanyomtatás a Godex sorba. Csak admin. */

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell from "@/components/AppShell";
import { api, API_URL, errorMessage } from "@/lib/api";
import { useT } from "@/lib/i18n";
import { useUI } from "@/lib/ui";

type ElType = "text" | "qr" | "box";
type Source = "custom" | "name" | "barcode" | "serial" | "phone" | "phone_or_serial" | "partner";

interface El {
  id: string;
  type: ElType;
  show: boolean;
  owner_only: boolean;
  customer_only: boolean;
  x: number;
  y: number;
  y_alt: number | null;
  w: number | null;
  h: number | null;
  source: Source;
  label: string;
  text: string;
  size_pt: number;
  min_size_pt: number;
  bold: boolean;
  align: "left" | "center";
  inverse: boolean;
  border: boolean;
  radius: number;
  line_mm: number;
  size: number | null;
}

interface Layout {
  width_mm: number;
  height_mm: number;
  frame: { show: boolean; inset_mm: number; radius_mm: number; line_mm: number };
  elements: El[];
}

interface Template {
  id: string;
  name: string;
  builtin_key: string | null;
  locked_layout: boolean;
  is_active: boolean;
  layout: Layout;
  updated_at: string;
}

interface Sample {
  name: string;
  barcode: string;
  serial_number: string;
  phone: string;
  partner_name: string;
  customer_owned: boolean;
}

const DEFAULT_SAMPLE: Sample = {
  name: "Jura X8 Platinum",
  barcode: "12345678901",
  serial_number: "SN-2024-0042",
  phone: "+36 1 700 4042",
  partner_name: "Minta Kávézó",
  customer_owned: false,
};

const inputCls = "mt-1 w-full rounded-lg border border-slate-300 px-2 py-1.5 text-sm";
const numCls = "mt-1 w-full rounded-lg border border-slate-300 px-2 py-1 text-sm";
const btn = "rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-50";
const btnPrimary = "rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50";

function newElement(type: ElType, n: number): El {
  return {
    id: `${type}${n}`,
    type,
    show: true,
    owner_only: false,
    customer_only: false,
    x: 4,
    y: type === "qr" ? 3 : 10,
    y_alt: null,
    w: type === "box" ? 62 : type === "text" ? 38 : null,
    h: type === "box" ? 6 : null,
    source: "custom",
    label: "",
    text: type === "text" ? "Szöveg" : type === "box" ? "Felirat" : "",
    size_pt: 10,
    min_size_pt: 6,
    bold: false,
    align: type === "box" ? "center" : "left",
    inverse: false,
    border: true,
    radius: 1.6,
    line_mm: 0.3,
    size: type === "qr" ? 22 : null,
  };
}

export default function GepcimkePage() {
  const { t } = useT();
  const { toast, confirm, prompt } = useUI();
  const [items, setItems] = useState<Template[]>([]);
  const [selId, setSelId] = useState<string | null>(null);
  const [draft, setDraft] = useState<Layout | null>(null);
  const [name, setName] = useState("");
  const [dirty, setDirty] = useState(false);
  const [sample, setSample] = useState<Sample>(DEFAULT_SAMPLE);
  const [preview, setPreview] = useState<string | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [openEl, setOpenEl] = useState<string | null>(null);
  const lastUrl = useRef<string | null>(null);

  const selected = items.find((i) => i.id === selId) ?? null;
  const locked = !!selected?.locked_layout;

  const load = useCallback(async (keepSel?: string | null) => {
    try {
      const res = await api.get<{ active_id: string | null; items: Template[] }>("/api/label-templates");
      setItems(res.items);
      const pick = res.items.find((i) => i.id === (keepSel ?? selId)) ?? res.items.find((i) => i.is_active) ?? res.items[0];
      if (pick) {
        setSelId(pick.id);
        setDraft(structuredClone(pick.layout));
        setName(pick.name);
        setDirty(false);
      }
    } catch (err) {
      toast(errorMessage(err), "error");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Élő előnézet: a szerver rajzolja (debounce), hogy pontosan a nyomtatót lássuk.
  const draftKey = draft ? JSON.stringify({ draft, sample }) : "";
  useEffect(() => {
    if (!draftKey) return;
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const { draft: lay, sample: smp } = JSON.parse(draftKey) as { draft: Layout; sample: Sample };
        const res = await fetch(`${API_URL}/api/label-templates/preview`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ layout: lay, sample: smp }),
        });
        if (!res.ok) {
          const body = await res.json().catch(() => null);
          throw new Error(body?.detail?.[0]?.msg || body?.detail?.code || `HTTP ${res.status}`);
        }
        const url = URL.createObjectURL(await res.blob());
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        if (lastUrl.current) URL.revokeObjectURL(lastUrl.current);
        lastUrl.current = url;
        setPreview(url);
        setPreviewErr(null);
      } catch (err) {
        if (!cancelled) setPreviewErr(err instanceof Error ? err.message : String(err));
      }
    }, 350);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [draftKey]);

  function select(tpl: Template) {
    if (dirty && !window.confirm(t("labelEd.discard"))) return;
    setSelId(tpl.id);
    setDraft(structuredClone(tpl.layout));
    setName(tpl.name);
    setDirty(false);
    setOpenEl(null);
  }

  function patchLayout(fn: (l: Layout) => void) {
    setDraft((d) => {
      if (!d) return d;
      const next = structuredClone(d);
      fn(next);
      return next;
    });
    setDirty(true);
  }

  function patchEl(id: string, patch: Partial<El>) {
    patchLayout((l) => {
      const el = l.elements.find((e) => e.id === id);
      if (el) Object.assign(el, patch);
    });
  }

  async function save() {
    if (!selected || !draft) return;
    setBusy(true);
    try {
      await api.put(`/api/label-templates/${selected.id}`, { name: name.trim() || selected.name, layout: draft });
      toast(t("labelEd.saved"), "success");
      await load(selected.id);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function saveAs() {
    if (!draft) return;
    const nm = await prompt(t("labelEd.saveAsPrompt"), { initial: `${name} – ${t("labelEd.copySuffix")}` });
    if (!nm || !nm.trim()) return;
    setBusy(true);
    try {
      const created = await api.post<Template>("/api/label-templates", { name: nm.trim(), layout: draft });
      toast(t("labelEd.savedAs", { name: created.name }), "success");
      await load(created.id);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function activate() {
    if (!selected) return;
    if (dirty && !(await confirm(t("labelEd.activateUnsaved")))) return;
    setBusy(true);
    try {
      await api.post(`/api/label-templates/${selected.id}/activate`, {});
      toast(t("labelEd.activated", { name: selected.name }), "success");
      await load(selected.id);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    if (!selected || !(await confirm(t("labelEd.resetConfirm", { name: selected.name })))) return;
    setBusy(true);
    try {
      await api.post(`/api/label-templates/${selected.id}/reset`, {});
      toast(t("labelEd.resetDone"), "success");
      await load(selected.id);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!selected || !(await confirm(t("labelEd.deleteConfirm", { name: selected.name })))) return;
    setBusy(true);
    try {
      await api.delete(`/api/label-templates/${selected.id}`);
      toast(t("labelEd.deleted"), "success");
      setSelId(null);
      await load(null);
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function testPrint() {
    if (!selected) return;
    if (dirty && !(await confirm(t("labelEd.testUnsaved")))) return;
    setBusy(true);
    try {
      const res = await api.post<{ ok: boolean; binary: boolean }>(`/api/label-templates/${selected.id}/test-print`, sample);
      toast(res.binary ? t("labelEd.testQueued") : t("labelEd.testQueuedText"), "success");
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  const num = (v: string) => (v === "" ? null : Number(v));

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold">{t("labelEd.title")}</h1>
        <Link href="/beallitasok" className="text-sm text-indigo-600 hover:underline">
          ← {t("labelEd.backToSettings")}
        </Link>
      </div>
      <p className="mb-4 max-w-3xl text-sm text-slate-500">{t("labelEd.intro")}</p>

      <div className="grid gap-4 lg:grid-cols-[260px_1fr]">
        {/* sablonlista */}
        <div className="space-y-2 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <p className="text-xs font-semibold uppercase text-slate-400">{t("labelEd.templates")}</p>
          {items.map((tpl) => (
            <button
              key={tpl.id}
              type="button"
              onClick={() => select(tpl)}
              className={`w-full rounded-lg border px-3 py-2 text-left text-sm ${
                tpl.id === selId ? "border-indigo-400 bg-indigo-50" : "border-slate-200 hover:bg-slate-50"
              }`}
            >
              <span className="font-medium">{tpl.name}</span>
              <span className="mt-0.5 flex flex-wrap gap-1 text-[11px]">
                {tpl.is_active && <span className="rounded bg-emerald-100 px-1.5 text-emerald-700">{t("labelEd.active")}</span>}
                {tpl.builtin_key && <span className="rounded bg-slate-100 px-1.5 text-slate-600">{t("labelEd.builtin")}</span>}
                {tpl.locked_layout && <span className="rounded bg-amber-100 px-1.5 text-amber-700">{t("labelEd.textOnly")}</span>}
              </span>
            </button>
          ))}
          <p className="pt-2 text-xs text-slate-500">{t("labelEd.listHint")}</p>
        </div>

        {/* szerkesztő */}
        {selected && draft && (
          <div className="space-y-4">
            {/* előnézet + minta */}
            <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
              <div className="flex flex-wrap items-start gap-6">
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase text-slate-400">
                    {t("labelEd.preview", { w: draft.width_mm, h: draft.height_mm })}
                  </p>
                  <div className="inline-block rounded-lg border border-slate-300 bg-slate-100 p-3">
                    {preview ? (
                      // eslint-disable-next-line @next/next/no-img-element
                      <img
                        src={preview}
                        alt={t("labelEd.previewAlt")}
                        width={Math.round(draft.width_mm * 8)}
                        height={Math.round(draft.height_mm * 8)}
                        style={{ imageRendering: "pixelated", maxWidth: "100%", height: "auto", background: "#fff" }}
                      />
                    ) : (
                      <div className="flex h-40 w-72 items-center justify-center text-sm text-slate-400">{t("labelEd.rendering")}</div>
                    )}
                  </div>
                  {previewErr && <p className="mt-1 text-xs text-rose-600">{previewErr}</p>}
                  <p className="mt-1 text-xs text-slate-400">{t("labelEd.previewHint")}</p>
                </div>
                <div className="grid min-w-[260px] flex-1 grid-cols-2 gap-2 text-sm">
                  <p className="col-span-2 text-xs font-semibold uppercase text-slate-400">{t("labelEd.sample")}</p>
                  <label>
                    {t("labelEd.sampleName")}
                    <input value={sample.name} onChange={(e) => setSample({ ...sample, name: e.target.value })} className={inputCls} />
                  </label>
                  <label>
                    {t("labelEd.sampleCode")}
                    <input value={sample.barcode} onChange={(e) => setSample({ ...sample, barcode: e.target.value })} className={inputCls} />
                  </label>
                  <label>
                    {t("labelEd.samplePhone")}
                    <input value={sample.phone} onChange={(e) => setSample({ ...sample, phone: e.target.value })} className={inputCls} />
                  </label>
                  <label>
                    {t("labelEd.sampleSerial")}
                    <input value={sample.serial_number} onChange={(e) => setSample({ ...sample, serial_number: e.target.value })} className={inputCls} />
                  </label>
                  <label className="col-span-2 flex items-center gap-2">
                    <input type="checkbox" checked={sample.customer_owned} onChange={(e) => setSample({ ...sample, customer_owned: e.target.checked })} />
                    {t("labelEd.sampleCustomer")}
                  </label>
                </div>
              </div>
            </div>

            {/* műveletek */}
            <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
              <label className="mr-2 text-sm">
                {t("labelEd.name")}
                <input value={name} onChange={(e) => { setName(e.target.value); setDirty(true); }} className="ml-2 w-56 rounded-lg border border-slate-300 px-2 py-1.5 text-sm" />
              </label>
              <button type="button" onClick={save} disabled={busy || !dirty} className={btnPrimary}>💾 {t("labelEd.save")}</button>
              <button type="button" onClick={saveAs} disabled={busy} className={btn}>📄 {t("labelEd.saveAs")}</button>
              {!selected.is_active && (
                <button type="button" onClick={activate} disabled={busy} className={btn}>✅ {t("labelEd.activate")}</button>
              )}
              {selected.builtin_key && (
                <button type="button" onClick={reset} disabled={busy} className={btn}>↩ {t("labelEd.reset")}</button>
              )}
              {!selected.builtin_key && !selected.is_active && (
                <button type="button" onClick={remove} disabled={busy} className={`${btn} text-rose-600`}>🗑 {t("labelEd.delete")}</button>
              )}
              <button type="button" onClick={testPrint} disabled={busy} className={btn}>🖨 {t("labelEd.testPrint")}</button>
              {dirty && <span className="text-xs text-amber-600">{t("labelEd.unsaved")}</span>}
            </div>

            {/* elrendezés */}
            <div className="space-y-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
              {locked ? (
                <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">{t("labelEd.lockedHint")}</p>
              ) : (
                <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4 lg:grid-cols-6">
                  <label>
                    {t("labelEd.width")}
                    <input type="number" step="1" min={20} max={200} value={draft.width_mm} onChange={(e) => patchLayout((l) => { l.width_mm = Number(e.target.value) || 70; })} className={numCls} />
                  </label>
                  <label>
                    {t("labelEd.height")}
                    <input type="number" step="1" min={10} max={200} value={draft.height_mm} onChange={(e) => patchLayout((l) => { l.height_mm = Number(e.target.value) || 40; })} className={numCls} />
                  </label>
                  <label className="flex items-end gap-2 pb-1.5">
                    <input type="checkbox" checked={draft.frame.show} onChange={(e) => patchLayout((l) => { l.frame.show = e.target.checked; })} />
                    {t("labelEd.frame")}
                  </label>
                  <label>
                    {t("labelEd.frameInset")}
                    <input type="number" step="0.1" value={draft.frame.inset_mm} onChange={(e) => patchLayout((l) => { l.frame.inset_mm = Number(e.target.value) || 0; })} className={numCls} />
                  </label>
                  <label>
                    {t("labelEd.frameRadius")}
                    <input type="number" step="0.5" value={draft.frame.radius_mm} onChange={(e) => patchLayout((l) => { l.frame.radius_mm = Number(e.target.value) || 0; })} className={numCls} />
                  </label>
                  <label>
                    {t("labelEd.frameLine")}
                    <input type="number" step="0.1" value={draft.frame.line_mm} onChange={(e) => patchLayout((l) => { l.frame.line_mm = Number(e.target.value) || 0.3; })} className={numCls} />
                  </label>
                </div>
              )}

              <p className="text-xs font-semibold uppercase text-slate-400">{t("labelEd.elements")}</p>
              <div className="space-y-2">
                {draft.elements.map((el, idx) => {
                  const open = openEl === el.id;
                  const title =
                    el.type === "qr" ? t("labelEd.elQr")
                    : el.source !== "custom" ? t(`labelEd.src.${el.source}`)
                    : el.text || el.label || el.id;
                  return (
                    <div key={el.id} className={`rounded-xl border ${el.show ? "border-slate-200" : "border-dashed border-slate-300 opacity-70"}`}>
                      <div className="flex flex-wrap items-center gap-2 px-3 py-2 text-sm">
                        <input
                          type="checkbox"
                          checked={el.show}
                          onChange={(e) => patchEl(el.id, { show: e.target.checked })}
                          title={t("labelEd.show")}
                        />
                        <button type="button" onClick={() => setOpenEl(open ? null : el.id)} className="flex-1 text-left font-medium">
                          {open ? "▾" : "▸"} {title}
                          <span className="ml-2 text-xs font-normal text-slate-400">
                            {t(`labelEd.type.${el.type}`)}
                            {el.owner_only ? ` · ${t("labelEd.ownerOnly")}` : ""}
                            {el.customer_only ? ` · ${t("labelEd.customerOnly")}` : ""}
                          </span>
                        </button>
                        {!locked && (
                          <>
                            <button type="button" disabled={idx === 0} onClick={() => patchLayout((l) => { [l.elements[idx - 1], l.elements[idx]] = [l.elements[idx], l.elements[idx - 1]]; })} className={btn} title={t("labelEd.up")}>↑</button>
                            <button type="button" disabled={idx === draft.elements.length - 1} onClick={() => patchLayout((l) => { [l.elements[idx + 1], l.elements[idx]] = [l.elements[idx], l.elements[idx + 1]]; })} className={btn} title={t("labelEd.down")}>↓</button>
                            <button type="button" onClick={() => patchLayout((l) => { l.elements.splice(idx, 1); })} className={`${btn} text-rose-600`} title={t("labelEd.removeEl")}>✕</button>
                          </>
                        )}
                      </div>
                      {open && (
                        <div className="grid grid-cols-2 gap-2 border-t border-slate-100 px-3 py-3 text-sm sm:grid-cols-3 lg:grid-cols-6">
                          {el.type !== "qr" && (
                            <>
                              {!locked && (
                                <label className="col-span-2">
                                  {t("labelEd.source")}
                                  <select value={el.source} onChange={(e) => patchEl(el.id, { source: e.target.value as Source })} className={inputCls}>
                                    {(["custom", "name", "barcode", "serial", "phone", "phone_or_serial", "partner"] as Source[]).map((s) => (
                                      <option key={s} value={s}>{t(`labelEd.src.${s}`)}</option>
                                    ))}
                                  </select>
                                </label>
                              )}
                              {(el.source === "custom" || el.type === "box") && (
                                <label className="col-span-2 lg:col-span-3">
                                  {t("labelEd.text")}
                                  <input value={el.text} onChange={(e) => patchEl(el.id, { text: e.target.value })} className={inputCls} />
                                </label>
                              )}
                              {el.type === "text" && (
                                <label className="col-span-2">
                                  {t("labelEd.label")}
                                  <input value={el.label} onChange={(e) => patchEl(el.id, { label: e.target.value })} className={inputCls} placeholder={t("labelEd.labelPh")} />
                                </label>
                              )}
                            </>
                          )}
                          {!locked && (
                            <>
                              <label>
                                X (mm)
                                <input type="number" step="0.5" value={el.x} onChange={(e) => patchEl(el.id, { x: Number(e.target.value) || 0 })} className={numCls} />
                              </label>
                              <label>
                                Y (mm)
                                <input type="number" step="0.5" value={el.y} onChange={(e) => patchEl(el.id, { y: Number(e.target.value) || 0 })} className={numCls} />
                              </label>
                              {el.type === "qr" ? (
                                <label>
                                  {t("labelEd.qrSize")}
                                  <input type="number" step="0.5" min={5} value={el.size ?? 22} onChange={(e) => patchEl(el.id, { size: Number(e.target.value) || 22 })} className={numCls} />
                                </label>
                              ) : (
                                <>
                                  <label>
                                    {el.type === "box" ? t("labelEd.boxW") : t("labelEd.maxW")}
                                    <input type="number" step="0.5" value={el.w ?? ""} onChange={(e) => patchEl(el.id, { w: num(e.target.value) })} className={numCls} />
                                  </label>
                                  {el.type === "box" && (
                                    <label>
                                      {t("labelEd.boxH")}
                                      <input type="number" step="0.5" value={el.h ?? ""} onChange={(e) => patchEl(el.id, { h: num(e.target.value) })} className={numCls} />
                                    </label>
                                  )}
                                  <label>
                                    {t("labelEd.fontPt")}
                                    <input type="number" step="0.5" min={4} value={el.size_pt} onChange={(e) => patchEl(el.id, { size_pt: Number(e.target.value) || 10 })} className={numCls} />
                                  </label>
                                  <label>
                                    {t("labelEd.minFontPt")}
                                    <input type="number" step="0.5" min={3} value={el.min_size_pt} onChange={(e) => patchEl(el.id, { min_size_pt: Number(e.target.value) || 6 })} className={numCls} />
                                  </label>
                                  <label className="flex items-end gap-2 pb-1.5">
                                    <input type="checkbox" checked={el.bold} onChange={(e) => patchEl(el.id, { bold: e.target.checked })} />
                                    {t("labelEd.bold")}
                                  </label>
                                  <label>
                                    {t("labelEd.align")}
                                    <select value={el.align} onChange={(e) => patchEl(el.id, { align: e.target.value as "left" | "center" })} className={inputCls}>
                                      <option value="left">{t("labelEd.alignLeft")}</option>
                                      <option value="center">{t("labelEd.alignCenter")}</option>
                                    </select>
                                  </label>
                                </>
                              )}
                              {el.type === "box" && (
                                <>
                                  <label className="flex items-end gap-2 pb-1.5">
                                    <input type="checkbox" checked={el.inverse} onChange={(e) => patchEl(el.id, { inverse: e.target.checked })} />
                                    {t("labelEd.inverse")}
                                  </label>
                                  <label className="flex items-end gap-2 pb-1.5">
                                    <input type="checkbox" checked={el.border} onChange={(e) => patchEl(el.id, { border: e.target.checked })} />
                                    {t("labelEd.border")}
                                  </label>
                                  <label>
                                    {t("labelEd.radius")}
                                    <input type="number" step="0.5" min={0} value={el.radius} onChange={(e) => patchEl(el.id, { radius: Number(e.target.value) || 0 })} className={numCls} />
                                  </label>
                                </>
                              )}
                              <label>
                                {t("labelEd.yAlt")}
                                <input type="number" step="0.5" value={el.y_alt ?? ""} onChange={(e) => patchEl(el.id, { y_alt: num(e.target.value) })} className={numCls} placeholder="—" />
                              </label>
                              <label className="flex items-end gap-2 pb-1.5">
                                <input type="checkbox" checked={el.owner_only} onChange={(e) => patchEl(el.id, { owner_only: e.target.checked, customer_only: e.target.checked ? false : el.customer_only })} />
                                {t("labelEd.ownerOnly")}
                              </label>
                              <label className="flex items-end gap-2 pb-1.5">
                                <input type="checkbox" checked={el.customer_only} onChange={(e) => patchEl(el.id, { customer_only: e.target.checked, owner_only: e.target.checked ? false : el.owner_only })} />
                                {t("labelEd.customerOnly")}
                              </label>
                            </>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
              {!locked && (
                <div className="flex flex-wrap gap-2">
                  {(["text", "box", "qr"] as ElType[]).map((ty) => (
                    <button
                      key={ty}
                      type="button"
                      onClick={() => {
                        const n = draft.elements.length + 1;
                        patchLayout((l) => { l.elements.push(newElement(ty, n)); });
                        setOpenEl(`${ty}${n}`);
                      }}
                      className={btn}
                    >
                      + {t(`labelEd.add.${ty}`)}
                    </button>
                  ))}
                </div>
              )}
              <p className="text-xs text-slate-400">{t("labelEd.elementsHint")}</p>
            </div>
          </div>
        )}
      </div>
    </AppShell>
  );
}
