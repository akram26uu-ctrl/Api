/** Lightweight SVG charts for analytics, drawn with the dashboard tokens. */
import React, { useId, useMemo, useRef, useState } from 'react';

export interface ChartSeries { key: string; label: string; color: string }
type Row = Record<string, any> & { bucket: string };

const niceMax = (value: number) => {
  if (value <= 0) return 1;
  const exp = Math.pow(10, Math.floor(Math.log10(value)));
  const f = value / exp;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * exp;
};

interface TrendChartProps {
  points: Row[];
  series: ChartSeries[];
  variant?: 'line' | 'bar';
  height?: number;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string) => string;
  ariaLabel: string;
  maxValue?: number;
}

/** Time series with a crosshair tooltip. One y-axis only. */
export const TrendChart: React.FC<TrendChartProps> = ({ points, series, variant = 'line', height = 190, formatValue, formatBucket, ariaLabel, maxValue }) => {
  const [hover, setHover] = useState<number | null>(null);
  const ref = useRef<SVGSVGElement>(null);
  const W = 640, H = height, padL = 44, padR = 12, padT = 12, padB = 24;
  const n = points.length;
  const max = useMemo(() => maxValue ?? niceMax(Math.max(0, ...points.flatMap(p => series.map(s => Number(p[s.key]) || 0)))), [points, series, maxValue]);
  const innerW = W - padL - padR, innerH = H - padT - padB;
  const step = variant === 'bar' ? innerW / Math.max(1, n) : innerW / Math.max(1, n - 1);
  const x = (i: number) => variant === 'bar' ? padL + step * i + step / 2 : padL + (n === 1 ? innerW / 2 : step * i);
  const y = (v: number) => padT + innerH - (v / max) * innerH;
  const ticks = [0, 0.5, 1].map(f => max * f);
  const labelEvery = Math.max(1, Math.ceil(n / 6));

  const onMove = (event: React.MouseEvent<SVGSVGElement>) => {
    const box = ref.current?.getBoundingClientRect();
    if (!box || n === 0) return;
    const px = ((event.clientX - box.left) / box.width) * W;
    const idx = variant === 'bar' ? Math.floor((px - padL) / step) : Math.round((px - padL) / Math.max(1, step));
    setHover(Math.min(n - 1, Math.max(0, idx)));
  };

  const paths = series.map(s => {
    let d = '';
    let pen = false;
    points.forEach((p, i) => {
      const v = p[s.key];
      if (v === null || v === undefined || Number.isNaN(Number(v))) { pen = false; return; }
      d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(Number(v)).toFixed(1)}`;
      pen = true;
    });
    return { s, d };
  });
  const barW = Math.max(2, Math.min(28, step / Math.max(1, series.length) - 2));
  const hovered = hover !== null ? points[hover] : null;
  const tipLeft = hover !== null ? (x(hover) / W) * 100 : 0;

  return (
    <div className="relative" dir="ltr">
      <svg ref={ref} viewBox={`0 0 ${W} ${H}`} className="w-full h-auto block" role="img" aria-label={ariaLabel}
        onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        {ticks.map(t => (
          <g key={t}>
            <line x1={padL} x2={W - padR} y1={y(t)} y2={y(t)} stroke="var(--ordium-border)" strokeWidth={1} />
            <text x={padL - 6} y={y(t) + 4} textAnchor="end" fontSize={10} fill="var(--ordium-subtle, #8291a7)">{formatValue(t)}</text>
          </g>
        ))}
        {points.map((p, i) => (i % labelEvery === 0 ? (
          <text key={p.bucket} x={x(i)} y={H - 6} textAnchor="middle" fontSize={10} fill="var(--ordium-subtle, #8291a7)">{formatBucket(p.bucket)}</text>
        ) : null))}
        {variant === 'bar' ? series.map((s, si) => points.map((p, i) => {
          const v = Number(p[s.key]) || 0;
          if (v <= 0) return null;
          const bx = x(i) - (barW * series.length) / 2 + si * barW;
          const top = y(v);
          return <rect key={`${s.key}-${p.bucket}`} x={bx + 1} y={top} width={Math.max(1, barW - 2)} height={Math.max(1, padT + innerH - top)} rx={2} fill={s.color} opacity={hover === null || hover === i ? 1 : 0.55} />;
        })) : paths.map(({ s, d }) => <path key={s.key} d={d} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />)}
        {hover !== null && (
          <g>
            <line x1={x(hover)} x2={x(hover)} y1={padT} y2={padT + innerH} stroke="var(--ordium-border-strong, rgba(148,163,184,.24))" strokeWidth={1} />
            {variant === 'line' && series.map(s => {
              const v = points[hover]?.[s.key];
              return v === null || v === undefined ? null : <circle key={s.key} cx={x(hover)} cy={y(Number(v))} r={4} fill={s.color} stroke="var(--ordium-surface)" strokeWidth={2} />;
            })}
          </g>
        )}
      </svg>
      {hovered && (
        <div className="pointer-events-none absolute top-1 z-10 min-w-[8rem] rounded-lg border border-white/10 bg-[var(--ordium-surface-raised)] px-3 py-2 text-xs shadow-lg"
          style={{ left: `${Math.min(78, Math.max(2, tipLeft - 8))}%` }}>
          <p className="font-semibold text-white mb-1">{formatBucket(hovered.bucket)}</p>
          {series.map(s => (
            <p key={s.key} className="flex items-center justify-between gap-3 text-[var(--ordium-muted)]">
              <span className="inline-flex items-center gap-1.5"><span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: s.color }} />{s.label}</span>
              <span className="font-mono text-white tabular-nums">{hovered[s.key] === null || hovered[s.key] === undefined ? '—' : formatValue(Number(hovered[s.key]))}</span>
            </p>
          ))}
        </div>
      )}
      {series.length > 1 && (
        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--ordium-muted)]" dir="auto">
          {series.map(s => <span key={s.key} className="inline-flex items-center gap-1.5"><span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ background: s.color }} />{s.label}</span>)}
        </div>
      )}
    </div>
  );
};

export interface BarRow { key: string; label: string; value: number; display?: string; sub?: string; color?: string; onClick?: () => void }

/** Ranked horizontal bars; each row optionally drills down. */
export const BarList: React.FC<{ rows: BarRow[]; max?: number; emptyText: string }> = ({ rows, max, emptyText }) => {
  const top = max ?? Math.max(1, ...rows.map(r => r.value));
  if (!rows.length) return <p className="py-6 text-center text-sm text-[var(--ordium-muted)]">{emptyText}</p>;
  return (
    <ul className="divide-y divide-white/5">
      {rows.map(row => {
        const body = (
          <>
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-sm text-[var(--ordium-text)] truncate">{row.label}</span>
              <span className="shrink-0 font-mono text-sm tabular-nums text-white">{row.display ?? row.value.toLocaleString()}</span>
            </div>
            <div className="mt-1.5 h-1.5 rounded-full bg-white/[0.06] overflow-hidden" aria-hidden="true">
              <div className="h-full rounded-full" style={{ width: `${Math.max(2, (row.value / top) * 100)}%`, background: row.color ?? 'var(--ordium-accent)' }} />
            </div>
            {row.sub && <p className="mt-1 text-xs text-[var(--ordium-subtle,#8291a7)]">{row.sub}</p>}
          </>
        );
        return (
          <li key={row.key} className="py-2.5">
            {row.onClick ? <button type="button" onClick={row.onClick} className="w-full text-start min-h-11 hover:bg-white/[0.02] rounded-lg">{body}</button> : body}
          </li>
        );
      })}
    </ul>
  );
};

/** Single stacked bar of parts of a whole, with a legend that carries the numbers. */
export const StackedBar: React.FC<{ parts: { key: string; label: string; value: number; color: string; onClick?: () => void }[]; total?: number; format?: (v: number) => string }> = ({ parts, total, format }) => {
  const sum = total ?? parts.reduce((acc, p) => acc + p.value, 0);
  const fmt = format ?? ((v: number) => v.toLocaleString());
  return (
    <div>
      <div className="flex h-3 w-full gap-[2px] overflow-hidden rounded-full bg-white/[0.06]" role="img" aria-label={parts.map(p => `${p.label}: ${fmt(p.value)}`).join(', ')}>
        {sum > 0 && parts.filter(p => p.value > 0).map(p => <div key={p.key} style={{ width: `${(p.value / sum) * 100}%`, background: p.color }} />)}
      </div>
      <ul className="mt-3 grid grid-cols-2 sm:grid-cols-3 gap-2">
        {parts.map(p => {
          const pct = sum > 0 ? Math.round((p.value / sum) * 1000) / 10 : 0;
          const inner = (
            <span className="flex items-center gap-2 text-xs">
              <span className="inline-block w-2.5 h-2.5 rounded-sm shrink-0" style={{ background: p.color }} />
              <span className="text-[var(--ordium-muted)] truncate">{p.label}</span>
              <span className="ms-auto font-mono tabular-nums text-white">{fmt(p.value)} <span className="text-[var(--ordium-subtle,#8291a7)]">({pct}%)</span></span>
            </span>
          );
          return <li key={p.key}>{p.onClick ? <button type="button" onClick={p.onClick} className="w-full min-h-11 rounded-lg px-1 hover:bg-white/[0.03] text-start">{inner}</button> : <div className="min-h-11 flex items-center px-1">{inner}</div>}</li>;
        })}
      </ul>
    </div>
  );
};

/** Vertical bars for a distribution (value bands, score bands). */
export const Histogram: React.FC<{ bins: { label: string; value: number }[]; ariaLabel: string; color?: string }> = ({ bins, ariaLabel, color = 'var(--ordium-accent)' }) => {
  const max = Math.max(1, ...bins.map(b => b.value));
  return (
    <div dir="ltr">
      <div className="flex h-36 items-end gap-1" role="img" aria-label={ariaLabel}>
        {bins.map(b => (
          <div key={b.label} className="group relative flex-1 h-full flex items-end" title={`${b.label}: ${b.value.toLocaleString()}`}>
            <div className="w-full rounded-t-[4px]" style={{ height: `${b.value ? Math.max(3, (b.value / max) * 100) : 0}%`, background: color }} />
            <span className="pointer-events-none absolute -top-5 left-1/2 -translate-x-1/2 text-xs font-mono text-white opacity-0 group-hover:opacity-100">{b.value.toLocaleString()}</span>
          </div>
        ))}
      </div>
      <div className="mt-1 flex gap-1">{bins.map(b => <span key={b.label} className="flex-1 truncate text-center text-xs text-[var(--ordium-subtle,#8291a7)]">{b.label}</span>)}</div>
    </div>
  );
};

/** Weekday x hour grid; single sequential hue. */
export const Heatmap: React.FC<{ grid: number[][]; dayLabels: string[]; ariaLabel: string; cellLabel: (day: string, hour: number, value: number) => string }> = ({ grid, dayLabels, ariaLabel, cellLabel }) => {
  const max = Math.max(1, ...grid.flat());
  const id = useId();
  return (
    <div className="overflow-x-auto" dir="ltr">
      <table className="border-separate" style={{ borderSpacing: 2 }} aria-label={ariaLabel} id={id}>
        <thead><tr><th />{Array.from({ length: 24 }, (_, h) => <th key={h} className="text-xs font-normal text-[var(--ordium-subtle,#8291a7)] w-4">{h % 3 === 0 ? h : ''}</th>)}</tr></thead>
        <tbody>
          {grid.map((row, d) => (
            <tr key={d}>
              <th scope="row" className="pe-2 text-end text-xs font-normal text-[var(--ordium-muted)] whitespace-nowrap">{dayLabels[d]}</th>
              {row.map((v, h) => (
                <td key={h} title={cellLabel(dayLabels[d], h, v)} className="w-4 h-4 rounded-[3px]"
                  style={{ background: v ? `color-mix(in srgb, var(--ordium-accent) ${Math.round(15 + (v / max) * 85)}%, transparent)` : 'rgba(255,255,255,0.04)' }}>
                  <span className="sr-only">{cellLabel(dayLabels[d], h, v)}</span>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};
