import React, { createContext, useCallback, useContext, useMemo, useState } from 'react';

interface BillingBannerVisibilityContextValue {
  bannerVisible: boolean;
  setBannerVisible: (visible: boolean) => void;
}

const BillingBannerVisibilityContext = createContext<BillingBannerVisibilityContextValue>({
  bannerVisible: false,
  setBannerVisible: () => {},
});

export function BillingBannerVisibilityProvider({ children }: { children: React.ReactNode }) {
  const [bannerVisible, setBannerVisibleState] = useState(false);

  const setBannerVisible = useCallback((visible: boolean) => {
    setBannerVisibleState(prev => (prev === visible ? prev : visible));
  }, []);

  const value = useMemo(
    () => ({ bannerVisible, setBannerVisible }),
    [bannerVisible, setBannerVisible],
  );

  return (
    <BillingBannerVisibilityContext.Provider value={value}>
      {children}
    </BillingBannerVisibilityContext.Provider>
  );
}

export function useBillingBannerVisibility() {
  return useContext(BillingBannerVisibilityContext);
}
