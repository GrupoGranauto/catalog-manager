import { barPercent, dayLabel, formatCount, niceMax } from "@/lib/dashboard";

// Graficas de Analisis y estadisticas: SVG/HTML sin dependencias, con los tokens del Auto Insights Design System. Cada una lleva una tabla equivalente solo para lectores de pantalla
// (la identidad nunca depende solo del color). La tabla va DENTRO de un <div className="sr-only">: una tabla no se encoge a 1px y, oculta por si misma, alargaba la pagina y un total que no se pudo calcular se dice «No disponible» en lugar de dibujarse como cero.

export type SeriesTone = "primary" | "info" | "accent" | "warning" | "muted" | "danger";

const FILL: Record<SeriesTone, string> = {
  primary: "fill-primary",
  info: "fill-info",
  accent: "fill-accent",
  warning: "fill-warning",
  muted: "fill-muted",
  danger: "fill-danger",
};

// Canal secundario para daltonismo e impresion: cada serie, ademas de su color (paleta estandar de Auto Insights), lleva una textura propia. La primera serie (y una serie unica) va lisa.
type Texture = "hatch" | "dots" | "cross" | "back";

const TEXTURE: Partial<Record<SeriesTone, Texture>> = {
  accent: "hatch",
  info: "dots",
  warning: "cross",
  muted: "back",
};

const PATTERN_PREFIX = "ai-chart-pattern-";

// Relleno de una marca: liso, o la textura de su serie. Las texturas se dibujan con la superficie sobre el color de la serie.
function markProps(tone: SeriesTone): { className?: string; fill?: string } {
  return TEXTURE[tone] ? { fill: `url(#${PATTERN_PREFIX}${tone})` } : { className: FILL[tone] };
}

function PatternTile({ tone, texture }: { tone: SeriesTone; texture: Texture }) {
  const base = <rect width={6} height={6} className={FILL[tone]} />;

  switch (texture) {
    case "dots":
      return (
        <pattern id={`${PATTERN_PREFIX}${tone}`} width={6} height={6} patternUnits="userSpaceOnUse">
          {base}
          <circle cx={3} cy={3} r={1.4} className="fill-surface" />
        </pattern>
      );
    case "cross":
      return (
        <pattern id={`${PATTERN_PREFIX}${tone}`} width={6} height={6} patternUnits="userSpaceOnUse">
          {base}
          <path d="M0 3H6M3 0V6" strokeWidth={1.4} className="stroke-surface" />
        </pattern>
      );
    default:
      return (
        <pattern id={`${PATTERN_PREFIX}${tone}`} width={6} height={6} patternUnits="userSpaceOnUse" patternTransform={`rotate(${texture === "back" ? -45 : 45})`}>
          {base}
          <path d="M0 0V6" strokeWidth={2} className="stroke-surface" />
        </pattern>
      );
  }
}

// Se monta una sola vez por pagina: las graficas y las leyendas se refieren a estas texturas por id.
export function ChartPatterns() {
  return (
    <svg className="absolute h-0 w-0 overflow-hidden" aria-hidden="true" focusable="false">
      <defs>
        {(Object.keys(TEXTURE) as SeriesTone[]).map((tone) => (
          <PatternTile key={tone} tone={tone} texture={TEXTURE[tone] as Texture} />
        ))}
      </defs>
    </svg>
  );
}

export interface Series {
  key: string;
  label: string;
  tone: SeriesTone;
}

export function Legend({ series }: { series: readonly Series[] }) {
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-secondary" aria-label="Leyenda">
      {series.map((item) => (
        <li key={item.key} className="inline-flex items-center gap-1.5">
          <svg className="h-3 w-3 shrink-0" aria-hidden="true" focusable="false">
            <rect width="100%" height="100%" rx={2} {...markProps(item.tone)} />
          </svg>
          {item.label}
        </li>
      ))}
    </ul>
  );
}

export interface BarItem {
  key: string;
  label: string;
  value: number | null;
}

