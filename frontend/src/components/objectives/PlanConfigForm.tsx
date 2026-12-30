"use client";

import { Plus, Save, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";

import Alert from "@/components/ui/Alert";
import FormActions from "@/components/ui/FormActions";
import FormField, { inputClass } from "@/components/ui/FormField";
import LoadingButton from "@/components/ui/LoadingButton";
import SectionCard from "@/components/ui/SectionCard";
import SegmentedControl from "@/components/ui/SegmentedControl";
import UnsavedChangesDialog from "@/components/ui/UnsavedChangesDialog";
import { btnRowDanger, btnSecondary, btnSmall } from "@/components/ui/buttons";
import { tableClass, tbodyClass, tdClass, thClass } from "@/components/ui/table";
import type { CalendarSplit, Destination, ObjectivePlansPort, Option } from "@/lib/objectivePlanApi";
import {
  MAX_DIMENSIONS,
  VALUE_TYPE_LABELS,
  configurationProblems,
  emptyConfiguration,
  fromPercent,
  generatePeriods,
  freshKey,
  nextKey,
  toPercent,
  type Configuration,
  type Periodicity,
  type PlanDetail,
  type ValueType,
} from "@/lib/objectivePlans";
import { registerLeaveGuard } from "@/lib/unsavedChanges";

interface PlanConfigFormProps {
  port: ObjectivePlansPort;
  organizationId: string;
  // Sin plan = alta.
  plan?: PlanDetail | null;
  onSaved: (planId: string) => void;
}

const BOX = "space-y-6 rounded-lg border border-line bg-surface p-4 sm:p-6";
const ITEM = "grid gap-3 rounded-lg border border-line p-3 md:grid-cols-2 lg:grid-cols-4";
const CHECK = "flex min-h-8 items-center gap-2 text-sm text-ink";

const message = (error: unknown) => (error instanceof Error ? error.message : "Ocurrió un error inesperado.");

// Lista editable: cambiar o quitar el elemento `index`.
const patch = <T,>(list: T[], index: number, change: Partial<T>): T[] => list.map((item, at) => (at === index ? { ...item, ...change } : item));
const without = <T,>(list: T[], index: number): T[] => list.filter((_, at) => at !== index);

const initialConfiguration = (plan: PlanDetail | null): Configuration =>
  plan
    ? { ...plan.configuracion, periods: plan.configuracion.periods.map(({ key, start, end, calendar_version }) => ({ key, start, end, calendar_version })) }
    : emptyConfiguration();

function Remove({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" className={`${btnRowDanger} justify-self-start self-end`} aria-label={label} onClick={onClick}>
      <Trash2 className="h-4 w-4" aria-hidden="true" />
      <span className="hidden lg:inline">Quitar</span>
    </button>
  );
}

function Add({ children, onClick }: { children: string; onClick: () => void }) {
  return (
    <button type="button" className={`${btnSecondary} ${btnSmall}`} onClick={onClick}>
      <Plus className="h-4 w-4" aria-hidden="true" />
      {children}
    </button>
  );
}

export default function PlanConfigForm({ port, organizationId, plan = null, onSaved }: PlanConfigFormProps) {
  const [name, setName] = useState(plan?.nombre ?? "");
  const [dataset, setDataset] = useState(plan?.destino.dataset ?? "");
  const [config, setConfig] = useState<Configuration>(() => initialConfiguration(plan));
  const [destinations, setDestinations] = useState<Destination[]>([]);
  const [catalogs, setCatalogs] = useState<Option[]>([]);
  const [fields, setFields] = useState<Record<string, Option[]>>({});
  const [people, setPeople] = useState<(Option & { editor: boolean })[]>([]);
  const [added, setAdded] = useState<{ usuario_id: string; todos: boolean }[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [periodicity, setPeriodicity] = useState<Periodicity | "calendario">(plan ? "personalizada" : "mensual");
  const [split, setSplit] = useState<CalendarSplit>("meses");
  // Solo se ofrece «Calendario» si la organizacion tiene tabla de dias.
  const [hasCalendar, setHasCalendar] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [from, setFrom] = useState("");
  const [count, setCount] = useState("12");
  const [member, setMember] = useState("");
  const [userNotice, setUserNotice] = useState<string | null>(null);
  // Persona cuyo alta o baja se esta guardando.
  const [savingUser, setSavingUser] = useState<string | null>(null);
  const [leaving, setLeaving] = useState<{ run: () => void } | null>(null);

  const set = (change: Partial<Configuration>) => setConfig((current) => ({ ...current, ...change }));

  const dirty =
    name !== (plan?.nombre ?? "") ||
    dataset !== (plan?.destino.dataset ?? "") ||
    JSON.stringify(config) !== JSON.stringify(initialConfiguration(plan));
  // Las dos escrituras avanzan el mismo control de la organizacion: mientras una esta en curso no se lanza la otra ni se sale.
  const busy = saving || savingUser !== null;
  const leaveState = useRef({ dirty, saving: busy });

  useEffect(() => {
    leaveState.current = { dirty, saving: busy };
  }, [dirty, busy]);

  // Quien cierre o cambie esta vista pregunta antes con `requestLeave`. Guardando no se sale: su resultado debe verse.
  useEffect(
    () =>
      registerLeaveGuard({
        active: () => leaveState.current.dirty || leaveState.current.saving,
        request: (action) => {
          if (!leaveState.current.saving) setLeaving({ run: action });
        },
      }),
    [],
  );

  useEffect(() => {
    let live = true;

    Promise.all([plan ? Promise.resolve([plan.destino]) : port.destinations(organizationId), port.catalogs(organizationId), port.people(organizationId), plan ? port.planUsers(plan.plan_id) : Promise.resolve([])]).then(
      ([nextDestinations, nextCatalogs, nextPeople, nextAdded]) => {
        if (!live) return;
        setDestinations(nextDestinations);
        setCatalogs(nextCatalogs);
        setPeople(nextPeople);
        setAdded(nextAdded);
      },
      (failure) => live && setLoadError(message(failure)),
    );

    return () => {
      live = false;
    };
  }, [port, organizationId, plan]);

  useEffect(() => {
    let live = true;

    // Sin tabla (o si no se puede consultar) el calendario sigue como siempre.
    port.calendarTable(organizationId).then(
      (found) => live && setHasCalendar(Boolean(found.tabla)),
      () => live && setHasCalendar(false),
    );

    return () => {
      live = false;
    };
  }, [port, organizationId]);

  const catalogIds = config.dimensions.map((item) => item.catalog_id).join("|");

  useEffect(() => {
    for (const id of catalogIds.split("|").filter(Boolean)) {
      port.catalogFields(id).then(
        (options) => setFields((current) => ({ ...current, [id]: options })),
        (failure) => setLoadError(message(failure)),
      );
    }
  }, [port, catalogIds]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const next = plan ? { ...config, version: plan.configuracion.version + 1 } : config;
    const found = configurationProblems(name, dataset, next);

    setProblems(found);
    setError(null);

    if (found.length) return;

    setSaving(true);

    try {
      if (plan) {
        await port.reconfigure(plan.plan_id, next);
        onSaved(plan.plan_id);
      } else {
        onSaved((await port.create(organizationId, name, dataset, next)).plan_id);
      }
    } catch (failure) {
      setError(message(failure));
    } finally {
      setSaving(false);
    }
  }

  async function generate() {
    if (periodicity === "personalizada") return;
    if (periodicity !== "calendario") {
      set({ periods: generatePeriods(periodicity, from, Number(count), config.calendar_version) });
      return;
    }

    setGenerating(true);
    setError(null);

    try {
      const periods = await port.calendarPeriods(organizationId, from, Number(count), split);
      setConfig((current) => ({ ...current, periods: periods.map((item) => ({ ...item, calendar_version: current.calendar_version })) }));
    } catch (failure) {
      setError(message(failure));
    } finally {
      setGenerating(false);
    }
  }

  async function setPlanUser(userId: string, adding: boolean) {
    if (!plan) return;
    setUserNotice(null);
    setError(null);
    setSavingUser(userId);

    try {
      await port.setPermissions(organizationId, userId, plan.plan_id, adding ? ["capturar", "publicar"] : []);
      setAdded(await port.planUsers(plan.plan_id));
      if (adding) setMember("");
      setUserNotice(adding ? "Usuario agregado." : "Usuario quitado.");
    } catch (failure) {
      setError(message(failure));
    } finally {
      setSavingUser(null);
    }
  }

  // Solo se agregan editores: quien administra ya puede ver, capturar y configurar.
  const candidates = people.filter((person) => person.editor && !added.some((item) => item.usuario_id === person.id));

  return (
    <form className={BOX} onSubmit={submit} noValidate>
      {loadError && <Alert tone="danger">{loadError}</Alert>}
      {plan && <Alert tone="info">Guardar crea la versión {plan.configuracion.version + 1}. Lo publicado no cambia.</Alert>}

      <SectionCard title="Plan" layout="stack">
        <div className="grid gap-4 md:grid-cols-2">
          <FormField label="Nombre" htmlFor="plan-name" required>
            <input id="plan-name" className={inputClass} value={name} maxLength={120} disabled={Boolean(plan)} onChange={(event) => setName(event.target.value)} />
          </FormField>
          <FormField label="Destino autorizado" htmlFor="plan-dataset" required hint="Solo los destinos de planes de la organización.">
            <select id="plan-dataset" className={inputClass} value={dataset} disabled={Boolean(plan)} onChange={(event) => setDataset(event.target.value)}>
              <option value="">Elige un destino</option>
              {destinations.map((item) => (
                <option key={item.dataset} value={item.dataset}>{`${item.proyecto} · ${item.dataset}`}</option>
              ))}
            </select>
          </FormField>
        </div>
      </SectionCard>

      <SectionCard title="Dimensiones" description="Una o dos, con llaves tomadas de un catálogo." layout="stack">
        <div className="space-y-3">
          {config.dimensions.map((item, index) => (
            <div key={item.key} className={ITEM}>
              <FormField label="Nombre" htmlFor={`dim-label-${index}`} required>
                <input id={`dim-label-${index}`} className={inputClass} value={item.label} onChange={(event) => set({ dimensions: patch(config.dimensions, index, { label: event.target.value }) })} />
              </FormField>
              <FormField label="Catálogo" htmlFor={`dim-catalog-${index}`} required>
                <select id={`dim-catalog-${index}`} className={inputClass} value={item.catalog_id} onChange={(event) => set({ dimensions: patch(config.dimensions, index, { catalog_id: event.target.value, label_field_id: "" }) })}>
                  <option value="">Elige un catálogo</option>
                  {catalogs.map((option) => (
                    <option key={option.id} value={option.id}>{option.label}</option>
                  ))}
                </select>
              </FormField>
              <FormField label="Campo de presentación" htmlFor={`dim-field-${index}`} required>
                <select id={`dim-field-${index}`} className={inputClass} value={item.label_field_id} disabled={!item.catalog_id} onChange={(event) => set({ dimensions: patch(config.dimensions, index, { label_field_id: event.target.value }) })}>
                  <option value="">Elige un campo</option>
                  {(fields[item.catalog_id] ?? []).map((option) => (
                    <option key={option.id} value={option.id}>{option.label}</option>
                  ))}
                </select>
              </FormField>
              {config.dimensions.length > 1 && <Remove label={`Quitar dimensión ${index + 1}`} onClick={() => set({ dimensions: without(config.dimensions, index) })} />}
            </div>
          ))}
          {config.dimensions.length < MAX_DIMENSIONS && (
            <Add onClick={() => set({ dimensions: [...config.dimensions, { key: nextKey("dim", config.dimensions.map((item) => item.key)), label: "", catalog_id: "", label_field_id: "" }] })}>Añadir dimensión</Add>
          )}
        </div>
      </SectionCard>

      <SectionCard title="Indicadores" description="Tipo de valor y rango permitido. Sin mínimo se admiten negativos." layout="stack">
        <div className="space-y-3">
          {config.indicators.map((item, index) => (
            <div key={item.key} className={ITEM}>
              <FormField label="Nombre" htmlFor={`ind-label-${index}`} required>
                <input id={`ind-label-${index}`} className={inputClass} value={item.label} onChange={(event) => set({ indicators: patch(config.indicators, index, { label: event.target.value }) })} />
              </FormField>
              <FormField label="Tipo de valor" htmlFor={`ind-type-${index}`}>
                <select id={`ind-type-${index}`} className={inputClass} value={item.value_type} onChange={(event) => set({ indicators: patch(config.indicators, index, { value_type: event.target.value as ValueType }) })}>
                  {Object.entries(VALUE_TYPE_LABELS).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </FormField>
              <FormField label="Mínimo" htmlFor={`ind-min-${index}`}>
                <input id={`ind-min-${index}`} className={inputClass} inputMode="decimal" value={item.minimum ?? ""} onChange={(event) => set({ indicators: patch(config.indicators, index, { minimum: event.target.value.trim() || null }) })} />
              </FormField>
              <FormField label="Máximo" htmlFor={`ind-max-${index}`}>
                <input id={`ind-max-${index}`} className={inputClass} inputMode="decimal" value={item.maximum ?? ""} onChange={(event) => set({ indicators: patch(config.indicators, index, { maximum: event.target.value.trim() || null }) })} />
              </FormField>
              {config.indicators.length > 1 && <Remove label={`Quitar indicador ${index + 1}`} onClick={() => set({ indicators: without(config.indicators, index) })} />}
            </div>
          ))}
          <Add onClick={() => set({ indicators: [...config.indicators, { key: freshKey("ind"), label: "", value_type: "entero", minimum: "0", maximum: null }] })}>Añadir indicador</Add>
        </div>
      </SectionCard>

      <SectionCard title="Bloques" description="Cada bloque se captura y publica por separado." layout="stack">
        <div className="space-y-3">
          {config.blocks.map((item, index) => (
            <div key={item.key} className={ITEM}>
              <FormField label="Nombre" htmlFor={`block-label-${index}`} required>
                <input id={`block-label-${index}`} className={inputClass} value={item.label} onChange={(event) => set({ blocks: patch(config.blocks, index, { label: event.target.value }) })} />
              </FormField>
              <fieldset className="lg:col-span-2">
                <legend className="mb-1 text-[13px] font-medium text-secondary">Indicadores del bloque</legend>
                <div className="flex flex-wrap gap-x-4">
                  {config.indicators.map((indicator, position) => (
                    <label key={indicator.key} className={CHECK}>
                      <input
                        type="checkbox"
                        checked={item.indicators.includes(indicator.key)}
                        onChange={(event) => set({ blocks: patch(config.blocks, index, { indicators: event.target.checked ? [...item.indicators, indicator.key] : item.indicators.filter((key) => key !== indicator.key) }) })}
                      />
                      {indicator.label || `Indicador ${position + 1}`}
                    </label>
                  ))}
                </div>
              </fieldset>
              {config.blocks.length > 1 && <Remove label={`Quitar bloque ${index + 1}`} onClick={() => set({ blocks: without(config.blocks, index) })} />}
            </div>
          ))}
          <Add onClick={() => set({ blocks: [...config.blocks, { key: freshKey("bloque"), label: "", indicators: [] }] })}>Añadir bloque</Add>
        </div>
      </SectionCard>

      <SectionCard title="Calendario y cierre" description="Cada periodo se cierra solo al terminar su último día en la zona horaria del plan; no hay días de gracia." layout="stack">
        <div className="space-y-3">
          <div className="grid gap-4 md:grid-cols-2">
            <FormField label="Zona horaria" htmlFor="plan-zone" required>
              <input id="plan-zone" className={inputClass} value={config.calendar_timezone} onChange={(event) => set({ calendar_timezone: event.target.value })} />
            </FormField>
            <FormField label="Versión del calendario" htmlFor="plan-calendar" required>
              <input id="plan-calendar" className={inputClass} value={config.calendar_version} onChange={(event) => set({ calendar_version: event.target.value })} />
            </FormField>
          </div>
          <SegmentedControl<Periodicity | "calendario">
            ariaLabel="Periodicidad" className="max-sm:grid max-sm:w-full max-sm:grid-cols-2"
            value={periodicity}
            onChange={setPeriodicity}
            options={[{ value: "mensual", label: "Mensual" }, { value: "trimestral", label: "Trimestral" }, ...(hasCalendar ? [{ value: "calendario" as const, label: "Calendario" }] : []), { value: "personalizada", label: "Personalizada" }]}
          />
          {periodicity === "calendario" && (
            <div>
              <SegmentedControl<CalendarSplit> ariaLabel="Dividir por" value={split} onChange={setSplit} options={[{ value: "meses", label: "Meses" }, { value: "semanas", label: "Semanas y cierre" }]} />
            </div>
          )}
          {periodicity !== "personalizada" && (
            <div className="grid items-end gap-3 md:grid-cols-3">
              <FormField label="Primer mes" htmlFor="plan-from">
                <input id="plan-from" type="month" className={inputClass} value={from} onChange={(event) => setFrom(event.target.value)} />
              </FormField>
              <FormField label={periodicity === "calendario" ? "Número de meses" : "Número de periodos"} htmlFor="plan-count">
                <input id="plan-count" className={inputClass} inputMode="numeric" value={count} onChange={(event) => setCount(event.target.value)} />
              </FormField>
              <button type="button" className={btnSecondary} onClick={generate} disabled={!from || generating}>Generar periodos</button>
            </div>
          )}
          {config.periods.map((item, index) => (
            <div key={index} className={ITEM}>
              <FormField label="Clave" htmlFor={`period-key-${index}`}>
                <input id={`period-key-${index}`} className={inputClass} value={item.key} onChange={(event) => set({ periods: patch(config.periods, index, { key: event.target.value }) })} />
              </FormField>
              <FormField label="Desde" htmlFor={`period-start-${index}`}>
                <input id={`period-start-${index}`} type="date" className={inputClass} value={item.start} onChange={(event) => set({ periods: patch(config.periods, index, { start: event.target.value }) })} />
              </FormField>
              <FormField label="Hasta" htmlFor={`period-end-${index}`}>
                <input id={`period-end-${index}`} type="date" className={inputClass} value={item.end} onChange={(event) => set({ periods: patch(config.periods, index, { end: event.target.value }) })} />
              </FormField>
              <Remove label={`Quitar periodo ${index + 1}`} onClick={() => set({ periods: without(config.periods, index) })} />
            </div>
          ))}
          <Add onClick={() => set({ periods: [...config.periods, { key: "", start: "", end: "", calendar_version: config.calendar_version }] })}>Añadir periodo</Add>
        </div>
      </SectionCard>

      <SectionCard title="Reglas" description="Cuadre entre bloques y aviso de variación. El bloque de referencia es el que sirve de comparación." layout="stack">
        <div className="space-y-3">
          {config.reconciliations.map((rule, index) => (
            <div key={index} className={ITEM}>
              {([["block", "Bloque"], ["against_block", "Bloque de referencia"]] as const).map(([property, label]) => (
                <FormField key={property} label={label} htmlFor={`rule-${property}-${index}`}>
                  <select id={`rule-${property}-${index}`} className={inputClass} value={rule[property]} onChange={(event) => set({ reconciliations: patch(config.reconciliations, index, { [property]: event.target.value }) })}>
                    <option value="">Elige un bloque</option>
                    {config.blocks.map((block) => (
                      <option key={block.key} value={block.key}>{block.label || block.key}</option>
                    ))}
                  </select>
                </FormField>
              ))}
              <FormField label="Indicador" htmlFor={`rule-indicator-${index}`}>
                <select id={`rule-indicator-${index}`} className={inputClass} value={rule.indicator} onChange={(event) => set({ reconciliations: patch(config.reconciliations, index, { indicator: event.target.value }) })}>
                  <option value="">Elige un indicador</option>
                  {config.indicators.map((indicator, position) => (
                    <option key={indicator.key} value={indicator.key}>{indicator.label || `Indicador ${position + 1}`}</option>
                  ))}
                </select>
              </FormField>
              <FormField label="Tolerancia" htmlFor={`rule-tolerance-${index}`}>
                <input id={`rule-tolerance-${index}`} className={inputClass} inputMode="decimal" value={rule.tolerance} onChange={(event) => set({ reconciliations: patch(config.reconciliations, index, { tolerance: event.target.value }) })} />
              </FormField>
              <Remove label={`Quitar cuadre ${index + 1}`} onClick={() => set({ reconciliations: without(config.reconciliations, index) })} />
            </div>
          ))}
          <Add onClick={() => set({ reconciliations: [...config.reconciliations, { block: "", against_block: "", indicator: "", tolerance: "0" }] })}>Añadir cuadre</Add>
          <FormField label="Avisar si un valor cambia más de (%)" htmlFor="plan-variation" hint="Advierte; no bloquea." className="max-w-xs">
            <input id="plan-variation" className={inputClass} inputMode="decimal" value={toPercent(config.variation_warning)} onChange={(event) => set({ variation_warning: fromPercent(event.target.value) })} />
          </FormField>
        </div>
      </SectionCard>

      <SectionCard title="Usuarios" description="Los editores agregados ven el plan y capturan. Los administradores ya pueden ver, capturar y configurar sin agregarse." layout="stack">
        {plan ? (
          <div className="space-y-3">
            <div className="flex flex-wrap items-end gap-2">
              <FormField label="Agregar usuario" htmlFor="plan-user" className="w-full max-w-md">
                <select id="plan-user" className={inputClass} value={member} disabled={savingUser !== null} onChange={(event) => { setMember(event.target.value); setUserNotice(null); }}>
                  <option value="">Elige una persona</option>
                  {candidates.map((person) => (
                    <option key={person.id} value={person.id}>{person.label}</option>
                  ))}
                </select>
              </FormField>
              <LoadingButton variant="secondary" icon={<Plus className="h-4 w-4" aria-hidden="true" />} loading={savingUser !== null && savingUser === member} loadingLabel="Agregando" disabled={!member || busy} onClick={() => setPlanUser(member, true)}>
                Agregar
              </LoadingButton>
            </div>
            {added.length === 0 ? (
              <p className="text-sm text-muted">Todavía no hay usuarios agregados.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className={`${tableClass} w-full`}>
                  <thead>
                    <tr>
                      <th scope="col" className={thClass}>Persona</th>
                      <th scope="col" className={thClass}>Rol</th>
                      <th scope="col" className={thClass}>Puede</th>
                      <th scope="col" className={thClass}><span className="sr-only">Acciones</span></th>
                    </tr>
                  </thead>
                  <tbody className={tbodyClass}>
                    {added.map((item) => {
                      const person = people.find((option) => option.id === item.usuario_id);
                      const label = person?.label ?? "Persona sin acceso vigente";

                      return (
                        <tr key={item.usuario_id}>
                          <td className={tdClass}>{label}</td>
                          <td className={tdClass}>{person?.editor ? "Editor" : "—"}</td>
                          <td className={tdClass}>{person?.editor ? "Ver y capturar" : "Según su rol"}</td>
                          <td className={`${tdClass} text-right`}>
                            {item.todos ? (
                              <span className="text-xs text-muted">Agregado a todos los planes</span>
                            ) : (
                              <LoadingButton variant="secondary" loading={savingUser === item.usuario_id} loadingLabel="Quitando" disabled={busy} onClick={() => setPlanUser(item.usuario_id, false)}>
                                Quitar<span className="sr-only"> a {label}</span>
                              </LoadingButton>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {userNotice && <Alert tone="success">{userNotice}</Alert>}
          </div>
        ) : (
          <p className="text-sm text-muted">Agrega usuarios después de crear el plan.</p>
        )}
      </SectionCard>

      {problems.length > 0 && (
        <Alert tone="danger" title="Revisa la configuración">
          <ul className="list-disc pl-4">
            {problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </Alert>
      )}
      {error && <Alert tone="danger">{error}</Alert>}

      <FormActions sticky>
        <LoadingButton type="submit" variant="primary" loading={saving} disabled={savingUser !== null} loadingLabel="Guardando" icon={<Save className="h-4 w-4" aria-hidden="true" />}>
          {plan ? "Guardar versión" : "Crear plan"}
        </LoadingButton>
      </FormActions>

      <UnsavedChangesDialog
        open={leaving !== null}
        busy={busy}
        onLeave={() => {
          setLeaving(null);
          leaving?.run();
        }}
        onStay={() => setLeaving(null)}
      />
    </form>
  );
}
