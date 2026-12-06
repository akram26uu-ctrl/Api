/** ORDIUM brand mark: one keyboard-accessible logo used across public and auth pages. */
import React from 'react';
import { useLanguage } from '../../i18n/LanguageContext';

interface BrandLogoProps {
  onClick?: () => void;
  subtitle?: string;
  compact?: boolean;
  className?: string;
}

export const BrandLogo: React.FC<BrandLogoProps> = ({ onClick, subtitle, compact = false, className = '' }) => {
  const { t } = useLanguage();
  const content = (
    <>
      <img src="/brand/logo-mark-128.png" alt="" aria-hidden="true" width={compact ? 28 : 34} height={compact ? 28 : 34} className={`ordium-brand-mark ${compact ? 'w-7 h-7' : 'w-[34px] h-[34px]'} shrink-0 object-contain transition-transform group-hover:scale-105`} />
      <span className="flex flex-col text-start leading-none">
        <span dir="ltr" className="font-mono text-base font-extrabold tracking-wider text-white">ORDIUM</span>
        {!compact && (
          <span className="mt-1 text-xs font-semibold tracking-wider rtl:tracking-normal text-[var(--ordium-signal)] uppercase whitespace-nowrap">
            {subtitle ?? t('mkt.brand.tagline', 'ذكاء المخاطر')}
          </span>
        )}
      </span>
    </>
  );

  if (!onClick) return <span className={`inline-flex items-center gap-2.5 select-none ${className}`}>{content}</span>;

  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={t('ui.home_link', 'ORDIUM — home')}
      className={`group inline-flex items-center gap-2.5 rounded-lg select-none bg-transparent border-0 p-0 cursor-pointer ${className}`}
    >
      {content}
    </button>
  );
};
