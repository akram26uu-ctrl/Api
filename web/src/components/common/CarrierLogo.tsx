import React, { useEffect, useState } from 'react';

/** Logo files live in web/public/carriers/<carrier_code>.svg (or .png), named after the carrier code. */
const LOGO_EXTENSIONS = ['svg', 'png'] as const;

interface CarrierLogoProps {
  code: string;
  name: string;
  size?: 'sm' | 'md';
  className?: string;
}

/** Carrier logo on a neutral tile (so any brand colours stay legible), or the carrier's initials when no logo file exists. */
export const CarrierLogo: React.FC<CarrierLogoProps> = ({ code, name, size = 'md', className = '' }) => {
  const [attempt, setAttempt] = useState(0);
  useEffect(() => setAttempt(0), [code]);

  const extension = LOGO_EXTENSIONS[attempt];
  const initials = (name || code).trim().split(/[\s_-]+/).filter(Boolean).slice(0, 2).map(part => part[0]).join('').toUpperCase();

  return (
    <span className={`carrier-logo carrier-logo--${size} ${extension ? '' : 'carrier-logo--fallback'} ${className}`} role="img" aria-label={name}>
      {extension ? (
        <img
          src={`/carriers/${encodeURIComponent(code)}.${extension}`}
          alt=""
          loading="lazy"
          decoding="async"
          draggable={false}
          onError={() => setAttempt(current => current + 1)}
        />
      ) : (
        <span aria-hidden="true">{initials || '•'}</span>
      )}
    </span>
  );
};
