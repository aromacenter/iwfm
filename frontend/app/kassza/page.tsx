"use client";

/** Kassza: minden dolgozónak saját készpénz-kasszája van — ide folyik be a
 * készpénzes elszámolás-bevétel, itt rögzíti a költségeit (összeg,
 * megnevezés, beszállító, bizonylatszám). A manager/admin (invoicing jog)
 * betétet/kivétet rögzíthet bármely kasszába, és látja a központi
 * összesítést dolgozónként + cégenként (készpénz jól elhatárolva). */

import { useCallback, useEffect, useState } from "react";
import AppShell from "@/components/AppShell";
import SuggestInput from "@/components/SuggestInput";
import { api, errorMessage } from "@/lib/api";
import { COMPANY_SHORT } from "@/lib/companies";
import { useT } from "@/lib/i18n";
import { useUI } from "@/lib/ui";

interface CashEntry {
  id: string;
  expense_date: string;
  amount_gross: number;
  entry_type: "expense" | "deposit" | "withdrawal" | "adjustment";
  note: string | null;
  supplier: string | null;
  receipt_no: string | null;
  created_by_name: string | null;
}

interface ContractorLedger {
  fee_total: number;
  costs: number;
  payouts: number;
  balance: number;
  worksheets: number;
}

interface Register {
  user_id: string;
  user_name: string | null;
  cash_revenue: number;
  deposits: number;
  withdrawals: number;
  expenses: number;
  adjustments?: number;  // 209. kör: előjeles egyenleg-korrekciók
  transfers_in: number;
  transfers_out: number;
  balance: number;
  contractor: ContractorLedger | null;
  entries: CashEntry[];
  movements?: CashMovement[];
}

interface CashMovement {
  id: string;
  date: string;
  kind: "revenue" | "deposit" | "withdrawal" | "expense" | "adjustment" | "transfer_in" | "transfer_out";
  amount: number;
  label: string | null;
}

const MOVE_CHIP: Record<string, string> = {
  revenue: "bg-sky-100 text-sky-800",
  deposit: "bg-emerald-100 text-emerald-800",
  withdrawal: "bg-amber-100 text-amber-800",
  expense: "bg-rose-100 text-rose-800",
  adjustment: "bg-sky-100 text-sky-800",
  transfer_in: "bg-indigo-100 text-indigo-800",
  transfer_out: "bg-slate-200 text-slate-700",
};
const MOVE_PLUS = new Set(["revenue", "deposit", "transfer_in"]);
// 209. kör: a korrekció előjeles — a kind nem dönt, az összeg előjele igen
function signedFt(amount: number): string {
  return `${amount < 0 ? "−" : "+"}${Math.round(Math.abs(amount)).toLocaleString("hu-HU")} Ft`;
}

interface Transfer {
  id: string;
  from_user_id: string;
  from_name: string | null;
  to_user_id: string;
  to_name: string | null;
  amount: number;
  note: string | null;
  status: "pending" | "accepted" | "declined";
  created_at: string;
}

interface Overview {
  registers: Register[];
  total_balance: number;
  by_company: Record<string, { cash: number; other: number; count: number }>;
  by_payment: Record<string, { gross: number; count: number }>;
}

const ENTRY_CHIP: Record<string, string> = {
  expense: "bg-rose-100 text-rose-800",
  deposit: "bg-emerald-100 text-emerald-800",
  withdrawal: "bg-amber-100 text-amber-800",
  adjustment: "bg-sky-100 text-sky-800",
};

