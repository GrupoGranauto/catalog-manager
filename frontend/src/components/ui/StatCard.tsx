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
}: {
  label: string;
  value: number;
  tone?: keyof typeof TONES;
}) {
  return (
    <div className="rounded-lg border border-line bg-surface p-4">
      <p className="text-xs font-semibold uppercase tracking-wide text-secondary">
        {label}
      </p>

      <p
        className={`mt-2 inline-block rounded-md px-2.5 py-0.5 text-2xl font-semibold tabular-nums ${TONES[tone]}`}
      >
        {value.toLocaleString("es-MX")}
      </p>
    </div>
  );
}
