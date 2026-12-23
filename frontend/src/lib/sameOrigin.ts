type HeaderReader = { get(name: string): string | null };

// Detrás del proxy, Host puede ser el interno; X-Forwarded-Host trae el dominio público.
function requestHost(headers: HeaderReader): string | null {
  const forwarded = headers.get("x-forwarded-host")?.split(",")[0]?.trim();
  return forwarded || headers.get("host");
}

export function isSameOriginRequest(headers: HeaderReader): boolean {
  const fetchSite = headers.get("sec-fetch-site");
  if (fetchSite && fetchSite !== "same-origin") return false;

  const origin = headers.get("origin");
  const host = requestHost(headers);
  if (!origin || !host) return false;

  try {
    const source = new URL(origin);
    // El proxy termina TLS y lo anuncia: un Origin http:// no es este sitio. Solo se rechaza la degradacion, para no bloquear el
    // acceso si la cabecera falta o dice "http".
    const proto = headers.get("x-forwarded-proto")?.split(",")[0].trim().toLowerCase();
    if (proto === "https" && source.protocol !== "https:") return false;

    // URL quita el puerto por omisión (443/80): así un "host:443" del proxy no rechaza el login.
    return source.host === new URL(`${source.protocol}//${host}`).host;
  } catch {
    return false;
  }
}
