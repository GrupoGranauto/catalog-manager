// PHASE-4A / E2: alta normal con Idempotency-Key. Modulo puro (sin React; red, almacenamiento, reloj y espera inyectables) para probarlo con `npm test`.
//
// Reglas que NO se relajan:
//  * hay como mucho UNA operacion sin resolver por usuario + organizacion + catalogo en el navegador, y su clave se guarda ANTES de enviar; si no se puede guardar, no se envia;
//  * en el navegador no se guarda NADA derivado de los valores del registro (tampoco una huella: con la clave al lado se podrian adivinar). El contenido enviado vive solo en memoria;
//  * una clave NUEVA solo nace cuando la anterior YA NO PUEDE ESCRIBIR: su exito ya fue visto, o el servidor lo prueba (cerrada, o agoto sus intentos). Ni `not_found`, ni un fallo, ni un rechazo,
//    ni la expiracion, ni el paso del tiempo bastan;
//  * el cierre se pide solo, sin controles: al menos 120 s despues del ultimo envio y nunca con un envio en curso. Cerrar no borra lo capturado en el formulario;
//  * mas alla de 150 dias no hay evidencia posible: la operacion queda bloqueada;
//  * no existe forma de descartar una operacion sin resolver (tampoco declarando que es otro registro);
//  * tras un rechazo definitivo se CONSERVA la clave aunque cambie el contenido: una clave produce como mucho un registro;
//  * un contenido que no se puede comprobar (recarga u otra pestana) solo se reenvia si el servidor confirma que ya tiene un trabajo de esa clave: es el quien rechaza otro contenido;
//  * antes de REENVIAR se consulta el estado: si el servidor no confirma que sigue protegiendo contra duplicados, no se envia;
//  * sin alta idempotente anunciada (drain, apagado u otra version) un pendiente se resuelve ANTES de permitir el alta de siempre;
//  * las consultas son progresivas y limitadas, igual que los reenvios y los cierres automaticos.

import { parseTemporalFailure } from "@/lib/temporalErrors";

export const IDEMPOTENCY_HEADER = "Idempotency-Key";
export const KEY_TTL_MS = 24 * 60 * 60 * 1000;
export const POLL_DELAYS_MS = [1000, 2000, 3000, 5000, 8000, 13000];
export const MAX_RETRY_AFTER_MS = 15000;
// Envios de una misma clave sin un resultado confirmado: el original y tres reintentos.
export const MAX_SENDS = 4;
// El primer 202 llego a tardar ~22 s en DEV: la espera de un envio es holgada. Cortarla no cancela la escritura.
export const SEND_TIMEOUT_MS = 90000;
export const STATUS_TIMEOUT_MS = 20000;
// Minimo desde el ultimo envio antes de pedir un cierre (mayor que la espera de un envio). Es politica de uso: la seguridad la da el cierre del servidor, no este plazo.
export const AUTO_CLOSE_AFTER_MS = 120000;
export const MAX_AUTO_ATTEMPTS = 3;
// El mismo horizonte de recuperacion del servidor.
export const KEY_HORIZON_MS = 150 * 24 * 60 * 60 * 1000;

export const MSG_NO_STORAGE = "Este navegador no permite recordar el envío, así que no se envió nada. Habilita el almacenamiento del sitio para guardar.";

