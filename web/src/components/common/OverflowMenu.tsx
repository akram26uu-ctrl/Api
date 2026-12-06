/**
 * "More" menu for secondary actions: keeps every action available while showing one primary
 * button. Rendered in a portal with fixed positioning so scrolling containers never clip it.
 * Keyboard: Enter/Space/ArrowDown open, arrows move, Escape closes and returns focus.
 */
import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { MoreHorizontal } from 'lucide-react';

export interface OverflowItem {
  key: string;
  label: string;
  icon?: React.ReactNode;
  onSelect: () => void;
  danger?: boolean;
  disabled?: boolean;
  /** Extra classes, e.g. "md:hidden" for an action already shown as a button on wider screens. */
  className?: string;
}

interface Props {
  items: OverflowItem[];
  /** Accessible name of the trigger, e.g. "More actions". */
  label: string;
  /** Visible text next to the icon; icon-only when omitted. */
  text?: string;
  className?: string;
  /** Text-button trigger (no border); `icon` replaces the "…" icon (null for none). */
  bare?: boolean;
  icon?: React.ReactNode;
}

/** Enabled items visible at this width (an item may be hidden with a responsive class). */
function menuItems(menu: HTMLElement | null): HTMLButtonElement[] {
  if (!menu) return [];
  const nodes: HTMLButtonElement[] = [];
  menu.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not([disabled])').forEach(n => { if (n.offsetParent !== null) nodes.push(n); });
  return nodes;
}

export const OverflowMenu: React.FC<Props> = ({ items, label, text, className = '', bare = false, icon }) => {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number; minWidth: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const visible = items.filter(Boolean);

  const place = useCallback(() => {
    const r = triggerRef.current?.getBoundingClientRect();
    if (!r) return;
    const width = Math.max(200, r.width);
    const rtl = document.documentElement.dir === 'rtl';
    // Align to the trigger's inline-end edge, kept inside the viewport with a 8px margin.
    let left = rtl ? r.left : r.right - width;
    left = Math.min(Math.max(8, left), window.innerWidth - width - 8);
    const below = r.bottom + 6;
    const height = menuRef.current?.offsetHeight ?? 0;
    const top = height && below + height > window.innerHeight - 8 ? Math.max(8, r.top - height - 6) : below;
    setPos({ top, left, minWidth: width });
  }, []);

  useLayoutEffect(() => { if (open) place(); }, [open, place]);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node) && !triggerRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const reflow = () => place();
    document.addEventListener('mousedown', close);
    window.addEventListener('resize', reflow);
    window.addEventListener('scroll', reflow, true);
    requestAnimationFrame(() => menuItems(menuRef.current)[0]?.focus());
    return () => { document.removeEventListener('mousedown', close); window.removeEventListener('resize', reflow); window.removeEventListener('scroll', reflow, true); };
  }, [open, place]);

  const closeAndFocus = () => { setOpen(false); triggerRef.current?.focus(); };
  const onMenuKey = (e: React.KeyboardEvent) => {
    const nodes = menuItems(menuRef.current);
    const i = nodes.indexOf(document.activeElement as HTMLButtonElement);
    // The menu's keys stay in the menu: Escape must not also close a parent Drawer or Modal.
    if (['Escape', 'ArrowDown', 'ArrowUp', 'Home', 'End', 'Tab'].includes(e.key)) e.stopPropagation();
    if (e.key === 'Escape') { e.preventDefault(); closeAndFocus(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); nodes[(i + 1) % nodes.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); nodes[(i - 1 + nodes.length) % nodes.length]?.focus(); }
    else if (e.key === 'Home') { e.preventDefault(); nodes[0]?.focus(); }
    else if (e.key === 'End') { e.preventDefault(); nodes[nodes.length - 1]?.focus(); }
    else if (e.key === 'Tab') { e.preventDefault(); closeAndFocus(); }  // back to the trigger, inside any focus trap
  };

  if (visible.length === 0) return null;
  return (
    <>
      <button ref={triggerRef} type="button" aria-label={label} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined}
        onClick={() => setOpen(o => !o)}
        onKeyDown={e => { if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); } }}
        className={`inline-flex items-center justify-center gap-2 min-h-11 min-w-11 px-3 rounded-lg ${bare ? '' : 'border border-white/15 text-sm text-[var(--ordium-text)]'} hover:bg-white/5 focus:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ordium-signal)] ${className}`}>
        {icon === undefined ? <MoreHorizontal className="w-4 h-4" aria-hidden="true" /> : icon}{text && <span>{text}</span>}
      </button>
      {open && createPortal(
        <div ref={menuRef} id={menuId} role="menu" aria-label={label} onKeyDown={onMenuKey}
          style={pos ? { position: 'fixed', top: pos.top, left: pos.left, minWidth: pos.minWidth } : { position: 'fixed', visibility: 'hidden' }}
          className="z-[200] rounded-lg border border-white/10 bg-[var(--ordium-surface-raised)] p-1 shadow-[0_8px_24px_rgba(0,0,0,0.45)]">
          {visible.map(item => (
            <button key={item.key} type="button" role="menuitem" disabled={item.disabled}
              onClick={() => { setOpen(false); item.onSelect(); }}
              className={`w-full flex items-center gap-2.5 min-h-11 px-3 rounded-md text-sm text-start focus:outline-none focus-visible:bg-white/10 hover:bg-white/5 disabled:opacity-50 disabled:cursor-not-allowed ${item.danger ? 'text-[var(--ordium-danger)]' : 'text-[var(--ordium-text)]'} ${item.className ?? ''}`}>
              {item.icon && <span className="shrink-0 [&>svg]:w-4 [&>svg]:h-4" aria-hidden="true">{item.icon}</span>}
              <span className="flex-1">{item.label}</span>
            </button>
          ))}
        </div>,
        document.body,
      )}
    </>
  );
};
