import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Download,
  MessageSquare,
  Play,
  Plus,
  RefreshCw,
  Send,
  Sparkles,
  Upload,
} from "lucide-react";
import { api } from "./api";

const SAMPLE_CSV = [
  "ruc,phone,company_name",
  "20100000001,987654321,Comercial Andina SAC",
  "20100000002,+51 987 654 322,Inversiones Pacífico EIRL",
  "20100000003,51-987-654-323,Logística Sur SRL",
  "20100000004,(51) 987 654 324,Textiles Lima SA",
  "20100000005,0051987654325,Agroindustrias Norte SAC",
  "20100000006,912345678,Consultora Central EIRL",
  "20100000007,+51 912 345 679,Servicios Tech Perú SAC",
  "20100000008,998877665,Distribuidora Sol SA",
  "20100000009,51999888000,Empresa Sin LID SAC",
  "20100000010,12345,Teléfono Inválido SRL",
  ",987654329,Sin RUC SA",
].join("\n");

const STATE_BADGES = {
  ACTIVE: "bg-emerald-100 text-emerald-800 border-emerald-200",
  RESTRICTED: "bg-amber-100 text-amber-800 border-amber-200",
  RETIRED: "bg-rose-100 text-rose-800 border-rose-200",
};

function formatDateTime(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("es-PE", {
      timeZone: "America/Lima",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [healthError, setHealthError] = useState(false);

  const [lines, setLines] = useState([]);
  const [campaigns, setCampaigns] = useState([]);
  const [selectedCampaignId, setSelectedCampaignId] = useState("");
  const [metrics, setMetrics] = useState(null);

  const [newName, setNewName] = useState("");
  const [newText, setNewText] = useState("");
  const [creating, setCreating] = useState(false);

  const [csvFile, setCsvFile] = useState(null);
  const [importResult, setImportResult] = useState(null);
  const [showDiscarded, setShowDiscarded] = useState(false);
  const [importing, setImporting] = useState(false);

  const [dispatching, setDispatching] = useState(false);
  const [dispatchSummary, setDispatchSummary] = useState(null);

  const [simPhone, setSimPhone] = useState("51987654321");
  const [simLine, setSimLine] = useState("Linea-01");
  const [simBody, setSimBody] = useState("");
  const [simResult, setSimResult] = useState(null);
  const [simSending, setSimSending] = useState(false);

  const [errorMsg, setErrorMsg] = useState("");

  const loadBaseData = useCallback(async () => {
    try {
      const h = await api.getHealth();
      setHealth(h);
      setHealthError(false);
    } catch {
      setHealthError(true);
    }

    try {
      const [linesRes, campsRes] = await Promise.all([
        api.getLines(),
        api.getCampaigns(),
      ]);
      const fetchedLines = linesRes.lines || [];
      setLines(fetchedLines);
      if (fetchedLines.length > 0 && !fetchedLines.some((l) => l.name === simLine)) {
        setSimLine(fetchedLines[0].name);
      }
      const fetchedCampaigns = campsRes.campaigns || [];
      setCampaigns(fetchedCampaigns);
      setSelectedCampaignId((prev) =>
        prev || (fetchedCampaigns[0] ? String(fetchedCampaigns[0].id) : "")
      );
    } catch (err) {
      setErrorMsg(err.message);
    }
  }, [simLine]);

  const loadMetrics = useCallback(async (campaignId) => {
    if (!campaignId) {
      setMetrics(null);
      return;
    }
    try {
      const data = await api.getCampaignMetrics(campaignId);
      setMetrics(data);
      if (data.lines) setLines(data.lines);
    } catch (err) {
      setErrorMsg(err.message);
    }
  }, []);

  useEffect(() => {
    loadBaseData();
  }, [loadBaseData]);

  useEffect(() => {
    if (selectedCampaignId) {
      loadMetrics(selectedCampaignId);
    }
  }, [selectedCampaignId, loadMetrics]);

  const handleSeedLines = async () => {
    setErrorMsg("");
    try {
      const res = await api.seedLines();
      setLines(res.lines || []);
      if (res.lines?.[0]) setSimLine(res.lines[0].name);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleCreateCampaign = async (e) => {
    e.preventDefault();
    if (!newName.trim() || !newText.trim() || newText.length > 180) return;
    setCreating(true);
    setErrorMsg("");
    try {
      const created = await api.createCampaign({
        name: newName.trim(),
        message_text: newText.trim(),
      });
      setCampaigns((prev) => [created, ...prev]);
      setSelectedCampaignId(String(created.id));
      setNewName("");
      setNewText("");
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setCreating(false);
    }
  };

  const handleDownloadSampleCsv = () => {
    const blob = new Blob([SAMPLE_CSV], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "contactos_demo_peru.csv";
    link.click();
    URL.revokeObjectURL(url);
  };

  const handleImportCsv = async (e) => {
    e.preventDefault();
    if (!csvFile) return;
    setImporting(true);
    setErrorMsg("");
    try {
      const res = await api.importContactsCsv(csvFile, selectedCampaignId);
      setImportResult(res);
      setShowDiscarded(false);
      if (selectedCampaignId) {
        await loadMetrics(selectedCampaignId);
      }
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setImporting(false);
    }
  };

  const handleDispatch = async () => {
    if (!selectedCampaignId) return;
    setDispatching(true);
    setErrorMsg("");
    try {
      const res = await api.dispatchCampaign(selectedCampaignId);
      setDispatchSummary(res);
      await loadMetrics(selectedCampaignId);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setDispatching(false);
    }
  };

  const handleSimulateInbound = async (e) => {
    e.preventDefault();
    if (!simPhone.trim() || !simLine.trim() || !simBody.trim()) return;
    setSimSending(true);
    setErrorMsg("");
    try {
      const res = await api.sendInboundWebhook({
        message_id: `sim-${Date.now()}`,
        line: simLine.trim(),
        from: simPhone.trim(),
        body: simBody.trim(),
        timestamp: new Date().toISOString(),
      });
      setSimResult(res);
      if (selectedCampaignId) {
        await loadMetrics(selectedCampaignId);
      }
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setSimSending(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Header */}
      <header className="bg-white border-b border-slate-200 sticky top-0 z-10">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 py-4 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-lg bg-emerald-600 text-white flex items-center justify-center">
              <MessageSquare className="w-5 h-5" />
            </div>
            <div>
              <h1 className="text-lg font-bold text-slate-900">
                WhatsApp Campaign Mini-CRM
              </h1>
              <p className="text-xs text-slate-500">
                Despacho resiliente &middot; America/Lima
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {lines.length === 0 && (
              <button
                onClick={handleSeedLines}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 text-white hover:bg-indigo-700 transition cursor-pointer"
              >
                <Sparkles className="w-3.5 h-3.5" />
                Inicializar líneas de prueba
              </button>
            )}

            <div
              className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full text-xs font-medium border ${
                healthError
                  ? "bg-rose-50 text-rose-700 border-rose-200"
                  : "bg-emerald-50 text-emerald-700 border-emerald-200"
              }`}
            >
              <span
                className={`w-2 h-2 rounded-full ${
                  healthError ? "bg-rose-500" : "bg-emerald-500"
                }`}
              />
              {healthError ? (
                <span>Backend desconectado</span>
              ) : (
                <span>
                  API Online &middot;{" "}
                  {health?.server_time_lima
                    ? formatDateTime(health.server_time_lima)
                    : "Lima"}
                </span>
              )}
            </div>
          </div>
        </div>
      </header>

      <main className="max-w-7xl mx-auto px-4 sm:px-6 py-6 space-y-6">
        {errorMsg && (
          <div className="flex items-center justify-between gap-3 bg-rose-50 border border-rose-200 text-rose-800 px-4 py-3 rounded-xl text-sm">
            <div className="flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{errorMsg}</span>
            </div>
            <button
              onClick={() => setErrorMsg("")}
              className="text-xs font-semibold underline cursor-pointer"
            >
              Cerrar
            </button>
          </div>
        )}

        {/* Top Row: Campaign Creation + CSV Import */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          {/* Create Campaign */}
          <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
            <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">
              1. Crear Campaña
            </h2>
            <form onSubmit={handleCreateCampaign} className="space-y-3">
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">
                  Nombre de campaña
                </label>
                <input
                  type="text"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="Ej. Reactivación B2B Diciembre"
                  className="w-full px-3 py-2 text-sm border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500"
                  required
                />
              </div>
              <div>
                <div className="flex items-center justify-between mb-1">
                  <label className="text-xs font-medium text-slate-600">
                    Mensaje
                  </label>
                  <span
                    className={`text-xs font-mono ${
                      newText.length > 180 ? "text-rose-600 font-bold" : "text-slate-400"
                    }`}
                  >
                    {newText.length} / 180
                  </span>
                </div>
                <textarea
                  rows={3}
                  maxLength={200}
                  value={newText}
                  onChange={(e) => setNewText(e.target.value)}
                  placeholder="Hola, te escribimos para compartir nuestra propuesta..."
                  className="w-full px-3 py-2 text-sm border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500"
                  required
                />
              </div>
              <button
                type="submit"
                disabled={creating || !newName.trim() || !newText.trim() || newText.length > 180}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold bg-slate-900 text-white hover:bg-slate-800 disabled:opacity-50 cursor-pointer"
              >
                <Plus className="w-4 h-4" />
                {creating ? "Creando..." : "Crear Campaña"}
              </button>
            </form>
          </section>

          {/* Active Campaign + CSV Import */}
          <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">
                2. Campaña Activa &amp; Carga CSV
              </h2>
              <button
                type="button"
                onClick={handleDownloadSampleCsv}
                className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-700 hover:text-emerald-800 cursor-pointer"
              >
                <Download className="w-3.5 h-3.5" />
                Descargar CSV de ejemplo
              </button>
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-600 mb-1">
                Seleccionar campaña a monitorear
              </label>
              <select
                value={selectedCampaignId}
                onChange={(e) => setSelectedCampaignId(e.target.value)}
                className="w-full px-3 py-2 text-sm border border-slate-300 rounded-lg bg-white focus:outline-none focus:ring-2 focus:ring-emerald-500"
              >
                {campaigns.length === 0 && (
                  <option value="">— Crea una campaña primero —</option>
                )}
                {campaigns.map((c) => (
                  <option key={c.id} value={c.id}>
                    #{c.id} — {c.name}
                  </option>
                ))}
              </select>
            </div>

            <form onSubmit={handleImportCsv} className="space-y-3">
              <div className="flex flex-wrap items-center gap-3">
                <input
                  type="file"
                  accept=".csv,text/csv"
                  onChange={(e) => setCsvFile(e.target.files?.[0] || null)}
                  className="text-xs text-slate-600 file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border-0 file:text-xs file:font-semibold file:bg-slate-100 file:text-slate-700 hover:file:bg-slate-200"
                />
                <button
                  type="submit"
                  disabled={!csvFile || importing}
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-sm font-semibold bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50 cursor-pointer"
                >
                  <Upload className="w-4 h-4" />
                  {importing ? "Importando..." : "Subir CSV e Inscribir"}
                </button>
              </div>
            </form>

            {importResult && (
              <div className="bg-slate-50 border border-slate-200 rounded-lg p-3 text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-3">
                    <span className="font-semibold text-emerald-700">
                      Importados: {importResult.imported}
                    </span>
                    <span className="font-semibold text-indigo-700">
                      Inscritos: {importResult.enrolled}
                    </span>
                    <span className="font-semibold text-amber-700">
                      Descartados: {importResult.discarded?.length || 0}
                    </span>
                  </div>
                  {(importResult.discarded?.length || 0) > 0 && (
                    <button
                      type="button"
                      onClick={() => setShowDiscarded((v) => !v)}
                      className="inline-flex items-center gap-1 text-slate-600 font-semibold cursor-pointer"
                    >
                      {showDiscarded ? "Ocultar" : "Ver descartados"}
                      {showDiscarded ? (
                        <ChevronUp className="w-3.5 h-3.5" />
                      ) : (
                        <ChevronDown className="w-3.5 h-3.5" />
                      )}
                    </button>
                  )}
                </div>

                {showDiscarded && importResult.discarded?.length > 0 && (
                  <div className="max-h-36 overflow-y-auto border-t border-slate-200 pt-2">
                    <table className="w-full text-left">
                      <thead className="text-slate-500">
                        <tr>
                          <th className="py-1">Fila</th>
                          <th className="py-1">RUC</th>
                          <th className="py-1">Motivo</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-200">
                        {importResult.discarded.map((d, idx) => (
                          <tr key={idx}>
                            <td className="py-1">{d.row_number}</td>
                            <td className="py-1">{d.ruc || "—"}</td>
                            <td className="py-1 text-rose-700">{d.reason}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </section>
        </div>

        {/* Dispatch Controls & KPIs */}
        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div>
              <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">
                3. Control de Despacho y Métricas en Vivo
              </h2>
              {dispatchSummary && (
                <div className="mt-1 space-y-0.5">
                  <p className="text-xs text-slate-500">
                    Último ciclo: enviados{" "}
                    <strong>{dispatchSummary.sent}</strong>, fallidos{" "}
                    <strong>{dispatchSummary.failed}</strong>, pendientes{" "}
                    <strong>{dispatchSummary.pending}</strong>
                  </p>
                  {dispatchSummary.message && (
                    <p className="text-xs font-medium text-amber-700">
                      {dispatchSummary.message}
                    </p>
                  )}
                </div>
              )}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => selectedCampaignId && loadMetrics(selectedCampaignId)}
                disabled={!selectedCampaignId}
                className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium border border-slate-300 text-slate-700 hover:bg-slate-50 disabled:opacity-50 cursor-pointer"
              >
                <RefreshCw className="w-4 h-4" />
                Refrescar
              </button>
              <button
                type="button"
                onClick={handleDispatch}
                disabled={!selectedCampaignId || dispatching}
                className="inline-flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50 shadow-sm cursor-pointer"
              >
                <Play className="w-4 h-4" />
                {dispatching ? "Despachando..." : "Ejecutar ciclo de despacho"}
              </button>
            </div>
          </div>

          {/* KPI Cards */}
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
            <div className="rounded-xl border border-slate-200 p-4 bg-slate-50/50">
              <p className="text-xs font-medium text-slate-500">Enviados</p>
              <p className="text-2xl font-bold text-emerald-700 mt-1">
                {metrics?.sent ?? 0}
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 p-4 bg-slate-50/50">
              <p className="text-xs font-medium text-slate-500">Pendientes</p>
              <p className="text-2xl font-bold text-slate-800 mt-1">
                {metrics?.pending ?? 0}
              </p>
            </div>
            <div className="rounded-xl border border-slate-200 p-4 bg-slate-50/50">
              <p className="text-xs font-medium text-slate-500">Fallidos</p>
              <p className="text-2xl font-bold text-rose-700 mt-1">
                {Object.values(metrics?.failed_by_reason || {}).reduce(
                  (a, b) => a + b,
                  0
                )}
              </p>
              {metrics?.failed_by_reason &&
                Object.keys(metrics.failed_by_reason).length > 0 && (
                  <div className="mt-1 space-y-0.5">
                    {Object.entries(metrics.failed_by_reason).map(
                      ([reason, count]) => (
                        <p key={reason} className="text-[11px] text-rose-600">
                          {reason}: {count}
                        </p>
                      )
                    )}
                  </div>
                )}
            </div>
            <div className="rounded-xl border border-slate-200 p-4 bg-slate-50/50">
              <p className="text-xs font-medium text-slate-500 mb-1.5">
                Respuestas clasificadas
              </p>
              <div className="grid grid-cols-2 gap-x-2 gap-y-1 text-xs">
                <span className="text-blue-700 font-semibold">
                  INTERESADO: {metrics?.responses_by_type?.INTERESADO ?? 0}
                </span>
                <span className="text-slate-600">
                  AUTO: {metrics?.responses_by_type?.AUTO_REPLY ?? 0}
                </span>
                <span className="text-rose-700 font-semibold">
                  OPT_OUT: {metrics?.responses_by_type?.OPT_OUT ?? 0}
                </span>
                <span className="text-slate-500">
                  OTRO: {metrics?.responses_by_type?.OTRO ?? 0}
                </span>
              </div>
            </div>
          </div>

          {/* Lines Table */}
          <div className="overflow-x-auto border border-slate-200 rounded-xl">
            <table className="min-w-full divide-y divide-slate-200 text-sm">
              <thead className="bg-slate-50 text-xs uppercase text-slate-500">
                <tr>
                  <th className="px-4 py-3 text-left">Línea</th>
                  <th className="px-4 py-3 text-left">Estado</th>
                  <th className="px-4 py-3 text-left">Uso diario</th>
                  <th className="px-4 py-3 text-left">Último envío</th>
                  <th className="px-4 py-3 text-left">Restringida hasta</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200">
                {lines.map((line) => {
                  const max = line.daily_max || 20;
                  const pct = Math.min(100, Math.round((line.sent_today / max) * 100));
                  return (
                    <tr key={line.name} className="hover:bg-slate-50/60">
                      <td className="px-4 py-3 font-medium text-slate-900">
                        {line.name}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`inline-flex px-2.5 py-0.5 text-xs font-semibold rounded-full border ${
                            STATE_BADGES[line.state] || STATE_BADGES.RETIRED
                          }`}
                        >
                          {line.state}
                        </span>
                      </td>
                      <td className="px-4 py-3 w-52">
                        <div className="flex items-center gap-2">
                          <div className="flex-1 h-2 bg-slate-200 rounded-full overflow-hidden">
                            <div
                              className="h-full bg-emerald-600 rounded-full transition-all"
                              style={{ width: `${pct}%` }}
                            />
                          </div>
                          <span className="text-xs font-mono text-slate-600">
                            {line.sent_today}/{max}
                          </span>
                        </div>
                      </td>
                      <td className="px-4 py-3 text-xs text-slate-600">
                        {formatDateTime(line.last_sent_at)}
                      </td>
                      <td className="px-4 py-3 text-xs text-amber-700">
                        {formatDateTime(line.restricted_until)}
                      </td>
                    </tr>
                  );
                })}
                {lines.length === 0 && (
                  <tr>
                    <td
                      colSpan={5}
                      className="px-4 py-6 text-center text-sm text-slate-500"
                    >
                      No hay líneas registradas. Usa &ldquo;Inicializar líneas de prueba&rdquo; arriba.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>

        {/* Inbound Webhook Simulator */}
        <section className="bg-white rounded-xl border border-slate-200 p-5 shadow-sm space-y-4">
          <div className="flex items-center gap-2">
            <Activity className="w-4 h-4 text-emerald-600" />
            <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">
              4. Simulador de Webhook Entrante
            </h2>
          </div>

          <form
            onSubmit={handleSimulateInbound}
            className="grid grid-cols-1 md:grid-cols-4 gap-3 items-end"
          >
            <div>
              <label className="block text-xs font-medium text-slate-600 mb-1">
                Teléfono remitente
              </label>
              <input
                type="text"
                value={simPhone}
                onChange={(e) => setSimPhone(e.target.value)}
                placeholder="51987654321"
                className="w-full px-3 py-2 text-sm border border-slate-300 rounded-lg"
                required
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-600 mb-1">
                Línea receptora
              </label>
              <input
                type="text"
                value={simLine}
                onChange={(e) => setSimLine(e.target.value)}
                placeholder="Linea-01"
                className="w-full px-3 py-2 text-sm border border-slate-300 rounded-lg"
                required
              />
            </div>

            <div>
              <label className="block text-xs font-medium text-slate-600 mb-1">
                Mensaje recibido
              </label>
              <input
                type="text"
                value={simBody}
                onChange={(e) => setSimBody(e.target.value)}
                placeholder="Escribe o usa un botón rápido..."
                className="w-full px-3 py-2 text-sm border border-slate-300 rounded-lg"
                required
              />
            </div>

            <button
              type="submit"
              disabled={simSending || !simBody.trim()}
              className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold bg-slate-900 text-white hover:bg-slate-800 disabled:opacity-50 cursor-pointer"
            >
              <Send className="w-4 h-4" />
              {simSending ? "Enviando..." : "Simular respuesta"}
            </button>
          </form>

          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-slate-500">Pruebas rápidas:</span>
            {[
              "Sí, me interesa",
              "Gracias por escribir, horario de oficina",
              "STOP baja",
            ].map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => setSimBody(preset)}
                className="px-2.5 py-1 rounded-md text-xs bg-slate-100 hover:bg-slate-200 text-slate-700 cursor-pointer"
              >
                {preset}
              </button>
            ))}
          </div>

          {simResult && (
            <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800">
              <CheckCircle2 className="w-4 h-4" />
              <span>
                Clasificación devuelta:{" "}
                <strong className="font-bold">{simResult.classification}</strong>
              </span>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
