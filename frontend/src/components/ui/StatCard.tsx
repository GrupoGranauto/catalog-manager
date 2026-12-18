import type { LucideIcon } from "lucide-react";
import Link from "next/link";

const TONES = {
  success: "text-success bg-success-soft",
  primary: "text-primary bg-primary-soft",
  warning: "text-warning bg-warning-soft",
  danger: "text-danger bg-danger-soft",
  neutral: "text-muted bg-hover",
} as const;

export default function StatCard({
  label,
  value,
  tone = "neutral",
  href,
  icon: Icon,
}: {
  label: string;
  // null = no se pudo calcular: se dice «No disponible», nunca 0.
  value: number | null;
  tone?: keyof typeof TONES;
  // Con destino, el indicador completo es un enlace a la seccion donde se ve su detalle (sin boton nuevo). Sin destino es solo informativo.
  href?: string | null;
  // Con icono, el indicador es compacto (icono, cifra y etiqueta en una sola fila): se usa en los resumenes. Sin icono conserva su presentacion de siempre.
  icon?: LucideIcon;
}) {
  const shown = value === null ? "No disponible" : value.toLocaleString("es-MX");

  const card = Icon ? (
    <span className="flex items-center gap-3">
      <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${TONES[tone]}`}>
        <Icon className="h-[18px] w-[18px]" aria-hidden="true" />
      </span>

      <span className="min-w-0">
        <span className={`block font-semibold leading-tight tabular-nums text-ink ${value === null ? "text-sm" : "text-xl"}`}>{shown}</span>
        <span className="block text-xs leading-tight text-secondary">{label}</span>
      </span>
    </span>
  ) : (
    <>
      <p className="text-xs font-semibold uppercase tracking-wide text-secondary">
        {label}
      </p>

      <p
        className={`mt-2 inline-block rounded-md px-2.5 py-0.5 font-semibold tabular-nums ${value === null ? "text-base" : "text-2xl"} ${TONES[tone]}`}
      >
        {shown}
      </p>
    </>
  );

  const padding = Icon ? "px-3 py-2.5" : "p-4";

  if (!href) {
    return <div className={`rounded-lg border border-line bg-surface ${padding}`}>{card}</div>;
  }

  return (
    <Link
      href={href}
      aria-label={`${label}: ${shown}. Ver detalle`}
      className={`block rounded-lg border border-line bg-surface ${padding} transition-colors hover:border-primary/40 hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary`}
    >
      {card}
    </Link>
  );
}
