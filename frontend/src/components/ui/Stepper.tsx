import { Check } from "lucide-react";

// Indicador visual de pasos (no controla el flujo).
export default function Stepper({
  steps,
  current,
}: {
  steps: string[];
  current: number;
}) {
  return (
    <ol className="flex items-center gap-3" aria-label="Progreso">
      {steps.map((label, index) => {
        const done = index < current;
        const active = index === current;

        return (
          <li key={label} className="flex items-center gap-3">
            {index > 0 && (
              <span
                aria-hidden="true"
                className={`h-px w-10 sm:w-16 ${done || active ? "bg-primary" : "bg-line"}`}
              />
            )}

            <span
              aria-current={active ? "step" : undefined}
              className="flex items-center gap-2"
            >
              <span
                className={`flex h-7 w-7 items-center justify-center rounded-full text-xs font-bold ${
                  done
                    ? "bg-primary text-on-primary"
                    : active
                      ? "bg-primary text-on-primary ring-4 ring-primary/15"
                      : "bg-hover text-muted"
                }`}
              >
                {done ? (
                  <Check className="h-4 w-4" aria-hidden="true" />
                ) : (
                  index + 1
                )}
              </span>

              <span
                className={`text-sm font-medium ${
                  active || done ? "text-ink" : "text-muted"
                }`}
              >
                {label}
              </span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}