export default function KasszaPage() {
  const { t, lang } = useT();
  const { toast } = useUI();
  const ft = (n: number) => `${n.toLocaleString(lang === "hu" ? "hu-HU" : "en-GB")} Ft`;

  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  // Gyors-szűrők: teljes idő (alap) / nap / hét / hónap / év / egyedi —
  // a "teljes idő" a 2026-10-12-i kassza-újraindítástól értendő (30ea42b2).
  const [period, setPeriod] = useState<"all" | "day" | "week" | "month" | "year" | "custom">("all");
  // Admin-archívum: az újraindítás ELŐTTI tételek (csak megtekintés)
  const [archiveMode, setArchiveMode] = useState(false);
  const [mine, setMine] = useState<Register | null>(null);
  const [meId, setMeId] = useState<string>("");
  const [meRole, setMeRole] = useState<string | null>(null);
  // Központi címzettek a "Pénz leadása" gombhoz (admin + manager lista)
  const [centralTargets, setCentralTargets] = useState<{ user_id: string; name: string; role: string }[]>([]);
  const [transfers, setTransfers] = useState<Transfer[]>([]);
  const [agents, setAgents] = useState<{ user_id: string | null; name: string }[]>([]);
  const [transferForm, setTransferForm] = useState<{ to: string; amount: string; note: string } | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [drillUser, setDrillUser] = useState<string>("");
  const [drill, setDrill] = useState<Register | null>(null);

  // Tétel-űrlap: saját költség, vagy (managerként) betét/kivét másnak
  const [form, setForm] = useState<{
    entry_type: "expense" | "deposit" | "withdrawal" | "adjustment";
    amount: string; note: string; supplier: string; receipt_no: string;
    user_id: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  // Beszállító-javaslatok a korábbi költésekből (szabad szavas marad)
  const [suppliers, setSuppliers] = useState<string[]>([]);
  useEffect(() => {
    api.get<string[]>("/api/stats/cash/suppliers").then(setSuppliers).catch(() => {});
  }, []);

  const params = useCallback(() => {
    const p = new URLSearchParams();
    if (archiveMode) {
      // Az archívum a teljes régi időszak — a gyors-szűrők itt nem élnek.
      p.set("archive", "true");
      return p;
    }
    const now = new Date();
    const iso = (d: Date) =>
      `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (period === "day") p.set("date_from", iso(now));
    else if (period === "week") {
      // Hétfőtől máig (hu: a hét hétfőn indul)
      const monday = new Date(now);
      monday.setDate(now.getDate() - ((now.getDay() + 6) % 7));
      p.set("date_from", iso(monday));
    }
    else if (period === "year") p.set("date_from", `${now.getFullYear()}-01-01`);
    else if (period === "month") p.set("date_from", iso(new Date(now.getFullYear(), now.getMonth(), 1)));
    else if (period === "custom") {
      if (dateFrom) p.set("date_from", dateFrom);
      if (dateTo) p.set("date_to", dateTo);
    }
    return p;
  }, [period, dateFrom, dateTo, archiveMode]);

  const load = useCallback(() => {
    api.get<Register>(`/api/stats/cash/me?${params()}`).then(setMine).catch(() => {});
    api.get<Transfer[]>("/api/stats/cash/transfers").then(setTransfers).catch(() => {});
    api.get<{ user_id: string | null; name: string }[]>("/api/settlements/agents")
      .then((rows) => setAgents(rows.filter((a) => a.user_id)))
      .catch(() => {});
    api.get<{ id: string; role?: string }>("/api/auth/me").then((m) => { setMeId(m.id); setMeRole(m.role ?? null); }).catch(() => {});
    api.get<{ user_id: string; name: string; role: string }[]>("/api/stats/cash/central-recipients").then(setCentralTargets).catch(() => {});
  }, [params]);
  useEffect(load, [load]);
  // Központi áttekintés + betét/kivét CSAK admin és manager (5870270b, e16fec86) —
  // a képviselő a saját kasszáját látja és költséget rögzít.
  const isMgr = meRole === "admin" || meRole === "manager";
  useEffect(() => {
    if (!isMgr) return;
    api.get<Overview>(`/api/stats/cash/overview?${params()}`).then(setOverview).catch(() => {});
  }, [isMgr, params]);

  useEffect(() => {
    if (!drillUser) { setDrill(null); return; }
    const p = params();
    p.set("user_id", drillUser);
    api.get<Overview>(`/api/stats/cash/overview?${p}`)
      .then((o) => setDrill(o.registers[0] ?? null))
      .catch(() => {});
  }, [drillUser, params]);

  async function sendTransfer(e: React.FormEvent) {
    e.preventDefault();
    if (!transferForm) return;
    setBusy(true);
    try {
      await api.post("/api/stats/cash/transfer", {
        to_user_id: transferForm.to,
        amount: Number(transferForm.amount),
        note: transferForm.note || null,
      });
      toast(t("cash.transferSent"), "success");
      setTransferForm(null);
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  async function decideTransfer(tr: Transfer, accept: boolean) {
    try {
      await api.post(`/api/stats/cash/transfers/${tr.id}/decide?accept=${accept}`, {});
      toast(t(accept ? "cash.transferAccepted" : "cash.transferDeclined"), "success");
      load();
    } catch (err) {
      toast(errorMessage(err), "error");
    }
  }

  async function saveEntry(e: React.FormEvent) {
    e.preventDefault();
    if (!form) return;
    setBusy(true);
    try {
      await api.post("/api/settlements/expenses", {
        amount_gross: Number(form.amount),
        note: form.note || null,
        supplier: form.supplier || null,
        receipt_no: form.receipt_no || null,
        entry_type: form.entry_type,
        user_id: form.user_id || null,
      });
      toast(t("cash.entrySaved"), "success");
      setForm(null);
      load();
      if (drillUser) setDrillUser((u) => u); // frissítés
    } catch (err) {
      toast(errorMessage(err), "error");
    } finally {
      setBusy(false);
    }
  }

  function registerCard(r: Register, title: string) {
    return (
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">💰 {title}</h2>
          <span className={`rounded-lg px-3 py-1 text-lg font-bold ${r.balance >= 0 ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"}`}>
            {ft(r.balance)}
          </span>
        </div>
        <div className="mb-3 grid grid-cols-2 gap-2 text-sm sm:grid-cols-3 lg:grid-cols-7">
          <div className="rounded-xl bg-slate-50 px-3 py-2">
            <p className="text-xs text-slate-500">{t("cash.revenue")}</p>
            <p className="font-semibold">{ft(r.cash_revenue)}</p>
          </div>
          <div className="rounded-xl bg-emerald-50 px-3 py-2">
            <p className="text-xs text-emerald-700">{t("cash.deposits")}</p>
            <p className="font-semibold text-emerald-800">+{ft(r.deposits)}</p>
          </div>
          <div className="rounded-xl bg-amber-50 px-3 py-2">
            <p className="text-xs text-amber-700">{t("cash.withdrawals")}</p>
            <p className="font-semibold text-amber-800">−{ft(r.withdrawals)}</p>
          </div>
          <div className="rounded-xl bg-rose-50 px-3 py-2">
            <p className="text-xs text-rose-700">{t("cash.expenses")}</p>
            <p className="font-semibold text-rose-800">−{ft(r.expenses)}</p>
          </div>
          <div className="rounded-xl bg-sky-50 px-3 py-2" title={t("cash.adjustmentHint")}>
            <p className="text-xs text-sky-700">{t("cash.adjustments")}</p>
            <p className="font-semibold text-sky-800">{signedFt(r.adjustments ?? 0)}</p>
          </div>
          <div className="rounded-xl bg-indigo-50 px-3 py-2">
            <p className="text-xs text-indigo-700">{t("cash.transfersIn")}</p>
            <p className="font-semibold text-indigo-800">+{ft(r.transfers_in)}</p>
          </div>
          <div className="rounded-xl bg-slate-50 px-3 py-2">
            <p className="text-xs text-slate-500">{t("cash.transfersOut")}</p>
            <p className="font-semibold text-slate-700">−{ft(r.transfers_out)}</p>
          </div>
        </div>
        {r.contractor && (
          <div className="mb-3 rounded-2xl border border-orange-200 bg-orange-50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm font-semibold text-orange-900">🔧 {t("cash.contractorTitle")}</p>
              <span className={`rounded-lg px-2.5 py-0.5 font-bold ${r.contractor.balance > 0 ? "bg-emerald-100 text-emerald-800" : r.contractor.balance < 0 ? "bg-rose-100 text-rose-800" : "bg-slate-100 text-slate-600"}`}>
                {ft(r.contractor.balance)}
              </span>
            </div>
            <p className="mb-2 text-xs text-orange-800">{t("cash.contractorHint")}</p>
            <div className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
              <div className="rounded-xl bg-orange-100 px-3 py-2">
                <p className="text-xs text-slate-500">{t("cash.contractorFees", { n: r.contractor.worksheets })}</p>
                <p className="font-semibold">{ft(r.contractor.fee_total)}</p>
              </div>
              <div className="rounded-xl bg-orange-100 px-3 py-2">
                <p className="text-xs text-slate-500">{t("svcHo.costsCol")}</p>
                <p className="font-semibold text-orange-800">+{ft(r.contractor.costs)}</p>
              </div>
              <div className="rounded-xl bg-orange-100 px-3 py-2">
                <p className="text-xs text-slate-500">{t("svcHo.payoutsCol")}</p>
                <p className="font-semibold text-emerald-800">−{ft(r.contractor.payouts)}</p>
              </div>
              <div className="rounded-xl bg-orange-100 px-3 py-2">
                <p className="text-xs text-slate-500">{t("svcHo.balance")}</p>
                <p className="font-semibold">{ft(r.contractor.balance)}</p>
              </div>
            </div>
          </div>
        )}
        {/* Az időszak ÖSSZES mozgása (dbd12c93): bevétel, betét/kivét/költség, átadások */}
        {(r.movements?.length ?? 0) > 0 && (
          <div className="mb-3">
            <p className="mb-1 text-xs font-semibold uppercase tracking-wide text-slate-400">{t("cash.movementsTitle")}</p>
            <div className="max-h-96 overflow-auto rounded-xl border border-slate-200">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-white">
                  <tr className="text-left text-xs uppercase text-slate-500">
                    <th className="px-2 py-1.5">{t("cash.date")}</th>
                    <th className="px-2 py-1.5">{t("cash.type")}</th>
                    <th className="px-2 py-1.5 text-right">{t("cash.amount")}</th>
                    <th className="px-2 py-1.5">{t("cash.details")}</th>
                  </tr>
                </thead>
                <tbody>
                  {r.movements!.map((m) => (
                    <tr key={`${m.kind}-${m.id}`} className="border-t border-slate-100">
                      <td className="px-2 py-1.5 whitespace-nowrap text-xs">{m.date.slice(0, 16).replace("T", " ")}</td>
                      <td className="px-2 py-1.5">
                        <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${MOVE_CHIP[m.kind] ?? ""}`}>{t(`cash.kinds.${m.kind}`)}</span>
                      </td>
                      <td className={`px-2 py-1.5 text-right font-medium tabular-nums ${(m.kind === "adjustment" ? m.amount >= 0 : MOVE_PLUS.has(m.kind)) ? "text-emerald-700" : "text-rose-700"}`}>
                        {m.kind === "adjustment" ? signedFt(m.amount) : `${MOVE_PLUS.has(m.kind) ? "+" : "−"}${ft(m.amount)}`}
                      </td>
                      <td className="px-2 py-1.5 text-xs text-slate-500">{m.label ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
        {r.entries.length > 0 && !(r.movements?.length) && (
          <div className="max-h-80 overflow-y-auto">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase text-slate-500">
                    <th className="py-1.5 pr-2">{t("cash.date")}</th>
                    <th className="py-1.5 pr-2">{t("cash.type")}</th>
                    <th className="py-1.5 pr-2 text-right">{t("cash.amount")}</th>
                    <th className="py-1.5 pr-2">{t("cash.details")}</th>
                  </tr>
                </thead>
                <tbody>
                  {r.entries.map((e) => (
                    <tr key={e.id} className="border-t border-slate-100">
                      <td className="py-1.5 pr-2 whitespace-nowrap">{e.expense_date}</td>
                      <td className="py-1.5 pr-2">
                        <span className={`rounded px-1.5 py-0.5 text-xs font-medium ${ENTRY_CHIP[e.entry_type]}`}>
                          {t(`cash.types.${e.entry_type}`)}
                        </span>
                      </td>
                      <td className={`py-1.5 pr-2 text-right font-medium tabular-nums ${(e.entry_type === "deposit" || (e.entry_type === "adjustment" && e.amount_gross >= 0)) ? "text-emerald-700" : "text-rose-700"}`}>
                        {e.entry_type === "adjustment" ? signedFt(e.amount_gross) : `${e.entry_type === "deposit" ? "+" : "−"}${ft(e.amount_gross)}`}
                      </td>
                      <td className="py-1.5 pr-2 text-xs text-slate-500">
                        {[e.note, e.supplier, e.receipt_no && `#${e.receipt_no}`, e.created_by_name && `(${e.created_by_name})`]
                          .filter(Boolean)
                          .join(" · ")}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <AppShell>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-bold">💰 {t("cash.title")}</h1>
        <div className="flex flex-wrap gap-1.5">
          {([["all", t("cash.periodAll")], ["day", t("cash.periodDay")], ["week", t("cash.periodWeek")], ["month", t("stats.month")], ["year", t("stats.year")], ["custom", t("stats.custom")]] as const).map(([key, label]) => (
            <button
              key={key}
              onClick={() => { setPeriod(key); setArchiveMode(false); }}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition ${
                period === key && !archiveMode ? "bg-indigo-600 text-white" : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"
              }`}
            >
              {label}
            </button>
          ))}
          {meRole === "admin" && (
            <button
              onClick={() => setArchiveMode((a) => !a)}
              title={t("cash.archiveHint")}
              className={`rounded-full px-3 py-1.5 text-xs font-medium transition ${
                archiveMode ? "bg-slate-700 text-white" : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-50"
              }`}
            >
              📦 {t("cash.archiveBtn")}
            </button>
          )}
        </div>
        {period === "custom" && (
          <>
            <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm" />
            <span className="text-slate-400">–</span>
            <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="rounded-lg border border-slate-300 px-3 py-2 text-sm" />
          </>
        )}
        <button
          onClick={() => setTransferForm({ to: "", amount: "", note: "" })}
          className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
        >
          🤝 {t("cash.transferBtn")}
        </button>
        {centralTargets.length > 0 && meRole !== "admin" && (
          <button
            onClick={() =>
              setTransferForm({
                to: centralTargets[0].user_id,
                amount: "",
                note: t("cash.handInNote"),
              })
            }
            title={t("cash.handInHint")}
            className="rounded-lg bg-emerald-700 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-800"
          >
            💰 {t("cash.handInBtn")}
          </button>
        )}
        <button
          onClick={() => setForm({ entry_type: "expense", amount: "", note: "", supplier: "", receipt_no: "", user_id: "" })}
          className="rounded-lg bg-rose-600 px-4 py-2 text-sm font-medium text-white hover:bg-rose-700"
        >
          − {t("cash.addExpense")}
        </button>
        {isMgr && (
          <>
            <button
              onClick={() => setForm({ entry_type: "deposit", amount: "", note: "", supplier: "", receipt_no: "", user_id: "" })}
              className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700"
            >
              + {t("cash.addDeposit")}
            </button>
            <button
              onClick={() => setForm({ entry_type: "withdrawal", amount: "", note: "", supplier: "", receipt_no: "", user_id: "" })}
              className="rounded-lg bg-amber-600 px-4 py-2 text-sm font-medium text-white hover:bg-amber-700"
            >
              − {t("cash.addWithdrawal")}
            </button>
            {meRole === "admin" && (
              <button
                onClick={() => setForm({ entry_type: "adjustment", amount: "", note: "", supplier: "", receipt_no: "", user_id: "" })}
                title={t("cash.adjustmentHint")}
                className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-700"
              >
                ± {t("cash.addAdjustment")}
              </button>
            )}
          </>
        )}
      </div>

      <div className="space-y-4">
        {/* Rám váró pénz-átadások: elfogadásig függőben */}
        {transfers.filter((tr) => tr.status === "pending" && tr.to_user_id === meId).map((tr) => (
          <div key={tr.id} className="flex flex-wrap items-center gap-3 rounded-2xl border border-indigo-300 bg-indigo-50 px-4 py-3">
            <span className="text-sm text-indigo-900">
              🤝 <b>{tr.from_name ?? "?"}</b> {t("cash.transferIncoming", { amount: Math.round(tr.amount).toLocaleString("hu-HU") })}
              {tr.note && <span className="text-indigo-700"> — {tr.note}</span>}
            </span>
            <button onClick={() => void decideTransfer(tr, true)} className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700">
              ✔ {t("cash.transferAccept")}
            </button>
            <button onClick={() => void decideTransfer(tr, false)} className="rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-700">
              ✕ {t("cash.transferDecline")}
            </button>
          </div>
        ))}
        {transfers.filter((tr) => tr.status === "pending" && tr.from_user_id === meId).map((tr) => (
          <p key={tr.id} className="rounded-2xl border border-slate-200 bg-white px-4 py-2 text-sm text-slate-500">
            ⏳ {t("cash.transferPendingOut", { name: tr.to_name ?? "?", amount: Math.round(tr.amount).toLocaleString("hu-HU") })}
          </p>
        ))}
        {meRole === "admin" && !archiveMode && (
          <p className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600">
            ℹ️ {t("cash.adminSinkHint")}
          </p>
        )}
        {archiveMode && (
          <p className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900">
            📦 {t("cash.archiveBanner")}
          </p>
        )}
        {mine && registerCard(mine, archiveMode ? t("cash.myRegisterArchive") : t("cash.myRegister"))}

        {isMgr && overview && (
          <div className="rounded-2xl border border-indigo-200 bg-white p-5 shadow-sm">
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-semibold">🏦 {t("cash.central")}</h2>
              <span className="rounded-lg bg-indigo-50 px-3 py-1 text-lg font-bold text-indigo-700">
                {ft(overview.total_balance)}
              </span>
            </div>
            <div className="mb-3 flex flex-wrap gap-2 text-sm">
              {Object.entries(overview.by_company).map(([c, v]) => (
                <span key={c} className="rounded-xl bg-slate-50 px-3 py-2">
                  <b>{c === "none" ? "—" : COMPANY_SHORT[c as "xp" | "pc"]}</b>:{" "}
                  💵 {ft(v.cash)} <span className="text-slate-400">·</span>{" "}
                  <span className="text-slate-500">{t("cash.otherPayments")}: {ft(v.other)}</span>
                </span>
              ))}
            </div>
            {/* 209. kör (92a220f8): telefonon kártyák — az egyenleg ne csússzon ki a képernyőről */}
            <div className="space-y-2 md:hidden">
              {overview.registers.map((r) => (
                <div key={r.user_id} className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2">
                  <div className="flex items-center justify-between gap-2">
                    <button onClick={() => setDrillUser(drillUser === r.user_id ? "" : r.user_id)} className="font-medium text-indigo-700 hover:underline">
                      {r.user_name ?? r.user_id.slice(0, 8)}
                    </button>
                    <span className={`rounded-lg px-2 py-0.5 text-base font-bold tabular-nums ${r.balance >= 0 ? "bg-emerald-50 text-emerald-700" : "bg-rose-50 text-rose-700"}`}>
                      {ft(r.balance)}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-500">
                    {t("cash.revenue")} {ft(r.cash_revenue)} · {t("cash.deposits")} +{ft(r.deposits)} · {t("cash.withdrawals")} −{ft(r.withdrawals)} · {t("cash.expenses")} −{ft(r.expenses)}
                    {(r.adjustments ?? 0) !== 0 && <> · {t("cash.adjustments")} {signedFt(r.adjustments ?? 0)}</>}
                  </p>
                </div>
              ))}
            </div>
            <div className="hidden overflow-x-auto md:block">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs uppercase text-slate-500">
                    <th className="py-1.5 pr-2">{t("cash.worker")}</th>
                    <th className="py-1.5 pr-2 text-right">{t("cash.revenue")}</th>
                    <th className="py-1.5 pr-2 text-right">{t("cash.deposits")}</th>
                    <th className="py-1.5 pr-2 text-right">{t("cash.withdrawals")}</th>
                    <th className="py-1.5 pr-2 text-right">{t("cash.expenses")}</th>
                    <th className="py-1.5 pr-2 text-right" title={t("cash.adjustmentHint")}>{t("cash.adjustments")}</th>
                    <th className="py-1.5 pr-2 text-right">{t("cash.balance")}</th>
                  </tr>
                </thead>
                <tbody>
                  {overview.registers.map((r) => (
                    <tr key={r.user_id} className="border-t border-slate-100">
                      <td className="py-1.5 pr-2">
                        <button
                          onClick={() => setDrillUser(drillUser === r.user_id ? "" : r.user_id)}
                          className="font-medium text-indigo-700 hover:underline"
                        >
                          {r.user_name ?? r.user_id.slice(0, 8)}
                        </button>
                      </td>
                      <td className="py-1.5 pr-2 text-right tabular-nums">{ft(r.cash_revenue)}</td>
                      <td className="py-1.5 pr-2 text-right tabular-nums text-emerald-700">+{ft(r.deposits)}</td>
                      <td className="py-1.5 pr-2 text-right tabular-nums text-amber-700">−{ft(r.withdrawals)}</td>
                      <td className="py-1.5 pr-2 text-right tabular-nums text-rose-700">−{ft(r.expenses)}</td>
                      <td className="py-1.5 pr-2 text-right tabular-nums text-sky-700">{(r.adjustments ?? 0) !== 0 ? signedFt(r.adjustments ?? 0) : "—"}</td>
                      <td className={`py-1.5 pr-2 text-right font-semibold tabular-nums ${r.balance >= 0 ? "text-emerald-700" : "text-rose-700"}`}>
                        {ft(r.balance)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {drill && registerCard(drill, `${drill.user_name ?? "?"} — ${t("cash.title")}`)}
      </div>

      {transferForm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={sendTransfer} className="relative w-full max-w-sm space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setTransferForm(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">🤝 {t("cash.transferTitle")}</h2>
            <p className="text-xs text-slate-500">{t("cash.transferHint")}</p>
            <label className="block text-sm">
              {t("cash.transferTo")} *
              <select
                required
                value={transferForm.to}
                onChange={(e) => setTransferForm({ ...transferForm, to: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"
              >
                <option value="">{t("tasks.choose")}</option>
                {/* Címzettek (2817884b): az elszámolók ÉS a központi címzettek (manager,
                    képviselők) együtt, saját magam nélkül — így az is választható, aki még
                    nem számolt el. Admin csak a „Pénz átadása” gombbal (előválasztva). */}
                {(() => {
                  const seen = new Set<string>();
                  const opts: { id: string; name: string }[] = [];
                  for (const a of agents) {
                    if (!a.user_id || a.user_id === meId || seen.has(a.user_id)) continue;
                    const isAdmin = centralTargets.some((c) => c.user_id === a.user_id && c.role === "admin");
                    if (isAdmin && a.user_id !== transferForm.to) continue;
                    seen.add(a.user_id); opts.push({ id: a.user_id, name: a.name });
                  }
                  for (const c of centralTargets) {
                    if (c.user_id === meId || seen.has(c.user_id)) continue;
                    if (c.role === "admin" && c.user_id !== transferForm.to) continue;
                    seen.add(c.user_id); opts.push({ id: c.user_id, name: c.name });
                  }
                  return opts.map((o) => <option key={o.id} value={o.id}>{o.name}</option>);
                })()}
              </select>
            </label>
            <label className="block text-sm">
              {t("cash.amount")} (Ft) *
              <input required type="number" min={1} value={transferForm.amount} onChange={(e) => setTransferForm({ ...transferForm, amount: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <label className="block text-sm">
              {t("cash.note")}
              <input value={transferForm.note} onChange={(e) => setTransferForm({ ...transferForm, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setTransferForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
                {busy ? t("common.saving") : t("cash.transferSend")}
              </button>
            </div>
          </form>
        </div>
      )}

      {form && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <form onSubmit={saveEntry} className="relative w-full max-w-sm space-y-3 rounded-2xl bg-white p-6 shadow-xl">
            {/* ✕ bezárás — a mellé-kattintás szándékosan NEM zár (user-kérés) */}
            <button type="button" onClick={() => setForm(null)} aria-label="Bezárás" className="absolute right-2.5 top-2.5 z-10 rounded-lg px-2 py-0.5 text-lg leading-none text-slate-400 hover:bg-slate-100 hover:text-slate-700">✕</button>
            <h2 className="text-lg font-semibold">
              {t(`cash.formTitles.${form.entry_type}`)}
            </h2>
            {isMgr && form.entry_type !== "expense" && overview && (
              <label className="block text-sm">
                {t("cash.worker")}
                <select
                  required
                  value={form.user_id}
                  onChange={(e) => setForm({ ...form, user_id: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2"
                >
                  <option value="">{t("tasks.choose")}</option>
                  {overview.registers.map((r) => (
                    <option key={r.user_id} value={r.user_id}>{r.user_name ?? r.user_id.slice(0, 8)}</option>
                  ))}
                </select>
              </label>
            )}
            <label className="block text-sm">
              {t("cash.amount")} (Ft) *
              <input required type="number" min={form.entry_type === "adjustment" ? undefined : 1} value={form.amount} onChange={(e) => setForm({ ...form, amount: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
              {form.entry_type === "adjustment" && <span className="mt-0.5 block text-xs text-slate-500">{t("cash.adjustmentHint")}</span>}
            </label>
            <label className="block text-sm">
              {t("cash.note")} *
              <input required value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
            </label>
            {form.entry_type === "expense" && (
              <>
                <label className="block text-sm">
                  {t("cash.supplier")}
                  <SuggestInput
                    value={form.supplier}
                    onChange={(v) => setForm({ ...form, supplier: v })}
                    options={suppliers}
                  />
                </label>
                <label className="block text-sm">
                  {t("cash.receiptNo")}
                  <input value={form.receipt_no} onChange={(e) => setForm({ ...form, receipt_no: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2" />
                </label>
              </>
            )}
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setForm(null)} className="rounded-lg border border-slate-300 px-4 py-2 text-sm hover:bg-slate-100">{t("common.cancel")}</button>
              <button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700 disabled:opacity-50">
                {busy ? t("common.saving") : t("common.save")}
              </button>
            </div>
          </form>
        </div>
      )}
    </AppShell>
  );
}
