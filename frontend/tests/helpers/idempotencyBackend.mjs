// Backend y navegador SIMULADOS para el alta con Idempotency-Key. Reproduce el contrato de E2 (docs de record_idempotency.py) y lo observado en E2-2: nada sale del proceso.

export const json = (body, status = 200, headers = {}) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
const failure = (status, code, extra = {}, headers = {}) => json({ detail: { code, message: `simulado ${code}`, ...extra } }, status, headers);

const DAY = 24 * 60 * 60 * 1000;
const SKEW = 10 * 60 * 1000;
const HORIZON = 150 * DAY;

const canonical = (body) => JSON.stringify(Object.keys(body).sort().map((key) => [key, body[key]]));

export function fakeBackend({ now = () => Date.now() } = {}) {
  const jobs = new Map();
  const backend = {
    rows: [],
    requests: [],
    // Resultado de los proximos jobs NUEVOS: "ok" | "running" | "fail" | "stopped".
    outcomes: [],
    // Fallas de transporte de los proximos envios / consultas / cierres: "lose-response" | "never-arrives" | Response | "offline".
    postFaults: [],
    statusFaults: [],
    closeFaults: [],
    enabled: true,
    // Modo drain: no nace ningun job escritor.
    draining: false,
    // Modo on: el alta normal sin clave se rechaza (428) sin escribir.
    requireKey: false,
    // Claves con CREATE_RECORD (el servidor lo registra como mucho una vez).
    audits: new Set(),
    late: [],
    jobs,
    posts: () => backend.requests.filter((request) => request.kind === "create"),
    statuses: () => backend.requests.filter((request) => request.kind === "status"),
    closes: () => backend.requests.filter((request) => request.kind === "close"),
    keys: () => [...new Set(backend.posts().map((request) => request.key))],
    // El job en curso de una clave termina.
    finish(key, result = "ok") {
      const job = jobs.get(key);

      job.state = result === "ok" ? "succeeded" : result === "fail" ? "failed" : "stopped";

      if (result === "ok") {
        backend.rows.push({ registroId: job.registroId, content: job.content });
      }
    },
    // Copia de un envio ya hecho que llega otra vez (reenvio del navegador o de un intermediario).
    replay: (request) => create(request.key, request.body),
    // Entrega los envios que se habian quedado en el camino.
    deliverLate() {
      return backend.late.splice(0).map((request) => create(request.key, request.body));
    },
    fetch: async (url, init = {}) => {
      const method = init.method ?? "GET";
      const operation = /\/record-operations\/([^/]+?)(\/close)?$/.exec(url);
      const kind = operation ? (operation[2] ? "close" : "status") : "create";
      const key = operation ? decodeURIComponent(operation[1]) : init.headers?.["Idempotency-Key"];
      const body = typeof init.body === "string" ? JSON.parse(init.body) : undefined;

      backend.requests.push({ kind, method, url, key, body, signal: init.signal });

      const fault = { status: backend.statusFaults, close: backend.closeFaults, create: backend.postFaults }[kind].shift();

      if (fault === "offline") {
        throw new Error("No se pudo conectar con el servidor.");
      }

      if (fault instanceof Response) {
        return fault;
      }

      if (kind === "status") {
        return lookup(key);
      }

      if (kind === "close") {
        const answer = close(key);

        if (fault === "lose-response") {
          throw new Error("No se pudo conectar con el servidor.");
        }

        return answer;
      }

      if (fault === "never-arrives") {
        backend.late.push({ key, body });
        throw new Error("No se pudo conectar con el servidor.");
      }

      const response = create(key, body);

      if (fault === "lose-response") {
        throw new Error("No se pudo conectar con el servidor.");
      }

      return response;
    },
  };

  const expired = (key) => {
    const issued = Number(key.split(".")[0]);

    return now() - issued > DAY || issued - now() > SKEW;
  };

  const unverifiable = (key) => Math.abs(now() - Number(key.split(".")[0])) > HORIZON;
  const sealed = (job) => job.sealed || (job.state === "failed" && job.attempts >= 5);

  const succeededBody = (job) => json({ operation: { state: "succeeded" }, registro_id: job.registroId });

  // Cierre: el sello toma el siguiente id; nunca salta un job en curso.
  function close(key) {
    if (!backend.enabled) {
      return json({ detail: "Operacion no disponible" }, 404);
    }

    if (unverifiable(key)) {
      return failure(422, "IDEMPOTENCY_KEY_UNVERIFIABLE");
    }

    const job = jobs.get(key);

    if (!job) {
      jobs.set(key, { sealed: true, state: "closed", attempts: 0, content: null });

      return json({ operation: { state: "closed" } });
    }

    if (job.state === "running" && !job.sealed) {
      return json({ operation: { state: "in_progress" } }, 202, { "Retry-After": "3" });
    }

    if (job.state === "succeeded") {
      backend.audits.add(key);

      return succeededBody(job);
    }

    job.sealed = true;

    return json({ operation: { state: "closed" } });
  }

  function run(job) {
    const outcome = backend.outcomes.shift() ?? "ok";

    job.attempts += 1;

    if (outcome === "ok") {
      job.state = "succeeded";
      backend.rows.push({ registroId: job.registroId, content: job.content });

      backend.audits.add(job.key);

      return json({ status: "ok", registro_id: job.registroId, operation: { state: "succeeded", replayed: false } });
    }

    job.state = outcome === "running" ? "running" : outcome === "fail" ? "failed" : "stopped";

    if (outcome === "running") {
      return json({ operation: { state: "in_progress" } }, 202, { "Retry-After": "3" });
    }

    if (outcome === "fail" && job.attempts >= 5) {
      return failure(503, "IDEMPOTENCY_ATTEMPTS_EXHAUSTED");
    }

    return outcome === "fail"
      ? failure(503, "IDEMPOTENCY_WRITE_FAILED", { retryable: true }, { "Retry-After": "3" })
      : failure(503, "IDEMPOTENCY_STATE_UNKNOWN", { retryable: true }, { "Retry-After": "3" });
  }

  function create(key, body) {
    if (backend.requireKey && key === undefined) {
      return failure(428, "IDEMPOTENCY_KEY_REQUIRED");
    }

    // Apagado sin identidad: una clave nunca se escribe.
    if (!backend.enabled && key !== undefined) {
      return failure(503, "IDEMPOTENCY_DRAINING");
    }

    // Sin cabecera: el alta de siempre; CADA envio crea un registro.
    if (key === undefined) {
      backend.rows.push({ registroId: `plain-${backend.rows.length + 1}`, content: canonical(body) });

      return json({ status: "ok", registro_id: `plain-${backend.rows.length}` });
    }

    if (expired(key)) {
      return failure(422, "IDEMPOTENCY_KEY_EXPIRED", { server_time_ms: now() });
    }

    const content = canonical(body);
    const job = jobs.get(key);

    if (job && sealed(job)) {
      return job.sealed ? failure(422, "IDEMPOTENCY_KEY_CLOSED") : failure(503, "IDEMPOTENCY_ATTEMPTS_EXHAUSTED");
    }

    if (backend.draining && (!job || job.state === "failed")) {
      return failure(503, "IDEMPOTENCY_DRAINING");
    }

    if (!job) {
      const fresh = { key, content, attempts: 0, registroId: `reg-${jobs.size + 1}` };

      jobs.set(key, fresh);

      return run(fresh);
    }

    if (job.content !== content) {
      return failure(422, "IDEMPOTENCY_KEY_REUSED");
    }

    if (job.state === "succeeded") {
      backend.audits.add(key);

      return json({ status: "ok", registro_id: job.registroId, operation: { state: "succeeded", replayed: true } });
    }

    if (job.state === "running") {
      return json({ operation: { state: "in_progress" } }, 202, { "Retry-After": "3" });
    }

    if (job.state === "stopped") {
      return failure(503, "IDEMPOTENCY_STATE_UNKNOWN", { retryable: true });
    }

    return run(job);
  }

  function lookup(key) {
    if (!backend.enabled || key === undefined) {
      return json({ detail: "Operacion no disponible" }, 404);
    }

    if (unverifiable(key)) {
      return json({ operation: { state: "unverifiable" } });
    }

    const job = jobs.get(key);

    if (!job) {
      return json({ operation: { state: "not_found" } });
    }

    // SOLO LECTURA: no registra auditoria.
    if (sealed(job)) {
      return json({ operation: { state: "closed" } });
    }

    if (job.state === "stopped") {
      return failure(503, "IDEMPOTENCY_STATE_UNKNOWN", { retryable: true });
    }

    if (job.state === "succeeded") {
      return json({ operation: { state: "succeeded" }, registro_id: job.registroId });
    }

    return json({ operation: { state: job.state === "running" ? "in_progress" : "failed" } });
  }

  return backend;
}

export function memoryStorage() {
  const data = new Map();

  return {
    getItem: (name) => (data.has(name) ? data.get(name) : null),
    setItem: (name, value) => data.set(name, String(value)),
    removeItem: (name) => data.delete(name),
    names: () => [...data.keys()],
    dump: () => [...data.entries()].map(([name, value]) => `${name}=${value}`).join("\n"),
    entries: () => [...data.values()].map((value) => JSON.parse(value)),
  };
}

// Exclusion por nombre compartida entre "pestanas", como Web Locks.
export function sharedLock() {
  const queues = new Map();

  return (name, task) => {
    const result = (queues.get(name) ?? Promise.resolve()).then(task);

    queues.set(name, result.catch(() => undefined));

    return result;
  };
}
