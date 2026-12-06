/** A definition behind an info icon that works by tap and keyboard, not only by mouse hover. */
import React, { useEffect, useId, useRef, useState } from 'react';
import { Info } from 'lucide-react';

export const InfoTip: React.FC<{ text: string }> = ({ text }) => {
  const [open, setOpen] = useState(false);
  const id = useId();
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => { if (!ref.current?.contains(event.target as Node)) setOpen(false); };
    const onKey = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    document.addEventListener('pointerdown', close);
    document.addEventListener('keydown', onKey);
    return () => { document.removeEventListener('pointerdown', close); document.removeEventListener('keydown', onKey); };
  }, [open]);
  return (
    <span ref={ref} className="relative inline-flex align-middle">
      <button type="button" onClick={() => setOpen(value => !value)} aria-expanded={open} aria-describedby={open ? id : undefined} aria-label={text} title={text} className="-m-3 inline-flex min-h-11 min-w-11 items-center justify-center text-[var(--ordium-subtle)] hover:text-white">
        <Info className="w-3.5 h-3.5" aria-hidden="true" />
      </button>
      {open && (
        <span id={id} role="tooltip" className="absolute top-full start-0 z-30 mt-1 w-60 rounded-lg border border-white/10 bg-[var(--ordium-surface-raised)] p-3 text-xs font-normal leading-relaxed text-[var(--ordium-text)] shadow-[0_12px_32px_rgba(0,0,0,0.35)]">
          {text}
        </span>
      )}
    </span>
  );
};