const STORAGE_PREFIX = "cm:record-create:v1";
const KEY_PATTERN = /^\d{13}\.[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const REJECTION_FALLBACK = "No se pudo crear el registro";

export interface OperationScope {
  userId: string;
  organizationId: string;
  catalogId: string;
}

export const storageKey = ({ userId, organizationId, catalogId }: OperationScope) =>
  [STORAGE_PREFIX, ...[userId, organizationId, catalogId].map(encodeURIComponent)].join(":");

// "elsewhere": otra pestana cerro el envio cuyo contenido aun tiene este formulario (no se persiste).
// "unverifiable": la clave es mas antigua que el horizonte; no hay evidencia posible.
export type ReviewReason = "limit" | "elsewhere" | "unverifiable";
// "unverified": no hay forma de comprobar que lo capturado sea lo ya enviado.
export type PendingReason = "in_progress" | "unknown" | "not_found" | "unreachable" | "unavailable" | "denied" | "stopped" | "unverified" | "expired" | "draining" | "closing";

// Lo UNICO que se guarda en el navegador.
export interface OperationEntry {
  v: 1;
  key: string;
  createdAt: number;
  // Momento del ultimo envio: desde ahi corre el minimo para pedir un cierre.
  lastSentAt: number;
  // "rejected": todo lo enviado fue rechazado sin escribir; la clave se conserva y el contenido es libre.
  state: "unresolved" | "failed" | "rejected" | "succeeded" | "review";
  // Envios desde el ultimo resultado confirmado (limita los reintentos).
  sends: number;
  reason?: ReviewReason;
  registroId?: string;
  // false: exito conocido por una consulta cuya confirmacion (donde el servidor audita) aun no llego.
  audited?: boolean;
}

export type Outcome =
  | { kind: "idle" }
  | { kind: "succeeded"; registroId: string; recovered: boolean }
  | { kind: "pending"; reason: PendingReason }
  | { kind: "failed" }
  | { kind: "rejected"; message: string }
  | { kind: "review"; reason: ReviewReason }
  | { kind: "mismatch" }
  // El servidor probo que el envio anterior no se guardo ni podra guardarse.
  | { kind: "closed" }
  | { kind: "busy" };

export interface OperationView {
  activity: "sending" | "waiting" | null;
  outcome: Outcome;
  // Este formulario envio el contenido pendiente y aun lo tiene: no se edita, para reenviar exactamente lo mismo.
  locked: boolean;
  // Queda un cierre automatico programado que PUEDE resolver lo mostrado: solo entonces el aviso lo anuncia.
  autoCheck: boolean;
}

export const IDLE_VIEW: OperationView = { activity: null, outcome: { kind: "idle" }, locked: false, autoCheck: false };

type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export interface OperationDeps {
  scope: OperationScope;
  apiUrl: string;
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  storage?: StorageLike | null;
  onChange?: (view: OperationView) => void;
  now?: () => number;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  // false: el servidor no anuncia el alta idempotente. No nace ni sale ninguna clave; solo se resuelve lo pendiente.
  admitsNew?: boolean;
  // Programa el cierre automatico y devuelve como cancelarlo.
  schedule?: (ms: number, task: () => void) => () => void;
  // Exclusion entre pestanas mientras se decide que clave usar (Web Locks); sin soporte, se ejecuta directamente.
  lock?: <T>(name: string, task: () => Promise<T>) => Promise<T>;
}

// --- clave y contenido ------------------------------------------------------------------------------------------------------------------------

export function newOperationKey(nowMs: number): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));

  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;

  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");

  return `${String(Math.floor(nowMs)).padStart(13, "0")}.${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

const issuedAt = (key: string) => Number(key.slice(0, 13));

// Forma comparable del contenido, sin depender del orden de los campos. SOLO para memoria: nunca se guarda ni se registra.
export function canonicalContent(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(canonicalContent).join(",")}]`;
  }

  if (value !== null && typeof value === "object") {
    const record = value as Record<string, unknown>;

    return `{${Object.keys(record)
      .filter((key) => record[key] !== undefined)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonicalContent(record[key])}`)
      .join(",")}}`;
  }

  return JSON.stringify(value) ?? "null";
}

// --- almacenamiento ---------------------------------------------------------------------------------------------------------------------------

// Devuelve SOLO los campos conocidos: cualquier otro dato se pierde en la siguiente escritura.
export function parseEntry(raw: string | null): OperationEntry | null {
  if (!raw) {
    return null;
  }

  try {
    const { v, key, createdAt, lastSentAt = createdAt, state, sends, reason, registroId, audited } = JSON.parse(raw) as OperationEntry;
    const valid =
      v === 1 &&
      typeof key === "string" &&
      KEY_PATTERN.test(key) &&
      typeof createdAt === "number" &&
      typeof lastSentAt === "number" &&
      ["unresolved", "failed", "rejected", "succeeded", "review"].includes(state) &&
      Number.isInteger(sends) &&
      (state !== "succeeded" || typeof registroId === "string");

    return valid ? { v, key, createdAt, lastSentAt, state, sends, reason, registroId, audited } : null;
  } catch {
    return null;
  }
}

function createStore(name: string, storage: StorageLike | null, now: () => number) {
  const read = (): OperationEntry | null => {
    try {
      const entry = parseEntry(storage?.getItem(name) ?? null);

      // Un exito ya vencido no necesita aviso. Lo NO resuelto nunca se borra por antiguedad.
      if (entry?.state === "succeeded" && now() - entry.createdAt > KEY_TTL_MS) {
        storage?.removeItem(name);
        return null;
      }

      return entry;
    } catch {
      return null;
    }
  };

  // false: no quedo guardado.
  const write = (entry: OperationEntry): boolean => {
    try {
      storage?.setItem(name, JSON.stringify(entry));
      return storage !== null;
    } catch {
      return false;
    }
  };

  return {
    read,
    write,
    // Solo toca la operacion si sigue siendo la de `key` (otra pestana pudo reemplazarla).
    update(key: string, patch: Partial<OperationEntry>) {
      const entry = read();

      if (entry?.key === key) {
        write({ ...entry, ...patch });
      }
    },
    // SOLO para claves que ya no pueden escribir (o cuyo exito ya se vio).
    remove(key: string) {
      if (read()?.key === key) {
        try {
          storage?.removeItem(name);
        } catch {
          // Si no se puede borrar, la operacion se conserva: es el lado seguro.
        }
      }
    },
  };
}

// --- controlador ------------------------------------------------------------------------------------------------------------------------------

type Probe =
  | { state: "succeeded"; registroId: string }
  | { state: "failed" | "closed" | "unverifiable"; retryAfterMs?: number }
  | { state: PendingReason; retryAfterMs?: number };

function defaultSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, ms);

    signal.addEventListener("abort", done);
  });
}

// En el navegador un temporizador pendiente no impide nada; en las pruebas de Node no debe retener el proceso.
function defaultSchedule(ms: number, task: () => void): () => void {
  const timer = setTimeout(task, ms) as unknown as { unref?: () => void };

  timer.unref?.();

  return () => clearTimeout(timer as unknown as ReturnType<typeof setTimeout>);
}

const retryAfterOf = (response: Response) => {
  const seconds = Number(response.headers.get("Retry-After"));

  return Number.isFinite(seconds) && seconds > 0 ? Math.min(seconds * 1000, MAX_RETRY_AFTER_MS) : 0;
};

const detailOf = (body: unknown): Record<string, unknown> => {
  const detail = (body as { detail?: unknown } | null)?.detail;

  return detail !== null && typeof detail === "object" && !Array.isArray(detail) ? (detail as Record<string, unknown>) : {};
};

interface Send {
  entry: OperationEntry;
  // Ningun envio de esta clave pudo escribir hasta ahora: un rechazo de este envio lo mantiene asi.
  clean: boolean;
  // Estado anterior, para restaurarlo si el servidor rechaza este contenido por no ser el de la clave.
  previous?: OperationEntry;
}

export function createRecordOperation(deps: OperationDeps) {
  const now = deps.now ?? Date.now;
  const sleep = deps.sleep ?? defaultSleep;
  const schedule = deps.schedule ?? defaultSchedule;
  const lock = deps.lock ?? (<T,>(_name: string, task: () => Promise<T>) => task());
  // false: el servidor no anuncia el alta idempotente (drain, apagado u otra version). No nace ni sale ninguna clave: solo se resuelve lo pendiente.
  const admitsNew = deps.admitsNew ?? true;
  const name = storageKey(deps.scope);
  const store = createStore(name, deps.storage ?? null, now);
  const base = `${deps.apiUrl}/catalogs/${encodeURIComponent(deps.scope.catalogId)}`;

  let view: OperationView = IDLE_VIEW;
  let running: AbortController | null = null;
  // Contenido que salio de ESTE formulario con una clave (solo memoria) y clave de la operacion que se esta mostrando.
  let sent: { key: string; content: string } | null = null;
  let shownKey: string | null = null;
  // Diferencia con el reloj del servidor, aprendida de un rechazo por vigencia.
  let clockOffset = 0;
  // Cierre automatico programado (como mucho uno) e intentos por clave.
  let cancelAuto: (() => void) | null = null;
  let autoAttempts = { key: "", count: 0 };

  function emit(activity: OperationView["activity"], outcome: Outcome) {
    const unresolved = activity !== null || outcome.kind === "pending" || outcome.kind === "review" || outcome.kind === "failed";

    view = { activity, outcome, locked: unresolved && sent !== null && sent.key === shownKey, autoCheck: activity === null && willAutoCheck(outcome) };
    deps.onChange?.(view);
  }

  const tooOld = (key: string) => now() + clockOffset - issuedAt(key) > KEY_HORIZON_MS;

  // El tiempo NO demuestra que no se vaya a escribir: solo decide cuando pedir el cierre. La prueba la da el servidor.
  const autoCloseDue = (entry: OperationEntry) => now() - entry.lastSentAt >= AUTO_CLOSE_AFTER_MS;

  const closable = (entry: OperationEntry) =>
    entry.state === "unresolved" || entry.state === "failed" || (entry.state === "review" && entry.reason === "limit") || (entry.state === "rejected" && !admitsNew);

  const autoAttemptsFor = (key: string) => (autoAttempts.key === key ? autoAttempts.count : 0);

  // Sin permiso o sin la proteccion disponible un cierre no puede resolver nada: no se promete.
  function willAutoCheck(outcome: Outcome): boolean {
    if (outcome.kind === "pending" && (outcome.reason === "unavailable" || outcome.reason === "denied")) {
      return false;
    }

    const entry = store.read();

    return !!entry && closable(entry) && !tooOld(entry.key) && autoAttemptsFor(entry.key) < MAX_AUTO_ATTEMPTS;
  }

  // --- resultados que se guardan ---

  const succeeded = (key: string, registroId: string, recovered: boolean, audited: boolean): Outcome => {
    store.update(key, { state: "succeeded", registroId, reason: undefined, audited });

    return { kind: "succeeded", registroId, recovered };
  };

  const confirmedFailure = (key: string): Outcome => {
    store.update(key, { state: "failed", sends: 0, reason: undefined });

    return { kind: "failed" };
  };

  const review = (key: string, reason: ReviewReason): Outcome => {
    store.update(key, { state: "review", reason });

    return { kind: "review", reason };
  };

  // Rechazo sin escritura posible: la clave se CONSERVA y el contenido queda libre para corregirse.
  const rejected = (key: string, message: string): Outcome => {
    store.update(key, { state: "rejected", sends: 0, reason: undefined });
    sent = null;

    return { kind: "rejected", message };
  };

  // UNICA salida de una clave sin exito: el servidor PROBO que ya no puede escribir. Los valores del formulario no se tocan.
  const release = (key: string) => {
    store.remove(key);
    sent = null;
  };

  const closed = (key: string): Outcome => {
    release(key);

    return { kind: "closed" };
  };

  // --- red ---

  async function request(url: string, init: RequestInit, timeoutMs: number, run: AbortController): Promise<Response> {
    const controller = new AbortController();
    const abort = () => controller.abort();
    const timer = setTimeout(abort, timeoutMs);

    run.signal.addEventListener("abort", abort);

    try {
      return await deps.fetch(url, { ...init, signal: controller.signal });
    } finally {
      clearTimeout(timer);
      run.signal.removeEventListener("abort", abort);
    }
  }

  // Lee la respuesta de una consulta de estado o de un cierre.
  async function readOperation(response: Response): Promise<Probe> {
    const body = await response.json().catch(() => null);

    if (response.ok) {
      const state = (body as { operation?: { state?: unknown } } | null)?.operation?.state;
      const registroId = (body as { registro_id?: unknown } | null)?.registro_id;

      if (state === "succeeded") {
        return typeof registroId === "string" && registroId ? { state, registroId } : { state: "unknown" };
      }

      if (state === "failed" || state === "closed" || state === "unverifiable" || state === "in_progress" || state === "not_found") {
        return { state, retryAfterMs: retryAfterOf(response) };
      }

      return { state: "unreachable" };
    }

    const code = detailOf(body).code;

    if (response.status === 503 && code === "IDEMPOTENCY_STATE_UNKNOWN") {
      return { state: "unknown", retryAfterMs: retryAfterOf(response) };
    }

    if (response.status === 422 && code === "IDEMPOTENCY_KEY_UNVERIFIABLE") {
      return { state: "unverifiable" };
    }

    if (response.status === 404) {
      return { state: "unavailable" };
    }

    return { state: response.status === 401 || response.status === 403 ? "denied" : "unreachable" };
  }

  async function ask(key: string, method: "GET" | "POST", run: AbortController): Promise<Probe> {
    const url = `${base}/record-operations/${encodeURIComponent(key)}${method === "POST" ? "/close" : ""}`;

    try {
      return await readOperation(await request(url, { method }, STATUS_TIMEOUT_MS, run));
    } catch {
      return { state: "unreachable" };
    }
  }

  // UNA consulta de estado. Solo lee: nunca envia el registro ni cambia nada en el servidor.
  const probe = (key: string, run: AbortController) => ask(key, "GET", run);

  // El exito conocido por una CONSULTA se confirma con la mutacion explicita (cerrar una operacion guardada no la cambia): ahi el servidor registra la auditoria, una sola vez.
  async function audit(key: string, run: AbortController): Promise<boolean> {
    for (let attempt = 0; attempt < 2 && !run.signal.aborted; attempt += 1) {
      if ((await ask(key, "POST", run)).state === "succeeded") {
        return true;
      }
    }

    return false;
  }

  const stopped: Outcome = { kind: "pending", reason: "stopped" };

  // Resultado DEFINITIVO de una respuesta, o null.
  async function settled(key: string, result: Probe, run: AbortController, recovered: boolean, viaClose = false): Promise<Outcome | null> {
    if (result.state === "succeeded") {
      const outcome = succeeded(key, result.registroId, recovered, viaClose);

      if (!viaClose && (await audit(key, run))) {
        store.update(key, { audited: true });
      }

      return run.signal.aborted ? stopped : outcome;
    }

    if (result.state === "closed") {
      return closed(key);
    }

    return result.state === "unverifiable" ? review(key, "unverifiable") : null;
  }

  // Pide el cierre. Solo `closed` libera la clave; en curso o con dudas, la operacion se conserva.
  async function requestClose(key: string, run: AbortController): Promise<Outcome> {
    emit("waiting", { kind: "pending", reason: "closing" });

    const result = await ask(key, "POST", run);

    if (run.signal.aborted) {
      return stopped;
    }

    return (await settled(key, result, run, true, true)) ?? { kind: "pending", reason: result.state as PendingReason };
  }

  // Consultas progresivas y LIMITADAS hasta un estado definitivo.
  async function poll(key: string, run: AbortController, options: { immediate?: boolean; retryAfterMs?: number; recovered?: boolean } = {}): Promise<Outcome> {
    let retryAfterMs = options.retryAfterMs ?? 0;
    let last: PendingReason = "unreachable";

    for (const delay of options.immediate ? [0, ...POLL_DELAYS_MS] : POLL_DELAYS_MS) {
      if (delay > 0) {
        emit("waiting", { kind: "pending", reason: last });
        await sleep(Math.max(delay, retryAfterMs), run.signal);
      }

      if (run.signal.aborted) {
        return stopped;
      }

      const result = await probe(key, run);

      if (run.signal.aborted) {
        return stopped;
      }

      const final = await settled(key, result, run, options.recovered ?? false);

      if (final) {
        return final;
      }

      if (result.state === "failed") {
        return confirmedFailure(key);
      }

      last = result.state as PendingReason;
      retryAfterMs = "retryAfterMs" in result ? (result.retryAfterMs ?? 0) : 0;

      // Sin proteccion disponible o sin permiso: repetir la consulta no cambia nada.
      if (last === "unavailable" || last === "denied") {
        break;
      }
    }

    const entry = store.read();

    if (entry?.key === key && entry.state === "review" && entry.reason) {
      return { kind: "review", reason: entry.reason };
    }

    if (entry?.key === key && entry.sends >= MAX_SENDS && (last === "unknown" || last === "not_found")) {
      return review(key, "limit");
    }

    return { kind: "pending", reason: last };
  }

  // Resuelve lo pendiente SIN enviar el registro: consulta y, si ya paso el minimo desde el ultimo envio, pide el cierre.
  async function recoverEntry(entry: OperationEntry, run: AbortController): Promise<Outcome> {
    const { key } = entry;

    if (tooOld(key)) {
      return review(key, "unverifiable");
    }

    emit("waiting", { kind: "pending", reason: "in_progress" });

    const result = await probe(key, run);

    if (run.signal.aborted) {
      return stopped;
    }

    const final = await settled(key, result, run, true);

    if (final) {
      return final;
    }

    // En curso o sin respuesta: se espera de forma acotada; un envio en curso nunca se salta.
    if (result.state === "in_progress" || result.state === "unreachable") {
      return poll(key, run, { recovered: true });
    }

    const current = store.read();
    const answered = result.state === "not_found" || result.state === "failed" || result.state === "unknown";

    if (answered && current?.key === key && closable(current) && autoCloseDue(current)) {
      return requestClose(key, run);
    }

    if (result.state === "failed") {
      return confirmedFailure(key);
    }

    return current?.state === "review" && current.reason ? { kind: "review", reason: current.reason } : { kind: "pending", reason: result.state as PendingReason };
  }

  // Operacion nueva, guardada ANTES de enviar: una recarga a mitad del envio no pierde la clave. null = no se pudo guardar.
  function claim(): OperationEntry | null {
    const entry: OperationEntry = { v: 1, key: newOperationKey(now() + clockOffset), createdAt: now(), lastSentAt: now(), state: "unresolved", sends: 1 };

    return store.write(entry) ? entry : null;
  }

  const noStorage: Outcome = { kind: "rejected", message: MSG_NO_STORAGE };

  async function post({ entry, clean, previous }: Send, body: unknown, run: AbortController): Promise<Outcome> {
    const { key } = entry;
    let response: Response;

    if (run.signal.aborted) {
      return stopped;
    }

    sent = { key, content: canonicalContent(body) };
    shownKey = key;
    emit("sending", { kind: "pending", reason: "in_progress" });

    try {
      response = await request(
        `${base}/records`,
        { method: "POST", headers: { "Content-Type": "application/json", [IDEMPOTENCY_HEADER]: key }, body: JSON.stringify(body) },
        SEND_TIMEOUT_MS,
        run
      );
    } catch {
      return run.signal.aborted ? stopped : poll(key, run);
    }

    const payload = await response.json().catch(() => null);

    if (run.signal.aborted) {
      return stopped;
    }

    if (response.status === 202) {
      return poll(key, run, { retryAfterMs: retryAfterOf(response) });
    }

    if (response.ok) {
      const registroId = (payload as { registro_id?: unknown } | null)?.registro_id;

      // El propio POST ya quedo auditado en el servidor.
      return typeof registroId === "string" && registroId ? succeeded(key, registroId, false, true) : poll(key, run);
    }

    const detail = detailOf(payload);
    const code = typeof detail.code === "string" ? detail.code : "";
    const message = parseTemporalFailure(response.status, payload, REJECTION_FALLBACK).message;

    switch (code) {
      case "IDEMPOTENCY_STATE_UNKNOWN":
        return poll(key, run, { retryAfterMs: retryAfterOf(response) });

      case "IDEMPOTENCY_WRITE_FAILED":
        return confirmedFailure(key);

      // Terminales seguros: la clave se cerro, o los cinco intentos del servidor fallaron sin escribir.
      case "IDEMPOTENCY_KEY_CLOSED":
        return closed(key);

      case "IDEMPOTENCY_ATTEMPTS_EXHAUSTED":
        release(key);

        return { kind: "rejected", message };

      // El servidor tiene esta clave ligada a OTRO contenido: no guardo nada. Lo capturado aqui no es lo enviado antes.
      case "IDEMPOTENCY_KEY_REUSED":
        store.update(key, { state: previous?.state === "failed" ? "failed" : "unresolved", sends: previous?.sends ?? 0 });
        sent = null;

        return { kind: "mismatch" };

      // Vencida para ESCRIBIR (o el reloj del equipo esta desfasado): no basta para usar otra clave. Se cerrara y solo entonces nacera otra.
      case "IDEMPOTENCY_KEY_EXPIRED":
        if (typeof detail.server_time_ms === "number") {
          clockOffset = detail.server_time_ms - now();
        }

        return { kind: "pending", reason: "expired" };

      case "IDEMPOTENCY_KEY_UNVERIFIABLE":
        return review(key, "unverifiable");

      case "IDEMPOTENCY_DRAINING":
        return { kind: "pending", reason: "draining" };
    }

    const definitive =
      code === "IDEMPOTENCY_KEY_INVALID" ||
      code === "IDEMPOTENCY_REGION_MISMATCH" ||
      code === "IDEMPOTENCY_IDENTITY_MISMATCH" ||
      (response.status >= 400 && response.status < 500 && response.status !== 408);

    return definitive && clean ? rejected(key, message) : poll(key, run, { retryAfterMs: retryAfterOf(response) });
  }

  type Plan = { done: Outcome } | { send: OperationEntry } | { check: OperationEntry } | { recover: OperationEntry };

  function decide(content: string): Plan {
    const entry = store.read();

    if (!entry) {
      if (!admitsNew) {
        return { done: { kind: "idle" } };
      }

      const created = claim();

      return created ? { send: created } : { done: noStorage };
    }

    shownKey = entry.key;

    if (entry.state === "succeeded") {
      return { done: { kind: "succeeded", registroId: entry.registroId as string, recovered: true } };
    }

    if (tooOld(entry.key)) {
      return { done: review(entry.key, "unverifiable") };
    }

    const verified = sent?.key === entry.key && sent.content === content;

    if (!admitsNew) {
      return { recover: entry };
    }

    if (entry.state === "review") {
      return entry.reason === "limit" && autoCloseDue(entry) ? { recover: entry } : { done: { kind: "review", reason: entry.reason ?? "limit" } };
    }

    // Defensa: con el contenido enviado aun en este formulario, otro distinto nunca sale.
    if (entry.state !== "rejected" && sent?.key === entry.key && !verified) {
      return { done: { kind: "mismatch" } };
    }

    if (entry.state === "unresolved" && entry.sends >= MAX_SENDS) {
      return autoCloseDue(entry) ? { recover: entry } : { done: review(entry.key, "limit") };
    }

    // Sin poder comprobar el contenido y pasado el minimo: no se reenvia; se consulta y se pide el cierre.
    if (!verified && entry.state !== "rejected" && autoCloseDue(entry)) {
      return { recover: entry };
    }

    return { check: entry };
  }

  async function submitRun(body: unknown, run: AbortController): Promise<Outcome> {
    const content = canonicalContent(body);
    const plan = await lock(name, async () => decide(content));

    if ("done" in plan) {
      return plan.done;
    }

    if ("send" in plan) {
      return post({ entry: plan.send, clean: true }, body, run);
    }

    if ("recover" in plan) {
      return recoverEntry(plan.recover, run);
    }

    // Hay una operacion previa: primero se confirma su estado.
    const { key, state } = plan.check;
    const verified = sent?.key === key && sent.content === content;
    // Tras un rechazo sin escritura el contenido es libre: lo unico garantizado es un registro como mucho por clave.
    const freeContent = state === "rejected";

    emit("sending", { kind: "pending", reason: "in_progress" });

    const result = await probe(key, run);

    if (run.signal.aborted) {
      return stopped;
    }

    // Si no se puede comprobar que lo guardado es lo capturado aqui, se avisa y no se continua con este formulario.
    const final = await settled(key, result, run, !verified);

    if (final) {
      return final;
    }

    if (result.state === "in_progress") {
      return poll(key, run, { recovered: !verified });
    }

    // Sin poder comprobar el contenido solo se envia cuando el servidor YA tiene un trabajo de la clave (fallo confirmado): es el quien rechaza otro contenido.
    const allowed = result.state === "failed" || ((result.state === "not_found" || result.state === "unknown") && (verified || freeContent));

    if (!allowed) {
      return { kind: "pending", reason: result.state === "not_found" || result.state === "unknown" ? "unverified" : (result.state as PendingReason) };
    }

    const next = await lock(name, async (): Promise<Send | "busy" | "storage"> => {
      const previous = store.read();

      if (previous?.key !== key || previous.state === "succeeded" || previous.state === "review") {
        return "busy";
      }

      const entry: OperationEntry = { ...previous, state: "unresolved", reason: undefined, lastSentAt: now(), sends: (result.state === "failed" ? 0 : previous.sends) + 1 };

      if (!store.write(entry)) {
        return "storage";
      }

      return { entry, previous, clean: freeContent && result.state === "not_found" };
    });

    if (next === "busy") {
      return { kind: "busy" };
    }

    return next === "storage" ? noStorage : post(next, body, run);
  }

  async function recoverRun(run: AbortController): Promise<Outcome> {
    const entry = store.read() as OperationEntry;

    shownKey = entry.key;

    if (entry.state === "succeeded") {
      // Auditoria pendiente de un exito que se conocio sin ella.
      if (entry.audited === false && (await audit(entry.key, run))) {
        store.update(entry.key, { audited: true });
      }

      return { kind: "succeeded", registroId: entry.registroId as string, recovered: true };
    }

    return recoverEntry(entry, run);
  }

  // --- cierre automatico ---

  function disarm() {
    cancelAuto?.();
    cancelAuto = null;
  }

  // Programa UN intento para cuando se cumpla el minimo desde el ultimo envio. Pocos intentos por clave: no es un sondeo sin fin.
  function arm() {
    disarm();

    const entry = store.read();

    if (!entry || !closable(entry) || tooOld(entry.key)) {
      return;
    }

    if (autoAttempts.key !== entry.key) {
      autoAttempts = { key: entry.key, count: 0 };
    }

    if (autoAttempts.count >= MAX_AUTO_ATTEMPTS) {
      return;
    }

    const remaining = entry.lastSentAt + AUTO_CLOSE_AFTER_MS - now();

    cancelAuto = schedule(remaining > 0 ? remaining : AUTO_CLOSE_AFTER_MS, () => {
      cancelAuto = null;

      const current = store.read();

      // Otra pestana pudo enviar despues: el minimo se cuenta desde el ULTIMO envio.
      if (!current || current.key !== entry.key || running || !autoCloseDue(current)) {
        if (!running) {
          arm();
        }

        return;
      }

      autoAttempts = { key: current.key, count: autoAttempts.count + 1 };
      shownKey = current.key;
      void exclusive((run) => recoverEntry(current, run)).catch(() => undefined);
    });
  }

  async function exclusive(task: (run: AbortController) => Promise<Outcome>): Promise<Outcome> {
    if (running) {
      return { kind: "busy" };
    }

    const run = new AbortController();

    running = run;
    disarm();

    try {
      const outcome = await task(run);

      // Una espera abandonada no pisa lo que ya muestra la pantalla.
      if (running === run) {
        running = null;
        emit(null, outcome);
        arm();
      }

      return outcome;
    } finally {
      if (running === run) {
        running = null;
        emit(null, view.outcome);
      }
    }
  }

  const closedElsewhere = () => view.outcome.kind === "review" && view.outcome.reason === "elsewhere";

  return {
    get view() {
      return view;
    },
    // Con que capacidad se creo: si el servidor pasa a exigir la clave, el formulario crea otro controlador.
    admitsNew,
    // Guardar: crea la operacion o resuelve la pendiente. Sin alta idempotente anunciada: `idle` = no hay nada pendiente y puede usarse el alta de siempre.
    submit(body: unknown): Promise<Outcome> {
      // El contenido que aun muestra este formulario pudo guardarse: no sale con otra clave.
      return closedElsewhere() ? Promise.resolve(view.outcome) : exclusive((run) => submitRun(body, run));
    },
    // Al abrir el formulario: consulta y, si corresponde, pide el cierre. Nunca envia el registro.
    recover(): Promise<Outcome> {
      const entry = store.read();

      // Sin nada que consultar no se ocupa el turno: un «Guardar» inmediato no debe ignorarse.
      if (!running && (!entry || (entry.state === "rejected" && admitsNew))) {
        return Promise.resolve({ kind: "idle" });
      }

      return exclusive(recoverRun);
    },
    // Deja de ESPERAR (al salir de la pagina). No cancela la escritura: la operacion se conserva.
    stop() {
      disarm();

      if (!running) {
        return;
      }

      const run = running;

      running = null;
      run.abort();
      emit(null, store.read() ? stopped : { kind: "idle" });
    },
    // El flujo termino (registro e imagenes) o la persona ya vio que se guardo. NUNCA olvida una operacion sin exito.
    complete() {
      const entry = store.read();

      if (shownKey && entry?.key === shownKey && entry.state === "succeeded") {
        disarm();

        if (entry.audited === false) {
          void ask(entry.key, "POST", new AbortController());
        }

        store.remove(shownKey);
      }
    },
    // Cambio hecho por OTRA pestana (evento `storage`).
    onStorage(changedKey: string | null, newValue: string | null) {
      if (changedKey !== name || running) {
        return;
      }

      const entry = parseEntry(newValue);

      if (!entry) {
        disarm();

        if (view.locked) {
          emit(null, { kind: "review", reason: "elsewhere" });
        } else if (view.outcome.kind !== "succeeded" && !closedElsewhere()) {
          // Un exito ya mostrado se conserva: no debe parecer que nunca se guardo.
          shownKey = null;
          emit(null, { kind: "idle" });
        }

        return;
      }

      shownKey = entry.key;

      if (entry.state === "succeeded") {
        disarm();
        emit(null, { kind: "succeeded", registroId: entry.registroId as string, recovered: true });
      } else if (entry.state === "failed") {
        emit(null, { kind: "failed" });
      } else if (entry.state === "review") {
        emit(null, { kind: "review", reason: entry.reason ?? "limit" });
      } else if (entry.state === "unresolved") {
        emit(null, { kind: "pending", reason: "in_progress" });
      }
    },
  };
}

export type RecordOperation = ReturnType<typeof createRecordOperation>;

// --- textos -----------------------------------------------------------------------------------------------------------------------------------

export interface OperationNotice {
  tone: "info" | "success" | "warning" | "danger";
  title: string;
  text: string;
}

export const MSG_LEAVING_DOES_NOT_CANCEL = "Salir de la página no cancela el envío: el registro puede guardarse igualmente.";
const MSG_RESEND_LOCKED = "Pulsa Guardar para reintentar el mismo envío; los datos quedan bloqueados mientras pueda guardarse.";
const MSG_AFTER_RELOAD = "Revisa la lista del catálogo.";
export const MSG_AUTO_CHECK = "Con la página abierta, pasados al menos 2 minutos se comprobará de nuevo y, si no se guardó, se cerrará ese envío.";
export const MSG_AUTO_UNLOCK = "Con la página abierta, pasados al menos 2 minutos se cerrará ese envío y podrás corregir los datos, que se conservan.";
export const MSG_AUTO_NEXT = "Con la página abierta, pasados al menos 2 minutos se cerrará ese envío y podrás guardar otros datos.";
export const MSG_NO_AUTO_CHECK = "Ahora no habrá una comprobación automática: vuelve a abrir este formulario más tarde. No captures este registro en otra pantalla o equipo.";
// El servidor ya exige la clave y esta pantalla aun no la usaba: no se guardo nada y lo capturado sigue aqui.
export const MSG_KEY_NOW_REQUIRED = "El registro no se guardó. Tus datos se conservan: pulsa Guardar de nuevo.";

const PENDING_TEXT: Record<PendingReason, string> = {
  in_progress: "El servidor sigue procesando el alta.",
  unknown: "El servidor no puede confirmar todavía si el registro se guardó.",
  not_found: "El servidor aún no ve este envío, pero todavía podría llegar.",
  unreachable: "No hubo respuesta del servidor.",
  unavailable: "No es posible consultar el estado, así que no se reenviará.",
  denied: "No fue posible consultar el estado con tu sesión o tus permisos actuales.",
  stopped: "No se esperó la respuesta.",
  unverified: "No se puede comprobar que estos datos sean los del envío anterior, que todavía podría guardarse. No se envió nada.",
  expired: "Ese envío ya no se puede reintentar o la hora de este equipo está desfasada. No se usará otro envío hasta confirmar que no se guardó.",
  draining: "El servidor no está admitiendo envíos nuevos en este momento.",
  closing: "Se está comprobando que el envío anterior no pueda guardarse.",
};

const REVIEW_TEXT: Record<ReviewReason, string> = {
  limit: "Se alcanzó el límite de reintentos sin confirmar el resultado.",
  unverifiable: "El envío anterior es demasiado antiguo para comprobar su resultado.",
  elsewhere: "Este envío se cerró desde otra pestaña.",
};

export function operationNotice(view: OperationView): OperationNotice | null {
  const { outcome, activity, locked, autoCheck } = view;
  const joined = (...parts: Array<string | false>) => parts.filter(Boolean).join(" ");

  if (activity !== null) {
    return { tone: "info", title: activity === "sending" ? "Enviando el registro…" : "Confirmando el resultado…", text: MSG_LEAVING_DOES_NOT_CANCEL };
  }

  switch (outcome.kind) {
    case "pending":
      return {
        tone: "warning",
        title: "Alta sin confirmar",
        text: joined(PENDING_TEXT[outcome.reason], locked ? MSG_RESEND_LOCKED : MSG_AFTER_RELOAD, autoCheck ? MSG_AUTO_CHECK : MSG_NO_AUTO_CHECK, MSG_LEAVING_DOES_NOT_CANCEL),
      };

    case "closed":
      return {
        tone: "info",
        title: "El envío anterior no se guardó",
        text: "Se cerró y ya no puede guardarse. Revisa los datos del formulario (si está vacío, captúralos de nuevo) y pulsa Guardar para enviarlos.",
      };

    case "mismatch":
      return {
        tone: "warning",
        title: "Hay un alta sin confirmar en este catálogo",
        text: "Estos datos no coinciden con ese envío, así que no se guardó nada. Para reintentarlo captura exactamente los mismos datos.",
      };

    case "failed":
      return {
        tone: "warning",
        title: "El envío no se guardó",
        text: joined(
          "El servidor lo confirmó.",
          locked ? MSG_RESEND_LOCKED : "Para reintentarlo captura exactamente los mismos datos.",
          autoCheck && (locked ? MSG_AUTO_UNLOCK : MSG_AUTO_NEXT)
        ),
      };

    case "review":
      return {
        tone: "danger",
        title: "Revisa la lista del catálogo",
        text: joined(REVIEW_TEXT[outcome.reason], "Comprueba si el registro ya está. No se enviará de nuevo para no duplicarlo.", outcome.reason === "limit" && autoCheck && MSG_AUTO_CHECK),
      };

    case "succeeded":
      return outcome.recovered
        ? { tone: "success", title: "El registro anterior sí se guardó", text: "No lo captures de nuevo. Usa Cancelar para volver a la lista." }
        : null;

    default:
      return null;
  }
}
