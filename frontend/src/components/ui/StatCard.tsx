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
}: {
  label: string;
  // null = no se pudo calcular: se dice «No disponible», nunca 0.
  value: number | null;
  tone?: keyof typeof TONES;
  // Con destino, el indicador completo es un enlace a la seccion donde se ve su detalle (sin boton nuevo). Sin destino es solo informativo.
  href?: string | null;
}) {
  const card = (
    <>
      <p className="text-xs font-semibold uppercase tracking-wide text-secondary">
        {label}
      </p>

      <p
        className={`mt-2 inline-block rounded-md px-2.5 py-0.5 font-semibold tabular-nums ${value === null ? "text-base" : "text-2xl"} ${TONES[tone]}`}
      >
        {value === null ? "No disponible" : value.toLocaleString("es-MX")}
      </p>
    </>
  );

  if (!href) {
    return <div className="rounded-lg border border-line bg-surface p-4">{card}</div>;
  }

  return (
    <Link
      href={href}
      aria-label={`${label}: ${value === null ? "No disponible" : value.toLocaleString("es-MX")}. Ver detalle`}
      className="block rounded-lg border border-line bg-surface p-4 transition-colors hover:border-primary/40 hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
    >
      {card}
    </Link>
  );
}
