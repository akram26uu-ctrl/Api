import React, { useEffect, useRef, useState } from 'react';

/** Frame for a decorative 3D illustration. The model is lazy-loaded (see ../3d/lazy)
 *  and mounted only when the panel nears the viewport, so three.js is not downloaded
 *  or run during the initial page load. Hidden from assistive tech; the caption says
 *  what it illustrates. */
export const Model3DPanel: React.FC<{ caption: string; className?: string; children: React.ReactNode }> = ({ caption, className = '', children }) => {
  const ref = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const node = ref.current;
    if (!node) return;
    if (typeof IntersectionObserver === 'undefined') { setVisible(true); return; }
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { setVisible(true); observer.disconnect(); }
    }, { rootMargin: '300px 0px' });
    observer.observe(node);
    return () => observer.disconnect();
  }, []);
  return (
    <figure className={`rounded-2xl border border-white/10 bg-[var(--ordium-surface)]/60 p-2 ${className}`}>
      <div ref={ref} aria-hidden="true" className="h-[260px] sm:h-[360px] w-full overflow-hidden rounded-xl bg-[var(--ordium-canvas)]/80">
        {visible ? children : <div className="h-full w-full bg-[radial-gradient(ellipse_at_center,rgba(82,217,232,0.08),transparent_70%)]" />}
      </div>
      <figcaption className="px-3 pt-2.5 pb-1 text-sm text-[var(--ordium-subtle)] text-start">{caption}</figcaption>
    </figure>
  );
};
