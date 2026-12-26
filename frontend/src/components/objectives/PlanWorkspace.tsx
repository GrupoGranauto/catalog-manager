"use client";

import { Ban, Check, History, Lock, RefreshCw, Save, ThumbsUp, Upload } from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";

import Alert from "@/components/ui/Alert";
import Badge from "@/components/ui/Badge";
import Card from "@/components/ui/Card";
import ConfirmDialog from "@/components/ui/ConfirmDialog";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import Modal from "@/components/ui/Modal";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { btnRowDanger, btnRowPrimary, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { numClass, tableClass, tbodyClass, tdClass, tdWrapClass, thClass } from "@/components/ui/table";
import { PlanApiError, type HistoryRow, type ObjectivePlansPort, type PendingApproval } from "@/lib/objectivePlanApi";
import {
  blockActions,
  canCapture,
  can,
  cellId,
  cellView,
  conflicts,
  reconcile,
  toMap,
  total,
  voidActions,
  type BlockState,
  type CellKey,
  type CellState,
  type Indicator,
  type Member,
  type PlanDetail,
  type PlanIssue,
  type Reconciliation,
  type Total,
} from "@/lib/objectivePlans";
import { useUnsavedChanges } from "@/lib/useUnsavedChanges";

interface PlanWorkspaceProps {
  port: ObjectivePlansPort;
  planId: string;
  userId: string;
  // Historial: solo ADMIN y SUPER_ADMIN (VIEW_HISTORY). El backend lo vuelve a comprobar.
  canViewHistory: boolean;
  // Nombres para mostrar; quien no puede conocerlos ve «otra persona», nunca un identificador.
  personName?: (id: string) => string;
}

interface Row { members: string[]; labels: string[] }
interface VoidRequest { cell: CellKey; label: string; mode: "anular" | "aprobar" }

const STALE_CODES = new Set(["PLAN_DRAFT_CONFLICT", "PLAN_CONCURRENT_UPDATE", "PLAN_APPROVAL_STALE", "PLAN_CONFIGURATION_CONFLICT"]);

const CELL_TONE: Record<CellState, string> = {
  invalida: "",
  conflicto: "border-warning! bg-warning-soft!",
  modificada: "border-info! bg-info-soft!",
  sin_cambios: "",
};

const STATE_TEXT: Record<CellState, string | null> = { invalida: null, conflicto: "Conflicto", modificada: "Modificada", sin_cambios: null };

const message = (error: unknown) => (error instanceof Error ? error.message : "Ocurrió un error inesperado.");

const combine = (dimensions: Member[][]): Row[] =>
  dimensions.reduce<Row[]>(
    (rows, members) => rows.flatMap((row) => members.map((member) => ({ members: [...row.members, member.key], labels: [...row.labels, member.label] }))),
    [{ members: [], labels: [] }],
  );

function TotalValue({ value }: { value: Total }) {
  return (
    <span className="inline-flex flex-col items-end">
      <span>{value.value ?? "Sin valor"}</span>
      {value.value !== null && value.missing > 0 && <span className="text-xs font-normal whitespace-normal text-warning">Incompleto: {value.missing === 1 ? "falta" : "faltan"} {value.missing}</span>}
    </span>
  );
}

export default function PlanWorkspace({ port, planId, userId, canViewHistory, personName = () => "otra persona" }: PlanWorkspaceProps) {
  const [detail, setDetail] = useState<PlanDetail | null>(null);
  const [dimensions, setDimensions] = useState<Member[][] | null>(null);
  const [periodKey, setPeriodKey] = useState("");
  const [blockKey, setBlockKey] = useState("");
  const [block, setBlock] = useState<BlockState | null>(null);
  const [others, setOthers] = useState<Record<string, Map<string, string>>>({});
  const [issues, setIssues] = useState<PlanIssue[]>([]);
  const [pending, setPending] = useState<PendingApproval[]>([]);
  const [edits, setEdits] = useState<Map<string, string>>(new Map());
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [correction, setCorrection] = useState("");
  const [conflictMap, setConflictMap] = useState<Map<string, string | null>>(new Map());
  const [stale, setStale] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [voiding, setVoiding] = useState<VoidRequest | null>(null);
  const [voidReason, setVoidReason] = useState("");
  const [history, setHistory] = useState<{ title: string; cell: string | null; rows: HistoryRow[] | null } | null>(null);
  const [reopenReason, setReopenReason] = useState("");
  // Misma operacion = misma clave: un reintento tras un fallo de red no publica dos veces.
  const operationKeys = useRef(new Map<string, string>());
  const sequence = useRef(0);

  const operationKey = (operation: string) => {
    const found = operationKeys.current.get(operation) ?? crypto.randomUUID();

    operationKeys.current.set(operation, found);

    return found;
  };

  const configuration = detail?.configuracion ?? null;
  const period = configuration?.periods.find((item) => item.key === periodKey) ?? null;
  const currentBlock = configuration?.blocks.find((item) => item.key === blockKey) ?? null;
  const rules = useMemo(() => configuration?.reconciliations.filter((rule) => rule.block === blockKey || rule.against_block === blockKey) ?? [], [configuration, blockKey]);

  useEffect(() => {
    let live = true;

    (async () => {
      try {
        const next = await port.detail(planId);

        if (!live) return;
        setDetail(next);
        const periods = next.configuracion.periods;

        setPeriodKey((periods.find((item) => !item.closed) ?? periods[0])?.key ?? "");
        setBlockKey(next.configuracion.blocks[0]?.key ?? "");
        const members = await Promise.all(next.configuracion.dimensions.map((dimension) => port.members(planId, dimension)));

        if (live) setDimensions(members);
      } catch (failure) {
        if (live) setError(message(failure));
      }
    })();

    return () => {
      live = false;
    };
  }, [port, planId]);

  // Lee el bloque, los bloques de referencia, las comprobaciones y los pendientes. Una respuesta atrasada se descarta.
  const load = useCallback(async (): Promise<BlockState | null> => {
    if (!detail || !periodKey || !blockKey) return null;

    const turn = ++sequence.current;
    const related = [...new Set(detail.configuracion.reconciliations.flatMap((rule) => (rule.block === blockKey ? [rule.against_block] : rule.against_block === blockKey ? [rule.block] : [])))];

    try {
      const [next, nextIssues, nextPending, ...references] = await Promise.all([
        port.block(planId, periodKey, blockKey),
        // Sin llaves completas las comprobaciones fallan cerradas: la publicacion queda pendiente, la lectura no.
        port.checks(planId, periodKey, blockKey).catch(() => [{ code: "UNAVAILABLE", blocking: true }]),
        can(detail.capacidades, "aprobar") ? port.pending(planId).catch(() => []) : Promise.resolve([]),
        ...related.map((key) => port.block(planId, periodKey, key)),
      ]);

      if (turn !== sequence.current) return null;

      setBlock(next);
      setIssues(nextIssues);
      setPending(nextPending);
      setOthers(Object.fromEntries(related.map((key, index) => [key, toMap(references[index].published)])));

      return next;
    } catch (failure) {
      if (turn === sequence.current) setError(message(failure));

      return null;
    }
  }, [port, planId, detail, periodKey, blockKey]);

  const reset = useCallback(() => {
    setEdits(new Map());
    setConflictMap(new Map());
    setStale(null);
    setError(null);
    setNotice(null);
  }, []);

  useEffect(() => {
    let live = true;

    void (async () => {
      const next = await load();

      if (live && next) {
        setReasons(next.reasons);
        setCorrection(next.correction_reason);
      }
    })();

    return () => {
      live = false;
    };
  }, [load]);

  const published = useMemo(() => toMap(block?.published ?? []), [block]);
  const draft = useMemo(() => toMap(block?.values ?? []), [block]);
  const rows = useMemo(() => (dimensions ? combine(dimensions) : []), [dimensions]);
  const reasonsDirty = block !== null && (correction !== block.correction_reason || JSON.stringify(reasons) !== JSON.stringify(block.reasons));
  const unsavedChanges = edits.size > 0 || reasonsDirty;
  const leaving = useUnsavedChanges({ dirty: unsavedChanges, busy: busy !== null });

  // Lo que quedaria vigente con lo publicado + borrador + ediciones.
  const effective = useCallback(
    (id: string) => {
      const edit = edits.get(id);

      return edit === undefined ? (draft.get(id) ?? published.get(id)) : edit === "" ? published.get(id) : edit;
    },
    [edits, draft, published],
  );

  if (!detail || !configuration) {
    return error ? <Alert tone="danger">{error}</Alert> : <p className="text-sm text-muted" role="status">Cargando el plan…</p>;
  }

  const closed = period?.closed === true;
  const capabilities = detail.capacidades;
  const editable = canCapture(capabilities, closed);
  const indicators = (currentBlock?.indicators ?? []).map((key) => configuration.indicators.find((item) => item.key === key)).filter((item): item is Indicator => Boolean(item));
  const referenceRule = (indicator: string): Reconciliation | undefined => rules.find((rule) => rule.block === blockKey && rule.indicator === indicator);
  const withReference = indicators.some((indicator) => referenceRule(indicator.key));
  const columns = 4 + (withReference ? 1 : 0);
  const views = new Map(
    rows.flatMap((row) =>
      indicators.map((indicator) => {
        const id = cellId({ members: row.members, indicator: indicator.key });

        return [id, cellView(indicator, published.get(id), draft.get(id), edits.get(id), conflictMap.has(id))] as const;
      }),
    ),
  );
  const invalid = [...views.values()].some((view) => view.state === "invalida");
  // Un valor invalido no se suma ni cuadra: cuenta como hueco.
  const summable = (id: string) => (views.get(id)?.state === "invalida" ? undefined : effective(id));
  // Lo decide el servidor; el puerto solo lo fuerza en pruebas.
  const publicationEnabled = port.publicationEnabled || detail?.publicacion_habilitada === true;
  const actions = block
    ? blockActions({
        capabilities, userId, closed, block, unsaved: unsavedChanges, conflicted: stale !== null, invalid,
        blockingIssues: issues.some((issue) => issue.blocking), publicationEnabled,
      })
    : null;
  const voids = voidActions(capabilities, closed, publicationEnabled);
  const blockLabel = (key: string) => configuration.blocks.find((item) => item.key === key)?.label ?? key;
  const rowLabel = (members: string[]) => rows.find((row) => JSON.stringify(row.members) === JSON.stringify(members))?.labels.join(" · ") ?? members.join(" · ");
  const indicatorLabel = (key: string) => configuration.indicators.find((item) => item.key === key)?.label ?? key;

  const reconciliations = rules.map((rule) => {
    const side = (key: string) =>
      rows.map((row) => {
        const id = cellId({ members: row.members, indicator: rule.indicator });

        return key === blockKey ? summable(id) : others[key]?.get(id);
      }).filter((value): value is string => value !== undefined);

    return { rule, status: reconcile(rule, side(rule.block), side(rule.against_block)) };
  });

  async function run(name: string, operation: () => Promise<unknown>, done: string) {
    setBusy(name);
    setError(null);
    setNotice(null);

    try {
      await operation();
      setNotice(done);

      return true;
    } catch (failure) {
      if (failure instanceof PlanApiError && STALE_CODES.has(failure.code)) {
        setStale(failure.message);
      } else {
        setError(message(failure));
      }

      return false;
    } finally {
      setBusy(null);
    }
  }

  async function refresh() {
    const next = await load();

    if (next) {
      setReasons(next.reasons);
      setCorrection(next.correction_reason);
    }
  }

  async function save() {
    if (!block) return;

    const changes = rows.flatMap((row) =>
      indicators.flatMap((indicator) => {
        const value = edits.get(cellId({ members: row.members, indicator: indicator.key }));

        return value === undefined ? [] : [{ members: row.members, indicator: indicator.key, value: value === "" ? null : value.trim() }];
      }),
    );
    const saved = await run(
      "guardar",
      () => port.saveDraft(planId, periodKey, blockKey, { base_version: block.draft_version, changes, correction_reason: closed ? correction : null, reasons }),
      "Borrador guardado. No es visible para BI.",
    );

    if (saved) {
      setEdits(new Map());
      setConflictMap(new Map());
      await refresh();
    }
  }

  // Tras un 409 no se sobrescribe nada: se lee la version actual y se marcan las celdas que ambos cambiamos; mis ediciones se conservan.
  async function review() {
    const before = draft;
    const next = await load();

    if (next) {
      setConflictMap(conflicts(edits, before, toMap(next.values)));
      setStale(null);
    }
  }

  async function approve() {
    if (block && (await run("aprobar", () => port.approve(planId, periodKey, blockKey, block.draft_version, block.digest), `Aprobada la versión ${block.draft_version}.`))) await refresh();
  }

  async function publish() {
    if (block && (await run("publicar", () => port.publish(planId, periodKey, blockKey, operationKey(`publicar|${periodKey}|${blockKey}|${block.digest}`)), "Bloque publicado."))) await refresh();
  }

  async function confirmVoid() {
    if (!voiding) return;

    const { cell, mode } = voiding;
    const reason = voidReason.trim();
    const done = await run(
      "anular",
      () => (mode === "aprobar" ? port.approveVoid(planId, cell, reason) : port.voidCell(planId, cell, reason, operationKey(`anular|${JSON.stringify(cell)}|${reason}`))),
      mode === "aprobar" ? "Anulación aprobada." : "Celda anulada.",
    );

    setVoiding(null);
    setVoidReason("");

    if (done) await refresh();
  }

  async function openHistory(title: string, cell: string | null) {
    setHistory({ title, cell, rows: null });

    try {
      const result = await port.history(planId, periodKey, blockKey);

      setHistory({ title, cell, rows: result.versiones.filter((row) => cell === null || cellId({ members: row.miembro_2 === null ? [row.miembro_1] : [row.miembro_1, row.miembro_2], indicator: row.indicador }) === cell) });
    } catch (failure) {
      setHistory(null);
      setError(message(failure));
    }
  }

  async function reopenOperation(mode: "aprobar" | "reabrir") {
    const reason = reopenReason.trim();
    const done = await run(
      mode,
      () => (mode === "aprobar" ? port.approveReopen(planId, periodKey, reason) : port.reopen(planId, periodKey, reason)),
      mode === "aprobar" ? "Reapertura aprobada." : "Periodo reabierto.",
    );

    if (done && mode === "reabrir") setDetail(await port.detail(planId));
  }

  const switchTo = (apply: () => void) => leaving.request(() => {
    reset();
    setBlock(null);
    apply();
  });

  const setEdit = (id: string, text: string) => {
    setEdits((current) => {
      const next = new Map(current);
      // Volver a lo que ya estaba guardado no es un cambio.
      const saved = draft.get(id) ?? published.get(id) ?? "";

      if (text === saved) next.delete(id);
      else next.set(id, text);

      return next;
    });
    setNotice(null);
  };

  const describeIssue = (issue: PlanIssue) => {
    const where = issue.cell ? `${rowLabel(issue.cell.members)} · ${indicatorLabel(issue.cell.indicator)}` : issue.indicator ? indicatorLabel(issue.indicator) : "";

    switch (issue.code) {
      case "MISSING": return `Falta capturar ${where}`;
      case "INVALID_CELL": return `El valor de ${where} ya no cumple la configuración`;
      case "RECONCILIATION": return `Diferencia de ${issue.difference} en ${where}${issue.blocking ? ": falta el motivo" : " (con motivo)"}`;
      case "RECONCILIATION_PENDING": return `Pendiente de cuadre en ${where}`;
      case "VARIATION": return `Variación grande en ${where}`;
      default: return "No se pudieron verificar las comprobaciones.";
    }
  };

  const showReopen = closed && block !== null && block.published.length === 0 && (can(capabilities, "aprobar") || can(capabilities, "corregir_cerrado"));
  const reasonCell = (text: string | null) => (text ? <span className="block text-xs text-muted">{text}</span> : null);
  const reviewAction = (
    <button type="button" className={`${btnSecondary} ${btnSmall}`} onClick={review}>
      <RefreshCw className="h-4 w-4" aria-hidden="true" />
      Revisar versión actual
    </button>
  );

  return (
    <div className="space-y-4">
      {can(capabilities, "aprobar") && (
        <Card className="space-y-2">
          <h2 className="text-base font-semibold text-ink">Pendientes de tu aprobación</h2>
          {pending.length === 0 && <p className="text-sm text-muted">No hay borradores pendientes.</p>}
          <ul className="space-y-2">
            {pending.map((item) => (
              <li key={`${item.period}|${item.block}`} className="flex flex-wrap items-center gap-2 text-sm text-ink">
                <span>
                  {blockLabel(item.block)} · {item.period} · versión {item.draft_version} · capturó {item.capturers.map(personName).join(", ")}
                </span>
                <button type="button" className={btnRowPrimary} onClick={() => (item.period === periodKey && item.block === blockKey ? void refresh() : switchTo(() => { setPeriodKey(item.period); setBlockKey(item.block); }))}>Revisar</button>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="grid w-full gap-3 sm:w-auto sm:grid-cols-2">
            <FormField label="Periodo" htmlFor="grid-period">
              <select id="grid-period" className={inputClass} value={periodKey} disabled={busy !== null} onChange={(event) => { const key = event.target.value; switchTo(() => setPeriodKey(key)); }}>
                {configuration.periods.map((item) => (
                  <option key={item.key} value={item.key}>{item.key}</option>
                ))}
              </select>
            </FormField>
            <FormField label="Bloque" htmlFor="grid-block">
              <select id="grid-block" className={inputClass} value={blockKey} disabled={busy !== null} onChange={(event) => { const key = event.target.value; switchTo(() => setBlockKey(key)); }}>
                {configuration.blocks.map((item) => (
                  <option key={item.key} value={item.key}>{item.label}</option>
                ))}
              </select>
            </FormField>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {period && <Badge tone={closed ? "warning" : "info"}>{`${closed ? "Cerrado" : "En curso"} · ${period.start} a ${period.end}`}</Badge>}
            {block && <Badge>{`Borrador compartido · v${block.draft_version}${block.approved_by ? " · aprobado" : ""}`}</Badge>}
            {!editable && <Badge>Solo lectura</Badge>}
            {canViewHistory && (
              <button type="button" className={`${btnSecondary} ${btnSmall}`} onClick={() => openHistory(`Historial del bloque ${blockLabel(blockKey)}`, null)}>
                <History className="h-4 w-4" aria-hidden="true" />
                Historial
              </button>
            )}
          </div>
        </div>

        {closed && <Alert tone="warning" role="note" icon={Lock}>Periodo cerrado. Las correcciones y anulaciones necesitan permiso, motivo y la aprobación de otra persona.</Alert>}
        {stale && (
          <Alert
            tone="danger"
            title="Hay una versión más reciente"
            actions={reviewAction}
          >
            {stale}
          </Alert>
        )}
        {conflictMap.size > 0 && <Alert tone="warning">{conflictMap.size} celda(s) también cambiaron en otra sesión. Revisa cada una antes de guardar.</Alert>}
        {error && <Alert tone="danger">{error}</Alert>}
        {notice && <Alert tone="success">{notice}</Alert>}

        {!dimensions || !block ? (
          <p className="text-sm text-muted" role="status">{error ? "La cuadrícula no está disponible." : "Cargando la cuadrícula…"}</p>
        ) : (
          <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={`Cuadrícula del bloque ${blockLabel(blockKey)}`}>
            <table className={`${tableClass} w-full max-sm:text-xs max-sm:[&_td]:px-1.5! max-sm:[&_th]:px-1.5!`}>
              <caption className="sr-only">Captura del bloque {blockLabel(blockKey)}, periodo {periodKey}</caption>
              <thead>
                <tr>
                  <th scope="col" className={`${thClass} max-sm:whitespace-normal!`}>{configuration.dimensions.map((item) => item.label).join(" / ")}</th>
                  <th scope="col" className={`${thClass} ${numClass} max-sm:hidden`}>Publicado</th>
                  {withReference && <th scope="col" className={`${thClass} ${numClass} max-sm:hidden`}>Referencia</th>}
                  <th scope="col" className={`${thClass} ${numClass}`}>Nuevo</th>
                  <th scope="col" className={`${thClass} ${numClass}`}><span className="max-sm:sr-only">Acciones</span></th>
                </tr>
              </thead>
              <tbody className={`${tbodyClass} [&>tr:last-child>th]:border-b-0`}>
                {indicators.map((indicator) => {
                  const rule = referenceRule(indicator.key);
                  const groups = configuration.dimensions.length > 1 ? (dimensions[0] ?? []) : [null];
                  const sums = (list: Row[]) => {
                    const ids = list.map((row) => cellId({ members: row.members, indicator: indicator.key }));
                    // Un porcentaje no se suma.
                    const sum = (values: (string | undefined)[]) => (indicator.value_type === "porcentaje" ? null : total(values));

                    return { published: sum(ids.map((id) => published.get(id))), reference: rule ? sum(ids.map((id) => others[rule.against_block]?.get(id))) : null, next: sum(ids.map(summable)) };
                  };
                  const sumRow = (label: string, list: Row[]) => {
                    const sum = sums(list);

                    return (
                      <tr className="bg-surface-alt font-semibold">
                        <th scope="row" className={`${tdWrapClass} text-left`}>
                          {label}
                          <span className="block text-xs font-normal text-muted sm:hidden">
                            Publicado {sum.published?.value ?? "—"}{withReference && ` · Referencia ${sum.reference?.value ?? "—"}`}
                          </span>
                        </th>
                        <td className={`${tdClass} ${numClass} max-sm:hidden`}>{sum.published ? <TotalValue value={sum.published} /> : "—"}</td>
                        {withReference && <td className={`${tdClass} ${numClass} max-sm:hidden`}>{sum.reference ? <TotalValue value={sum.reference} /> : "—"}</td>}
                        <td className={`${tdClass} ${numClass}`}>{sum.next ? <TotalValue value={sum.next} /> : "—"}</td>
                        <td className={tdClass} />
                      </tr>
                    );
                  };

                  return (
                    <Fragment key={indicator.key}>
                      {indicators.length > 1 && (
                        <tr>
                          <th scope="colgroup" colSpan={columns} className={`${tdClass} text-left font-semibold`}>{indicator.label}</th>
                        </tr>
                      )}
                      {groups.map((group) => {
                        const list = group ? rows.filter((row) => row.members[0] === group.key) : rows;

                        return (
                          <Fragment key={group?.key ?? "todo"}>
                            {group && sumRow(`Subtotal ${group.label}`, list)}
                            {list.map((row) => {
                              const id = cellId({ members: row.members, indicator: indicator.key });
                              const view = views.get(id)!;
                              const name = `${row.labels.join(" · ")} · ${indicator.label}`;
                              const current = published.get(id);
                              const theirs = conflictMap.has(id) ? (conflictMap.get(id) ?? "sin cambios en el borrador") : null;
                              const hint = view.error ?? (theirs ? `Otra sesión guardó ${theirs}` : STATE_TEXT[view.state]);
                              const reference = rule ? others[rule.against_block]?.get(id) : undefined;
                              const cell: CellKey = { period: periodKey, block: blockKey, members: row.members, indicator: indicator.key };

                              return (
                                <tr key={id}>
                                  <th scope="row" className={`${tdWrapClass} text-left font-normal`}>
                                    {group ? row.labels.slice(1).join(" · ") : row.labels.join(" · ")}
                                    <span className="block text-xs text-muted sm:hidden">
                                      Publicado {current ?? "sin valor"}{rule && ` · Referencia ${reference ?? "sin valor"}`}
                                    </span>
                                  </th>
                                  <td className={`${tdClass} ${numClass} max-sm:hidden`}>{current ?? <span className="text-muted">Sin valor</span>}</td>
                                  {withReference && (
                                    <td className={`${tdClass} ${numClass} text-muted max-sm:hidden`} title={rule ? `Publicado en ${blockLabel(rule.against_block)}` : undefined}>
                                      {rule ? (reference ?? "Sin valor") : "—"}
                                    </td>
                                  )}
                                  <td className={`${tdClass} ${numClass}`}>
                                    {editable ? (
                                      <input
                                        className={`${inputClass} ml-auto w-28! text-right tabular-nums max-sm:w-16! max-sm:px-1.5! ${CELL_TONE[view.state]}`}
                                        inputMode="decimal"
                                        value={view.text}
                                        aria-label={`Nuevo valor de ${name}`}
                                        aria-invalid={view.state === "invalida"}
                                        aria-describedby={hint ? `hint-${id}` : undefined}
                                        disabled={busy !== null}
                                        onChange={(event) => setEdit(id, event.target.value)}
                                      />
                                    ) : (
                                      <span aria-label={`Valor de ${name}, solo lectura`}>{view.text || "Sin valor"}</span>
                                    )}
                                    {hint && (
                                      <span id={`hint-${id}`} className={`block text-xs whitespace-normal ${view.state === "invalida" ? "text-danger" : theirs ? "text-warning" : "text-info"}`}>{hint}</span>
                                    )}
                                  </td>
                                  <td className={`${tdClass} ${numClass}`}>
                                    <span className="inline-flex flex-wrap justify-end gap-1">
                                      {canViewHistory && (
                                        <button type="button" className={btnRowPrimary} aria-label={`Historial de ${name}`} onClick={() => openHistory(name, id)}>
                                          <History className="h-4 w-4" aria-hidden="true" />
                                          <span className="hidden lg:inline">Historial</span>
                                        </button>
                                      )}
                                      {current !== undefined && voids.approve.visible && (
                                        <button type="button" className={btnRowPrimary} aria-label={`Aprobar anulación de ${name}`} onClick={() => setVoiding({ cell, label: name, mode: "aprobar" })}>
                                          <Check className="h-4 w-4" aria-hidden="true" />
                                          <span className="hidden lg:inline">Aprobar anulación</span>
                                        </button>
                                      )}
                                      {current !== undefined && voids.void.visible && (
                                        <button type="button" className={btnRowDanger} aria-label={`Anular ${name}`} title={voids.void.reason ?? undefined} disabled={voids.void.reason !== null} onClick={() => setVoiding({ cell, label: name, mode: "anular" })}>
                                          <Ban className="h-4 w-4" aria-hidden="true" />
                                          <span className="hidden lg:inline">Anular</span>
                                        </button>
                                      )}
                                    </span>
                                  </td>
                                </tr>
                              );
                            })}
                          </Fragment>
                        );
                      })}
                      {sumRow(indicators.length > 1 ? `Total ${indicator.label}` : "Total", rows)}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {block && closed && (
          <FormField label="Motivo de la corrección (periodo cerrado)" htmlFor="grid-correction">
            <textarea id="grid-correction" rows={2} maxLength={500} className={inputClass} value={correction} disabled={!editable} onChange={(event) => setCorrection(event.target.value)} />
          </FormField>
        )}
      </Card>

      {showReopen && (
        <Card className="space-y-3">
          <h2 className="text-base font-semibold text-ink">Reapertura del periodo</h2>
          <p className="text-sm text-secondary">Solo un periodo sin publicaciones y con el calendario ya ampliado. Requiere la aprobación de otra persona.</p>
          <FormField label="Motivo de la reapertura" htmlFor="grid-reopen">
            <textarea id="grid-reopen" rows={2} maxLength={500} className={inputClass} value={reopenReason} onChange={(event) => setReopenReason(event.target.value)} />
          </FormField>
          <div className="flex flex-wrap gap-2">
            {can(capabilities, "aprobar") && (
              <LoadingButton variant="secondary" loading={busy === "aprobar"} disabled={!reopenReason.trim() || busy !== null} onClick={() => reopenOperation("aprobar")}>Aprobar reapertura</LoadingButton>
            )}
            {can(capabilities, "corregir_cerrado") && (
              <LoadingButton variant="secondary" loading={busy === "reabrir"} disabled={!reopenReason.trim() || busy !== null} onClick={() => reopenOperation("reabrir")}>Reabrir periodo</LoadingButton>
            )}
          </div>
        </Card>
      )}

      {block && rules.length > 0 && (
        <Card className="space-y-3">
          <h2 className="text-base font-semibold text-ink">Cuadre entre bloques</h2>
          {reconciliations.map(({ rule, status }) => (
            <div key={`${rule.block}|${rule.against_block}|${rule.indicator}`} className="space-y-2">
              <p className="flex flex-wrap items-center gap-2 text-sm text-ink">
                <Badge tone={status.state === "pendiente" ? "info" : status.state === "cuadrado" ? "success" : "warning"}>
                  {status.state === "pendiente" ? "Pendiente de cuadre" : status.state === "cuadrado" ? "Cuadrado" : "Con diferencia"}
                </Badge>
                <span>
                  {indicatorLabel(rule.indicator)}: {blockLabel(rule.block)} {status.own ?? "sin valor"} frente a {blockLabel(rule.against_block)} {status.against ?? "sin valor"}
                  {status.state === "diferencia" && ` (diferencia ${status.difference}, tolerancia ${rule.tolerance})`}
                </span>
              </p>
              {status.state === "diferencia" && (
                <FormField label={`Motivo de la diferencia en ${indicatorLabel(rule.indicator)}`} htmlFor={`reason-${rule.indicator}`}>
                  <textarea
                    id={`reason-${rule.indicator}`}
                    rows={2}
                    maxLength={500}
                    className={inputClass}
                    value={reasons[rule.indicator] ?? ""}
                    disabled={!editable}
                    onChange={(event) => setReasons({ ...reasons, [rule.indicator]: event.target.value })}
                  />
                </FormField>
              )}
            </div>
          ))}
        </Card>
      )}

      {block && actions && (
        <Card className="space-y-3">
          <h2 className="text-base font-semibold text-ink">Antes de publicar</h2>
          <p className="text-xs text-muted">Se calcula sobre el borrador guardado{unsavedChanges ? "; hay cambios sin guardar" : ""}.</p>
          <ul className="space-y-1 text-sm text-ink">
            {issues.length === 0 && <li className="text-success">Sin puntos pendientes en los datos.</li>}
            {issues.slice(0, 8).map((issue, index) => (
              <li key={index} className={issue.blocking ? "text-danger" : "text-warning"}>
                {issue.blocking ? "Pendiente: " : "Aviso (no bloquea): "}
                {describeIssue(issue)}
              </li>
            ))}
            {issues.length > 8 && <li className="text-muted">Y {issues.length - 8} punto(s) más.</li>}
            <li className={block.approved_by ? "text-success" : "text-secondary"}>
              {block.approved_by ? `Aprobado por ${personName(block.approved_by)}` : "Pendiente: aprobación de alguien que no capturó"}
            </li>
          </ul>
          <div className="flex flex-wrap justify-end gap-2">
            {actions.save.visible && (
              <LoadingButton variant="secondary" icon={<Save className="h-4 w-4" aria-hidden="true" />} loading={busy === "guardar"} disabled={actions.save.reason !== null || busy !== null} onClick={save}>Guardar borrador</LoadingButton>
            )}
            {actions.approve.visible && (
              <LoadingButton variant="secondary" icon={<ThumbsUp className="h-4 w-4" aria-hidden="true" />} loading={busy === "aprobar"} disabled={actions.approve.reason !== null || busy !== null} onClick={approve}>Aprobar</LoadingButton>
            )}
            {actions.publish.visible && (
              <LoadingButton icon={<Upload className="h-4 w-4" aria-hidden="true" />} loading={busy === "publicar"} disabled={actions.publish.reason !== null || busy !== null} onClick={publish}>Publicar bloque</LoadingButton>
            )}
          </div>
          {[actions.approve, actions.publish, voids.void].map((action, index) => (action.visible && action.reason ? <Fragment key={index}>{reasonCell(action.reason)}</Fragment> : null))}
        </Card>
      )}

      <ConfirmDialog
        open={voiding !== null}
        title={voiding?.mode === "aprobar" ? "Aprobar anulación" : "Anular celda"}
        description={voiding ? `${voiding.label}. La celda queda sin valor vigente; no se recupera una versión anterior.` : undefined}
        confirmLabel={voiding?.mode === "aprobar" ? "Aprobar anulación" : "Anular"}
        tone={voiding?.mode === "aprobar" ? "primary" : "danger"}
        confirmDisabled={!voidReason.trim()}
        loading={busy === "anular"}
        onConfirm={confirmVoid}
        onCancel={() => { setVoiding(null); setVoidReason(""); }}
      >
        <FormField label="Motivo" htmlFor="void-reason" required>
          <textarea id="void-reason" data-autofocus rows={3} maxLength={500} className={inputClass} value={voidReason} onChange={(event) => setVoidReason(event.target.value)} />
        </FormField>
      </ConfirmDialog>

      <Modal open={history !== null} title={history?.title ?? "Historial"} onClose={() => setHistory(null)} size="lg">
        {history?.rows === null && <p className="text-sm text-muted" role="status">Cargando…</p>}
        {history?.rows?.length === 0 && <p className="text-sm text-muted">Todavía no hay publicaciones.</p>}
        <ol className="space-y-2">
          {history?.rows?.map((row) => (
            <li key={`${row.lote_id}|${row.miembro_1}|${row.miembro_2}|${row.indicador}|${row.version}`} className="rounded-lg border border-line p-3 text-sm text-ink">
              <p className="flex flex-wrap items-center gap-2">
                <Badge tone={row.estado === "ANULADA" ? "danger" : "success"}>{row.estado === "ANULADA" ? "Anulada" : "Publicada"}</Badge>
                <span className="font-semibold">Versión {row.version} · {row.valor ?? "sin valor"}</span>
                {history.cell === null && <span>{rowLabel(row.miembro_2 === null ? [row.miembro_1] : [row.miembro_1, row.miembro_2])} · {indicatorLabel(row.indicador)}</span>}
              </p>
              <p className="mt-1 text-xs text-muted">
                {new Date(row.fecha_publicacion).toLocaleString("es-MX", { timeZone: configuration.calendar_timezone })} · publicó {personName(row.publicado_por)}
                {row.aprobado_por && ` · aprobó ${personName(row.aprobado_por)}`}
                {row.motivo && ` · ${row.motivo}`}
              </p>
            </li>
          ))}
        </ol>
      </Modal>

      <UnsavedChangesDialog {...leaving.dialog} />
    </div>
  );
}
