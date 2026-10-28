import type { ReactNode } from "react";

export type BadgeTone =
  | "neutral"
  | "primary"
  | "success"
  | "warning"
  | "danger"
  | "info"
  | "accent";

// AI DS: Badge. Píldora de 24 px con borde de 1 px, punto de 6 px y texto de 12 px Medium. El estado lo comunica el texto; el color lo refuerza.
const TONES: Record<BadgeTone, { box: string; dot: string }> = {
  neutral: { box: "border-line bg-hover text-secondary", dot: "bg-muted" },
  primary: { box: "border-primary-soft-border bg-primary-soft text-primary", dot: "bg-primary" },
  success: { box: "border-success-border bg-success-soft text-success", dot: "bg-success" },
  warning: { box: "border-warning-border bg-warning-soft text-warning", dot: "bg-warning" },
  danger: { box: "border-danger-border bg-danger-soft text-danger", dot: "bg-danger" },
  info: { box: "border-info-border bg-info-soft text-info", dot: "bg-info" },
  accent: { box: "border-line bg-accent-soft text-ink", dot: "bg-accent" },
};

interface BadgeProps {
  tone?: BadgeTone;
  children: ReactNode;
  className?: string;
}

export default function Badge({
  tone = "neutral",
  children,
  className = "",
}: BadgeProps) {
  const style = TONES[tone];

  return (
    <span
      className={`inline-flex h-6 items-center gap-1.5 whitespace-nowrap rounded-full border px-2 text-xs font-medium ${style.box} ${className}`}
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${style.dot}`} aria-hidden="true" />
      {children}
    </span>
  );
}
