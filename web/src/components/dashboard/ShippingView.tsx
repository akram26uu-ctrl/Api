/** «الشحن»: decisions waiting («بانتظار القرار») and parcels («الشحنات») under one page. */
import React from 'react';
import type { Environment } from '../../lib/api/types';
import { useLanguage } from '../../i18n/LanguageContext';
import { PlanLockNotice } from './PlanLockNotice';
import { PendingView } from './PendingView';
import { ShipmentsView } from './ShipmentsView';
import { PageTabs, PageTabsBar } from './PageTabs';
import type { DashboardRoute } from './DashboardLayout';

export type ShippingTab = 'pending' | 'shipments';

interface ShippingViewProps {
  initialTab: ShippingTab;
  /** Decisions waiting, shown on the tab (the rail badge's count). */
  pendingCount?: number;
  environment: Environment;
  storeName?: string;
  showPlanNotice: boolean;
  onTabChange: (tab: ShippingTab) => void;
  onNavigate: (route: DashboardRoute) => void;
}

export const ShippingView: React.FC<ShippingViewProps> = ({ initialTab, pendingCount, environment, storeName, showPlanNotice, onTabChange, onNavigate }) => {
  const { t } = useLanguage();
  return (
    <>
      <PageTabsBar>
        {showPlanNotice && <PlanLockNotice environment={environment} onUpgrade={() => onNavigate('settings/usage')} />}
        <PageTabs
          idPrefix="shipping"
          label={t('dashboard.sidebar.shipping', 'الشحن')}
          active={initialTab}
          onChange={onTabChange}
          tabs={[
            { id: 'pending', label: t('dashboard.sidebar.pending', 'بانتظار القرار'), count: pendingCount },
            { id: 'shipments', label: t('dashboard.sidebar.shipments', 'الشحنات') },
          ]}
        />
      </PageTabsBar>
      <div role="tabpanel" id="shipping-panel" aria-labelledby={`shipping-tab-${initialTab}`}>
        {initialTab === 'pending'
          ? <PendingView onNavigate={onNavigate} storeName={storeName} embedded />
          : <ShipmentsView environment={environment} onNavigate={onNavigate} embedded />}
      </div>
    </>
  );
};