// Barras horizontales (magnitud por categoria). Una sola serie: un solo color; el valor va en texto.
export function BarList({ items, caption, tone = "primary" }: { items: readonly BarItem[]; caption: string; tone?: SeriesTone }) {
  const max = niceMax(Math.max(0, ...items.map((item) => item.value ?? 0)));

  return (
    <div>
      <ul className="space-y-2">
        {items.map((item) => (
          <li key={item.key} className="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)_auto] items-center gap-3 text-sm sm:grid-cols-[minmax(0,14rem)_minmax(0,1fr)_5.5rem]">
            <span className="truncate text-secondary" data-tooltip={item.label}>
              {item.label}
            </span>

            <svg className="h-2.5 w-full" role="presentation" aria-hidden="true">
              <rect width="100%" height="100%" rx={5} className="fill-hover" />
              <rect width={`${barPercent(item.value, max)}%`} height="100%" rx={5} {...markProps(tone)} />
            </svg>

            <span className="text-right tabular-nums text-ink">{formatCount(item.value)}</span>
          </li>
        ))}
      </ul>

      <div className="sr-only">
        <table>
          <caption>{caption}</caption>
          <thead>
            <tr>
              <th scope="col">Elemento</th>
              <th scope="col">Valor</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => (
              <tr key={item.key}>
                <th scope="row">{item.label}</th>
                <td>{formatCount(item.value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export interface DayPoint {
  dia: string;
  values: Record<string, number>;
}

const WIDTH = 640;
const HEIGHT = 220;
const LEFT = 40;
const RIGHT = 8;
const TOP = 10;
const BOTTOM = 26;

// Columnas apiladas por dia. Series en orden fijo, 2 px de separacion con la superficie entre segmentos, base alineada y rejilla recesiva.
export function ColumnChart({ days, series, caption }: { days: readonly DayPoint[]; series: readonly Series[]; caption: string }) {
  const totals = days.map((day) => series.reduce((sum, item) => sum + (day.values[item.key] ?? 0), 0));
  const max = niceMax(Math.max(0, ...totals));
  const plotWidth = WIDTH - LEFT - RIGHT;
  const plotHeight = HEIGHT - TOP - BOTTOM;
  const slot = days.length > 0 ? plotWidth / days.length : plotWidth;
  const barWidth = Math.max(2, Math.min(28, slot * 0.7));
  const labelEvery = Math.max(1, Math.ceil(days.length / 8));
  // Marcas enteras: la mitad solo cuando es un entero (con un maximo de 1, 2 o 5 la mitad seria 0.5, 1 o 2.5).
  const ticks = max >= 4 && max % 2 === 0 ? [0, max / 2, max] : [0, max];
  const y = (value: number) => TOP + plotHeight - (value / max) * plotHeight;

  return (
    <div>
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label={caption} className="h-auto w-full">
        {ticks.map((tick) => (
          <g key={tick}>
            <line x1={LEFT} x2={WIDTH - RIGHT} y1={y(tick)} y2={y(tick)} className="stroke-line" strokeWidth={1} />
            <text x={LEFT - 6} y={y(tick) + 4} textAnchor="end" className="fill-muted text-[11px]">
              {formatCount(Math.round(tick))}
            </text>
          </g>
        ))}

        {days.map((day, index) => {
          const x = LEFT + slot * index + (slot - barWidth) / 2;
          let acc = 0;

          return (
            <g key={day.dia}>
              <title>{`${dayLabel(day.dia)}: ${series.map((item) => `${item.label} ${day.values[item.key] ?? 0}`).join(", ")}`}</title>

              {series.map((item) => {
                const value = day.values[item.key] ?? 0;

                if (value <= 0) {
                  return null;
                }

                const top = y(acc + value);
                const height = y(acc) - top;

                acc += value;

                const mark = markProps(item.tone);

                return <rect key={item.key} x={x} y={top} width={barWidth} height={Math.max(1, height)} rx={1.5} {...mark} className={`${mark.className ?? ""} stroke-surface`} strokeWidth={1} />;
              })}

              {index % labelEvery === 0 && (
                <text x={x + barWidth / 2} y={HEIGHT - 8} textAnchor="middle" className="fill-muted text-[11px]">
                  {dayLabel(day.dia)}
                </text>
              )}
            </g>
          );
        })}
      </svg>

      <div className="sr-only">
        <table>
          <caption>{caption}</caption>
          <thead>
            <tr>
              <th scope="col">Día</th>
              {series.map((item) => (
                <th key={item.key} scope="col">
                  {item.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {days.map((day) => (
              <tr key={day.dia}>
                <th scope="row">{dayLabel(day.dia)}</th>
                {series.map((item) => (
                  <td key={item.key}>{day.values[item.key] ?? 0}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export interface StackedRow {
  key: string;
  label: string;
  values: Record<string, number>;
}

// Barras horizontales apiladas (p. ej. usuarios activos e inactivos por rol).
export function StackedBars({ rows, series, caption }: { rows: readonly StackedRow[]; series: readonly Series[]; caption: string }) {
  const totals = rows.map((row) => series.reduce((sum, item) => sum + (row.values[item.key] ?? 0), 0));
  const max = niceMax(Math.max(0, ...totals));

  return (
    <div>
      <ul className="space-y-2">
        {rows.map((row, index) => (
          <li key={row.key} className="grid grid-cols-[minmax(0,8rem)_minmax(0,1fr)_3rem] items-center gap-3 text-sm sm:grid-cols-[minmax(0,10rem)_minmax(0,1fr)_4rem]">
            <span className="truncate text-secondary">{row.label}</span>

            <svg className="h-2.5 w-full" role="presentation" aria-hidden="true">
              <rect width="100%" height="100%" rx={5} className="fill-hover" />
              {series.map((item, position) => {
                const before = series.slice(0, position).reduce((sum, other) => sum + (row.values[other.key] ?? 0), 0);

                const mark = markProps(item.tone);

                return <rect key={item.key} x={`${barPercent(before, max)}%`} width={`${barPercent(row.values[item.key] ?? 0, max)}%`} height="100%" {...mark} className={`${mark.className ?? ""} stroke-surface`} strokeWidth={1} />;
              })}
            </svg>

            <span className="text-right tabular-nums text-ink">{formatCount(totals[index])}</span>
          </li>
        ))}
      </ul>

      <div className="sr-only">
        <table>
          <caption>{caption}</caption>
          <thead>
            <tr>
              <th scope="col">Elemento</th>
              {series.map((item) => (
                <th key={item.key} scope="col">
                  {item.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key}>
                <th scope="row">{row.label}</th>
                {series.map((item) => (
                  <td key={item.key}>{row.values[item.key] ?? 0}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
